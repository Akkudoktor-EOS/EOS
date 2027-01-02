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
    plan_status,
)
from akkudoktoreos.core.emplan import (
    DDBCInstruction,
    EnergyManagementPlan,
    FRBCInstruction,
)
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


class TestPlanStatus:
    @pytest.mark.parametrize(
        ("start_offset", "end_offset", "generated_offset", "expected"),
        [
            (-1, 1, -2, "active"),
            (1, 2, -1, "pending"),
            (-2, 0, -3, "expired"),
            (-1, None, -2, "unbounded"),
            (-1, 1, 1, "invalid"),
        ],
    )
    def test_plan_bounds_and_dispatch_time(
        self, start_offset, end_offset, generated_offset, expected
    ):
        now = to_datetime("2026-01-01T10:00:00Z", in_timezone="UTC")
        instruction = FRBCInstruction(
            id="battery1@x",
            actuator_id="a",
            execution_time=now.subtract(minutes=1),
            operation_mode_id="IDLE",
            operation_mode_factor=0,
        )
        plan = EnergyManagementPlan(
            id="plan1",
            generated_at=now.add(minutes=generated_offset),
            valid_from=now.add(minutes=start_offset),
            valid_until=now.add(minutes=end_offset) if end_offset is not None else None,
            instructions=[instruction],
        )
        state, attrs = plan_status(plan, now, {"battery1"})
        assert state == expected
        assert attrs["plan_id"] == "plan1"
        assert to_datetime(attrs["last_dispatch_at"], in_timezone="UTC") == now
        assert (attrs["valid_until"] is None) == (end_offset is None)
        if expected != "active":
            assert attrs["instructions"] == {}

    def test_no_plan_and_empty_plan_are_distinct(self):
        now = to_datetime("2026-01-01T10:00:00Z", in_timezone="UTC")
        assert plan_status(None, now, set())[0] == "no_plan"
        empty = EnergyManagementPlan(id="plan1", generated_at=now, instructions=[])
        assert plan_status(empty, now, set())[0] == "empty"

    def test_plan_expiry_respects_subsecond_boundary(self):
        now = to_datetime("2026-01-01T10:00:00.500000Z", in_timezone="UTC")
        instruction = FRBCInstruction(
            id="battery1@start", actuator_id="a", execution_time=now.subtract(minutes=1),
            operation_mode_id="IDLE", operation_mode_factor=0.0,
        )
        plan = EnergyManagementPlan(
            id="plan1", generated_at=now.subtract(minutes=1),
            valid_until=now.add(microseconds=100000), instructions=[instruction],
        )
        assert plan_status(plan, now, {"battery1"})[0] == "active"
        assert plan_status(plan, now.add(microseconds=100000), {"battery1"})[0] == "expired"

    def test_snapshot_contains_only_selected_instructions_bounded_by_next_instruction(self):
        now = to_datetime("2026-01-01T10:00:00Z", in_timezone="UTC")

        def instruction(resource, offset, mode):
            return FRBCInstruction(
                id=f"{resource}@{offset}",
                actuator_id="a",
                execution_time=now.add(minutes=offset),
                operation_mode_id=mode,
                operation_mode_factor=0.5,
            )

        plan = EnergyManagementPlan(
            id="plan1",
            generated_at=now.subtract(minutes=10),
            valid_from=now.subtract(minutes=5),
            valid_until=now.add(hours=1),
            instructions=[
                instruction("battery1", -5, "CHARGE"),
                instruction("battery1", 10, "IDLE"),
                instruction("battery1", 20, "CHARGE"),
                instruction("battery1", 90, "IDLE"),  # after the end of the plan
                instruction("other", -5, "IDLE"),
                instruction("other", 5, "CHARGE"),
            ],
        )
        state, attrs = plan_status(plan, now, {"battery1"})
        assert state == "active"
        assert attrs["selected_resources"] == ["battery1"]
        assert to_datetime(attrs["next_instruction_at"], in_timezone="UTC") == now.add(minutes=10)
        assert list(attrs["instructions"]) == ["battery1"]
        published = attrs["instructions"]["battery1"]
        assert published["mode"] == "charge"
        assert published["operation_mode_factor"] == 0.5
        assert to_datetime(published["valid_until"], in_timezone="UTC") == now.add(minutes=10)
        # The first start is also known before the plan begins, the last one has no successor.
        state, attrs = plan_status(plan, now.subtract(minutes=7), {"battery1"})
        assert (state, attrs["instructions"]) == ("pending", {})
        assert to_datetime(attrs["next_instruction_at"]) == now.subtract(minutes=5)
        assert plan_status(plan, now.add(minutes=30), {"battery1"})[1]["next_instruction_at"] is None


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

    def test_no_plan(self):
        ems = MagicMock()
        ems.plan.return_value = None
        assert active_instruction_states(ems) == {}
