"""Regression tests for browser-facing links in the EOSdash footer."""

from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup
from fasthtml.common import to_xml

from akkudoktoreos.server.dash import footer as footer_module
from akkudoktoreos.server.dash.footer import Footer, running_versions


@pytest.mark.parametrize(
    "bind_host,request_host,expected_host",
    [
        ("0.0.0.0", "energy.example.com", "energy.example.com"),
        ("::", "2001:db8::1", "[2001:db8::1]"),
        ("api.example.com", "dashboard.example.com", "api.example.com"),
    ],
)
def test_footer_docs_link_uses_reachable_host(bind_host, request_host, expected_host):
    """The browser link must not expose a wildcard bind address."""
    with patch("akkudoktoreos.server.dash.footer.get_alive", return_value="alive") as health:
        footer = BeautifulSoup(to_xml(Footer(bind_host, 8503, request_host)), "html.parser")

    link = footer.find("a", href=f"http://{expected_host}:8503/docs")
    assert link is not None
    assert link.get_text(strip=True) == f"EOS {expected_host}:8503"
    health.assert_called_once_with(bind_host, 8503)


@pytest.mark.parametrize("api_link", [True, False])
def test_footer_docs_link_uses_public_url(config_eos, api_link):
    """The public URL replaces the guessed address, also behind a path prefix or Ingress."""
    config_eos.server.eos_public_url = "https://eos.example.com/api/"
    with patch("akkudoktoreos.server.dash.footer.get_alive", return_value="alive") as health:
        footer = BeautifulSoup(
            to_xml(Footer("0.0.0.0", 8503, "dash.example.com", api_link=api_link)), "html.parser"
        )

    link = footer.find("a", href="https://eos.example.com/api/docs")
    assert link is not None
    assert link.get_text(strip=True) == "EOS eos.example.com/api"
    health.assert_called_once_with("0.0.0.0", 8503)


def test_footer_through_ingress_shows_the_internal_address_of_the_addon(config_eos, monkeypatch):
    """The add-on publishes no port, so the host name of Home Assistant does not answer."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setattr(footer_module.socket, "gethostname", lambda: "ec9bffb2-eos")
    with patch("akkudoktoreos.server.dash.footer.get_alive", return_value="alive"):
        footer = BeautifulSoup(
            to_xml(Footer("0.0.0.0", 8503, "homeassistant.local", api_link=False)), "html.parser"
        )

    text = footer.get_text(" ", strip=True)
    assert "EOS ec9bffb2-eos:8503" in text
    assert "homeassistant.local" not in text


class TestFooterVersion:
    """The footer shows the version of the running server (#1767)."""

    def test_the_footer_shows_the_server_version(self, monkeypatch):
        monkeypatch.setattr(footer_module, "__version__", "0.4.2.dev1")
        monkeypatch.setattr(
            footer_module.eosstatus, "eos_health", {"status": "alive", "version": "0.4.2.dev1"}
        )
        with patch("akkudoktoreos.server.dash.footer.get_alive", return_value="alive"):
            text = BeautifulSoup(to_xml(Footer("127.0.0.1", 8503, "localhost")), "html.parser")
        assert "v0.4.2.dev1" in text.get_text(" ", strip=True)

    def test_no_version_while_the_server_does_not_answer(self, monkeypatch):
        monkeypatch.setattr(footer_module.eosstatus, "eos_health", None)
        with patch("akkudoktoreos.server.dash.footer.get_alive", return_value="refused"):
            text = BeautifulSoup(to_xml(Footer("127.0.0.1", 8503, "localhost")), "html.parser")
        assert " v0." not in text.get_text(" ", strip=True)

    @pytest.mark.parametrize(
        ("health", "expected"),
        [
            ({"version": "0.4.2"}, "v0.4.2"),
            ({"version": "0.4.3"}, "v0.4.3 · EOSdash v0.4.2"),
            ({"status": "alive"}, None),
            (None, None),
        ],
    )
    def test_running_versions(self, monkeypatch, health, expected):
        monkeypatch.setattr(footer_module, "__version__", "0.4.2")
        assert running_versions(health) == expected
