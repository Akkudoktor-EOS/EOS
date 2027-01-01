"""Tests for the shared EOSdash components."""

import json
from collections.abc import Callable

import pytest
from bs4 import BeautifulSoup
from fasthtml.common import to_xml
from monsterui.franken import Card, Grid

from akkudoktoreos.server.dash.components import (
    STATUS_TONES,
    ConfigCard,
    DashboardFooter,
    DashboardTabs,
    Error,
    Info,
    JsonView,
    Success,
    UpdateError,
    make_config_update_list_form,
    make_config_update_map_form,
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


class TestHomeAssistantManualEntry:
    @pytest.mark.parametrize("options", [[], ["sensor.suggested"]])
    def test_list_and_map_accept_manual_entity_ids(self, options: list[str]) -> None:
        list_page = BeautifulSoup(
            to_xml(make_config_update_list_form(options, allow_manual=True)("test.list", "[]")),
            "html.parser",
        )
        map_page = BeautifulSoup(
            to_xml(
                make_config_update_map_form(["battery1-soc-factor"], options, allow_manual=True)(
                    "test.map", "{}"
                )
            ),
            "html.parser",
        )
        assert list_page.select_one('input[name="test-list_selected_add_value"][list]')
        assert map_page.select_one('input[name="test-map_set_value"][list]')
        assert map_page.select_one('select[name="test-map_set_key"]')
        assert [option["value"] for option in list_page.select("datalist option")] == options
        assert [option["value"] for option in map_page.select("datalist option")] == options


class TestConfigCard:
    """The card of a configuration value whose last edit EOS rejected."""

    @pytest.mark.parametrize("rejected", ["foo", '["foo"]'])
    @pytest.mark.parametrize(
        ("form", "value"),
        [
            (make_config_update_list_form(["A", "B"]), '["A"]'),
            (make_config_update_map_form(), '{"a": "A"}'),
            (make_config_update_time_windows_windows_form(), '[{"start_time": "08:00"}]'),
        ],
        ids=["list", "map", "time_windows"],
    )
    def test_rejected_edit_keeps_the_current_value_in_the_editor(
        self, form: Callable[[str, str], Grid], value: str, rejected: str
    ) -> None:
        """The editor builds on the current value. The text field keeps the rejected input."""
        card = ConfigCard(
            config_name="test.setting",
            config_type="test",
            read_only="rw",
            value=value,
            default="null",
            description="",
            deprecated=None,
            scope=None,
            update_error="Can not set test.setting",
            update_value=rejected,
            update_open=True,
            update_form_factory=form,
        )
        page = BeautifulSoup(to_xml(card), "html.parser")
        editor_buttons = page.select("button[hx-vals*='shown:']")
        assert editor_buttons
        assert all(f"shown: {json.dumps(value)}" in str(b["hx-vals"]) for b in editor_buttons)
        field = page.select_one("#test-setting-update-form input[type='text']")
        assert field is not None
        assert field["value"] == rejected


class TestJsonView:
    @pytest.mark.parametrize(
        ("data", "highlighted"),
        [
            (None, False),
            (0.5, False),
            ("x" * 80, False),
            ("x" * 81, True),
            ([], False),
            ([0], True),
            ({"a": None}, True),
        ],
    )
    def test_only_structured_data_and_long_text_is_highlighted(
        self, data: object, highlighted: bool
    ) -> None:
        """Hundreds of simple values on the Config page must not cost highlighting time."""
        code = BeautifulSoup(to_xml(JsonView(data)), "html.parser").select_one("pre code")
        assert code is not None
        assert code["class"] == (["language-json"] if highlighted else ["nohighlight"])
        assert json.loads(code.text) == data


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


class TestDashboardTabsAndFooter:
    """The menu tabs and the footer are on every page. They send no value of the Config page."""

    @pytest.mark.parametrize(
        "component",
        [
            pytest.param(lambda: DashboardTabs({"Config": "/eosdash/configuration"}), id="tabs"),
            pytest.param(lambda: DashboardFooter("EOS", path="/eosdash/footer"), id="footer"),
        ],
    )
    def test_includes_no_search_box(self, component: Callable[[], Card]) -> None:
        page = BeautifulSoup(to_xml(component()), "html.parser")
        includes = [element["hx-include"] for element in page.select("[hx-include]")]
        assert all("config-search" not in include for include in includes)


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
