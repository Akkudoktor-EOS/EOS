"""Tests for the charts of the EOSdash plan page."""

import json
from typing import Any

import pandas as pd
import pytest
import requests
from bokeh.models import CustomJSTickFormatter, DatetimeTickFormatter
from fastapi.encoders import jsonable_encoder
from fasthtml.common import to_xml

from akkudoktoreos.config.config import SettingsEOS
from akkudoktoreos.core.emplan import EnergyManagementPlan, FRBCInstruction
from akkudoktoreos.core.pydantic import PydanticDateTimeDataFrame
from akkudoktoreos.optimization.optimization import OptimizationSolution
from akkudoktoreos.server.dash import eosstatus, plan
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime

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

    def test_the_discharge_permission_of_a_battery_is_shown_as_a_factor(
        self, plots: list[Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``<id>_discharge_allowed`` (1.0 / 0.0) is plotted on the factor axis, in percent."""
        config = SettingsEOS.model_validate(
            {
                "general": {"latitude": 52.5, "longitude": 13.4},
                "eosdash": {
                    "plan": {
                        "visible": {"grid_energy_wh": True, "battery1_discharge_allowed": True}
                    }
                },
            }
        )
        monkeypatch.setattr(eosstatus, "eos_config", config)
        start = to_datetime("2026-10-20T01:00:00+02:00", in_timezone=BERLIN)
        solution = make_solution(
            start, {"grid_energy_wh": [1.0, 2.0, 3.0], "battery1_discharge_allowed": [1.0, 0.0, 1.0]}
        )

        plan.SolutionCard(solution, config, None)

        plotted = [
            renderer
            for renderer in plots[0].renderers
            if getattr(renderer.glyph, "y", None) == "battery1_discharge_allowed"
        ]
        assert len(plotted) == 1
        assert plotted[0].y_range_name == "factor"
        data = plots[0].renderers[0].data_source.data
        assert list(data["battery1_discharge_allowed"]) == pytest.approx([100.0, 0.0, 100.0])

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


def test_the_plan_page_does_not_print_its_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The page logs with the logger, not on standard output."""

    def unreachable(*args: Any, **kwargs: Any) -> None:
        raise requests.exceptions.ConnectionError("EOS not reachable")

    monkeypatch.setattr(eosstatus, "eos_config", None)
    monkeypatch.setattr(plan.requests, "get", unreachable)

    with pytest.raises(requests.exceptions.ConnectionError):
        plan.Plan("localhost", 8503, {"dark": "true"})

    assert capsys.readouterr().out == ""
