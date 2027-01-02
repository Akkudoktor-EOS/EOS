"""EOSdash in a real (headless) browser.

These tests run only with ``pytest --browser-test`` (marker ``browser``) and need
the browser: ``uv run --extra dev playwright install chromium``. They start EOS
(which starts EOSdash) with temporary directories and check what unit tests
cannot see: that the pages render in a browser, in light and dark mode, without
JavaScript errors. This is also the place for checks of htmx page actions,
BokehJS plots and their dark mode.

Keep these tests few and coarse; test the logic of the pages in unit tests.
What only needs a form and htmx intercepts the requests and starts no server.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Literal
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fasthtml.common import to_xml
from fasthtml.core import htmxsrc
from starlette.testclient import TestClient

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.server.dash import components, prediction

if TYPE_CHECKING:
    from playwright.sync_api import (
        APIResponse,
        Browser,
        ConsoleMessage,
        Dialog,
        Page,
        Request,
        Route,
    )

pytestmark = pytest.mark.browser

# Console messages that are known and not caused by the page under test.
KNOWN_CONSOLE_NOISE = (
    # Tailwind is loaded from its CDN.
    "cdn.tailwindcss.com should not be used in production",
    # The configuration cards include the search box of the Config page in their requests.
    # The setup wizard shows the cards without that box, so htmx reports that it is missing.
    'The selector "#config-search" on hx-include returned no matches',
    # htmx writes an error for each request that it aborts. The search box aborts a search
    # that a newer search replaces, see ``hx-sync`` on the box.
    "htmx:afterRequest",
    "htmx:sendAbort",
)

# Time to wait for EOSdash (started by EOS after EOS is up) [s].
EOSDASH_STARTUP_S = 60
# Time to wait for page actions [ms].
PAGE_TIMEOUT_MS = 30000

# Element the menu tabs swap their content into.
PAGE_CONTENT_SELECTOR = "#page-content"
# The tab that the menu marks as the open page.
OPEN_TAB_SELECTOR = "#dashboard-menu [aria-current=page]"
# The search box of the Config page.
SEARCH_BOX = "input[name='search']"
# The forms of the PV planes in the setup wizard: an unconfirmed draft, the first and a new plane.
DRAFT_FORM = "form[data-pv-draft-form=true]"
FIRST_PLANE_FORM = "form[data-pv-plane-form]:has([name=plane_index][value='0'])"
NEW_PLANE_FORM = "form[data-pv-plane-form]:has([name=plane_index][value=new])"
# The name of the element that has the focus.
FOCUSED_NAME = "() => document.activeElement?.getAttribute('name')"
# htmx triggers ``htmx:afterSwap`` when the new content is in the page. It triggers
# ``htmx:afterSettle`` when it processed the content.
ARM_SETTLE = """() => {
    window.eosdashSettled = false
    const content = document.querySelector('#page-content')
    content.addEventListener('htmx:afterSwap', () => {
        content.addEventListener(
            'htmx:afterSettle', () => { window.eosdashSettled = true }, { once: true })
    }, { once: true })
}"""
SETTLED = "() => window.eosdashSettled === true"
# The page of a tab took the place of the element that loads it.
START_PAGE_LOADED = """() => document.querySelector('#page-content')
    && !document.querySelector('#page-content > [hx-trigger=load]')"""
# htmx triggers ``htmx:historyRestore`` on the body after it put the page of the history back.
# Its ``cacheMiss`` is true when htmx loaded that page from the server, because its history
# cache no longer had the page.
ARM_RESTORE = """() => {
    window.eosdashRestored = false
    window.eosdashCacheMiss = false
    document.body.addEventListener('htmx:historyRestore', event => {
        window.eosdashRestored = true
        window.eosdashCacheMiss = event.detail.cacheMiss === true
    }, { once: true })
}"""
RESTORED = "() => window.eosdashRestored === true"
CACHE_MISS = "() => window.eosdashCacheMiss === true"
# The pages that htmx keeps in the session storage for **Back** and **Forward**.
HISTORY_CACHE = "JSON.parse(sessionStorage.getItem('htmx-history-cache') || '[]')"
# Leave out the page with the given address from the history cache of htmx.
DROP_CACHED_PAGE = """address => {
    const cache = JSON.parse(sessionStorage.getItem('htmx-history-cache') || '[]')
    sessionStorage.setItem(
        'htmx-history-cache', JSON.stringify(cache.filter(page => page.url !== address)))
}"""
# htmx triggers ``htmx:afterOnLoad`` on the element of a request after it processed the answer,
# also an answer that swaps nothing.
ARM_ANSWER = """() => {
    window.eosdashAnswered = false
    document.querySelector('#page-content').addEventListener(
        'htmx:afterOnLoad', () => { window.eosdashAnswered = true }, { once: true })
}"""
ANSWERED = "() => window.eosdashAnswered === true"
CLIPBOARD = "() => navigator.clipboard.readText()"
# The scripts of the page highlight the JSON values that show, and give each a copy button with a
# text. A slow browser does that after the network is idle. A value that is highlighted without a
# button counts as ready, so that a test can find the missing button.
HIGHLIGHTED = """() => document.readyState === 'complete'
    && [...document.querySelectorAll('pre code:not(.nohighlight):not([data-highlighted])')]
        .every(block => !block.checkVisibility())"""


class DashPage:
    """A browser page on EOSdash that records JavaScript errors."""

    def __init__(self, page: Page, base_url: str) -> None:
        """Wrap a browser page and start recording errors.

        Args:
            page: Browser page to use.
            base_url: Base URL of EOSdash, e.g. ``http://127.0.0.1:8504``.
        """
        self.page = page
        self.base_url = base_url
        self.errors: list[str] = []
        page.set_default_timeout(PAGE_TIMEOUT_MS)
        page.on("pageerror", lambda exc: self.errors.append(f"pageerror: {exc}"))
        page.on("console", self._console)

    def _console(self, message: ConsoleMessage) -> None:
        """Record console errors that are not known noise."""
        if message.type != "error":
            return
        if any(noise in message.text for noise in KNOWN_CONSOLE_NOISE):
            return
        self.errors.append(f"console: {message.text}")

    def open(self) -> None:
        """Open the EOSdash start page and wait until the page of its tab is loaded.

        On a busy computer the network can be idle while the scripts of the head still run. The
        page has no content area then, or the start page did not yet ask for its tab.
        """
        self.page.goto(f"{self.base_url}/", wait_until="networkidle")
        self.page.wait_for_function(START_PAGE_LOADED)

    def tab_paths(self) -> list[str]:
        """Return the paths of the menu tabs."""
        paths: list[str] = self.page.eval_on_selector_all(
            "ul li button[hx-get^='/eosdash/']",
            "buttons => buttons.map(b => b.getAttribute('hx-get'))",
        )
        return paths

    def marked_tabs(self) -> list[str]:
        """Return the paths of the menu tabs that are marked as the open page."""
        paths: list[str] = self.page.eval_on_selector_all(
            OPEN_TAB_SELECTOR, "tabs => tabs.map(tab => tab.getAttribute('hx-get'))"
        )
        return paths

    def page_content(self) -> str:
        """Return the HTML of the page content area."""
        return self.page.inner_html(PAGE_CONTENT_SELECTOR)

    def page_text(self) -> str:
        """Return the text of the page content area, with the texts of the copy buttons."""
        self.page.wait_for_function(HIGHLIGHTED)
        return self.page.inner_text(PAGE_CONTENT_SELECTOR)

    def address(self) -> str:
        """Return the path and the query of the address of the page, without the host."""
        return self.page.evaluate("() => location.pathname + location.search")

    def history_length(self) -> int:
        """Return the number of entries in the history of the browser."""
        return self.page.evaluate("() => history.length")

    def cached_pages(self) -> int:
        """Return the number of pages that htmx keeps in its history cache."""
        return self.page.evaluate(f"() => ({HISTORY_CACHE}).length")

    def drop_cached_page(self, address: str) -> None:
        """Leave out the page with this address from the history cache of htmx.

        htmx saves the current page under the address in the key ``htmx-current-path-for-history``
        of the session storage before it goes back. That key must stay. Without it htmx saves the
        current page under the address of the page before, and **Back** shows the current page.
        """
        self.page.evaluate(DROP_CACHED_PAGE, address)

    def open_tab(self, path: str) -> int:
        """Click a menu tab and wait until its content is swapped in.

        The content area is emptied before the click, so content left over from
        the previous tab cannot be mistaken for the new tab: htmx does not swap
        error responses, which leaves the content area empty.

        htmx swaps the content in after the response has arrived. For a
        successful response this waits until the content area is filled again;
        ``wait_for_load_state()`` would not wait, as the page itself is loaded.

        Args:
            path: Path of the tab, as in its ``hx-get`` attribute.

        Returns:
            HTTP status of the tab request.
        """
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        self.page.eval_on_selector(PAGE_CONTENT_SELECTOR, "element => element.replaceChildren()")
        # The tabs add query values (e.g. dark=true): compare the path only.
        with self.page.expect_response(
            lambda response: urlsplit(response.url).path == path
        ) as response_info:
            self.page.click(f"button[hx-get='{path}']")
        response = response_info.value
        if response.ok:
            try:
                self.page.wait_for_function(
                    "selector => document.querySelector(selector)?.innerHTML.trim() !== ''",
                    arg=PAGE_CONTENT_SELECTOR,
                )
            except PlaywrightTimeoutError:
                # Nothing was swapped in; the caller's content check reports it.
                pass
        return response.status

    def swap(self, action: Callable[[], object]) -> None:
        """Run an action that makes htmx swap the page content. Return when htmx processed the swap.

        htmx attaches its behavior to the new content some time after the swap. An input or a
        submit that comes before that reaches the browser and not htmx.

        The settle of a swap before the action can be pending when this method arms the listener.
        Only a settle after the next ``htmx:afterSwap`` counts.

        Args:
            action: The action, for example typing into the search box.
        """
        self.page.evaluate(ARM_SETTLE)
        action()
        self.page.wait_for_function(SETTLED)

    def answer(self, action: Callable[[], object]) -> None:
        """Run an action that makes htmx send a request. Return when htmx processed the answer.

        The request must come from an element in the page content. The event ``htmx:afterOnLoad``
        comes also for an answer that swaps nothing, for example one with the status 500. For that
        answer ``swap()`` does not return.

        Args:
            action: The action, for example typing into the search box.
        """
        self.page.evaluate(ARM_ANSWER)
        action()
        self.page.wait_for_function(ANSWERED)

    def go_back(self) -> bool:
        """Go one page back. Return when htmx put the page of the history back.

        htmx swaps that page into the body and not into the page content. So ``swap()``
        does not see it. Return True when htmx loaded the page from the server, because its
        history cache no longer had the page.
        """
        self.page.evaluate(ARM_RESTORE)
        self.page.go_back()
        self.page.wait_for_function(RESTORED)
        return self.page.evaluate(CACHE_MISS)


def wait_for_eosdash(base_url: str) -> None:
    """Wait until EOSdash answers; EOS starts it after its own startup."""
    deadline = time.monotonic() + EOSDASH_STARTUP_S
    while time.monotonic() < deadline:
        try:
            if requests.get(f"{base_url}/eosdash/health", timeout=2).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    pytest.fail(f"EOSdash at {base_url} did not start within {EOSDASH_STARTUP_S} s")


@pytest.fixture(scope="class")
def servers(server_setup_for_class: dict[str, Any]) -> dict[str, Any]:
    """EOS and EOSdash, started with temporary directories for the test class."""
    wait_for_eosdash(str(server_setup_for_class["eosdash_server"]))
    return server_setup_for_class


class TestEOSdashInBrowser:
    """EOSdash pages rendered in headless Chromium."""

    eos_env = {"EOS_CONFIG_EXPORT_SECRETS": "true"}  # For the backup of the configuration

    def test_pv_draft_survives_reload_after_an_interrupted_edit(
        self, dash: DashPage, servers: dict[str, Any]
    ) -> None:
        """The browser keeps an uncertain edit and its original index through reloads.

        This takes over one second because it waits for browser requests and page updates.
        """
        planes_url = f"{servers['server']}/v1/config/pvforecast/planes"
        provider_url = f"{servers['server']}/v1/config/pvforecast/provider"
        original = requests.get(planes_url, timeout=10).json()
        original_provider = requests.get(provider_url, timeout=10).json()
        try:
            requests.put(provider_url, json="PVForecastAkkudoktor", timeout=10).raise_for_status()
            requests.put(
                planes_url, json=[{"name": "Original", "peakpower": 1}], timeout=10
            ).raise_for_status()
            page = dash.page
            page.goto(f"{dash.base_url}/eosdash/wizard?wizard_step=pv", wait_until="networkidle")
            page.locator("summary").filter(has_text="1: Original").first.click()
            page.locator("#pv-plane-0-name").fill("Draft")

            def disconnect(route: Route) -> None:
                fields = (
                    parse_qs(route.request.post_data or "")
                    if route.request.method == "POST"
                    else {}
                )
                if fields.get("action") == ["save_pv_plane"]:
                    route.abort("failed")
                else:
                    route.continue_()

            page.route("**/eosdash/wizard", disconnect)
            page.locator(
                'form:has(input[name="plane_index"][value="0"]) button[type="submit"]'
            ).click()
            page.wait_for_selector('input[name="unconfirmed"]', state="attached")
            page.unroute("**/eosdash/wizard", disconnect)
            page.reload(wait_until="networkidle")
            form = page.locator('form[data-pv-draft-form="true"]')
            form.wait_for(state="visible")
            assert form.locator('input[name="plane_index"]').input_value() == "0"
            assert form.locator('input[name="name"]').input_value() == "Draft"
            page.get_by_text("Add PV plane", exact=True).click()
            page.locator("#pv-plane-new-name").fill("Another plane")
            page.locator("#pv-plane-new-peakpower").fill("0.2")
            page.locator(
                'form:has(input[name="plane_index"][value="new"]) button[type="submit"]'
            ).click()
            page.get_by_text(
                "Finish or discard the current PV draft before saving another plane."
            ).wait_for()
            form.get_by_role("button", name="Check the current planes").click()
            page.wait_for_selector(
                'form[data-pv-draft-form="true"]:not(:has(input[name="unconfirmed"]))'
            )
            form.locator('input[name="name"]').fill("Edited draft")
            page.locator("#wizard-next").click()
            page.wait_for_function(
                "JSON.parse(document.querySelector('#wizard').getAttribute('hx-vals')).wizard_step === 'weather'"
            )
            page.locator("#wizard-back").click()
            form.wait_for(state="visible")
            page.reload(wait_until="networkidle")
            form.wait_for(state="visible")
            assert form.locator('input[name="plane_index"]').input_value() == "0"
            assert form.locator('input[name="name"]').input_value() == "Edited draft"
            form.get_by_role("button", name="Discard draft").click()
            form.wait_for(state="detached")
            assert requests.get(planes_url, timeout=10).json()[0]["name"] == "Original"
        finally:
            requests.put(planes_url, json=original, timeout=10).raise_for_status()
            requests.put(provider_url, json=original_provider, timeout=10).raise_for_status()

    @pytest.fixture
    def pv_planes(self, servers: dict[str, Any]) -> Iterator[Callable[..., list[Any]]]:
        """Return a function that sets the planes, if given, and returns the names of the planes."""
        url = f"{servers['server']}/v1/config/pvforecast"
        original = {
            key: requests.get(f"{url}/{key}", timeout=10).json() for key in ("planes", "provider")
        }
        requests.put(
            f"{url}/provider", json="PVForecastAkkudoktor", timeout=10
        ).raise_for_status()

        def planes(*names: str) -> list[Any]:
            if names:
                entries = [{"name": name, "peakpower": 1} for name in names]
                requests.put(f"{url}/planes", json=entries, timeout=10).raise_for_status()
            return [plane["name"] for plane in requests.get(f"{url}/planes", timeout=10).json()]

        yield planes
        for key, value in original.items():
            requests.put(f"{url}/{key}", json=value, timeout=10).raise_for_status()

    def _lose_answers(self, page: Page, form: str, actions: tuple[str, ...]) -> None:
        """Save the form of a plane while the browser loses the requests of the actions."""

        def disconnect(route: Route) -> None:
            fields = parse_qs(route.request.post_data or "")
            if fields.get("action", [""])[0] in actions:
                route.abort("failed")
            else:
                route.continue_()

        page.route("**/eosdash/wizard", disconnect)
        page.locator(f"{form} button[type=submit]").click()
        if "restore_pv_plane" in actions:
            page.locator("[data-pv-no-answer-warning]").wait_for()
        else:
            page.locator(f"{DRAFT_FORM} [name=unconfirmed]").wait_for(state="attached")
        page.unroute("**/eosdash/wizard", disconnect)

    def test_pv_draft_leaves_the_rest_of_the_page(
        self, dash: DashPage, servers: dict[str, Any], pv_planes: Callable[..., list[Any]]
    ) -> None:
        """A restored draft keeps the language and the message of a deleted plane.

        A provider without planes has no editor for the draft. The browser must not ask for it
        again and again. This takes over one second because it waits for browser requests.
        """
        pv_planes("First", "Second")
        page = dash.page
        page.goto(
            f"{dash.base_url}/eosdash/wizard?wizard_step=pv&wizard_language=de",
            wait_until="networkidle",
        )
        page.get_by_text("1: First").first.click()
        self._lose_answers(page, FIRST_PLANE_FORM, ("save_pv_plane",))
        assert "Entwurf verwerfen" in page.inner_text(DRAFT_FORM)

        page.get_by_text("2: Second").first.click()
        page.get_by_text("Fläche löschen").last.click()
        page.get_by_role("button", name="Löschen bestätigen").last.click()
        page.get_by_text("2: Second").first.wait_for(state="detached")
        page.locator(DRAFT_FORM).wait_for()
        assert pv_planes() == ["First"]
        assert page.get_by_text("PV-Fläche gelöscht.").is_visible()

        url = f"{servers['server']}/v1/config/pvforecast/provider"
        requests.put(url, json="PVForecastImport", timeout=10).raise_for_status()
        posts: list[str] = []
        page.on("request", lambda request: posts.append(request.method))
        dash.swap(lambda: page.click("#wizard-step-pv"))
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(500)
        assert posts.count("POST") <= 1

    def test_pv_draft_after_an_outage_of_eosdash(
        self, dash: DashPage, pv_planes: Callable[..., list[Any]]
    ) -> None:
        """A save works again after EOSdash was away, or if the browser keeps an unreadable draft.

        This takes over one second because it waits for browser requests and page updates.
        """
        pv_planes("First")
        page = dash.page
        page.goto(f"{dash.base_url}/eosdash/wizard?wizard_step=pv", wait_until="networkidle")
        page.get_by_text("Add PV plane", exact=True).click()
        page.fill("#pv-plane-new-name", "Second")
        self._lose_answers(page, NEW_PLANE_FORM, ("save_pv_plane", "restore_pv_plane"))
        page.fill("#pv-plane-new-name", "Edited")
        page.locator(f"{NEW_PLANE_FORM} button[type=submit]").click()
        page.locator(DRAFT_FORM).wait_for()
        assert page.input_value("#pv-plane-new-name") == "Edited"
        original = json.loads(page.locator(f'{DRAFT_FORM} input[name="unconfirmed"]').input_value())
        assert original["form"]["name"] == "Second"
        dash.swap(lambda: page.get_by_role("button", name="Check the current planes").click())
        dash.swap(lambda: page.locator(f"{DRAFT_FORM} button[type=submit]").click())
        assert pv_planes() == ["First", "Edited"]

        for draft in ("{", "null"):
            page.evaluate(
                "draft => sessionStorage.setItem('eos-pv-draft:/eosdash/wizard', draft)", draft
            )
            page.reload(wait_until="networkidle")
            page.get_by_text("1: First").first.click()
            page.fill("#pv-plane-0-name", draft)
            dash.swap(lambda: page.locator(f"{FIRST_PLANE_FORM} button[type=submit]").click())
            assert pv_planes() == [draft, "Edited"]
            pv_planes("First", "Edited")

    def test_pv_draft_keeps_an_edit_during_its_restore(
        self, dash: DashPage, pv_planes: Callable[..., list[Any]]
    ) -> None:
        """An answer with the draft from before the last edit does not replace the newer entry.

        This takes over one second because it waits for browser requests and page updates.
        """
        pv_planes("First")
        page = self._open_new_plane(dash, "Second")
        held: list[Route] = []

        def disconnect(route: Route) -> None:
            data = route.request.post_data or ""
            if "action=save_pv_plane" in data:
                route.abort("failed")
            elif "action=restore_pv_plane" in data and not held:
                held.append(route)
            else:
                route.continue_()

        page.route("**/eosdash/wizard", disconnect)
        with page.expect_request(
            lambda request: "action=restore_pv_plane" in (request.post_data or "")
        ):
            page.locator(f"{NEW_PLANE_FORM} button[type=submit]").click()
        page.fill("#pv-plane-new-name", "Edited")
        held[0].continue_()
        page.locator(f"{DRAFT_FORM} [name=unconfirmed]").wait_for(state="attached")
        stored = "JSON.parse(sessionStorage.getItem('eos-pv-draft:/eosdash/wizard'))"
        assert page.input_value("#pv-plane-new-name") == "Edited"
        assert page.evaluate(stored)["name"] == "Edited"
        assert json.loads(page.evaluate(stored)["unconfirmed"])["form"]["name"] == "Second"
        assert not page.locator("[data-pv-no-answer-warning]").is_visible()
        dash.swap(lambda: page.get_by_role("button", name="Check the current planes").click())
        assert page.input_value("#pv-plane-new-name") == "Edited"
        assert page.evaluate(stored)["name"] == "Edited"

    def _open_new_plane(self, dash: DashPage, name: str) -> Page:
        """Open the PV step and name a new plane there."""
        dash.page.goto(f"{dash.base_url}/eosdash/wizard?wizard_step=pv", wait_until="networkidle")
        dash.page.get_by_text("Add PV plane", exact=True).click()
        dash.page.fill("#pv-plane-new-name", name)
        return dash.page

    def _save_without_answer(self, page: Page, form: str) -> None:
        """Save a plane. EOSdash stores it, but its answer does not reach the browser."""

        def disconnect(route: Route) -> None:
            if "action=save_pv_plane" in (route.request.post_data or ""):
                route.fetch()
            route.abort("failed")

        page.route("**/eosdash/wizard", disconnect)
        page.locator(f"{form} button[type=submit]").click()
        page.locator("[data-pv-no-answer-warning]").wait_for()
        page.unroute("**/eosdash/wizard", disconnect)

    def test_pv_draft_is_not_saved_again_without_an_answer(
        self, dash: DashPage, pv_planes: Callable[..., list[Any]]
    ) -> None:
        """A checked draft needs a new check if EOSdash does not answer its next save either.

        This takes over one second because it waits for browser requests and page updates.
        """
        pv_planes("First")
        page = self._open_new_plane(dash, "Second")
        self._lose_answers(page, NEW_PLANE_FORM, ("save_pv_plane",))
        dash.swap(lambda: page.get_by_role("button", name="Check the current planes").click())
        self._save_without_answer(page, DRAFT_FORM)
        page.fill("#pv-plane-new-name", "Edited")
        page.locator(f"{DRAFT_FORM} button[type=submit]").click()
        page.locator(f"{DRAFT_FORM} [name=unconfirmed]").wait_for(state="attached")
        assert page.locator(f"{DRAFT_FORM} button[type=submit]").is_disabled()
        assert page.input_value("#pv-plane-new-name") == "Edited"
        unconfirmed = page.locator(f"{DRAFT_FORM} [name=unconfirmed]").input_value()
        assert json.loads(unconfirmed)["form"]["name"] == "Second"
        assert pv_planes() == ["First", "Second"]

    def test_pv_plane_is_stored_once_without_storage_in_the_browser(
        self, dash: DashPage, pv_planes: Callable[..., list[Any]]
    ) -> None:
        """Without the storage of the browser, a save without an answer needs the check, too.

        This takes over one second because it waits for browser requests and page updates.
        """
        pv_planes("First")
        dash.page.add_init_script(
            "for (const name of ['getItem', 'setItem', 'removeItem'])"
            " Storage.prototype[name] = () => { throw new Error('no storage') }"
        )
        page = self._open_new_plane(dash, "Second")
        self._save_without_answer(page, NEW_PLANE_FORM)
        assert page.locator("[data-pv-storage-warning]").is_visible()
        page.locator(f"{NEW_PLANE_FORM} button[type=submit]").click()
        page.locator(f"{DRAFT_FORM} [name=unconfirmed]").wait_for(state="attached")
        assert pv_planes() == ["First", "Second"]
        page.get_by_role("button", name="Discard draft").click()
        page.locator(DRAFT_FORM).wait_for(state="detached")

    def test_pv_draft_equal_to_another_plane_is_not_taken_for_it(
        self, dash: DashPage, pv_planes: Callable[..., list[Any]]
    ) -> None:
        """An equal plane from before does not stand for a save that did not reach EOSdash.

        This takes over one second because it waits for browser requests and page updates.
        """
        pv_planes("First")
        page = self._open_new_plane(dash, "First")
        page.fill("#pv-plane-new-peakpower", "1")
        self._lose_answers(page, NEW_PLANE_FORM, ("save_pv_plane",))
        page.fill("#pv-plane-new-name", "Second")
        dash.swap(lambda: page.get_by_role("button", name="Check the current planes").click())
        dash.swap(lambda: page.locator(f"{DRAFT_FORM} button[type=submit]").click())
        assert pv_planes() == ["First", "Second"]

    def test_pv_draft_is_compared_with_the_same_planes_after_a_reload(
        self, dash: DashPage, pv_planes: Callable[..., list[Any]]
    ) -> None:
        """A second check does not take an equal plane from before for the lost save either.

        This takes over one second because it waits for browser requests and page updates.
        """
        pv_planes("First")
        page = self._open_new_plane(dash, "First")
        page.fill("#pv-plane-new-peakpower", "1")
        self._lose_answers(page, NEW_PLANE_FORM, ("save_pv_plane",))
        for check in range(2):
            if check:
                page.reload(wait_until="networkidle")
                page.locator(f"{DRAFT_FORM} [name=unconfirmed]").wait_for(state="attached")
            dash.swap(lambda: page.get_by_role("button", name="Check the current planes").click())
            assert page.locator(f"{DRAFT_FORM} [name=plane_index]").input_value() == "new"
            assert "has the values you sent" not in page.inner_text(DRAFT_FORM)
        assert pv_planes() == ["First"]

    def test_pv_draft_and_the_entries_of_another_plane(
        self, dash: DashPage, pv_planes: Callable[..., list[Any]]
    ) -> None:
        """The draft has the calculated peak power. Another plane keeps its entries without it.

        This takes over one second because it waits for browser requests and page updates.
        """
        pv_planes("First")
        page = dash.page
        page.goto(f"{dash.base_url}/eosdash/wizard", wait_until="networkidle")
        dash.swap(lambda: page.click("#wizard-step-pv"))
        page.get_by_text("1: First").first.click()
        self._lose_answers(page, FIRST_PLANE_FORM, ("save_pv_plane",))
        form = page.locator(DRAFT_FORM)
        form.get_by_text("Calculate peak power from modules").click()
        page.fill("#pv-plane-0-module-count", "10")
        page.fill("#pv-plane-0-module-power", "400")
        form.get_by_role("button", name="Calculate", exact=True).click()
        page.reload(wait_until="networkidle")
        dash.swap(lambda: page.click("#wizard-step-pv"))
        form.wait_for()
        assert page.input_value("#pv-plane-0-peakpower") == "4"

        page.get_by_text("Add PV plane", exact=True).click()
        page.fill("#pv-plane-new-name", "Second")
        page.locator(f"{NEW_PLANE_FORM} button[type=submit]").click()
        box = page.locator("[data-pv-existing-draft-warning]").bounding_box()
        assert box is not None and 0 < box["y"] < 1000
        form.get_by_role("button", name="Discard draft").click()
        form.wait_for(state="detached")
        assert page.locator("[data-pv-existing-draft-warning]").is_hidden()
        assert page.input_value("#pv-plane-0-peakpower") == "1.0"
        dash.swap(lambda: page.locator(f"{NEW_PLANE_FORM} button[type=submit]").click())
        assert pv_planes() == ["First", "Second"]

    def test_pv_plane_editor(self, dash: DashPage, servers: dict[str, Any]) -> None:
        """Create, recover, edit and delete a plane in the browser and the real EOS API.

        This takes over one second because it waits for each browser request and page update.
        """
        api = str(servers["server"])
        provider_url = f"{api}/v1/config/pvforecast/provider"
        planes_url = f"{api}/v1/config/pvforecast/planes"
        original_provider = requests.get(provider_url, timeout=10).json()
        original_planes = requests.get(planes_url, timeout=10).json()
        try:
            requests.put(
                provider_url, json="PVForecastAdaptiveAkkudoktor", timeout=10
            ).raise_for_status()
            requests.put(planes_url, json=[], timeout=10).raise_for_status()
            assert dash.open_tab("/eosdash/wizard") == 200
            dash.swap(lambda: dash.page.click("#wizard-step-pv"))
            dash.page.get_by_text("Add PV plane", exact=True).click()
            dash.page.fill("#pv-plane-new-name", "West")
            dash.page.locator("#pv-plane-new-surface_azimuth").locator("..").locator(
                "select"
            ).select_option("270")
            assert dash.page.input_value("#pv-plane-new-surface_azimuth") == "270"
            dash.page.fill("#pv-plane-new-surface_tilt", "25")
            calculator = dash.page.locator("summary:text-is('Calculate peak power from modules')")
            calculator.click()
            form = dash.page.locator("form:has(input[name=plane_index][value=new])")
            form.get_by_role("button", name="Calculate", exact=True).click()
            assert "positive whole number" in dash.page.inner_text("#pv-plane-new-module-error")
            dash.page.fill("#pv-plane-new-module-count", "7")
            dash.page.fill("#pv-plane-new-module-power", "500")
            form.get_by_role("button", name="Calculate", exact=True).click()
            assert dash.page.input_value("#pv-plane-new-peakpower") == "3.5"
            # Enter calculates, too, and does not save the plane without the result
            dash.page.fill("#pv-plane-new-peakpower", "")
            dash.page.press("#pv-plane-new-module-power", "Enter")
            assert dash.page.input_value("#pv-plane-new-peakpower") == "3.5"
            assert requests.get(planes_url, timeout=10).json() == []
            # A closed section with an invalid value opens, so the browser can show its message
            dash.page.fill("#pv-plane-new-module-count", "1.5")
            calculator.click()
            form.locator("button[type=submit]").click()
            assert dash.page.locator("#pv-plane-new-module-count").is_visible()
            dash.page.fill("#pv-plane-new-module-count", "7")
            dash.page.fill("#pv-plane-new-inverter_paco", "3000")
            dash.page.get_by_text("Advanced settings", exact=True).click()
            dash.page.fill("#pv-plane-new-measurement_key", "pv-west-w")
            dash.page.fill("#pv-plane-new-userhorizon", "1; 2; 3")
            dash.page.fill("#pv-plane-new-surface_azimuth", "400")
            dash.swap(
                lambda: dash.page.locator(
                    "form:has(input[name=plane_index][value=new]) button[type=submit]"
                ).click()
            )
            # The error of a refused save shows at the button, and the open section stays open
            assert requests.get(planes_url, timeout=10).json() == []
            box = dash.page.get_by_text("Could not save the plane").bounding_box()
            assert box is not None and 200 < box["y"] < 1000
            assert dash.page.locator("#pv-plane-new-measurement_key").is_visible()
            dash.page.fill("#pv-plane-new-surface_azimuth", "270")
            dash.swap(lambda: form.locator("button[type=submit]").click())
            plane = requests.get(planes_url, timeout=10).json()[0]
            assert (plane["name"], plane["surface_azimuth"], plane["peakpower"]) == (
                "West",
                270,
                3.5,
            )
            assert plane["measurement_key"] == "pv-west-w"
            assert plane["userhorizon"] == [1, 2, 3]
            dash.page.get_by_text("1: West", exact=True).first.click()
            dash.page.fill("#pv-plane-0-peakpower", "3.7")
            requests.put(planes_url, json=[], timeout=10).raise_for_status()
            dash.swap(
                lambda: dash.page.locator(
                    "form:has(input[name=plane_index][value='0']) button[type=submit]"
                ).click()
            )
            assert dash.page.input_value("#pv-plane-new-peakpower") == "3.7"
            assert "Recover unsaved plane as new" in dash.page_text()
            dash.swap(
                lambda: dash.page.locator(
                    "form:has(input[name=plane_index][value=new]) button[type=submit]"
                ).click()
            )
            assert requests.get(planes_url, timeout=10).json()[0]["peakpower"] == 3.7
            dash.page.get_by_text("1: West", exact=True).first.click()
            dash.page.fill("#pv-plane-0-peakpower", "4.2")
            dash.swap(
                lambda: dash.page.locator(
                    "form:has(input[name=plane_index][value='0']) button[type=submit]"
                ).click()
            )
            assert requests.get(planes_url, timeout=10).json()[0]["peakpower"] == 4.2
            assert requests.get(planes_url, timeout=10).json()[0]["measurement_key"] == "pv-west-w"
            dash.page.get_by_text("1: West", exact=True).first.click()
            dash.page.get_by_text("Delete plane", exact=True).click()
            dash.swap(
                lambda: dash.page.get_by_role("button", name="Confirm delete", exact=True).click()
            )
            assert requests.get(planes_url, timeout=10).json() == []
            assert dash.errors == []
        finally:
            requests.put(planes_url, json=original_planes, timeout=10).raise_for_status()
            requests.put(provider_url, json=original_provider, timeout=10).raise_for_status()

    @pytest.fixture
    def dash(
        self, chromium: Browser, servers: dict[str, Any], request: pytest.FixtureRequest
    ) -> Iterator[DashPage]:
        """A fresh page; parametrize ``dash`` indirectly with "light" or "dark" for the color scheme.

        ``chromium`` comes before ``servers`` so that a missing browser fails before EOS is started.
        """
        color_scheme: Literal["light", "dark"] = (
            "dark" if getattr(request, "param", "light") == "dark" else "light"
        )
        context = chromium.new_context(
            viewport={"width": 1400, "height": 1000}, color_scheme=color_scheme
        )
        try:
            page = DashPage(context.new_page(), str(servers["eosdash_server"]))
            page.open()
            yield page
        finally:
            context.close()

    @pytest.mark.parametrize("dash", ["light", "dark"], indirect=True)
    def test_every_tab_renders_without_errors(self, dash: DashPage) -> None:
        """Every menu tab loads successfully and renders content without JavaScript errors."""
        paths = dash.tab_paths()
        assert paths
        for path in paths:
            status = dash.open_tab(path)
            assert status == 200, f"{path}: HTTP {status}"
            assert dash.page_content().strip(), f"{path}: no content rendered"
        assert dash.errors == []

    def test_tab_addresses_show_the_whole_page(self, dash: DashPage) -> None:
        """The path of a tab and the address of a search show the menu and the footer.

        A search on the Config page puts its text into the address of the browser. So a reload
        of the page asks the route of a tab for a page, and not for the content of a swap of
        htmx. A click on a tab puts the path of the tab into the address and adds no entry to
        the history of the browser.

        The case needs about 6 seconds. It loads each of the 7 tabs twice, by a click and by
        its path. It loads the Config page 2 more times.
        """

        def assert_whole_page() -> None:
            """The page has the 7 menu tabs, the footer and the content area."""
            assert len(dash.tab_paths()) == 7
            assert dash.page.locator("#footer-content").count() == 1
            assert dash.page.locator(PAGE_CONTENT_SELECTOR).count() == 1

        assert dash.open_tab("/eosdash/configuration") == 200
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general.latitude"))
        assert dash.page.locator("#page-content summary").count() == 2

        dash.page.reload(wait_until="networkidle")
        assert_whole_page()
        assert dash.page.locator(SEARCH_BOX).input_value() == "general.latitude"
        assert dash.page.locator("#page-content summary").count() == 2

        for path in dash.tab_paths():
            entries = dash.history_length()
            assert dash.open_tab(path) == 200
            assert urlsplit(dash.address()).path == path
            assert dash.history_length() == entries
            assert dash.marked_tabs() == [path]
            text = dash.page_text()
            dash.page.goto(f"{dash.base_url}{path}", wait_until="networkidle")
            assert_whole_page()
            assert dash.marked_tabs() == [path]
            assert dash.page_text() == text, path
        assert dash.errors == []

    def test_start_page_on_a_phone(self, dash: DashPage) -> None:
        """The start page opens a tab, and a click that comes before its late answer wins.

        If the page of the clicked tab fails to load, the start page goes on.
        On a narrow screen the menu is one row, and the open tab is in view.
        The case needs about 4 seconds. It loads the start page twice and waits for the network.
        """
        late: list[Route] = []
        dash.page.set_viewport_size({"width": 390, "height": 844})
        dash.page.route("**/eosdash/wizard?*", late.append)
        with dash.page.expect_request("**/eosdash/wizard?*"):
            dash.page.goto(f"{dash.base_url}/")
        assert dash.marked_tabs() == ["/eosdash/wizard"]

        dash.page.route("**/eosdash/about?*", lambda route: route.fulfill(status=502), times=1)
        with dash.page.expect_response("**/eosdash/about?*"):
            dash.page.click("button[hx-get='/eosdash/about']")
        dash.swap(lambda: late.pop().continue_())
        assert dash.page.locator("#wizard").count() == 1
        assert dash.marked_tabs() == ["/eosdash/wizard"]

        with dash.page.expect_request("**/eosdash/wizard?*"):
            dash.page.goto(f"{dash.base_url}/")
        dash.swap(lambda: dash.page.click("button[hx-get='/eosdash/about']"))
        for route in late:
            route.continue_()
        dash.page.wait_for_load_state("networkidle")

        assert urlsplit(dash.address()).path == "/eosdash/about"
        assert dash.marked_tabs() == ["/eosdash/about"]
        assert "Akkudoktor EOSdash" in dash.page_text()
        tab = dash.page.locator(OPEN_TAB_SELECTOR).bounding_box()
        menu = dash.page.locator("#dashboard-menu").bounding_box()
        assert tab and menu
        assert tab["x"] >= 0 and tab["x"] + tab["width"] <= 390
        assert menu["height"] < 2 * tab["height"]

    def test_open_tab_is_in_view_after_a_phone_turns(
        self, chromium: "Browser", servers: dict[str, Any]
    ) -> None:
        """The menu scrolls to the open tab, also if the footer is wider than the screen.

        The width of the window is then the same in both directions.
        The case needs about 2 seconds. It loads a page in a context for phones.
        """
        context = chromium.new_context(
            viewport={"width": 320, "height": 568}, is_mobile=True, has_touch=True
        )
        try:
            page = context.new_page()
            page.goto(f"{servers['eosdash_server']}/eosdash/about", wait_until="networkidle")
            # The width of the real footer depends on the fonts of the computer
            page.add_style_tag(content="#footer-content { min-width: 600px; }")
            page.evaluate("""() => window.addEventListener("resize", () => {
                window.eosdashTurnedTo = screen.width > screen.height ? "landscape" : "portrait"
            })""")
            for width, height, turned in ((568, 320, "landscape"), (320, 568, "portrait")):
                page.set_viewport_size({"width": width, "height": height})
                # The browser reports two changes of the size in one frame as one
                page.wait_for_function(
                    "turned => window.eosdashTurnedTo === turned", arg=turned, timeout=5000
                )
            page.wait_for_function(
                """selector => {
                    const menu = document.getElementById("dashboard-menu").getBoundingClientRect();
                    const tab = document.querySelector(selector).getBoundingClientRect();
                    return tab.left >= menu.left - 1 && tab.right <= menu.right + 1;
                }""",
                arg=OPEN_TAB_SELECTOR,
                timeout=5000,
            )
        finally:
            context.close()

    def test_a_mouse_reaches_the_tabs_in_a_narrow_window(
        self, chromium: "Browser", servers: dict[str, Any]
    ) -> None:
        """The menu has a scrollbar if its tabs do not fit, and a mouse can move it to the last tab.

        Playwright hides all scrollbars. So the case starts its own browser. macOS can lay them over
        the content and hide them until the menu moves. The case turns that off.
        It takes some seconds, as it starts a browser and loads a page.
        """
        browser = chromium.browser_type.launch(
            ignore_default_args=["--hide-scrollbars"], args=["--disable-features=OverlayScrollbar"]
        )
        try:
            page = browser.new_page(viewport={"width": 480, "height": 800})
            page.goto(f"{servers['eosdash_server']}/eosdash/plan", wait_until="networkidle")
            box = page.locator("#dashboard-menu").bounding_box()
            assert box
            page.mouse.move(box["x"] + 30, box["y"] + box["height"] - 4)
            page.mouse.down()
            page.mouse.move(box["x"] + box["width"], box["y"] + box["height"] - 4)
            page.mouse.up()
            # A click would scroll the menu itself. The browser scrolls after the mouse event
            page.wait_for_function(
                """() => {
                    const menu = document.getElementById("dashboard-menu");
                    const last = menu.querySelector("li:last-child").getBoundingClientRect();
                    return last.right <= menu.getBoundingClientRect().right + 1;
                }""",
                timeout=5000,
            )
        finally:
            browser.close()

    def test_start_page_that_fails_to_load_keeps_the_mark(self, dash: DashPage) -> None:
        """Without its page, the start page shows an error, and its tab stays marked.

        Here a reverse proxy serves EOSdash below ``/eosdash``, the start of the paths of the tabs.
        The case needs about 2 seconds. It waits for the network.
        """
        root = f"{dash.base_url}/eosdash"

        def proxy(route: Route) -> None:
            """Strip the prefix and name it in a header, like a reverse proxy."""
            url = route.request.url.replace(root, dash.base_url, 1)
            headers = {**route.request.headers, "X-Forwarded-Prefix": "/eosdash"}
            route.fulfill(response=route.fetch(url=url, headers=headers))

        dash.page.route(f"{root}/**", proxy)
        dash.page.route("**/eosdash/wizard?*", lambda route: route.fulfill(status=502))
        dash.page.goto(f"{root}/", wait_until="networkidle")

        assert dash.marked_tabs() == ["/eosdash/eosdash/wizard"]
        assert "could not be loaded" in dash.page_text()

    def test_setup_wizard_stays_on_step_after_config_update(self, dash: DashPage) -> None:
        """A configuration card in the setup wizard updates the value and returns to the wizard."""
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.page.click("#wizard-next")
        dash.page.wait_for_selector("#wizard-back")

        dash.page.click("#wizard summary:has-text('general.latitude')")
        value_input = "#general-latitude-update-form input[type='text']"
        dash.page.fill(value_input, "48.137")
        with dash.page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/eosdash/configuration"
                and response.request.method == "PUT"
            )
        ) as response_info:
            dash.page.press(value_input, "Enter")
        assert response_info.value.ok
        dash.page.wait_for_function(
            "selector => document.querySelector(selector)?.innerHTML.includes('48.137')",
            arg=PAGE_CONTENT_SELECTOR,
        )

        # Still the location step of the wizard, not the Config page
        assert dash.page.locator("#wizard").count() == 1
        assert "Step 2 of" in dash.page_content()
        assert dash.errors == []

    def test_setup_requires_a_provider_selection_before_sending_an_update(
        self, dash: DashPage
    ) -> None:
        """Only an actual option can be submitted, including the explicit None option."""
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.page.click("#wizard-step-load")
        dash.page.wait_for_selector("#wizard[hx-vals*='\"load\"']")
        dash.page.click("#wizard summary:has-text('load.provider')")
        select = dash.page.locator("#load-provider-value-select")
        set_button = dash.page.locator("#load-provider-update-value-form button")
        # Exercise the placeholder even when a missing provider is displayed as None.
        select.evaluate("field => field.selectedIndex = 0")
        assert select.input_value() == ""

        select.evaluate(
            """field => field.addEventListener('invalid', () => {
                field.dataset.validationReported = 'true'
            }, {once: true})"""
        )
        updates: list[Request] = []

        def capture_update(request: Request) -> None:
            if request.method == "PUT" and urlsplit(request.url).path == "/eosdash/configuration":
                updates.append(request)

        dash.page.on("request", capture_update)
        set_button.click()
        assert select.get_attribute("data-validation-reported") == "true"

        select.select_option("None")
        with dash.page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/eosdash/configuration"
                and response.request.method == "PUT"
            )
        ) as response_info:
            set_button.click()
        response = response_info.value
        assert response.ok
        assert len(updates) == 1
        assert 'id="wizard"' in response.text()
        params = parse_qs(response.request.post_data or "")
        assert params["key"] == ["load.provider"]
        assert params["value"] == ["None"]
        assert params["wizard_step"] == ["load"]
        assert dash.errors == []

    def test_setup_language_survives_navigation_and_config_update(self, dash: DashPage) -> None:
        """The selected language remains active for htmx navigation and updates."""
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.page.select_option("#dashboard-language", "de")
        dash.page.locator('form[action="/eosdash/language"] button').click()
        dash.page.wait_for_selector("html[lang=de] #page-content")
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.page.wait_for_selector("#wizard[lang='de']")
        # This step has an example with a copy button
        dash.page.click("#wizard-step-homeassistant")
        dash.page.wait_for_selector("#wizard .hljs-copy-button:text-is('Kopieren')")
        dash.page.click("#wizard-step-start")
        dash.page.wait_for_selector("#wizard[hx-vals*='\"start\"']")
        dash.swap(lambda: dash.page.click("#wizard-next"))
        dash.page.wait_for_selector("#wizard-location-query")
        assert "Schritt 2" in dash.page_content()
        value_input = "#general-latitude-update-form input[type='text']"
        dash.page.locator(value_input).evaluate("field => field.closest('details').open = true")
        dash.page.fill(value_input, "48.138")
        with dash.page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/eosdash/configuration"
                and response.request.method == "PUT"
            )
        ) as response_info:
            dash.page.press(value_input, "Enter")
        assert response_info.value.ok
        dash.page.wait_for_function(
            "() => document.querySelector('#wizard[lang=de]')?.innerHTML.includes('48.138')"
        )
        assert "Standort" in dash.page_content()
        assert dash.errors == []

    def test_changes_need_the_own_address(self, dash: DashPage) -> None:
        """Changes work behind Home Assistant over HTTP, but not from another address.

        Browsers send no ``Sec-Fetch-Site`` over HTTP. Home Assistant adds a ``Referrer-Policy``.
        The stand-in follows redirects itself, as Playwright does not route them.
        """
        ingress = "/api/hassio_ingress/token"

        def home_assistant(route: Route) -> None:
            request = route.request
            url = urlsplit(request.url)
            answer = requests.request(
                request.method,
                f"{dash.base_url}{url.path.removeprefix(ingress)}?{url.query}",
                headers={
                    **request.all_headers(),
                    "host": "ha.example:8123",
                    "x-forwarded-host": "ha.example:8123",
                    "x-ingress-path": ingress,
                },
                data=request.post_data_buffer,
                timeout=20,
            )
            headers = {
                name: value
                for name, value in answer.headers.items()
                if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
            }
            route.fulfill(
                status=answer.status_code,
                headers={**headers, "Referrer-Policy": "no-referrer"},
                body=answer.content,
            )

        page = dash.page
        page.route("http://ha.example:8123/**", home_assistant)
        page.goto(f"http://ha.example:8123{ingress}/")
        language = f"{ingress}/eosdash/language"
        with page.expect_response(lambda response: response.url.endswith(language)) as own:
            page.locator(f'form[action="{language}"] button').click()
        assert own.value.request.header_value("origin") == "http://ha.example:8123"
        assert own.value.status == 200

        page.route(
            "http://other.example/",
            lambda route: route.fulfill(
                content_type="text/html",
                body=f'<form method="post" action="{dash.base_url}/eosdash/admin"><button>',
            ),
        )
        page.goto("http://other.example/")
        with page.expect_response(f"{dash.base_url}/eosdash/admin") as other:
            page.click("button")
        assert other.value.status == 403

    def test_setup_wizard_shows_provider_settings(
        self, dash: DashPage, servers: dict[str, Any]
    ) -> None:
        """Provider settings and the dropdown follow both wizard edits and API changes."""
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.page.click("#wizard-step-pv")
        dash.page.wait_for_selector("#wizard[hx-vals*='\"pv\"']")

        dash.page.click("#wizard summary:has-text('pvforecast.provider')")
        provider_select = "#pvforecast-provider-value-select"
        dash.page.select_option(provider_select, "PVForecastAkkudoktor")
        dash.page.click("#pvforecast-provider-update-value-form button")
        planes = "#wizard summary:has-text('pvforecast.planes')"
        dash.page.get_by_text("Expert configuration", exact=True).click()
        dash.page.wait_for_selector(planes)
        assert dash.page.locator(provider_select).input_value() == "PVForecastAkkudoktor"

        # The card of a list of items sends its updates to the wizard, too
        dash.page.click(f"{planes} button:has-text('Add item')")
        dash.page.wait_for_selector(f"{planes} >> text=1 item")
        assert dash.page.locator("#wizard[hx-vals*='\"pv\"']").count() == 1

        response = requests.put(
            f"{servers['server']}/v1/config/pvforecast/provider",
            data="null",
            headers={"Content-Type": "application/json"},
            timeout=10,
        )
        response.raise_for_status()
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.page.click("#wizard-step-pv")
        dash.page.wait_for_selector("#wizard[hx-vals*='\"pv\"']")
        dropdown = dash.page.locator(provider_select)
        assert dropdown.input_value() == "None"
        assert dash.page.locator(planes).count() == 0

        # A successful clear must still leave the explicit None option selected.
        dropdown.evaluate("field => field.closest('details').open = true")
        previous_dropdown = dropdown.element_handle()
        with dash.page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/eosdash/configuration"
                and response.request.method == "PUT"
            )
        ) as response_info:
            dash.page.click("#pvforecast-provider-update-value-form button")
        assert response_info.value.ok
        dash.page.wait_for_function("previous => !previous.isConnected", arg=previous_dropdown)
        assert dropdown.input_value() == "None"
        response = requests.get(f"{servers['server']}/v1/config/pvforecast/provider", timeout=10)
        response.raise_for_status()
        assert response.json() is None
        assert dash.errors == []

    def test_config_highlights_a_value_when_its_section_opens(self, dash: DashPage) -> None:
        """A closed section costs no highlighting. An open one highlights what it shows.

        The case needs about 2 seconds, because it loads the Config page twice.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        # The section of the last change comes back open
        closed = "#config-sections > details:not([open])"
        assert dash.page.locator(f"{closed} code[data-highlighted]").count() == 0
        section = dash.page.locator(
            closed, has=dash.page.locator("summary code.language-json")
        ).first.element_handle()
        section.eval_on_selector("summary", "summary => summary.click()")
        # The value is in the summary of its card, which is closed
        section.wait_for_selector("summary .hljs-copy-button", state="attached")
        assert dash.page.locator(f"{closed} code[data-highlighted]").count() == 0

        # The section of the last change comes back open. The browser reports that at any time of
        # the page load, here right before MonsterUI is ready. The buttons must not be missing.
        dash.page.evaluate("""() => fetch('/eosdash/configuration', { method: 'PUT',
            body: new URLSearchParams(
                { action: 'update', key: 'pvforecast.provider', value: 'null' }) })""")
        dash.page.add_init_script("""document.addEventListener('readystatechange', () => {
            if (document.readyState === 'interactive') document.dispatchEvent(new Event('toggle'))
        })""")
        dash.page.reload(wait_until="networkidle")
        dash.page.wait_for_function(HIGHLIGHTED)
        highlighted = dash.page.locator("#config-sections pre:has(code[data-highlighted])")
        assert highlighted.count() > 0
        assert highlighted.locator(".hljs-copy-button").count() == highlighted.count()
        assert dash.errors == []

    def test_config_search_keeps_the_focus(self, dash: DashPage) -> None:
        """A person types a search in parts. The focus stays, and **Back** brings a part back.

        A search swaps only the cards of the page and leaves the box in the page. So the
        focus stays, and the keys of the next part go into the box. The history of the
        browser keeps the text of each answered search. So **Back** brings the part before
        back with its text and its cards. The case needs more than one second. The search
        waits 250 ms after the last key, and each swap needs an answer of EOSdash.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        all_cards = dash.page.locator("#page-content summary").count()
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general"))
        assert dash.page.evaluate(FOCUSED_NAME) == "search"
        general_cards = dash.page.locator("#page-content summary").count()
        assert general_cards < all_cards
        dash.swap(lambda: dash.page.keyboard.type(".lat"))
        assert dash.page.evaluate(FOCUSED_NAME) == "search"
        assert dash.page.locator(SEARCH_BOX).input_value() == "general.lat"
        assert dash.page.locator("#page-content summary").count() < general_cards
        dash.go_back()
        assert dash.page.locator(SEARCH_BOX).input_value() == "general"
        assert dash.page.locator("#page-content summary").count() == general_cards
        assert dash.errors == []

    def test_config_search_back_brings_the_text_that_fits_the_cards(self, dash: DashPage) -> None:
        """A search fails between 2 searches. **Back** brings the text that fits the cards.

        htmx triggers ``htmx:afterOnLoad`` also for an answer with the status 500. That answer
        swaps nothing. Before a swap, htmx saves the page for the history of the browser. So the
        text of that search must stay out of the page. Then **Back** brings the text of the search
        before, with its cards. htmx takes that page from its history cache, and not from the
        server. The case needs more than one second. Each search waits 250 ms after the last key.
        Each swap needs an answer of EOSdash.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general"))
        general_cards = dash.page.locator("#page-content summary").count()

        def is_failed_search(url: str) -> bool:
            """Tell whether a request is the search ``general.lat``."""
            parts = urlsplit(url)
            searches = parse_qs(parts.query).get("search", [])
            return parts.path == "/eosdash/configuration" and searches == ["general.lat"]

        def fail(route: Route) -> None:
            """Answer the search with the status 500."""
            route.fulfill(status=500, body="Internal Server Error")

        dash.page.route(is_failed_search, fail)
        dash.answer(lambda: dash.page.keyboard.type(".lat"))
        # The failed answer swaps nothing, so the cards of the search before stay.
        assert dash.page.locator("#page-content summary").count() == general_cards
        dash.swap(lambda: dash.page.keyboard.type("itude"))
        assert dash.page.locator(SEARCH_BOX).input_value() == "general.latitude"
        assert dash.page.locator("#page-content summary").count() < general_cards
        assert not dash.go_back()
        assert dash.page.locator(SEARCH_BOX).input_value() == "general"
        assert dash.page.locator("#page-content summary").count() == general_cards
        # The browser and htmx write one console error each for the answer with the status 500.
        assert len(dash.errors) == 2
        assert any("status of 500" in error for error in dash.errors)
        assert any("Response Status Error Code 500" in error for error in dash.errors)

    def test_copy_button_copies_after_back(self, dash: DashPage) -> None:
        """**Back** to a page that htmx saved brings copy buttons that copy (#2031).

        One section is open when htmx saves the page. The other one was open before, and opens
        again after **Back**. The case needs about 2 seconds. It loads the Config page and
        searches once.
        """
        dash.page.context.grant_permissions(
            ["clipboard-read", "clipboard-write"], origin=dash.base_url
        )
        sections = dash.page.locator(
            "#config-sections > details", has=dash.page.locator("summary code.language-json")
        )

        def copy_value(number: int) -> tuple[str, str]:
            """Open a section and click its first copy button. Return the clipboard and the value."""
            section = sections.nth(number)
            section.evaluate("section => { section.open = true }")
            block = section.locator("pre:has(.hljs-copy-button)").first
            block.wait_for(state="attached")
            dash.page.evaluate("() => navigator.clipboard.writeText('before')")
            block.locator(".hljs-copy-button").evaluate("button => button.click()")
            block.locator(".hljs-copy-button[data-copied=true]").wait_for(state="attached")
            copied = dash.page.evaluate(CLIPBOARD).replace("\r\n", "\n")  # Windows
            return copied, block.locator("code").text_content() or ""

        assert dash.open_tab("/eosdash/configuration") == 200
        values = [copy_value(number) for number in range(2)]
        assert all(copied == value != "" for copied, value in values)
        sections.nth(1).evaluate("section => { section.open = false }")

        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general.latitude"))
        assert dash.go_back() is False, "htmx no longer had the page"
        assert dash.page.locator(".hljs-copy-alert").count() == 0
        highlighted = dash.page.locator("#config-sections pre:has(code[data-highlighted])")
        assert highlighted.count() > 0
        assert highlighted.locator(".hljs-copy-button").count() == highlighted.count()
        assert [copy_value(number) for number in range(2)] == values
        assert dash.errors == []

    def test_charts_show_once_after_back_and_forward(self, dash: DashPage) -> None:
        """**Forward** to a page that htmx saved with its charts shows each chart once.

        The browser keeps only the charts of the page that shows in its memory.

        The search adds an entry to the history of the browser, and the click on **Profiles**
        puts that page into the entry. The case needs about 2 seconds, because it loads the Config
        page and draws the charts twice.
        """
        figures = dash.page.locator("#page-content .bk-Figure")
        drawn = (
            "() => { const roots = [...document.querySelectorAll('#page-content [data-root-id]')];"
            " return roots.length > 0 && roots.every(root => root.querySelector('.bk-Figure')) }"
        )
        assert dash.open_tab("/eosdash/configuration") == 200
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general"))
        assert dash.open_tab("/eosdash/profile") == 200
        dash.page.wait_for_function(drawn)
        charts = figures.count()
        assert charts == dash.page.locator("#page-content [data-root-id]").count()

        dash.go_back()
        dash.page.evaluate(ARM_RESTORE)
        dash.page.go_forward()
        dash.page.wait_for_function(RESTORED)
        assert dash.page.evaluate(CACHE_MISS) is False, "htmx no longer had the page"
        dash.page.wait_for_function(drawn)
        assert figures.count() == charts
        assert dash.page.evaluate("() => Bokeh.documents.length") == charts
        assert dash.page.locator("body > [class^='bk-']").count() == 0

        assert dash.open_tab("/eosdash/configuration") == 200
        assert dash.page.evaluate("() => Bokeh.documents.length") == 0
        assert dash.errors == []

    def test_config_search_back_without_a_cached_page_shows_the_whole_page(
        self, dash: DashPage
    ) -> None:
        """**Back** to a page that htmx no longer has in its history cache shows the whole page.

        htmx keeps 2 pages in its history cache. For an older page it sends a request with the
        header ``HX-History-Restore-Request``. It puts the answer into the whole page. That
        answer must have the menu and the footer around the content.
        The case needs about one second. Each search waits 250 ms after the last key, and each
        swap needs an answer of EOSdash.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general"))
        general_cards = dash.page.locator("#page-content summary").count()
        address = dash.address()
        dash.swap(lambda: dash.page.keyboard.type(".latitude"))
        assert dash.page.locator("#page-content summary").count() < general_cards

        dash.drop_cached_page(address)
        assert dash.go_back()

        assert dash.address() == address
        assert len(dash.tab_paths()) == 7
        assert dash.marked_tabs() == ["/eosdash/configuration"]
        assert dash.page.locator("#footer-content").count() == 1
        assert dash.page.locator(SEARCH_BOX).input_value() == "general"
        assert dash.page.locator("#page-content summary").count() == general_cards
        assert dash.errors == []

    @pytest.mark.parametrize("open_config", [True, False])
    def test_back_after_the_language_form_shows_the_page_of_the_address(
        self, dash: DashPage, open_config: bool
    ) -> None:
        """**Back** after a new page load shows the cards of the address in the new language.

        The language form loads a new page. The session storage keeps the address and the pages
        that htmx saved before. With them htmx puts the cards of the search, or the page in the
        language before, under the address of the whole Config page.

        The case needs up to 5 seconds, because it loads the Config page up to 5 times.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        address = dash.address()
        all_cards = dash.page.locator("#page-content summary").count()
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general"))
        assert dash.page.locator("#page-content summary").count() < all_cards

        dash.page.select_option("#dashboard-language", "de")
        dash.page.click("form[action='/eosdash/language'] button")
        dash.page.wait_for_function("() => document.documentElement.lang === 'de'")
        dash.page.wait_for_load_state("networkidle")
        assert dash.marked_tabs() == [dash.address().split("?")[0]]
        if open_config:
            assert dash.open_tab("/eosdash/configuration") == 200

        dash.page.go_back(wait_until="networkidle")
        assert dash.page.locator(SEARCH_BOX).input_value() == "general"
        dash.go_back()
        assert dash.address() == address
        assert dash.page.locator(SEARCH_BOX).input_value() == ""
        assert dash.page.locator("#page-content summary").count() == all_cards
        text = dash.page_text()
        dash.page.reload(wait_until="networkidle")
        assert dash.page_text() == text
        assert dash.errors == []

    def test_back_from_another_site_shows_the_search_text_of_the_address(
        self, dash: DashPage
    ) -> None:
        """A person goes back 2 pages from another site. The box is empty, and all cards show.

        The case needs about 2 seconds, because it loads the Config page twice.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        address = dash.address()
        all_cards = dash.page.locator("#page-content summary").count()
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general"))
        dash.page.goto("about:blank")
        dash.page.evaluate("() => history.go(-2)")
        dash.page.wait_for_url(f"{dash.base_url}{address}", wait_until="networkidle")
        assert dash.page.locator("#page-content summary").count() == all_cards
        assert dash.page.locator(SEARCH_BOX).input_value() == ""
        assert dash.errors == []

    def test_prediction_shows_the_selected_day_after_back(self, dash: DashPage) -> None:
        """The browser does not select **Tomorrow** again while the page shows today.

        Loading two pages and going back takes about two seconds in Chrome.
        """
        address = f"{dash.base_url}/eosdash/prediction"
        dash.page.goto(address, wait_until="networkidle")
        tomorrow = dash.page.locator("input[name=prediction-day][value='1']")
        tomorrow.check(force=True)
        assert dash.page.locator("[data-forecast-day='1']").is_visible()
        dash.page.goto(f"{dash.base_url}/eosdash/about", wait_until="networkidle")
        dash.page.go_back(wait_until="networkidle")

        assert dash.page.url == address
        assert dash.page.locator("[data-forecast-day='0']").is_visible()
        assert not tomorrow.is_checked()
        assert dash.errors == []

    def test_prediction_charts_leave_the_memory_with_the_page(self, dash: DashPage) -> None:
        """The browser keeps no chart of the Prediction page after another tab opens.

        The case needs about 1 second, because it opens 2 tabs and draws the charts once.
        """
        assert dash.open_tab("/eosdash/prediction") == 200
        dash.page.wait_for_function(
            "() => Bokeh.documents.length > 0"
            " && Bokeh.documents.every(doc => doc.views_manager?.roots.length)"
        )
        assert dash.page.locator("body > [class^='bk-']").count() == 0
        assert dash.open_tab("/eosdash/about") == 200
        assert dash.page.evaluate("() => Bokeh.documents.length") == 0
        assert dash.errors == []

    def test_prediction_shows_the_selected_day_after_forward(self, dash: DashPage) -> None:
        """**Back** to a search and **Forward** show the selected day, and each chart once.

        The case needs about 3 seconds, because it loads the Config and the Prediction page twice.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general"))
        dash.swap(lambda: dash.page.click("button[hx-get='/eosdash/prediction']"))
        charts = dash.page.locator("[data-forecast-day] .bk-Figure")
        charts.first.wait_for(state="attached")
        count = charts.count()
        dash.page.locator("input[name=prediction-day][value='1']").check(force=True)
        dash.go_back()
        dash.page.evaluate(ARM_RESTORE)
        dash.page.go_forward()
        dash.page.wait_for_function(RESTORED)
        dash.page.wait_for_load_state("networkidle")

        selected = dash.page.locator("input[name=prediction-day]:checked").get_attribute("value")
        assert dash.page.locator(f"[data-forecast-day='{selected}']").is_visible()
        charts.first.wait_for(state="attached")
        assert charts.count() == count
        assert dash.errors == []

    def test_back_from_the_cache_of_the_browser_loads_the_page_again(
        self, chromium: Browser, servers: dict[str, Any]
    ) -> None:
        """**Back** shows the page of the address, also from the back/forward cache of the browser.

        A page from that cache runs no script again. Playwright switches the cache off, and only
        the whole Chromium has it. So the case starts its own browser and needs about 7 seconds.
        """
        browser = chromium.browser_type.launch(
            channel="chromium", ignore_default_args=["--disable-back-forward-cache"]
        )
        try:
            page = browser.new_page()
            page.add_init_script(
                "window.addEventListener('pageshow', event => {"
                " if (event.persisted) sessionStorage.setItem('test-persisted', 'yes') })"
            )
            dash = DashPage(page, str(servers["eosdash_server"]))
            dash.open()
            assert dash.open_tab("/eosdash/configuration") == 200
            address = dash.address()
            all_cards = page.locator("#page-content summary").count()
            page.click(SEARCH_BOX)
            dash.swap(lambda: page.keyboard.type("general"))
            language = page.evaluate("() => document.documentElement.lang")
            other = "de" if language != "de" else "en"
            page.select_option("#dashboard-language", other)
            page.click("form[action='/eosdash/language'] button")
            in_other_language = f"() => document.documentElement.lang === '{other}'"
            page.wait_for_function(in_other_language)
            page.wait_for_load_state("networkidle")
            assert dash.open_tab("/eosdash/configuration") == 200

            page.evaluate("() => history.back()")
            page.wait_for_function("() => sessionStorage.getItem('test-persisted') === 'yes'")
            page.wait_for_function(in_other_language)
            page.wait_for_load_state("networkidle")
            assert page.locator(SEARCH_BOX).input_value() == "general"
            dash.go_back()
            assert dash.address() == address
            assert page.locator(SEARCH_BOX).input_value() == ""
            assert page.locator("#page-content summary").count() == all_cards
            assert dash.errors == []
        finally:
            browser.close()

    def test_a_late_search_keeps_the_address_of_the_tab(self, dash: DashPage) -> None:
        """A person clicks **About** while a search is on its way. The address names About.

        The page cancels the search, so its answer cannot come later. The case needs about
        2 seconds, because it loads the Config page.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        searches: list[Route] = []
        dash.page.route("**/eosdash/configuration?search=*", searches.append)
        dash.page.click(SEARCH_BOX)
        with dash.page.expect_request("**/eosdash/configuration?search=*"):
            dash.page.keyboard.type("general")
        entries = dash.history_length()
        # ``open_tab()`` empties the page itself, and htmx would not see that the box goes away
        with dash.page.expect_event(
            "requestfailed", lambda request: "search=" in request.url, timeout=5000
        ):
            dash.swap(lambda: dash.page.click("button[hx-get='/eosdash/about']"))
        assert searches

        assert urlsplit(dash.address()).path == "/eosdash/about"
        assert dash.history_length() == entries
        assert dash.errors == []

    def test_late_answers_do_not_replace_a_newer_page(self, dash: DashPage) -> None:
        """The page that the user opened last shows, whatever answer comes last (#2062).

        The case needs about 12 seconds. It loads the Config page several times, and late answers
        need time to show that they change nothing.
        """
        from playwright.sync_api import Error as PlaywrightError

        page = dash.page
        about, admin = (f"button[hx-get='/eosdash/{name}']" for name in ("about", "admin"))

        def hold(pattern: str, action: Callable[[], object]) -> list[Route]:
            """Run an action and hold back the answers of its requests."""
            held: list[Route] = []
            page.route(pattern, held.append)
            with page.expect_request(pattern):
                action()
            return held

        def release(pattern: str, held: list[Route]) -> None:
            """Let the answers through, also those of the requests that follow."""
            page.unroute(pattern)
            for route in held:
                try:
                    route.continue_()
                except PlaywrightError:
                    pass  # The page aborted this request
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(300)

        def assert_about() -> None:
            assert urlsplit(dash.address()).path == "/eosdash/about"
            assert dash.marked_tabs() == ["/eosdash/about"]
            assert "Akkudoktor EOSdash" in dash.page_text()

        def search_twice() -> str:
            """Search twice. Return the address of the first search."""
            assert dash.open_tab("/eosdash/configuration") == 200
            page.click(SEARCH_BOX)
            dash.swap(lambda: page.keyboard.type("general"))
            address = dash.address()
            dash.swap(lambda: page.keyboard.type(".l"))
            return address

        def assert_first_search(address: str) -> None:
            assert dash.address() == address
            assert page.locator(SEARCH_BOX).input_value() == "general"

        # A step of the setup answers after another tab
        assert dash.open_tab("/eosdash/wizard") == 200
        held = hold("**/eosdash/wizard*", lambda: page.click("#wizard-next"))
        dash.swap(lambda: page.click(about))
        release("**/eosdash/wizard*", held)
        assert_about()

        # Of two steps the last one shows, also if the answers come in the order of the clicks
        assert dash.open_tab("/eosdash/wizard") == 200
        held = hold("**/eosdash/wizard*", lambda: page.click("#wizard-step-location"))
        with page.expect_request("**/eosdash/wizard*"):
            page.click("#wizard-step-load")
        release("**/eosdash/wizard*", held)
        assert page.locator("#wizard[hx-vals*='\"load\"']").count() == 1

        # A double click queues a second request
        held = hold("**/eosdash/admin?*", lambda: page.dblclick(admin))
        dash.swap(lambda: page.click(about))
        release("**/eosdash/admin?*", held)
        assert_about()

        # Back before the tab answers
        address = search_twice()
        held = hold("**/eosdash/admin?*", lambda: page.dblclick(admin))
        assert not dash.go_back()
        release("**/eosdash/admin?*", held)
        assert_first_search(address)

        # Back loads the page from the server, and a tab answers first
        address = search_twice()
        dash.drop_cached_page(address)
        searches = "**/eosdash/configuration?*"
        held = hold(searches, lambda: page.evaluate("() => history.back()"))
        dash.swap(lambda: page.click(about))
        release(searches, held)
        assert_about()

        # Back during a search, and the search answers first
        address = search_twice()
        held = hold(searches, lambda: page.keyboard.type("at"))
        dash.drop_cached_page(address)
        with page.expect_request(searches):
            page.evaluate("() => history.back()")
        release(searches, held)
        assert_first_search(address)
        assert dash.errors == []

        # Back fails to load its page, so the browser loads the address
        address = search_twice()
        page.evaluate("() => sessionStorage.removeItem('htmx-history-cache')")
        held = hold("**/eosdash/about?*", lambda: page.click(about))
        backs = hold(searches, lambda: page.evaluate("() => history.back()"))
        # Playwright hands over the route after the event of the request
        page.wait_for_timeout(100)
        page.unroute(searches)
        with page.expect_navigation(wait_until="networkidle"):
            backs.pop().fulfill(status=502)
        assert_first_search(address)
        release("**/eosdash/about?*", held)
        assert_first_search(address)
        dash.errors.clear()

        # Back during a search, and then Forward: the box fits the address
        search_twice()
        address = dash.address()
        page.evaluate("() => sessionStorage.removeItem('htmx-history-cache')")
        held = hold(searches, lambda: page.keyboard.type("at"))
        with page.expect_request(searches):
            page.evaluate("() => history.back()")
        page.wait_for_timeout(100)
        with page.expect_response(searches):
            held[0].continue_()
        page.evaluate(ARM_RESTORE)
        page.evaluate("() => history.forward()")
        page.wait_for_function(RESTORED)
        assert dash.address() == address
        assert page.locator(SEARCH_BOX).input_value() == "general.l"

    def test_a_changed_value_is_not_lost(self, dash: DashPage, servers: dict[str, Any]) -> None:
        """EOSdash is locked while it saves a value, and then it shows the value or the error (#2062).

        The case needs about 14 seconds. It loads the Config and the Setup page several times, and a
        late answer needs time to show that it changes nothing.
        """
        page = dash.page
        box = page.locator("#general-longitude-update-form input[type='text']")
        puts: list[Route] = []

        def hold(route: Route) -> None:
            if route.request.method == "PUT":
                puts.append(route)
            else:
                route.fallback()

        def change(value: str) -> None:
            """Change the longitude. Its answer is held back."""
            box.evaluate("field => field.closest('details').open = true")
            box.fill(value)
            with page.expect_request(lambda request: request.method == "PUT"):
                box.press("Enter")
            assert page.locator("#page-content[inert]").count() == 1
            assert page.locator("#dashboard-menu[inert]").count() == 1
            assert page.locator("#dashboard-controls[inert]").count() == 1

        def search_longitude() -> None:
            """Show only the longitude. So Back goes to the page with all settings."""
            assert dash.open_tab("/eosdash/configuration") == 200
            page.click(SEARCH_BOX)
            dash.swap(lambda: page.keyboard.type("general.longitude"))

        def assert_message(text: str) -> None:
            """Check the message above the page and close it."""
            message = page.locator("#dashboard-message")
            message.wait_for()
            assert text in message.inner_text()
            page.set_viewport_size({"width": 390, "height": 844})
            button = message.get_by_role("button").bounding_box()
            assert button and button["x"] + button["width"] <= 390 and button["y"] >= 0
            page.set_viewport_size({"width": 1400, "height": 1000})
            message.get_by_role("button").click()
            assert message.count() == 0

        def assert_shown(value: str, saved: str = "") -> None:
            """Check the value in the form and in EOS. The form keeps a refused value."""
            page.wait_for_function(
                """value => {
                    const field = document.querySelector(
                        "#general-longitude-update-form input[type='text']");
                    return field && !document.querySelector('[inert]') && field.value === value;
                }""",
                arg=value,
            )
            url = f"{servers['server']}/v1/config/general/longitude"
            assert requests.get(url, timeout=10).json() == float(saved or value)

        page.route("**/eosdash/configuration", hold)

        # Back goes to a page that htmx saved before the change
        search_longitude()
        change("11.11")
        assert not dash.go_back()
        assert page.locator("#page-content[inert]").count() == 1
        puts.pop().continue_()
        assert_shown("11.11")

        # EOS has the change, but its answer gets lost
        search_longitude()
        change("12.22")
        assert not dash.go_back()
        route = puts.pop()
        route.fetch()
        route.fulfill(status=504)
        assert_shown("12.22")
        assert_message("was not confirmed")

        # The same without Back. The browser asks before it leaves the page meanwhile.
        search_longitude()
        change("12.23")
        questions: list[str] = []

        def stay(dialog: Dialog) -> None:
            questions.append(dialog.type)
            dialog.dismiss()

        page.once("dialog", stay)
        page.evaluate("() => { location.href = '/eosdash/about' }")
        page.wait_for_timeout(100)
        assert questions == ["beforeunload"]
        puts.pop().fulfill(status=502)
        assert_message("was not confirmed")
        dash.errors.clear()

        # Back loads a page that was built before the change, and fails the second time. The browser
        # then loads the address, and the message of a change that EOS refuses still shows.
        for value, status in (("13.33", 200), ("999", 502)):
            search_longitude()
            change(value)
            page.evaluate("() => sessionStorage.removeItem('htmx-history-cache')")
            loads: list[tuple[Route, APIResponse]] = []
            tab = re.compile(r"/eosdash/configuration(\?dark=\w+)?$")
            page.route(tab, lambda route: loads.append((route, route.fetch())), times=1)
            with page.expect_request(tab):
                page.evaluate("() => history.back()")
            while not loads:
                page.wait_for_timeout(20)  # until EOSdash built the page
            with page.expect_response(lambda response: response.request.method == "PUT"):
                puts.pop().continue_()
            route, response = loads.pop()
            route.fulfill(response=response, status=status)
            assert_shown(value, saved="13.33")
        assert_message("less than or equal to 180")
        dash.errors.clear()

        assert dash.open_tab("/eosdash/configuration") == 200

        # A change answers before a search that was typed before it, and a tab clicked then opens
        page.click(SEARCH_BOX)
        searches: list[Route] = []
        page.route("**/eosdash/configuration?search=*", searches.append, times=1)
        with page.expect_request("**/eosdash/configuration?search=*"):
            page.keyboard.type("general")
        change("13.35")
        dash.swap(lambda: puts.pop().continue_())
        assert_shown("13.35")
        page.wait_for_function("() => location.search.includes('search=general')")
        assert page.locator(SEARCH_BOX).input_value() == "general"
        dash.swap(lambda: page.click("button[hx-get='/eosdash/about']"))
        assert urlsplit(dash.address()).path == "/eosdash/about"

        # An action that changes no setting does not lock the Config page
        dash.swap(lambda: page.click("button[hx-get='/eosdash/admin']"))
        actions: list[Route] = []
        page.route("**/eosdash/admin", actions.append)
        with page.expect_request("**/eosdash/admin"):
            page.locator("[hx-vals*='clear-expired']").evaluate("button => button.click()")
        assert page.locator("#page-content[inert]").count() == 1
        dash.swap(lambda: page.click("button[hx-get='/eosdash/configuration']"))
        page.wait_for_function("() => !document.querySelector('#page-content[inert]')")
        actions.pop().continue_()

        # Nor does the search for a place, which asks another server
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.swap(lambda: page.click("#wizard-step-location"))
        page.route("**/eosdash/wizard", actions.append, times=1)
        page.fill("#wizard-location-query", "Berlin")
        with page.expect_request("**/eosdash/wizard"):
            page.press("#wizard-location-query", "Enter")
        dash.swap(lambda: page.click("button[hx-get='/eosdash/configuration']"))
        page.wait_for_function("() => !document.querySelector('#page-content[inert]')")
        actions.pop().fulfill(body="")

        # A change on the setup page does not bring back the step before
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.swap(lambda: page.click("#wizard-step-location"))
        steps: list[Route] = []
        page.route("**/eosdash/wizard?*", steps.append, times=1)
        with page.expect_request("**/eosdash/wizard?*"):
            page.click("#wizard-next")
        change("14.44")
        dash.swap(lambda: steps.pop().continue_())
        assert page.locator("#page-content[inert]").count() == 1
        dash.swap(lambda: puts.pop().continue_())
        page.wait_for_function("() => !document.querySelector('[inert]')")
        assert "Step 3 of" in dash.page_content()

        # A step clicked before a change does not hide its error
        dash.swap(lambda: page.click("#wizard-step-location"))
        page.route("**/eosdash/wizard?*", steps.append, times=1)
        with page.expect_request("**/eosdash/wizard?*"):
            page.click("#wizard-next")
        change("999")
        dash.swap(lambda: puts.pop().continue_())
        steps.pop().continue_()
        page.wait_for_load_state("networkidle")
        assert "less than or equal to 180" in dash.page_text()
        dash.errors.clear()

        # Nor does a search that hides the setting
        assert dash.open_tab("/eosdash/configuration") == 200
        page.fill(SEARCH_BOX, "general.latitude")
        change("999")
        dash.swap(lambda: puts.pop().continue_())
        page.wait_for_function("() => !document.querySelector('[inert]')")
        assert box.count() == 0
        assert "Can not set general.longitude" in str(
            page.locator("#page-content [role=alert]").first.text_content()
        )

        # Nor does this error show as the message of another change
        assert dash.open_tab("/eosdash/configuration") == 200
        page.click(SEARCH_BOX)
        dash.swap(lambda: page.keyboard.type("general.l"))
        latitude = page.locator("#general-latitude-update-form input[type='text']")
        latitude.evaluate("field => field.closest('details').open = true")
        latitude.fill("48.5")
        with page.expect_request(lambda request: request.method == "PUT"):
            latitude.press("Enter")
        dash.go_back()
        puts.pop().continue_()
        page.wait_for_function("() => !document.querySelector('[inert]')")
        page.wait_for_load_state("networkidle")
        assert page.locator("#dashboard-message").count() == 0

        # The error of a profile shows, also after Back
        search_longitude()
        assert dash.open_tab("/eosdash/profile") == 200
        page.focus("#profile-edit")
        dash.swap(lambda: page.keyboard.press("Enter"))
        page.wait_for_function("() => !document.querySelector('[inert]')")
        assert page.locator("#profile-edit:focus").inner_text() == "Close editor"
        page.locator("#page-content textarea").first.fill('{"my": "edit"}')
        posts: list[Route] = []
        page.route("**/eosdash/profile", posts.append, times=1)
        with page.expect_request("**/eosdash/profile"):
            page.get_by_role("button", name="Save", exact=True).click()
        assert page.locator("#dashboard-menu[inert]").count() == 1
        dash.go_back()
        posts.pop().continue_()
        page.wait_for_selector("#dashboard-message")
        page.wait_for_function("() => !document.querySelector('[inert]')")
        assert urlsplit(dash.address()).path == "/eosdash/configuration"
        assert dash.open_tab("/eosdash/about") == 200
        assert_message("not saved")
        assert dash.errors == []

    def test_repeated_config_searches_cause_no_history_cache_error(self, dash: DashPage) -> None:
        """A person clicks **Config**, searches and switches **Configuration (read-only)** 8 times.

        Each click on **Config** shows all cards again. The next search makes htmx save that page
        into its history cache in the session storage of the browser. That page has about 1
        million characters, and the storage holds about 5 million. So the head of each page
        limits the cache of htmx to 2 pages. With the default of 10 pages the storage refuses a
        write, and htmx reports ``htmx:historyCacheError``.
        The case needs about 6 seconds. Each of the 8 rounds loads the Config page with all its
        cards, then waits for a search and for the switch.
        """
        read_only = dash.page.locator("#page-content input[type=checkbox][id$='-visible']").first
        searches = (
            "general",
            "latitude",
            "notify",
            "zzzz-no-match",
            "pvforecast",
            "elecprice",
            "load",
            "weather",
        )
        sizes: list[int] = []
        for text in searches:
            assert dash.open_tab("/eosdash/configuration") == 200
            dash.page.click(SEARCH_BOX)
            dash.swap(lambda: dash.page.keyboard.type(text))
            dash.swap(read_only.uncheck if read_only.is_checked() else read_only.check)
            sizes.append(dash.cached_pages())
        assert [error for error in dash.errors if "htmx:historyCacheError" in error] == []
        assert dash.errors == []
        assert max(sizes) <= 2

    def test_config_search_keeps_keys_typed_during_a_search(self, dash: DashPage) -> None:
        """A person types slowly while the answers of a search come late. Each key stays.

        The test types ``lat`` with 300 ms between 2 keys. A route answers each search
        400 ms late. So a search is on its way when the next keys come. The search swaps
        only the cards and leaves the box in the page. So each key goes into the box, and
        only the newest answer reaches the cards. A newer search replaces one that is on
        its way. So the page sends the search ``lat`` before an answer for ``la`` comes.
        The case needs about 3 seconds, because only a pause between the keys shows the
        behavior.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        events: list[tuple[str, str]] = []

        def text(url: str) -> str:
            """The search text that a request to the configuration route carries."""
            return parse_qs(urlsplit(url).query)["search"][0]

        def is_search(url: str) -> bool:
            """Tell whether a request is a search of the Config page."""
            parts = urlsplit(url)
            return parts.path == "/eosdash/configuration" and "search=" in parts.query

        def record(kind: str, url: str) -> None:
            """Put a search that the page sent or got into the list of the events."""
            if is_search(url):
                events.append((kind, text(url)))

        def late_answer(route: Route) -> None:
            """Answer a search 400 ms late, as a slow server does."""
            response = route.fetch()
            dash.page.wait_for_timeout(400)
            route.fulfill(response=response)

        dash.page.on("request", lambda request: record("request", request.url))
        dash.page.on("response", lambda response: record("response", response.url))
        dash.page.route(is_search, late_answer)
        dash.page.click(SEARCH_BOX)
        dash.page.keyboard.type("lat", delay=300)
        dash.page.wait_for_timeout(1500)
        assert dash.page.locator(SEARCH_BOX).input_value() == "lat"
        response = requests.get(
            f"{dash.base_url}/eosdash/configuration", params={"search": "lat"}, timeout=10
        )
        matching = response.text.count("<summary")
        assert matching > 0
        assert dash.page.locator("#page-content summary").count() == matching
        # A newer search does not wait for the answer of an older one.
        newest = events.index(("request", "lat"))
        assert ("response", "la") not in events[:newest]
        assert dash.errors == []

    def test_config_update_keeps_the_search(self, dash: DashPage) -> None:
        """A person changes a value while a search is active. The page keeps the search.

        The request of the card carries the search text, so the answer shows only the
        matching cards again and the search box keeps the text. The case needs about one
        second. The search waits 250 ms after the last key, and each swap needs an answer
        of EOSdash.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        all_cards = dash.page.locator("#page-content summary").count()
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general.latitude"))
        cards = dash.page.locator("#page-content summary").count()
        assert cards < all_cards
        value_input = "#general-latitude-update-form input[type='text']"
        dash.page.locator(value_input).evaluate("field => field.closest('details').open = true")
        dash.page.fill(value_input, "48.137")
        # A second Enter must not reach the new form before htmx knows it
        dash.page.evaluate("""() => document.addEventListener('htmx:afterSwap', () => setTimeout(
            () => { window.lockedAfterSwap = !!document.querySelector('#page-content[inert]') }
        ), { once: true })""")
        with dash.page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/eosdash/configuration"
                and response.request.method == "PUT"
            )
        ) as response_info:
            dash.swap(lambda: dash.page.press(value_input, "Enter"))
        assert response_info.value.ok
        assert dash.page.locator(SEARCH_BOX).input_value() == "general.latitude"
        assert dash.page.locator("#page-content summary").count() == cards
        assert dash.page.evaluate("() => window.lockedAfterSwap")
        dash.page.wait_for_function("() => !document.querySelector('#page-content[inert]')")
        focused = dash.page.locator(value_input)
        assert focused.evaluate("field => field === document.activeElement")
        dash.page.keyboard.type("5")
        assert focused.input_value() == "48.1375"
        assert dash.errors == []

    def test_menu_tabs_send_no_search(self, dash: DashPage) -> None:
        """The menu tabs send no search text, and htmx reports no missing search box.

        The tabs are on every page. A search that is active on the Config page must not
        reach the other pages. The case needs a few seconds, because it loads every tab.
        """
        assert dash.open_tab("/eosdash/configuration") == 200
        dash.page.click(SEARCH_BOX)
        dash.swap(lambda: dash.page.keyboard.type("general.lat"))
        sent: list[Request] = []
        messages: list[str] = []
        dash.page.on("request", sent.append)
        dash.page.on("console", lambda message: messages.append(message.text))
        for path in dash.tab_paths():
            dash.open_tab(path)
        assert sent
        assert all("search" not in parse_qs(urlsplit(request.url).query) for request in sent)
        assert all("search" not in parse_qs(request.post_data or "") for request in sent)
        assert [text for text in messages if "config-search" in text] == []
        assert dash.errors == []

    def test_configuration_is_restored_from_a_download(
        self, dash: DashPage, servers: dict[str, Any], tmp_path: Path
    ) -> None:
        """The browser reads the selected file, asks, and EOS replaces its configuration.

        The case needs a few seconds, because it loads the page and restores in a real server.
        """
        page = dash.page
        hours = f"{servers['server']}/v1/config/prediction/hours"
        requests.put(hours, json=31, timeout=10).raise_for_status()
        dash.open()
        dash.open_tab("/eosdash/admin")
        page.once("dialog", lambda dialog: dialog.accept())
        with page.expect_download() as download:
            page.click("button:has-text('Full backup')")
        file = tmp_path / download.value.suggested_filename
        download.value.save_as(file)
        assert "with-passwords" in file.name

        requests.put(hours, json=32, timeout=10).raise_for_status()
        page.set_input_files("#restore_file", file)
        page.wait_for_function("document.getElementById('restore_file_content').value !== ''")
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.click("button:has-text('Restore from upload')")
        assert requests.get(hours, timeout=10).json() == 32

        page.once("dialog", lambda dialog: dialog.accept())
        dash.swap(lambda: page.click("button:has-text('Restore from upload')"))
        assert "Restored the configuration from the file." in dash.page_content()
        assert requests.get(hours, timeout=10).json() == 31

        # The selected backup is the one the restore made
        dash.swap(lambda: page.click("button:has-text('Revert to backup')"))
        assert requests.get(hours, timeout=10).json() == 32

        # With a password, the backup is encrypted and there is no warning
        for name in ("backup_password", "backup_password_repeat"):
            page.fill(f"input[name='{name}']", "example password")
        with page.expect_download() as download:
            page.click("button:has-text('Full backup')")
        download.value.save_as(file)
        assert "encrypted" in download.value.suggested_filename
        requests.put(hours, json=33, timeout=10).raise_for_status()
        page.set_input_files("#restore_file", file)
        page.wait_for_function("document.getElementById('restore_file_content').value !== ''")
        page.fill("#restore_password", "example password")
        page.once("dialog", lambda dialog: dialog.accept())
        dash.swap(lambda: page.click("button:has-text('Restore from upload')"))
        assert requests.get(hours, timeout=10).json() == 32
        assert dash.errors == []


class TestConfigMapFormInBrowser:
    """The map editor with htmx, without servers: the requests it sends are intercepted."""

    URL = "http://eosdash.test/"

    @pytest.mark.parametrize(
        "available, incomplete",
        [
            (["K"], [("", ""), ("K", ""), ("", "V")]),
            (None, [("", ""), ("K", ""), ("", "V"), ("  ", "V"), ("K", "  ")]),
        ],
        ids=["dropdowns", "text"],
    )
    def test_set_sends_only_complete_entries(
        self,
        chromium: Browser,
        monkeypatch: pytest.MonkeyPatch,
        available: list[str] | None,
        incomplete: list[tuple[str, str]],
    ) -> None:
        """An entry without key or value is not sent, a complete one is."""
        monkeypatch.setattr(components, "request_url_for", lambda path: self.URL + path[1:])
        factory = components.make_config_update_map_form(available, available and ["V"])
        html = (
            f"<html><head>{to_xml(htmxsrc)}</head><body><div id='config-search'></div>"
            f"<div id='page-content'></div>{to_xml(factory('a.b', '{}'))}</body></html>"
        )
        sent: list[str] = []

        def answer(route: Route) -> None:
            if route.request.method == "PUT":
                sent.append(parse_qs(route.request.post_data or "")["value"][0])
                route.fulfill(body="")
            else:
                route.fulfill(body=html, content_type="text/html")

        context = chromium.new_context()
        try:
            page = context.new_page()
            page.route(f"{self.URL}**", answer)
            page.goto(self.URL)
            button = page.get_by_role("button", name="Set")

            def enter(key: str, value: str) -> None:
                for name, text in (("a-b_set_key", key), ("a-b_set_value", value)):
                    field = page.locator(f"[name='{name}']")
                    if available is None:
                        field.fill(text)
                    elif text:
                        field.select_option(text)

            for key, value in incomplete:
                page.reload()
                enter(key, value)
                button.click()
            page.reload()
            enter("K", "V")
            with page.expect_request(lambda request: request.method == "PUT"):
                button.click()
            assert sent == ['{"K":"V"}']
        finally:
            context.close()


class TestFrameAncestorsInBrowser:
    """EOSdash in a frame, without servers: the application answers the intercepted requests."""

    def test_only_own_and_listed_pages_show_the_frame(
        self, chromium: Browser, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ingress has the origin of Home Assistant, a dashboard with a standalone EOSdash not."""
        monkeypatch.setattr("sys.argv", ["eosdash"])
        from akkudoktoreos.server import eosdash

        monkeypatch.setattr(eosdash, "config_eos", config_eos)
        config_eos.server.trusted_hosts = ["ha.test", "eosdash.test"]
        config_eos.server.frame_ancestors = ["http://ha.test:8123"]
        client = TestClient(eosdash.app)

        def answer(route: Route) -> None:
            url = urlsplit(route.request.url)
            if url.path == "/":
                body = f"<iframe src='{url.query}'></iframe>"
                route.fulfill(body=body, content_type="text/html")
                return
            response = client.get(url.path, headers={"Host": url.netloc})
            route.fulfill(
                status=response.status_code, headers=dict(response.headers), body=response.content
            )

        context = chromium.new_context()
        try:
            page = context.new_page()
            page.route("**", answer)
            standalone = "http://eosdash.test:8504/eosdash/health"
            for outer, frame, shown in (
                ("http://ha.test:8123", "http://ha.test:8123/eosdash/health", True),
                ("http://ha.test:8123", standalone, True),
                ("http://evil.test", standalone, False),
            ):
                page.goto(f"{outer}/?{frame}")
                assert (page.frames[1].url == frame) is shown, (outer, page.frames[1].url)
                assert ("alive" in page.frames[1].content()) is shown
        finally:
            context.close()


class TestPredictionDetailsInBrowser:
    """The details of the Prediction page with htmx, without servers."""

    URL = "http://eosdash.test/"

    @pytest.mark.parametrize("opened_by", ["section", "entire forecast", "failed overview"])
    def test_details_load_again_until_there_is_a_chart(
        self, chromium: Browser, monkeypatch: pytest.MonkeyPatch, opened_by: str
    ) -> None:
        """A failed request shows a message, and the next opening or choice tries again.

        One request fills the section and the entire forecast.
        """
        monkeypatch.setattr(prediction, "request_url_for", lambda path: self.URL + path[1:])
        overview = requests.Response()
        overview.status_code = 500 if opened_by == "failed overview" else 200
        overview._content = b'{"timezone": "Europe/Berlin", "today": 0, "generated_at": 0}'
        monkeypatch.setattr(prediction.requests, "get", lambda url, **kwargs: overview)
        page_content = to_xml(prediction.Prediction("localhost", 8503, {"dark": "true"}))
        html = f"<html><head>{to_xml(htmxsrc)}</head><body>{page_content}</body></html>"
        failed = "Could not load the forecast"
        entire = "<div id='prediction-entire' hx-swap-oob='innerHTML'>{}</div>"
        no_answer = "<p>EOS does not answer</p>"
        # HTTP status (None: no connection), body and the text that both places show then
        answers = [
            (502, "", failed),
            (None, "", failed),
            (200, no_answer + entire.format(no_answer), "EOS does not answer"),
            (200, "Chart" + entire.format("<div data-root-id='p1'>Chart</div>"), "Chart"),
        ]
        sent: list[Route] = []

        def answer(route: Route) -> None:
            if route.request.url.startswith(f"{self.URL}eosdash/"):
                sent.append(route)
            else:
                route.fulfill(body=html, content_type="text/html; charset=utf-8")

        context = chromium.new_context()
        try:
            page = context.new_page()
            page.route(f"{self.URL}**", answer)
            section = page.locator("summary")
            choice = page.locator(".prediction-days label", has_text="Entire forecast")

            def load(count: int) -> None:
                """Open the section or choose the entire forecast, the first time or again."""
                if count == 1:
                    page.goto(self.URL)
                    if opened_by == "failed overview":
                        return
                    page.wait_for_timeout(300)
                    assert sent == []
                elif opened_by != "entire forecast" and page.locator("details[open]").count():
                    section.click()
                (choice if opened_by == "entire forecast" else section).click()

            def wait_for_text(text: str) -> None:
                """Wait until both places show the text."""
                for place in ("#prediction-weather", "#prediction-entire"):
                    page.locator(place, has_text=text).wait_for(state="attached")

            for count, (status, body, text) in enumerate(answers, start=1):
                with page.expect_request("**/eosdash/prediction/details?dark=true"):
                    load(count)
                wait_for_text("Loading …")
                if opened_by != "failed overview":
                    # The request under way also answers this choice
                    choice.click()
                if status is None:
                    sent[-1].abort()
                else:
                    sent[-1].fulfill(status=status, body=body, content_type="text/html")
                wait_for_text(text)
                assert len(sent) == count
            # Both are there now, so neither the one nor the other loads them again
            for _ in range(2):
                section.click()
                if opened_by != "failed overview":
                    choice.click()
            page.wait_for_timeout(300)
            assert len(sent) == len(answers)
        finally:
            context.close()
