"""Tests for the shared EOSdash components."""

import pytest
from bs4 import BeautifulSoup
from fasthtml.common import to_xml

from akkudoktoreos.server.dash.components import (
    STATUS_TONES,
    Error,
    Info,
    Success,
    UpdateError,
    make_config_update_time_windows_windows_form,
    make_config_update_value_form,
)
from akkudoktoreos.server.dash.translation import LANGUAGE


class TestConfigUpdateValueForm:
    """The form selects exactly one option, including when there is no match."""

    @pytest.mark.parametrize(
        ("value", "selected"),
        [
            ('"OpenMeteo"', "OpenMeteo"),
            ("OpenMeteo", "OpenMeteo"),
            ("UnknownProvider", ""),
            ("null", "None"),
        ],
    )
    def test_selected_option(self, value: str, selected: str) -> None:
        form = make_config_update_value_form(["BrightSky", "OpenMeteo", "None"])
        page = BeautifulSoup(to_xml(form("weather.provider", value)), "html.parser")
        options = page.select("option[selected]")
        assert [option["value"] for option in options] == [selected]
        assert options[0].has_attr("disabled") == (selected == "")

    def test_literal_null_option(self) -> None:
        form = make_config_update_value_form(["loadforecast_power_w", "None", "null"])
        page = BeautifulSoup(to_xml(form("load.example", "null")), "html.parser")
        assert [option["value"] for option in page.select("option[selected]")] == ["null"]


class TestTimeWindowLanguage:
    """Translated labels do not change the stored numeric day or month values."""

    def test_german_time_window_controls(self):
        token = LANGUAGE.set("de")
        try:
            html = to_xml(make_config_update_time_windows_windows_form()("prices.windows", "[]"))
        finally:
            LANGUAGE.reset(token)
        assert "0 – Montag" in html
        assert "1 – Januar" in html
        assert "Zeitfenster hinzufügen" in html
        assert 'value="0"' in html

    @pytest.mark.parametrize(("language", "word"), [("en", "or  until"), ("de", "oder  bis")])
    def test_time_window_summary(self, language, word):
        value = '[{"start_time":"08:00","duration":"1 hour","end_time":"09:00"}]'
        token = LANGUAGE.set(language)
        try:
            html = to_xml(make_config_update_time_windows_windows_form()("prices.windows", value))
        finally:
            LANGUAGE.reset(token)
        assert f"08:00  ·  +1 hour  {word} 09:00" in html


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
        """daisyUI's alert colors come from its own theme: dark text on green or gray."""
        html = to_xml(component("message"))
        assert "alert-success" not in html
        assert "alert-info" not in html
        assert "alert-error" not in html

    def test_update_error_keeps_the_details(self):
        html = to_xml(UpdateError("first line\nsecond line"))
        assert "<details" in html
        assert "first line" in html
        assert STATUS_TONES["error"][0] in html
