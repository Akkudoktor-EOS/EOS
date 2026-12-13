"""Tests for the shared EOSdash components."""

import pytest
from fasthtml.common import to_xml

from akkudoktoreos.server.dash.components import (
    STATUS_TONES,
    Error,
    Info,
    Success,
    UpdateError,
)


class TestStatusMessages:
    """Status messages use the colors of the EOSdash theme, readable in light and dark mode."""

    @pytest.mark.parametrize(
        ("component", "tone"),
        [(Success, "success"), (Info, "info"), (Error, "error")],
    )
    def test_message_uses_the_theme_colors(self, component, tone):
        html = to_xml(component("Saved battery profile 'x'."))
        box_cls, icon_cls = STATUS_TONES[tone]
        assert 'role="alert"' in html
        assert "text-foreground" in html
        assert box_cls in html
        assert icon_cls in html
        assert "Saved battery profile" in html

    @pytest.mark.parametrize("component", [Success, Info, Error, UpdateError])
    def test_no_daisy_alert_colors(self, component):
        """DaisyUI's alert colors come from its own theme: dark text on green or gray."""
        html = to_xml(component("message"))
        assert "alert-success" not in html
        assert "alert-info" not in html
        assert "alert-error" not in html

    def test_update_error_keeps_the_details(self):
        html = to_xml(UpdateError("first line\nsecond line"))
        assert "<details" in html
        assert "first line" in html
        assert STATUS_TONES["error"][0] in html


class TestAdminFeedback:
    @pytest.mark.parametrize("action", ["clear", "clear-expired"])
    @pytest.mark.parametrize("failed", [False, True])
    def test_cache_action_result_is_visible(self, monkeypatch, action, failed):
        from unittest.mock import Mock

        from akkudoktoreos.server.dash import admin

        response = Mock()
        if failed:
            response.raise_for_status.side_effect = RuntimeError("cache unavailable")
        monkeypatch.setattr(admin.requests, "post", Mock(return_value=response))
        category, cards = admin.AdminCache(
            "localhost", 8503, {"category": "cache", "action": action}, {}
        )
        html = "".join(to_xml(card) for card in cards)
        assert category == "cache"
        assert "cache unavailable" in html if failed else "Cleared" in html
        assert html.count('role="alert"') == 1

    def test_import_and_restore_disabled_without_files(self, monkeypatch, tmp_path):
        from bs4 import BeautifulSoup

        from akkudoktoreos.server.dash import admin

        monkeypatch.setattr(admin, "export_import_directory", tmp_path)
        _, cards = admin.AdminConfig("localhost", 8503, None, {}, {})
        html = "".join(to_xml(card) for card in cards)
        soup = BeautifulSoup(html, "html.parser")
        for label in ("Import from file", "Revert to backup"):
            button = next(b for b in soup.find_all("button") if b.get_text(strip=True) == label)
            assert button.has_attr("disabled")
        assert "No import files available" in html
        assert "No backups available" in html
