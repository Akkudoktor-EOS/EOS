"""Requests to the EOSdash application in this process, without servers."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
import requests
from bs4 import BeautifulSoup
from fasthtml.common import to_xml
from monsterui.franken import Div
from starlette.testclient import TestClient

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.readiness import ConfigReadiness
from akkudoktoreos.server.dash import admin, configuration, context
from akkudoktoreos.server.dash.components import AssetScript

INGRESS = "/api/hassio_ingress/visitor"
PLAN = "/eosdash/plan"


@pytest.fixture
def dash(config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The EOSdash module."""
    monkeypatch.setattr("sys.argv", ["eosdash"])
    from akkudoktoreos.server import eosdash

    return eosdash


@pytest.fixture
def client(dash: Any) -> TestClient:
    return TestClient(dash.app)


class TestIngress:
    def test_review_and_download_report(
        self, client: TestClient, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from akkudoktoreos.server import eos

        output = config_eos.general.data_output_path
        assert output is not None
        identifier = "b3758592-d92e-4565-8360-57a6b3018330"
        path = output / "ems-reports" / f"{identifier}.json"
        path.parent.mkdir(parents=True)
        content = json.dumps({"report_id": identifier, "timestamp": "2026-12-24T12:00:00Z"})
        path.write_text(content)
        api = TestClient(eos.app)

        def get(url: str, *, timeout: int, **kwargs: Any) -> Any:
            return api.get(url, **kwargs)

        monkeypatch.setattr(admin.requests, "get", get)
        page = client.get("/eosdash/admin", headers={"X-Ingress-Path": INGRESS})
        links = BeautifulSoup(page.text, "html.parser").select(f'a[href*="{identifier}"]')
        url = f"/eosdash/admin/reports/{identifier}"
        assert [link["href"] for link in links] == [INGRESS + url, INGRESS + url + "?download=true"]
        review = client.get(url)
        assert review.text == content
        assert "content-disposition" not in review.headers
        download = client.get(url + "?download=true")
        assert download.content == review.content
        assert (
            download.headers["content-disposition"] == f'attachment; filename="{identifier}.json"'
        )
        assert download.headers["cache-control"] == "no-store"
        path.unlink()
        assert client.get(url).status_code == 404

    def test_path_is_kept_per_request(
        self, dash: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A visitor never gets links with the ingress path of another one."""
        monkeypatch.setattr(dash, "About", lambda: context.request_url_for("footer"))

        def link(**headers: str) -> str:
            return client.get("/eosdash/about", headers=headers).text

        assert f"{INGRESS}/eosdash/footer" in link(**{"X-Ingress-Path": INGRESS})
        assert f"{INGRESS}/eosdash/footer" in link(**{"X-Forwarded-Prefix": INGRESS})
        assert "hassio_ingress" not in link()
        assert "evil" not in link(**{"X-Ingress-Path": "//evil.example/"})
        assert context.request_url_for("footer") == "/eosdash/footer"

    @pytest.mark.parametrize("prefix", ["/dash", "/eosdash", "/eosdash/home"])
    @pytest.mark.parametrize("kept", [False, True])
    def test_pages_below_prefix(self, client: TestClient, prefix: str, kept: bool) -> None:
        """The proxy may strip or keep the prefix, also if the own routes start with it."""
        for path in ("", "/", "/favicon.ico", "/eosdash/about"):
            response = client.get(
                (prefix if kept else "") + path, headers={"X-Forwarded-Prefix": prefix}
            )
            assert response.status_code == 200, path


class TestReportDownload:
    def test_report_download_with_incomplete_or_failed_response(self, client: TestClient) -> None:
        identifier = "b3758592-d92e-4565-8360-57a6b3018330"
        url = f"/eosdash/admin/reports/{identifier}?download=true"
        with patch.object(requests, "get") as get:
            get.return_value.headers = {}
            get.return_value.content = b"{}"
            response = client.get(url)
            assert (
                response.headers["content-disposition"]
                == f'attachment; filename="{identifier}.json"'
            )
            get.side_effect = requests.Timeout()
            assert client.get(url).status_code == 502


class TestGetRequests:
    """A link to a page displays something, it never executes an action."""

    @pytest.mark.parametrize("path", ["/", "/eosdash/footer"])
    def test_api_link_is_only_displayed_outside_ingress(
        self, client: TestClient, path: str
    ) -> None:
        """The footer links to EOS only when the browser can access it directly."""
        direct = client.get(path)
        ingress = client.get(path, headers={"X-Ingress-Path": INGRESS})
        assert direct.status_code == ingress.status_code == 200
        direct_links = {
            tag["href"] for tag in BeautifulSoup(direct.text, "html.parser").select("a[href]")
        }
        ingress_links = {
            tag["href"] for tag in BeautifulSoup(ingress.text, "html.parser").select("a[href]")
        }
        api_link = "http://127.0.0.1:8503/docs"
        assert api_link in direct_links
        assert api_link not in ingress_links
        assert "https://akkudoktor-eos.readthedocs.io/en/latest/" in ingress_links

    @pytest.mark.parametrize(
        "page, query, shown",
        [
            (
                "Profile",
                {"action": "delete", "kind": "inverter", "profile_name": "mine", "dark": "true"},
                {"kind": "inverter", "profile_name": "mine", "dark": "true"},
            ),
            (
                "Wizard",
                {"action": "update", "key": "ems.mode", "value": "x", "wizard_step": "pv"},
                {"wizard_step": "pv"},
            ),
            (
                "Plan",
                {"category": "plan_option", "option": "energy_kwh", "dark": "false"},
                {"dark": "false"},
            ),
        ],
    )
    def test_only_display_parameters(
        self,
        dash: Any,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
        page: str,
        query: dict[str, str],
        shown: dict[str, str],
    ) -> None:
        received: list[dict] = []

        def render(host: str, port: int, data: dict) -> str:
            received.append(data)
            return ""

        monkeypatch.setattr(dash, page, render)
        url = f"/eosdash/{page.lower()}"

        assert client.get(url, params=query).status_code == 200
        assert client.post(url, data=query).status_code == 200

        assert received == [shown, query]

    @pytest.mark.parametrize(
        ("page", "url"),
        [
            ("Prediction", "/eosdash/prediction"),
            ("PredictionDetails", "/eosdash/prediction/details"),
        ],
    )
    def test_prediction_gets_only_the_dark_mode(
        self, dash: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch, page: str, url: str
    ) -> None:
        """A link gives the Prediction page and its details only the dark mode.

        The page reads no action, so the test has no POST control.
        """
        received: list[dict] = []

        def render(host: str, port: int, data: dict) -> str:
            """Stand-in for the page. It records the data that the route gives it."""
            received.append(data)
            return ""

        monkeypatch.setattr(dash, page, render)
        link = {"dark": "true", "action": "update", "key": "general.longitude", "value": "1.11"}

        assert client.get(url, params=link).status_code == 200

        assert received == [{"dark": "true"}]

    def test_wizard_language_cookie_and_explicit_choice(
        self, dash: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The browser preference is per request, and explicit choice takes precedence."""
        received: list[dict] = []

        def render(host: str, port: int, data: dict) -> str:
            received.append(data)
            return ""

        monkeypatch.setattr(dash, "Wizard", render)
        client.cookies.set("eosdash_language", "de")
        assert client.get("/eosdash/wizard").status_code == 200
        assert client.get("/eosdash/wizard", params={"wizard_language": "en"}).status_code == 200
        assert received == [{}, {"wizard_language": "en"}]


class TestTabAddresses:
    """A route of a menu tab answers its content to a swap of htmx and the whole page to each other.

    A person opens the path of a menu tab in a new browser tab or from a bookmark. A person also
    reloads the page after a search on the Config page changed the address. htmx asks for the path
    too when a page is missing in its history cache. Each of these requests must show the menu and
    the footer.
    """

    TABS = [
        ("/eosdash/plan", "Plan"),
        ("/eosdash/prediction", "Prediction"),
        ("/eosdash/configuration", "Configuration"),
        ("/eosdash/profile", "Profile"),
        ("/eosdash/wizard", "Wizard"),
        ("/eosdash/admin", "Admin"),
        ("/eosdash/about", "About"),
    ]
    # The headers of a swap of htmx, and of its request for a page that is missing in its cache.
    SWAP = {"HX-Request": "true"}
    RESTORE = {"HX-Request": "true", "HX-History-Restore-Request": "true"}

    @classmethod
    def assert_whole_page(cls, html: str, content: str, path: str) -> None:
        """The document has the menu with the open tab, the footer and the content in its area."""
        page = BeautifulSoup(html, "html.parser")
        assert page.html is not None
        assert [area.get_text().strip() for area in page.select("#page-content")] == [content]
        tabs = page.select("button[hx-get^='/eosdash/']")
        assert [tab["hx-get"] for tab in tabs] == [tab_path for tab_path, _ in cls.TABS]
        assert [tab["hx-get"] for tab in page.select("nav [aria-current=page]")] == [path]
        assert page.select_one("#footer-content") is not None

    @pytest.mark.parametrize(
        "path, page",
        [pytest.param(path, page, id=path.removeprefix("/eosdash/")) for path, page in TABS],
    )
    def test_a_tab_shows_the_whole_page_to_a_page_load(
        self, dash: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str, page: str
    ) -> None:
        """A swap of htmx gets the content of the tab. Each other request gets the whole page."""
        content = f"content of {page}"
        monkeypatch.setattr(dash, page, lambda *args: Div(content))

        swap = BeautifulSoup(client.get(path, headers=self.SWAP).text, "html.parser")
        assert swap.html is None
        assert swap.get_text().strip() == content

        # Below the Ingress path, the links have its prefix and the open tab is still marked
        ingress = client.get(path, headers={"X-Ingress-Path": INGRESS})
        self.assert_whole_page(ingress.text.replace(INGRESS, ""), content, path)

        for headers in ({}, self.RESTORE):
            response = client.get(path, headers=headers)
            self.assert_whole_page(response.text, content, path)
            # The browser must not show the cached answer of a swap as a page
            assert "HX-Request" in response.headers["vary"]

    def test_a_click_on_a_tab_replaces_the_address(self, client: TestClient) -> None:
        """Each menu tab has ``hx-replace-url``. A click puts the path of the tab into the address.

        The history of the browser gets no entry for the click. So **Back** leads to the page
        before the tab. It also does when htmx loads the page of the tab from the server, because
        its history cache no longer has that page.
        """
        page = BeautifulSoup(client.get("/").text, "html.parser")
        tabs = page.select("button[hx-get^='/eosdash/']")
        assert [tab["hx-get"] for tab in tabs] == [tab_path for tab_path, _ in self.TABS]
        assert [tab.get("hx-replace-url") for tab in tabs] == ["true"] * len(self.TABS)


class TestStartPage:
    """The start page opens the menu tab that helps the user now."""

    @pytest.mark.parametrize(
        "areas, plan_status, path",
        [
            pytest.param({"pv": ["No provider."]}, 404, "/eosdash/wizard", id="setup-open"),
            pytest.param({"pv": ["No provider."]}, None, PLAN, id="plan-unknown"),
            pytest.param({"pv": ["No provider."]}, 503, PLAN, id="plan-fails"),
            pytest.param({"horizon": ["DISABLED"]}, 200, PLAN, id="plan-by-rest"),
            pytest.param(
                {"pv": [], "weather": ["-"], "measurements": ["-"]}, 404, PLAN, id="optional-open"
            ),
            pytest.param(None, None, PLAN, id="eos-does-not-answer"),
        ],
    )
    def test_opens_setup_until_eos_can_plan(
        self,
        dash: Any,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
        areas: Optional[dict[str, list[str]]],
        plan_status: Optional[int],
        path: str,
    ) -> None:
        """The start page marks the tab and loads its page with the color scheme of the browser."""

        def get(url: str, **kwargs: Any) -> requests.Response:
            if plan_status is None or not url.endswith("/v1/energy-management/plan"):
                raise requests.exceptions.ConnectionError
            answer = requests.Response()
            answer.status_code = plan_status
            return answer

        monkeypatch.setattr(dash.requests, "get", get)
        readiness = None if areas is None else ConfigReadiness(ready=False, areas=areas)
        monkeypatch.setattr(dash, "get_readiness", lambda *args: readiness)

        response = client.get("/", headers={"X-Ingress-Path": INGRESS})
        page = BeautifulSoup(response.text, "html.parser")

        loader = page.select_one("#page-content [hx-trigger=load]")
        assert loader is not None
        assert loader["hx-get"] == INGRESS + path
        assert "prefers-color-scheme: dark" in str(loader["hx-vals"])
        marked = page.select("nav [aria-current=page]")
        assert [tab["hx-get"] for tab in marked] == [INGRESS + path]


class TestHistoryCache:
    """The history cache of htmx in the session storage of the browser."""

    def test_the_head_limits_the_history_cache_to_2_pages(self, client: TestClient) -> None:
        """The head of each page limits the history cache of htmx to 2 pages.

        htmx saves the whole page before each search on the Config page. That page has about 1
        million characters, and the session storage of a browser holds about 5 million. With
        the default of 10 pages the storage refuses a write, and htmx reports
        ``htmx:historyCacheError``.
        """
        page = BeautifulSoup(client.get("/").text, "html.parser")
        config = page.select_one("head meta[name='htmx-config']")
        assert config is not None
        content = config["content"]
        assert isinstance(content, str)
        assert json.loads(content) == {"historyCacheSize": 2}


class TestCompression:
    def test_only_large_answers_are_compressed(self, client: TestClient) -> None:
        """Compression makes a small answer larger, so it is sent as it is."""
        small = client.get("/eosdash/health")
        assert "content-encoding" not in small.headers
        assert small.headers["content-length"] == str(len(small.content))
        assert client.get("/eosdash/about").headers["content-encoding"] == "gzip"


class TestAssets:
    def test_packaged_asset(self, client: TestClient) -> None:
        response = client.get("/eosdash/assets/logo.png")
        assert response.status_code == 200
        assert response.content.startswith(b"\x89PNG")

    @pytest.mark.parametrize("ingress", ["", INGRESS])
    def test_bokehjs_is_a_file_that_browsers_keep(self, client: TestClient, ingress: str) -> None:
        """The page links BokehJS instead of containing it, also below the Ingress path."""
        page = client.get("/", headers={"X-Ingress-Path": ingress} if ingress else {})
        assert len(page.content) < 100_000
        assert page.headers["content-encoding"] == "gzip"
        scripts = BeautifulSoup(page.text, "html.parser").select('script[src*="bokeh"]')
        assert len(scripts) == 1
        url = str(scripts[0]["src"])
        assert url.startswith(f"{ingress}/eosdash/bokeh/")
        response = client.get(url.removeprefix(ingress))
        assert response.status_code == 200
        assert "immutable" in response.headers["cache-control"]
        assert client.get("/eosdash/bokeh/bokeh-0.0.0.min.js").status_code == 404

    def test_bokehjs_does_not_depend_on_the_cookies_or_the_language(self, client: TestClient) -> None:
        """A browser loads a kept file again when a request header in ``Vary`` changes.

        Home Assistant sets a new cookie for each session, and the language is a cookie, too.
        """
        page = BeautifulSoup(client.get("/").text, "html.parser")
        script = page.select_one('script[src*="bokeh"]')
        assert script is not None
        response = client.get(str(script["src"]))
        assert response.status_code == 200
        assert response.headers["vary"] == "Accept-Encoding"
        assert "content-language" not in response.headers
        assert "Cookie" in client.get("/eosdash/health").headers["vary"]

    @pytest.mark.parametrize("ingress", ["", INGRESS, "/eosdash/assets"])
    def test_scripts_are_files_that_browsers_keep(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch, ingress: str
    ) -> None:
        """The page links the scripts of EOSdash, also below the Ingress path."""
        # As on Windows with another type for .js in its registry
        monkeypatch.setattr("starlette.responses.guess_type", lambda path: ("text/plain", None))
        page = client.get("/", headers={"X-Ingress-Path": ingress} if ingress else {})
        scripts = BeautifulSoup(page.text, "html.parser").select('script[src*="/assets/js/"]')
        urls = [str(script["src"]) for script in scripts]
        assert [url.partition("?v=")[0] for url in urls] == [
            f"{ingress}/eosdash/assets/js/menu.js",
            f"{ingress}/eosdash/assets/js/requests.js",
        ]
        for url in urls:
            response = client.get(url.removeprefix(ingress))
            assert response.status_code == 200
            assert "javascript" in response.headers["content-type"]
            assert "immutable" in response.headers["cache-control"]
            assert response.headers["vary"] == "Accept-Encoding"
        assert "cache-control" not in client.get("/eosdash/assets/logo.png").headers

    def test_changed_script_gets_another_address(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A browser does not keep a script that changes while EOSdash runs under its old address."""
        old = str(to_xml(AssetScript("menu.js")))
        (tmp_path / "js").mkdir()
        (tmp_path / "js" / "menu.js").write_text("// changed", encoding="utf-8")
        monkeypatch.setattr(context, "ASSETS_DIRECTORY", tmp_path)
        assert str(to_xml(AssetScript("menu.js"))) != old
        url = str(BeautifulSoup(old, "html.parser").select("script")[0]["src"])
        response = client.get(url)
        assert response.text == "// changed"
        assert "cache-control" not in response.headers

    @pytest.mark.parametrize(
        "path, status", [("missing.png", 404), ("%2e%2e/plan.py", 403), ("%2Fetc/hosts", 403)]
    )
    def test_no_asset(self, client: TestClient, path: str, status: int) -> None:
        assert client.get(f"/eosdash/assets/{path}").status_code == status


class TestConfigExport:
    @pytest.fixture(autouse=True)
    def directory(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        directory = tmp_path / "exports"
        directory.mkdir()
        monkeypatch.setattr(admin, "export_import_directory", directory)
        return directory

    @staticmethod
    def export(tag: str) -> str:
        data = {"category": "configuration", "action": "export_to_file", "export_to_file_tag": tag}
        _, cards = admin.AdminConfig("localhost", 8503, data, {"ems": {"interval": 300}}, {})
        return "".join(to_xml(card) for card in cards)

    def test_export(self, directory: Path) -> None:
        assert "Exported to" in self.export("2026-07 winter.1")
        exported = directory / "eos_config_2026-07 winter.1.json"
        assert json.loads(exported.read_text()) == {"ems": {"interval": 300}}

    @pytest.mark.parametrize("tag", ["x/../../other", "/../other", "a\\b", "a\n"])
    def test_other_directories_are_refused(self, directory: Path, tag: str) -> None:
        before = set(directory.parent.rglob("*"))
        assert "Can not export" in self.export(tag)
        assert set(directory.parent.rglob("*")) == before

    def test_symbolic_links_are_refused(
        self, directory: Path, symlink_or_skip: Callable[[Path, Path], None]
    ) -> None:
        target = directory.parent / "target.json"
        target.write_text("{}")
        symlink_or_skip(directory / "eos_config_link.json", target)
        assert "Can not export" in self.export("link")
        assert target.read_text() == "{}"


class TestConfigFile:
    """Download the configuration and restore it from an uploaded file."""

    RESTORED: dict[str, Any] = {
        "missing_secrets": [], "unknown_settings": [], "unusable_settings": [], "backup_id": None, "saved": True,
    }

    @staticmethod
    def answer(status: int, content: Any) -> Any:
        response = admin.requests.Response()
        response.status_code = status
        response._content = json.dumps(content).encode()
        response.headers["Content-Disposition"] = 'attachment; filename="x.json"'
        return response

    @pytest.mark.parametrize(
        "content, status, answer, message, sent",
        [
            ("", 200, {}, "No file selected", False),
            ("{", 200, {}, "no valid JSON", False),
            ("[]", 200, {}, "no EOS configuration", False),
            (
                '{"ems": {}}',
                200,
                {"unknown_settings": ["a/b", "c"], "unusable_settings": ["d/e"]},
                "left them out: a/b, c This system can not use these settings, they were left out: "
                "d/e",
                True,
            ),
            ('{"ems": {}}', 200, {"saved": False}, "is not saved", True),
            (
                '{"ems": {}}',
                200,
                {"missing_secrets": ["a/token"]},
                "There is no backup of the configuration before, see the log of EOS. Enter these "
                "values again, they are masked in the file: a/token",
                True,
            ),
            ('{"ems": {}}', 400, {"detail": "ems.x: wrong"}, "ems.x: wrong", True),
            ('{"format": "eos-config-encrypted-1"}', 200, {}, "enter its password", False),
        ],
    )
    def test_restore(
        self,
        monkeypatch: pytest.MonkeyPatch,
        content: str,
        status: int,
        answer: dict[str, Any],
        message: str,
        sent: bool,
    ) -> None:
        requested: list[tuple[str, Any]] = []

        def put(url: str, json: Any, timeout: float) -> Any:
            requested.append((url, json))
            return self.answer(status, {**self.RESTORED, **answer} if status == 200 else answer)

        monkeypatch.setattr(admin.requests, "put", put)
        monkeypatch.setattr(admin.requests, "get", lambda url, timeout: self.answer(200, {}))
        data = {
            "category": "configuration",
            "action": "restore_from_upload",
            "restore_content": content,
        }
        _, cards = admin.AdminConfig("eos", 8503, data, {}, {})
        assert message in "".join(to_xml(card) for card in cards)
        assert requested == ([("http://eos:8503/v1/config/restore", {"ems": {}})] if sent else [])

    def test_restore_of_a_deeply_nested_file(self) -> None:
        """Python can not read it. It is refused like any other invalid file."""
        message, backups = admin.restore_config("http://eos:8503", '{"a":' * 200000, "", {})
        assert "no valid JSON" in to_xml(message)
        assert backups == {}

    def test_restore_offers_the_new_backup(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The message names the backup of this restore. It is in the list, before older ones."""
        backups = {"1": {"date_time": "2026-12-26T10:00:00+01:00", "version": "0.4.1"}}

        def get(url: str, timeout: float) -> Any:
            if url.endswith("/v1/config/backup"):
                return self.answer(200, backups)
            return self.answer(200, [] if url.endswith("/reports") else {"general": {}})

        def put(url: str, json: Any, timeout: float) -> Any:
            backups["2"] = {"date_time": "2026-12-27T10:00:00+01:00", "version": "0.4.2"}
            return self.answer(200, {**self.RESTORED, "backup_id": "2"})

        monkeypatch.setattr(admin.requests, "get", get)
        monkeypatch.setattr(admin.requests, "put", put)
        data = {
            "category": "configuration",
            "action": "restore_from_upload",
            "restore_content": '{"ems": {}}',
        }
        page = BeautifulSoup(to_xml(admin.Admin("eos", 8503, data)), "html.parser")
        offered = [option.get_text(strip=True) for option in page.select("#backup_metadata option")]
        assert offered == ["2026-12-27T10:00:00+01:00 0.4.2", "2026-12-26T10:00:00+01:00 0.4.1"]
        assert f"revert to the backup {offered[0]}" in page.get_text()

    @pytest.mark.parametrize("enabled", ["true", "false"])
    def test_cards(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: str) -> None:
        """Offer the full backup unless it is switched off, and no file with measurements."""
        for name in ("measurement.json", "eos_config_1.json"):
            (tmp_path / name).write_text("{}")
        monkeypatch.setattr(admin, "export_import_directory", tmp_path)
        monkeypatch.setenv("EOS_CONFIG_EXPORT_SECRETS", enabled)
        _, cards = admin.AdminConfig("localhost", 8503, None, {}, {})
        html = "".join(to_xml(card) for card in cards)
        assert "eos_config_1.json" in html
        assert "measurement.json" not in html
        assert ('name="backup_password"' in html) == (enabled == "true")
        assert ("EOS_CONFIG_EXPORT_SECRETS=true" in html) == (enabled == "false")

    @pytest.mark.parametrize(
        "form, status, sent",
        [
            (None, 200, ("GET", "/v1/config/export", None)),
            ({}, 403, ("GET", "/v1/config/export/secrets", None)),
            (
                {"backup_password": "a&b=\u00e4 c+%20", "backup_password_repeat": "a&b=\u00e4 c+%20"},
                200,
                ("POST", "/v1/config/export/secrets", {"password": "a&b=\u00e4 c+%20"}),
            ),
            ({"backup_password": "one", "backup_password_repeat": "two"}, 400, None),
        ],
    )
    def test_download(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
        form: Optional[dict[str, str]],
        status: int,
        sent: Optional[tuple[str, str, Any]],
    ) -> None:
        """Pass on the file or the refusal of EOS. The form sends the password of a full backup."""
        requested: list[tuple[str, str, Any]] = []

        def request(method: str, url: str, json: Any, timeout: float) -> Any:
            requested.append((method, urlsplit(url).path, json))
            return self.answer(status, {"detail": "switched off"})

        monkeypatch.setattr(admin.requests, "request", request)
        path = "/eosdash/admin/config/export"
        response = client.get(path) if form is None else client.post(path, data=form)
        assert response.status_code == status
        assert requested == ([] if sent is None else [sent])
        assert ("Content-Disposition" in response.headers) == (status == 200)
        if sent is not None:
            assert response.headers["Cache-Control"] == "no-store"

    def test_restore_sends_the_password(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """EOS gets the password with an encrypted backup. The page does not show it."""
        sent: list[Any] = []

        def put(url: str, json: Any, timeout: float) -> Any:
            sent.append(json)
            return self.answer(400, {"detail": "The password is wrong"})

        monkeypatch.setattr(admin.requests, "put", put)
        encrypted = '{"format": "eos-config-encrypted-1"}'
        message, _ = admin.restore_config("http://eos", encrypted, "example-password", {})
        assert sent == [{"format": "eos-config-encrypted-1", "password": "example-password"}]
        assert "password is wrong" in to_xml(message)
        assert "example-password" not in to_xml(message)


class TestSubmittedSecrets:
    """All visitors share the remembered updates, so there must not be a secret in them."""

    SECRET = "dummy-credential"

    @pytest.mark.parametrize("status", [200, 400])
    @pytest.mark.parametrize(
        "key, value, remembered_on_error",
        [
            ("elecprice.tibber.access_token", SECRET, "***"),
            ("elecprice.tibber", json.dumps({"access_token": SECRET, "x": 1}), '"x": 1'),
            ("elecprice.tibber", '{"access_token": "' + SECRET, ""),
            ("measurement.load_emr_keys", '["meter"]', '["meter"]'),
        ],
    )
    def test_not_remembered(
        self,
        monkeypatch: pytest.MonkeyPatch,
        status: int,
        key: str,
        value: str,
        remembered_on_error: str,
    ) -> None:
        sent: list[Any] = []

        def put(url: str, json: Any, timeout: float) -> Any:
            sent.append(json)
            response = configuration.requests.Response()
            response.status_code = status
            response._content = f'{{"detail": "Invalid {value!r}"}}'.encode()
            monkeypatch.setattr(response, "json", lambda: {"detail": f"Invalid: {value}"})
            return response

        monkeypatch.setattr(configuration.requests, "put", put)
        monkeypatch.setattr(configuration, "config_update_latest", {})

        configuration.config_update("localhost", 8503, {"key": key, "value": value})

        latest = configuration.config_update_latest[key]
        if status == 200:
            assert latest["value"] == ""
        else:
            assert remembered_on_error in str(latest["value"])
        assert (latest["error"] is None) == (status == 200)
        if self.SECRET in value:
            assert self.SECRET in str(sent)
            assert self.SECRET not in f"{latest['value']} {latest['error']}"
        elif status == 400:
            assert value in str(latest["error"])


class TestLanguagePreference:
    def test_https_ingress_cookie_and_redirect(self, dash):
        ingress = "/api/hassio_ingress/test-token"
        with TestClient(dash.app, base_url="https://example.test") as client:
            response = client.post(
                ingress + "/eosdash/language",
                data={"language": "de"},
                headers={"X-Ingress-Path": ingress},
                follow_redirects=False,
            )
            landing = client.get(
                response.headers["location"],
                headers={"X-Forwarded-Prefix": ingress + "/", "Accept-Language": "en"},
            )
            sibling = client.get("/", headers={"Accept-Language": "en"})
        assert response.status_code == 303
        assert response.headers["location"] == ingress + "/"
        cookie = response.headers["set-cookie"]
        assert "eosdash_language=de" in cookie
        assert f"Path={ingress}/" in cookie
        assert "Secure" in cookie
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie
        assert landing.status_code == 200
        assert landing.headers["content-language"] == "de"
        assert 'id="dashboard-language"' in landing.text
        assert f'href="{ingress}/"' in landing.text
        assert f'action="{ingress}/eosdash/language"' in landing.text
        assert sibling.headers["content-language"] == "en"

    def test_unsupported_language_does_not_set_cookie(self, client):
        response = client.post(
            "/eosdash/language", data={"language": "invalid"}, follow_redirects=False
        )
        assert response.status_code == 400
        assert "set-cookie" not in response.headers
