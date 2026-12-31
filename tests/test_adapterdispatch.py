"""Tests for the values the adapters hand over at control dispatch."""

import json
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from akkudoktoreos.adapter.dispatch import (
    active_instruction_states,
    active_solution_values,
    clean_value,
)
from akkudoktoreos.core.emplan import DDBCInstruction, FRBCInstruction
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.core.pydantic import PydanticDateTimeDataFrame
from akkudoktoreos.utils.datetimeutil import to_datetime


def _ems(valid_until=None):
    index = pd.date_range(
        pd.Timestamp.now(tz="Europe/Berlin").floor("h") - pd.Timedelta(hours=1),
        periods=3,
        freq="h",
    )
    df = pd.DataFrame({"costs_amt": [1.0, 2.0, 3.0]}, index=index)
    ems = MagicMock()
    # the real solution model, as the energy management stores it
    ems.optimization_solution.return_value.solution = PydanticDateTimeDataFrame.from_dataframe(df)
    ems.optimization_solution.return_value.valid_until = valid_until
    return ems


class TestActiveSolutionValues:
    def test_row_of_the_current_interval(self):
        values = active_solution_values(_ems())
        assert values["costs_amt"] == 2.0
        assert set(values) == {"costs_amt", "date_time"}  # the model adds the interval start

    def test_values_are_json_values(self):
        """Home Assistant and MQTT get them as JSON, which has no NaN and no time stamp."""
        ems = _ems()
        frame = ems.optimization_solution.return_value.solution.to_dataframe()
        frame["costs_amt"] = np.nan
        ems.optimization_solution.return_value.solution = MagicMock()
        ems.optimization_solution.return_value.solution.to_dataframe.return_value = frame
        values = active_solution_values(ems)
        assert values["costs_amt"] is None
        json.dumps(values, allow_nan=False)
        assert to_datetime(values["date_time"], in_timezone="UTC").minute == 0

    def test_no_values_between_two_runs(self):
        """They contain the operation modes of the home appliances, which only a run changes."""
        ems = _ems()
        ems.stage.return_value = EnergyManagementStage.INSTRUCTION_DISPATCH
        assert active_solution_values(ems) == {}

    def test_outdated_solution(self):
        assert active_solution_values(_ems(valid_until=to_datetime().subtract(minutes=1))) == {}

    def test_no_solution(self):
        ems = MagicMock()
        ems.optimization_solution.return_value = None
        assert active_solution_values(ems) == {}


class TestCleanValue:
    @pytest.mark.parametrize(
        "value, expected",
        [
            (np.float64(1.5), 1.5),
            (np.float64("nan"), None),
            (float("inf"), None),
            (pd.NaT, None),
            (pd.Timestamp("2026-12-11T10:00:00+01:00"), "2026-12-11T10:00:00+01:00"),
            ("idle", "idle"),
            (None, None),
        ],
    )
    def test_clean_value(self, value, expected):
        assert clean_value(value) == expected


class TestActiveInstructionStates:
    def test_modes_and_attributes(self):
        ems = MagicMock()
        ems.plan.return_value.get_active_instructions.return_value = [
            DDBCInstruction(
                id="battery1@x",
                operation_mode_id="SELF_CONSUMPTION",
                operation_mode_factor=0.5,
                actuator_id="a",
                execution_time=to_datetime(),
            ),
            FRBCInstruction(
                id="ev11",
                operation_mode_id="IDLE",
                operation_mode_factor=0.0,
                actuator_id="a",
                execution_time=to_datetime(),
                peak_shaving_threshold_w=4000.0,
            ),
        ]
        assert active_instruction_states(ems) == {
            "battery1": ("self_consumption", {"operation_mode_factor": 0.5}),
            "ev11": (
                "idle",
                {"operation_mode_factor": 0.0, "peak_shaving_threshold_w": 4000.0},
            ),
        }
        # Between two runs a home appliance (DDBC) gets nothing: it may still be running.
        ems.stage.return_value = EnergyManagementStage.INSTRUCTION_DISPATCH
        assert set(active_instruction_states(ems)) == {"ev11"}

    def test_no_plan(self):
        ems = MagicMock()
        ems.plan.return_value = None
        assert active_instruction_states(ems) == {}
