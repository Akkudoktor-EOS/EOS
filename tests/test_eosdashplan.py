"""Tests for the charts of the EOSdash plan page."""

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock
from uuid import UUID

import pandas as pd
import pytest
import requests
from bokeh.embed import file_html
from bokeh.models import CustomJSTickFormatter, DatetimeTickFormatter, HBar, HoverTool
from bokeh.resources import INLINE
from fastapi.encoders import jsonable_encoder
from fasthtml.common import to_xml

from akkudoktoreos.config.config import SettingsEOS
from akkudoktoreos.core.emplan import (
    EnergyManagementPlan,
    FRBCInstruction,
    PPBCStartInterruptionInstruction,
)
from akkudoktoreos.core.emsdiagnostics import (
    DiagnosticFrame,
    DiagnosticReport,
    DiagnosticTraceback,
)
from akkudoktoreos.core.emsettings import EnergyManagementStage
from akkudoktoreos.core.pydantic import PydanticDateTimeDataFrame
from akkudoktoreos.optimization.forecast import ForecastCoverage, ForecastCoverageWindow
from akkudoktoreos.optimization.optimization import OptimizationSolution
from akkudoktoreos.server.dash import eosstatus, plan
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime

if TYPE_CHECKING:
    from playwright.sync_api import Browser

BERLIN = "Europe/Berlin"


def make_solution(
    start: DateTime, columns: dict[str, list[Any]], **prediction: list[Any]
) -> OptimizationSolution:
    """Solution with hourly values, as EOSdash receives it from EOS."""
    count = len(next(iter(columns.values())))
    times = [start.add(hours=hour) for hour in range(count)]

    def frame(data: dict[str, list[Any]]) -> PydanticDateTimeDataFrame:
        index = pd.DatetimeIndex(times)
        series = {
            key: pd.Series(values, index=index, dtype=object if None in values else None)
            for key, values in data.items()
        }
        return PydanticDateTimeDataFrame.from_dataframe(pd.DataFrame(series))

    solution = OptimizationSolution(
        id="solution",
        generated_at=start,
        total_losses_energy_wh=0.0,
        total_revenues_amt=0.0,
        total_costs_amt=0.0,
        fitness_score={0.0},
        prediction=frame({"pv_energy_wh": [0.0] * count, **prediction}),
        solution=frame(columns),
    )
    return OptimizationSolution(**json.loads(json.dumps(jsonable_encoder(solution))))


def make_plan(*steps: tuple[DateTime, str]) -> EnergyManagementPlan:
    """Plan with the operation modes of a battery."""
    return EnergyManagementPlan(
        id="plan",
        generated_at=steps[0][0],
        instructions=[
            FRBCInstruction(
                id=f"battery1@{number}",
                execution_time=time,
                actuator_id="battery1",
                operation_mode_id=mode,
                operation_mode_factor=1.0,
            )
            for number, (time, mode) in enumerate(steps)
        ],
    )


@pytest.fixture
def plots(monkeypatch: pytest.MonkeyPatch, config: SettingsEOS) -> list[Any]:
    """The plots of the rendered cards."""
    rendered: list[Any] = []

    def render(plot: Any) -> str:
        rendered.append(plot)
        return ""

    monkeypatch.setattr(plan, "Bokeh", render)
    monkeypatch.setattr(eosstatus, "eos_health", None)
    monkeypatch.setattr(eosstatus, "eos_plan", None)
    monkeypatch.setattr(eosstatus, "eos_config", config)
    return rendered


@pytest.fixture
def config() -> SettingsEOS:
    return SettingsEOS.model_validate(
        {
            "general": {"latitude": 52.5, "longitude": 13.4},
            "eosdash": {"plan": {"visible": {"grid_energy_wh": True}}},
        }
    )


class TestPlanChartCard:
    @staticmethod
    def bars(plot: Any) -> list[tuple[str, float, str]]:
        """Mode, length in hours and displayed period of the bars."""
        data = next(r for r in plot.renderers if "mode" in r.data_source.data).data_source.data
        hours = (pd.DatetimeIndex(data["end"]) - pd.DatetimeIndex(data["start"])).total_seconds()
        return list(zip(data["mode"], hours / 3600, data["period"]))

    def test_repeated_hour(self, plots: list[Any], config: SettingsEOS) -> None:
        """Both hours from 02:00 to 03:00 have a bar when the clock is set back."""
        start = to_datetime("2026-10-25T01:00:00+02:00", in_timezone=BERLIN)
        steps = make_plan(
            (start, "SELF_CONSUMPTION"),
            (start.add(hours=1), "GRID_SUPPORT_IMPORT"),
            (start.add(hours=2), "IDLE"),
        )

        plan.PlanChartCard(steps, make_solution(start, {"grid_energy_wh": [1.0] * 4}), config, None)

        assert self.bars(plots[0]) == [
            ("SELF_CONSUMPTION", 1, "25.10. 01:00 +02:00 - 25.10. 02:00 +02:00"),
            ("GRID_SUPPORT_IMPORT", 1, "25.10. 02:00 +02:00 - 25.10. 02:00 +01:00"),
            ("IDLE", 2, "25.10. 02:00 +01:00 - 25.10. 04:00 +01:00"),
        ]
        formatter = plots[0].xaxis[0].formatter
        assert isinstance(formatter, CustomJSTickFormatter)
        # The axis goes on with 03:00, which is 02:00 after the change
        assert formatter.args == {
            "change": pd.Timestamp("2026-10-25T03:00:00Z").timestamp() * 1000,
            "shift": -3_600_000,
        }

    @pytest.mark.browser
    def test_bar_labels_fit_after_resize(
        self, chromium: "Browser", plots: list[Any], config: SettingsEOS
    ) -> None:
        """Chromium startup and Bokeh layout can take over a second."""
        start = to_datetime("2026-10-20T01:00:00+02:00", in_timezone=BERLIN)
        plan.PlanChartCard(
            make_plan((start, "FORCED_CHARGE"), (start.add(hours=1), "IDLE")),
            make_solution(start, {"grid_energy_wh": [1.0] * 8}),
            config,
            None,
        )
        page = chromium.new_page(viewport={"width": 1440, "height": 600})
        try:
            page.set_content(file_html(plots[0], INLINE))
            labels = "Array.from(Bokeh.index)[0].model.renderers[0].data_source.data.text"
            page.wait_for_function(
                f"() => Array.from(Bokeh.index).length && {labels}[0] === 'forced_charge'"
            )
            page.set_viewport_size({"width": 400, "height": 600})
            page.wait_for_function(f"() => {labels}[0] === ''")
            assert page.evaluate(labels) == ["", "idle"]
        finally:
            page.close()

    def test_usual_day(self, plots: list[Any], config: SettingsEOS) -> None:
        start = to_datetime("2026-10-20T01:00:00+02:00", in_timezone=BERLIN)

        plan.PlanChartCard(
            make_plan((start, "IDLE")),
            make_solution(start, {"grid_energy_wh": [1.0] * 4}),
            config,
            None,
        )

        assert self.bars(plots[0]) == [("IDLE", 4, "20.10. 01:00 - 20.10. 05:00")]
        assert plots[0].x_range.start == pd.Timestamp("2026-10-20T01:00:00")
        assert isinstance(plots[0].xaxis[0].formatter, DatetimeTickFormatter)
        # The label on a bar does not show the tooltip of the bar a second time
        hover = plots[0].select_one(HoverTool)
        assert [type(renderer.glyph) for renderer in hover.renderers] == [HBar]


class TestSolutionCard:
    def test_unknown_optional_values(self, plots: list[Any], config: SettingsEOS) -> None:
        """Values EOS does not know, e.g. of the presence, do not hide the solution."""
        start = to_datetime("2026-10-20T01:00:00+02:00", in_timezone=BERLIN)
        solution = make_solution(
            start,
            {"grid_energy_wh": [1.0, 2.0, 3.0]},
            house_presence_probability=[None, None, None],
            flat_presence_probability=[None, 0.5, 1.0],
        )

        card = plan.SolutionCard(solution, config, None)

        data = plots[0].renderers[0].data_source.data
        assert list(data["grid_energy_wh"]) == pytest.approx([0.001, 0.002, 0.003])
        assert "house_presence_probability" not in data
        assert "flat_presence_probability" in data
        assert "Not known: house_presence_probability" in to_xml(card)

    def test_repeated_hour(self, plots: list[Any], config: SettingsEOS) -> None:
        start = to_datetime("2026-10-25T01:00:00+02:00", in_timezone=BERLIN)

        plan.SolutionCard(make_solution(start, {"grid_energy_wh": [1.0] * 4}), config, None)

        data = plots[0].renderers[0].data_source.data
        assert data["time_label"] == [
            "25.10. 01:00 +02:00",
            "25.10. 02:00 +02:00",
            "25.10. 02:00 +01:00",
            "25.10. 03:00 +01:00",
        ]
        assert pd.Series(data["date_time_local"]).is_unique


class TestPlanTimezone:
    @pytest.fixture
    def config(self) -> SettingsEOS:
        """Configuration without a location."""
        config = SettingsEOS.model_validate(
            {
                "general": {"latitude": None, "longitude": None},
                "eosdash": {"plan": {"visible": {"grid_energy_wh": True}}},
            }
        )
        assert config.general is not None and config.general.timezone is None
        return config

    def test_without_a_location_the_plan_is_shown_in_utc_like_the_backend(
        self, plots: list[Any], config: SettingsEOS
    ) -> None:
        start = to_datetime("2026-10-20T01:00:00+02:00", in_timezone=BERLIN)
        solution = make_solution(start, {"grid_energy_wh": [1.0] * 2})

        plan.SolutionCard(solution, config, None)
        plan.PlanChartCard(make_plan((start, "IDLE")), solution, config, None)

        assert plots[0].renderers[0].data_source.data["time_label"] == [
            "19.10. 23:00",
            "20.10. 00:00",
        ]
        assert TestPlanChartCard.bars(plots[1]) == [("IDLE", 2, "19.10. 23:00 - 20.10. 01:00")]


class TestInstructionCard:
    @pytest.mark.parametrize(
        ("mode", "icon"),
        [("FORCED_CHARGE", "battery-charging"), ("SELF_CONSUMPTION", "battery")],
    )
    def test_a_battery_shows_charging_while_it_charges_from_the_grid(
        self, config_eos: Any, mode: str, icon: str
    ) -> None:
        config_eos.merge_settings_from_dict(
            {"devices": {"batteries": {"battery1": {"device_id": "battery1"}}}}
        )
        instruction = make_plan((to_datetime("2026-10-20T01:00:00Z"), mode)).instructions[0]

        card = to_xml(plan.InstructionCard(instruction, config_eos, None))

        assert f'icon="{icon}"' in card

    @pytest.mark.parametrize("host", ["UTC", "America/New_York"])
    def test_the_time_is_the_one_of_the_location(
        self, config_eos: Any, set_other_timezone: Any, host: str
    ) -> None:
        """The chart shows the time of the location, too, whatever the time zone of the host is."""
        set_other_timezone(host)
        config_eos.merge_settings_from_dict({"general": {"latitude": 52.5, "longitude": 13.4}})
        instruction = make_plan((to_datetime("2026-12-21T17:00:00Z"), "IDLE")).instructions[0]

        card = to_xml(plan.InstructionCard(instruction, config_eos, None))

        assert "2026-12-21T18:00:00" in card
        assert "17:00:00" not in card


class TestPlan:
    def test_schedule_before_charts(
        self, plots: list[Any], config: SettingsEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        start = to_datetime("2099-01-01T08:00:00Z", in_timezone="UTC")
        schedule = make_plan(
            (start.add(hours=1), "IDLE"),
            (to_datetime("2000-01-01", in_timezone="UTC"), "OFF"),
            (start, "FORCED_CHARGE"),
            (start.add(hours=2), "SELF_CONSUMPTION"),
            (start.add(hours=3), "NON_EXPORT"),
        )
        schedule.instructions.append(
            PPBCStartInterruptionInstruction(
                id="washer@1",
                execution_time=start.add(hours=2),
                power_profile_id="wash",
                sequence_container_id="cycle",
                power_sequence_id="spin",
            )
        )
        schedule.generated_at = start.subtract(hours=1)
        plan.plan_settings().device_alias["battery1"] = "Home battery"
        monkeypatch.setattr(
            eosstatus,
            "eos_health",
            {"energy-management": {"last_run_datetime": schedule.generated_at}},
        )
        monkeypatch.setattr(eosstatus, "eos_plan", schedule)
        monkeypatch.setattr(
            eosstatus, "eos_solution", make_solution(start, {"grid_energy_wh": [1.0] * 3})
        )

        page = to_xml(plan.Plan("localhost", 8503))
        summary = page.split("</ol>")[0]
        assert "Next scheduled actions" in summary
        assert "Plan generated at 01.01.2099 08:00" in summary
        assert (
            summary.index("09:00")
            < summary.index("Home battery")
            < summary.index("Forced charge")
            < summary.index("10:00")
        )
        assert "Off" not in summary
        assert summary.count("11:00") == 1 and "Self consumption" in summary
        assert "Pause power sequence" in summary and "Hold" not in summary
        assert TestPlanChartCard.bars(plots[0])
        assert plots[0].x_range.start == plots[1].x_range.start
        assert plots[0].x_range.end == plots[1].x_range.end
        assert "Energy Management Plan (6)" in page

        schedule.clear()
        page = to_xml(plan.Plan("localhost", 8503))
        assert "No upcoming actions scheduled." in page
        assert "Can not create plan chart" not in page

    @pytest.mark.parametrize("missing_solution", [True, False])
    def test_missing_plan(self, monkeypatch: pytest.MonkeyPatch, missing_solution: bool) -> None:
        monkeypatch.setattr(eosstatus, "eos_config", None)
        monkeypatch.setattr(eosstatus, "eos_solution", None)
        start = to_datetime("2026-01-01", in_timezone="UTC")
        solution = make_solution(start, {"grid_energy_wh": [1.0] * 2})
        missing = requests.Response()
        missing.status_code = 404
        responses: list[Mock | requests.Response] = [Mock(json=lambda: {})]
        if not missing_solution:
            responses.append(Mock(json=lambda: jsonable_encoder(solution)))
        responses.append(missing)
        monkeypatch.setattr(plan.requests, "get", Mock(side_effect=responses))

        page = to_xml(plan.Plan("localhost", 8503))
        assert "No plan available." in page
        assert "automatic optimization" in page and "energy management run" in page

    def test_the_plan_page_does_not_print_its_request(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The page logs with the logger, not on standard output."""

        def unreachable(*args: Any, **kwargs: Any) -> None:
            raise requests.exceptions.ConnectionError("EOS not reachable")

        monkeypatch.setattr(eosstatus, "eos_config", None)
        monkeypatch.setattr(plan.requests, "get", unreachable)

        page = to_xml(plan.Plan("localhost", 8503, {"dark": "true"}))

        # An answer with an error status would not be shown by htmx.
        assert "Can not retrieve configuration" in page
        assert "EOS not reachable" in page

        assert capsys.readouterr().out == ""


class TestMissingPlan:
    """The hints of the Plan page while EOS answers 404 for the solution."""

    REPORT_ID = "4f2b2f5e-6d0e-4c0e-9c38-0f7c3a5d1b11"
    GENERAL = "No plan available."
    WAITING = "normal shortly after a start"
    OVERDUE = "look for the reason in the EOS log"
    FAILED = "an energy management run failed"
    LATER_FAILURES = "look in the EOS log for later failures"

    @pytest.fixture
    def eos(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        """Answers of EOS by path: bytes, an object to send as JSON, or an exception to raise."""
        answers: dict[str, Any] = {
            "config": {
                "ems": {"mode": "OPTIMIZATION"},
                "general": {"timezone_override": BERLIN},
            },
            "health": self.health(to_datetime().subtract(minutes=1)),
            "energy-management/reports": [],
        }

        def get(url: str, **kwargs: Any) -> requests.Response:
            answer = answers.get(url.split("/v1/")[1])
            if isinstance(answer, Exception):
                raise answer
            response = requests.Response()
            response.status_code = 404 if answer is None else 200
            response._content = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
            return response

        monkeypatch.setattr(eosstatus, "eos_config", None)
        monkeypatch.setattr(plan.requests, "get", get)
        return answers

    @staticmethod
    def health(started_at: DateTime, last_run: str | None = None) -> dict[str, Any]:
        return {
            "started_at": to_datetime(started_at, as_string=True),
            "energy-management": {"last_run_datetime": last_run},
        }

    @classmethod
    def add_report(cls, eos: dict[str, Any], timestamp: DateTime) -> None:
        """A report of a run without PV forecast, as EOS saves it."""
        report = DiagnosticReport(
            report_id=UUID(cls.REPORT_ID),
            timestamp=timestamp,
            eos="0",
            python="3",
            os="Linux",
            os_release="6",
            stage=EnergyManagementStage.OPTIMIZATION,
            error="ForecastCoverageError",
            events=(),
            config={},
            # EOS does not know the source file if it runs below a symbolic link.
            traceback=[
                DiagnosticTraceback(
                    error="ForecastCoverageError",
                    frames=[DiagnosticFrame(file=None, line=1, function="run")],
                )
            ],
            forecast_coverage=ForecastCoverage(
                control=ForecastCoverageWindow(96, pv=0, load=96, import_price=95, feed_in_tariff=96),
                tail=ForecastCoverageWindow(0, 0, 0, 0, 0),
            ),
        )
        content = report.model_dump_json(exclude_none=True)
        summary = json.loads(content)
        eos["energy-management/reports"] = [{k: summary[k] for k in ("report_id", "timestamp")}]
        eos[f"energy-management/reports/{cls.REPORT_ID}"] = content.encode()

    @pytest.mark.parametrize(
        "mode, title",
        [
            ("DISABLED", "Automatic planning is off"),
            ("PREDICTION", "EOS only updates the predictions"),
        ],
    )
    def test_mode_without_plans_links_to_the_setting(
        self, eos: dict[str, Any], mode: str, title: str
    ) -> None:
        eos["config"]["ems"]["mode"] = mode

        page = to_xml(plan.Plan("localhost", 8503))

        assert title in page
        assert 'href="/eosdash/configuration?search=ems.mode"' in page

    @pytest.mark.parametrize(
        "minutes_since_start, startup_delay, expected",
        [(9, 5, WAITING), (11, 5, OVERDUE), (11, 120, WAITING)],
    )
    def test_no_finished_run(
        self, eos: dict[str, Any], minutes_since_start: int, startup_delay: int, expected: str
    ) -> None:
        """A report from before the start of EOS does not count as a failure since then."""
        started_at = to_datetime().subtract(minutes=minutes_since_start)
        eos["config"]["ems"]["startup_delay"] = startup_delay
        eos["health"] = self.health(started_at)
        self.add_report(eos, started_at.subtract(seconds=1))

        page = to_xml(plan.Plan("localhost", 8503))

        assert expected in page
        assert self.FAILED not in page

    @pytest.mark.parametrize("readable", [True, False])
    def test_failed_run(self, eos: dict[str, Any], readable: bool) -> None:
        eos["health"] = self.health(to_datetime("2026-06-30T22:00:00Z"))
        self.add_report(eos, to_datetime("2026-06-30T22:30:00Z"))
        if not readable:
            eos[f"energy-management/reports/{self.REPORT_ID}"] = b"{"

        page = to_xml(plan.Plan("localhost", 8503))

        assert self.FAILED in page
        assert "failure was at 01.07.2026 00:30" in page
        assert f'href="/eosdash/admin/reports/{self.REPORT_ID}"' in page
        assert ("forecasts in this run: PV power, Grid purchase price." in page) == readable

    @pytest.mark.parametrize("minutes_since_start, overdue", [(5, False), (60, True)])
    def test_report_does_not_hide_the_log_for_long(
        self, eos: dict[str, Any], minutes_since_start: int, overdue: bool
    ) -> None:
        """A later failure can come without a report, so the one of the first run stays the latest."""
        started_at = to_datetime().subtract(minutes=minutes_since_start)
        eos["health"] = self.health(started_at)
        self.add_report(eos, started_at.add(seconds=10))

        page = to_xml(plan.Plan("localhost", 8503))

        assert "forecasts in this run: PV power, Grid purchase price." in page
        assert f'href="/eosdash/admin/reports/{self.REPORT_ID}"' in page
        assert (self.LATER_FAILURES in page) == overdue

    @pytest.mark.parametrize(
        "path, answer",
        [
            ("health", requests.ConnectionError("EOS not reachable")),
            ("health", b"Bad Gateway"),
            ("health", {"status": "alive"}),
            ("health", {"started_at": None, "energy-management": {"last_run_datetime": None}}),
            ("health", {"started_at": "P1D", "energy-management": {"last_run_datetime": None}}),
            ("health", health(to_datetime("2026-07-01"), last_run="2026-07-01")),
            ("energy-management/reports", None),
            ("energy-management/reports", [{"report_id": "1"}]),
        ],
    )
    def test_unknown_reason_gives_the_general_hint(
        self, eos: dict[str, Any], path: str, answer: Any
    ) -> None:
        eos[path] = answer

        page = to_xml(plan.Plan("localhost", 8503))

        assert self.GENERAL in page
        assert "energy management run has succeeded" in page


class TestPlanSchedule:
    def test_schedule_shows_changes_per_device(self, plots: list[Any], config: SettingsEOS) -> None:
        start = to_datetime("2099-01-01T08:00:00Z", in_timezone="UTC")
        schedule = make_plan(
            (start.add(hours=2), "NON_EXPORT"),
            (to_datetime("2000-01-01", in_timezone="UTC"), "NON_EXPORT"),
            (start, "NON_EXPORT"),
            (start.add(hours=1), "IDLE"),
        )
        for index, instruction in enumerate(schedule.instructions):
            assert isinstance(instruction, FRBCInstruction)
            instruction.peak_shaving_threshold_w = 1000 + index
        for hour, factor in enumerate((0.5, 0.75, 1.0)):
            schedule.instructions.append(
                FRBCInstruction(
                    id=f"car@{hour}",
                    execution_time=start.add(hours=hour),
                    actuator_id="car",
                    operation_mode_id="GRID_SUPPORT_IMPORT",
                    operation_mode_factor=factor,
                )
            )
        plan.plan_settings().alias[plan.mode_key("IDLE")] = "Wait"
        plan.plan_settings().device_alias.update(battery1="Storage", car="Storage")

        summary = to_xml(plan.PlanSchedule(schedule, config))

        # The timeline names two devices with the same alias in the same way.
        assert summary.count(">Storage<") == 2 and summary.count(">Storage (car)<") == 3
        assert summary.index("Wait") < summary.index("Hold, charge from PV only")
        assert summary.index("Charge 50%") < summary.index("Charge 75%") < summary.index(">Charge<")

    def test_schedule_tells_the_repeated_hour_apart(self, config: SettingsEOS) -> None:
        start = to_datetime("2099-10-25T02:00:00+02:00", in_timezone=BERLIN)
        schedule = make_plan((start, "FORCED_CHARGE"), (start.add(hours=1), "IDLE"))

        summary = to_xml(plan.PlanSchedule(schedule, config))

        assert "25.10. 02:00 +02:00" in summary and "25.10. 02:00 +01:00" in summary
