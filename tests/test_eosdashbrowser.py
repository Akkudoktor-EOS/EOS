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
from akkudoktoreos.server.dash import components

if TYPE_CHECKING:
    from playwright.sync_api import Browser, ConsoleMessage, Page, Request, Route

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
# The search box of the Config page.
SEARCH_BOX = "input[name='search']"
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
# htmx triggers ``htmx:historyRestore`` on the body after it put the page of the history back.
ARM_RESTORE = """() => {
    window.eosdashRestored = false
    document.body.addEventListener(
        'htmx:historyRestore', () => { window.eosdashRestored = true }, { once: true })
}"""
RESTORED = "() => window.eosdashRestored === true"
# htmx triggers ``htmx:afterOnLoad`` on the element of a request after it processed the answer,
# also an answer that swaps nothing.
ARM_ANSWER = """() => {
    window.eosdashAnswered = false
    document.querySelector('#page-content').addEventListener(
        'htmx:afterOnLoad', () => { window.eosdashAnswered = true }, { once: true })
}"""
ANSWERED = "() => window.eosdashAnswered === true"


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
        """Open the EOSdash start page and wait until it is loaded."""
        self.page.goto(f"{self.base_url}/", wait_until="networkidle")

    def tab_paths(self) -> list[str]:
        """Return the paths of the menu tabs."""
        paths: list[str] = self.page.eval_on_selector_all(
            "button[hx-get^='/eosdash/']", "buttons => buttons.map(b => b.getAttribute('hx-get'))"
        )
        return paths

    def page_content(self) -> str:
        """Return the HTML of the page content area."""
        return self.page.inner_html(PAGE_CONTENT_SELECTOR)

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

    def go_back(self) -> None:
        """Go one page back. Return when htmx put the page of the history into the document.

        htmx swaps that page into the body and not into the page content. So ``swap()``
        does not see it.
        """
        self.page.evaluate(ARM_RESTORE)
        self.page.go_back()
        self.page.wait_for_function(RESTORED)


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
            lambda response: urlsplit(response.url).path == "/eosdash/configuration"
            and response.request.method == "PUT"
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
            lambda response: urlsplit(response.url).path == "/eosdash/configuration"
            and response.request.method == "PUT"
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
        """A closed section costs no highlighting. An open one highlights what it shows."""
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
        before, with its cards. The case needs more than one second. Each search waits 250 ms after
        the last key. Each swap needs an answer of EOSdash.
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
        dash.go_back()
        assert dash.page.locator(SEARCH_BOX).input_value() == "general"
        assert dash.page.locator("#page-content summary").count() == general_cards
        # The browser and htmx write one console error each for the answer with the status 500.
        assert len(dash.errors) == 2
        assert any("status of 500" in error for error in dash.errors)
        assert any("Response Status Error Code 500" in error for error in dash.errors)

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
