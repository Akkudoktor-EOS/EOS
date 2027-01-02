"""EOSdash page of the grid load index."""

from typing import Any
from unittest.mock import Mock

import pytest
import requests
from fasthtml.common import to_xml

from akkudoktoreos.gridload.gridloadsettings import (
    GridLoadCommonSettings,
    MeasuredConnectionSettings,
)
from akkudoktoreos.server.dash import gridload
from akkudoktoreos.server.dash.configuration import create_config_details
from akkudoktoreos.server.dash.translation import LANGUAGE, translate
from akkudoktoreos.server.dash.uihints import UI_HINTS, resolve_item_model

CONNECTION = {
    "state": "ready",
    "load_steps": 223,
    "volt_per_kw": 0.0943,
    "volt_per_kw_error": 0.0015,
    "ohm_per_phase": 0.065,
    "tap_changes_per_day": 6.8,
    "tap_change_size_v": 2.7,
    "last_tap_change_at": None,
    "measured_until": "2026-03-10T12:00:00+00:00",
}
TRANSFORMER = {
    "rated_power_kva": 400.0,
    "model_state": "no_measurement",
    "learned_days": 0,
    "needed_days": 14,
    "houses": [],
    "range_width_pct": None,
    "coverage_pct": None,
    "forecast_coverage_pct": None,
    "basis": "assumed",
    "time": "2026-03-10T11:45:00+00:00",
    "load_min_pct": -62.0,
    "load_max_pct": 51.0,
    "load_expected_pct": None,
    "load_measured_pct": None,
    "assessment": "unknown",
    "planning": "off",
}
STATUS = {
    "enabled": True,
    "missing_settings": [],
    "timezone": "Europe/Berlin",
    "evaluated_at": "2026-03-10T12:00:00+00:00",
    "complete": True,
    "connections": {"home": CONNECTION},
    "transformer": TRANSFORMER,
}


def row(time: str, **values: Any) -> dict[str, Any]:
    """Return one quarter hour of the history."""
    empty = {"load_expected_pct": None, "load_measured_pct": None}
    return {"time": time, "load_min_pct": -10.0, "load_max_pct": 30.0, **empty, **values}


def page(monkeypatch: pytest.MonkeyPatch, status: dict, history: list, forecast: list) -> str:
    """Return the page for the given answers of EOS."""
    answers = {"status": status, "history": history, "forecast": forecast}

    def get(url: str, **_: Any) -> Mock:
        return Mock(json=lambda: answers[url.rsplit("/", 1)[1]])

    monkeypatch.setattr(gridload.requests, "get", get)
    return to_xml(gridload.GridLoad("localhost", 8503, {"dark": "true"}))


class TestPage:
    """What the page says in each state."""

    @pytest.mark.parametrize(
        ("changes", "text"),
        [
            ({"enabled": False}, "The grid load index is switched off"),
            ({"missing_settings": ["gridload.connections"]}, "gridload.connections"),
            ({"evaluated_at": None}, "not evaluated yet"),
        ],
    )
    def test_without_a_result_it_tells_what_to_do(
        self, monkeypatch: pytest.MonkeyPatch, changes: dict, text: str
    ) -> None:
        assert text in page(monkeypatch, {**STATUS, **changes}, [], [])

    def test_an_assumed_range_is_marked_as_such(self, monkeypatch: pytest.MonkeyPatch) -> None:
        history = [row("2026-03-10T11:45:00Z", basis="assumed")]

        html = page(monkeypatch, STATUS, history, [])

        assert "Between -62 % and 51 %" in html
        assert "The range is an assumption from your settings" in html
        assert "Assumed from your settings, not measured" in html
        assert "Assumed range" in html and "Learned range" not in html
        assert "High load" not in html
        assert "0.094 V/kW ± 0.002" in html
        assert "3/10/26, 1:00" in html  # the last measurement in local time

    def test_a_learned_range_names_its_hit_rate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        learned = {
            **TRANSFORMER,
            "basis": "learned",
            "model_state": "ready",
            "learned_days": 40,
            "coverage_pct": 89.4,
            "forecast_coverage_pct": 85.6,
            "load_expected_pct": 91.2,
            "load_measured_pct": 93.0,
            "assessment": "high_load",
            "planning": "active",
        }
        measured = {"load_expected_pct": 1.0, "load_measured_pct": 2.0}
        history = [row("2026-03-10T11:45:00Z", basis="learned", **measured)]
        forecast = [row("2026-03-10T12:00:00Z", load_expected_pct=3.0)]

        html = page(monkeypatch, {**STATUS, "transformer": learned}, history, forecast)

        texts = ("High load", "Learned from 40 days", "89 % of", "Expected: 91 %", "Measured")
        forecast_was = "On days it did not know, the forecast was right 86 % of the time"
        for text in (*texts, forecast_was, "Learned range"):
            assert text in html
        assert "Assumed" not in html

    @pytest.mark.parametrize(
        ("planning", "text", "unchanged"),
        [
            ("off", "Display only: your plan is unchanged.", True),
            ("ending", "The planning is switched off.", False),
            ("waiting", "takes effect with the next plan.", False),
            ("no_forecast", "but there is no forecast. Your plan is unchanged.", True),
            ("calm", "but no hour has a surcharge. Your plan is unchanged.", True),
            ("active", "The planning avoids hours with a high expected load or feedback.", False),
        ],
    )
    def test_it_says_whether_the_plan_changes(
        self, monkeypatch: pytest.MonkeyPatch, planning: str, text: str, unchanged: bool
    ) -> None:
        transformer = {**TRANSFORMER, "planning": planning}

        html = page(monkeypatch, {**STATUS, "transformer": transformer}, [], [])

        assert text in html
        assert ("our plan is unchanged" in html) is unchanged

    def test_it_speaks_german(self, monkeypatch: pytest.MonkeyPatch) -> None:
        token = LANGUAGE.set("de")
        status = {**STATUS, "transformer": {**TRANSFORMER, "rated_power_kva": 1250.5}}
        try:
            html = page(monkeypatch, status, [], [])
        finally:
            LANGUAGE.reset(token)

        assert "Zwischen -62 % und 51 %" in html and "Trafostufen je Tag" in html
        assert "1.250,5 kVA" in html

    def test_a_failing_server_gives_a_message(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(gridload.requests, "get", Mock(side_effect=requests.ConnectionError()))

        assert "Can not retrieve the grid load" in to_xml(gridload.GridLoad("localhost", 8503))


class TestSettings:
    """The settings are explained in the language of the page."""

    def test_all_descriptions_are_translated(self) -> None:
        details = create_config_details(GridLoadCommonSettings, {}, values_prefix=["gridload"])
        token = LANGUAGE.set("de")
        try:
            english = [d["description"] for d in details.values()]
            missing = [text for text in english if translate(text) == text]
        finally:
            LANGUAGE.reset(token)

        assert len(english) > 15 and missing == []

    def test_a_connection_has_a_form(self) -> None:
        item_model = resolve_item_model(UI_HINTS["gridload.connections"])

        assert item_model is MeasuredConnectionSettings


class TestChartColumns:
    """The chart does not draw a line across missing quarter hours."""

    def test_a_gap_stays_a_gap(self) -> None:
        columns = gridload._columns([row("2026-03-10T11:00:00Z"), row("2026-03-10T11:45:00Z")])

        assert [value == value for value in columns["load_min_pct"]] == [True, False, True]

    def test_the_range_is_not_drawn_across_a_gap(self) -> None:
        """Bokeh fills an area across a missing value, so each stretch needs its own."""
        times = ("11:00", "11:15", "12:00", "12:15", "13:00")
        rows = [row(f"2026-03-10T{time}:00Z") for time in times]

        assert [len(stretch) for stretch in gridload._stretches(rows)] == [2, 2, 1]

    def test_a_learned_and_an_assumed_range_touch(self) -> None:
        """Each has its own color, and no gap is left between them."""
        rows = [
            row("2026-03-10T11:30:00Z", basis="assumed"),
            row("2026-03-10T11:45:00Z", basis="learned"),
            row("2026-03-10T12:00:00Z", basis="learned"),
        ]

        found = gridload._stretches(rows)

        assert [[part["basis"] for part in stretch] for stretch in found] == [
            ["assumed"] * 2,
            ["learned"] * 2,
        ]
        assert found[0][-1]["time"] == found[1][0]["time"]

    def test_the_ticks_are_at_local_midnight(self) -> None:
        """Bokeh sets the ticks of a day at 00:00 UTC of the axis."""
        midnight = row("2026-03-09T23:00:00Z")

        offset_ms = gridload._offset_ms(midnight["time"], "Europe/Berlin")

        assert gridload._columns([midnight], offset_ms)["time"][0] % 86_400_000 == 0
