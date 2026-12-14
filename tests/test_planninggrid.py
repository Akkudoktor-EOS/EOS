"""The slot grid of a planning: start, daylight saving changes and the shortened first slot.

The grid counts elapsed time from the start of the run, also in the repeated hour in autumn.
Within a slot only the rest of slot 0 is planned: load, charge energy and vehicle charging of
slot 0 shrink to it, all other slots are complete.
"""

from dataclasses import replace
from datetime import datetime
from typing import Any, Callable
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    INVERTER,
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
from akkudoktoreos.adapter.nodered import NodeREDAdapter
from akkudoktoreos.config.config import ConfigEOS, SettingsEOS
from akkudoktoreos.core.emplan import (
    DDBCInstruction,
    EnergyManagementPlan,
    FRBCInstruction,
)
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.devices.devicesabc import BatteryOperationMode
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.optimization.kernel import Plan, PlanningProblem, simulate
from akkudoktoreos.optimization.planner import run_planning
from akkudoktoreos.optimization.request.task import PlanningTask
from akkudoktoreos.optimization.search import check_plan
from akkudoktoreos.optimization.solution import (
    appliance_starts_from_periods,
    energy_management_plan_of,
    plan_from_instructions,
)
from akkudoktoreos.optimization.solutionmodel import Ohmrakel42Solution
from akkudoktoreos.utils.datetimeutil import to_datetime

BERLIN = "Europe/Berlin"


def house(capacity_wh: int = 10000, power_w: int = 2000, **battery: Any) -> dict[str, Any]:
    """Return the devices of a house with one battery."""
    adjustment = {"nominal_capacity_wh": capacity_wh, "max_charge_power_w": power_w}
    return {
        "batteries": {"bat1": {"profile_adjustment": adjustment, **battery}},
        "inverters": {"inv1": INVERTER},
    }


def flat_forecasts(slots: int, load_wh: float, price_per_wh: float) -> dict[str, list[float]]:
    """Return constant forecasts without PV and without feed-in revenue."""
    return {
        "pv_forecast_wh": [0.0] * slots,
        "total_load": [load_wh] * slots,
        "electricity_price_per_wh": [price_per_wh] * slots,
        "feed_in_tariff_per_wh": [0.0] * slots,
    }


class TestDaylightSaving:
    """Start, end and spacing of the grid on the days the clocks change."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("timestamp", "first"),
        [
            # 2 h 15 min after midnight, as the hour from 02:00 to 03:00 is missing.
            ("2026-03-29T03:15:00+02:00", 9),
            ("2026-10-25T02:30:00+02:00", 10),
            # The second 02:30, one hour after the first.
            ("2026-10-25T02:30:00+01:00", 14),
        ],
    )
    async def test_the_grid_counts_elapsed_time(
        self, config_eos: ConfigEOS, fake_measurement: Any, timestamp: str, first: int
    ) -> None:
        start = to_datetime(timestamp).in_timezone(BERLIN)
        forecasts = flat_forecasts(first + 4, 25.0, 0.0003)
        # Mark the first planned slot: the forecasts count from midnight.
        forecasts["total_load"][first] = 30.0

        async def resolve() -> PlanningTask:
            return await resolve_task(
                config_eos,
                house(1000, 1000),
                {"bat1": 50},
                interval=900,
                horizon=1,
                forecasts=forecasts,
                start=timestamp,
            )

        task = await resolve()
        outcome = run_planning(task)
        assert task.grid.first == first
        assert task.grid.start.timestamp() == start.timestamp()
        assert task.grid.start.utcoffset() == start.utcoffset()
        assert outcome.solution.interval_seconds == 900
        assert outcome.solution.first_slot_fraction == 1.0

        solution = outcome.optimization_solution
        assert solution.valid_from == start
        assert solution.valid_until == start.add(hours=1)
        frame = solution.prediction.to_dataframe()
        np.testing.assert_allclose(frame["loadforecast_energy_wh"], [30.0, 25.0, 25.0, 25.0])
        np.testing.assert_allclose(frame["elec_price_amt_kwh"], [0.3] * 4)
        assert [stamp.timestamp() for stamp in frame.index] == [
            start.timestamp() + 900 * slot for slot in range(4)
        ]
        assert len(solution.solution.to_dataframe()) == 4
        assert "bat1_soc_factor" in solution.solution.to_dataframe().columns

        plan = outcome.energy_management_plan
        assert plan.valid_from == start and plan.valid_until == solution.valid_until
        assert plan.instructions
        assert all(
            start.timestamp() <= instruction.execution_time.timestamp() < start.timestamp() + 3600
            for instruction in plan.instructions
        )

        # A repeated run gives the same plan; later changes of the input do not reach the task.
        assert run_planning(await resolve()).solution.controls == outcome.solution.controls
        forecasts["total_load"][first + 1] = 999.0
        np.testing.assert_allclose(task.problem.load_wh, [30.0, 25.0, 25.0, 25.0])

    @pytest.mark.parametrize("host_timezone", ["UTC", BERLIN])
    @pytest.mark.parametrize("offset", ["+02:00", "+01:00"])
    @pytest.mark.parametrize("as_string", [False, True])
    def test_both_occurrences_of_the_repeated_hour_survive_saving(
        self,
        config_eos: ConfigEOS,
        set_other_timezone: Callable[[str], str],
        host_timezone: str,
        offset: str,
        as_string: bool,
    ) -> None:
        set_other_timezone(host_timezone)
        moment = to_datetime(f"2026-10-25T02:30:00{offset}", in_timezone=BERLIN)
        supplied = moment.to_iso8601_string() if as_string else moment
        solution = Ohmrakel42Solution.model_validate(
            {
                "id": "test",
                "generated_at": supplied,
                "start_datetime": supplied,
                "observation_datetime": supplied,
                "interval_seconds": 900,
                "first_slot_fraction": 1.0,
            }
        )
        restored = Ohmrakel42Solution.model_validate_json(solution.model_dump_json())
        for value in (solution.start_datetime, restored.start_datetime):
            assert value.timestamp() == moment.timestamp()
            assert value.utcoffset() == moment.utcoffset()


class TestFirstSlot:
    """A run within slot 0 plans the rest of it only."""

    @pytest.mark.asyncio
    async def test_short_appliance_start_uses_the_time_of_observation(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        devices = {
            **house(),
            "home_appliances": {
                "washer": {"load_profile_power_w": [600.0], "load_profile_interval_seconds": 300}
            },
        }
        task = await resolve_task(
            config_eos,
            devices,
            {"bat1": 50},
            interval=900,
            horizon=1,
            forecasts=flat_forecasts(4, 0.0, 0.0003),
            start="2026-09-16T00:05:00+02:00",
        )
        assert 0 in task.space.appliances[0].allowed_starts[0]
        plan = Plan.idle(task.problem)
        plan.appliance_starts[0, 0] = 0
        instructions = energy_management_plan_of(task, plan)
        start = task.grid.observation
        assert "washer" not in {
            i.resource_id for i in instructions.get_active_instructions(start.subtract(seconds=1))
        }
        active = {i.resource_id: i for i in instructions.get_active_instructions(start)}
        assert isinstance(active["washer"], DDBCInstruction)
        assert active["washer"].execution_time == start
        assert active["washer"].operation_mode_id == "RUN"
        finished = {
            i.resource_id: i for i in instructions.get_active_instructions(start.add(minutes=5))
        }
        assert isinstance(finished["washer"], DDBCInstruction)
        assert finished["washer"].operation_mode_id == "OFF"
        restored = plan_from_instructions(task, instructions)
        np.testing.assert_array_equal(restored.appliance_starts, plan.appliance_starts)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("starts", "expected"),
        [
            ([0], [("RUN", "10:45"), ("OFF", "11:45")]),
            ([0, 2], [("RUN", "10:45"), ("OFF", "11:45"), ("RUN", "12:00"), ("OFF", "13:00")]),
            # Cycles that follow each other without a break are one period.
            ([1, 2], [("OFF", "10:00"), ("RUN", "11:00"), ("OFF", "13:00")]),
        ],
    )
    async def test_the_instructions_of_an_appliance_follow_its_actual_run_time(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        starts: list[int],
        expected: list[tuple[str, str]],
    ) -> None:
        """A run from 10:45 on lasts its full hour, not only to the end of the slot."""
        washer = {"consumption_wh": 1000, "duration_h": 1, "num_cycles": len(starts)}
        task = await resolve_task(
            config_eos,
            {**house(), "home_appliances": {"washer": washer}},
            {"bat1": 50},
            horizon=6,
            forecasts=flat_forecasts(24, 400.0, 0.0003),
            start="2026-09-16T10:45:00+02:00",
        )
        plan = Plan.idle(task.problem)
        plan.appliance_starts[0] = starts
        assert check_plan(task.problem, plan, task.space) == []
        instructions = energy_management_plan_of(task, plan)
        own = [i for i in instructions.instructions if isinstance(i, DDBCInstruction)]
        assert [
            (i.operation_mode_id, i.execution_time.in_timezone(BERLIN).format("HH:mm")) for i in own
        ] == expected
        restored = plan_from_instructions(task, instructions)
        np.testing.assert_array_equal(restored.appliance_starts, plan.appliance_starts)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("horizon", "starts"), [(1, [0]), (2, [0, 1])])
    async def test_a_run_within_the_start_grace_may_end_after_the_horizon(
        self, config_eos: ConfigEOS, fake_measurement: Any, horizon: int, starts: list[int]
    ) -> None:
        """A start at 10:00:30 counts as one at 10:00, so the hour fits; the OFF is left out."""
        washer = {"consumption_wh": 1000, "duration_h": 1, "num_cycles": len(starts)}
        task = await resolve_task(
            config_eos,
            {**house(), "home_appliances": {"washer": washer}},
            {"bat1": 50},
            horizon=horizon,
            forecasts=flat_forecasts(24, 400.0, 0.0003),
            start="2026-09-16T10:00:30+02:00",
        )
        plan = Plan.idle(task.problem)
        plan.appliance_starts[0] = starts
        assert check_plan(task.problem, plan, task.space) == []
        instructions = energy_management_plan_of(task, plan)
        restored = plan_from_instructions(task, instructions)
        np.testing.assert_array_equal(restored.appliance_starts, plan.appliance_starts)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("run_minutes", "stop_minutes"),
        [
            (5, 15),  # 5 minutes are over, but the next cycle only starts with the next slot
            (20, 45),
            (20, 10),
        ],
    )
    async def test_a_run_that_is_no_whole_number_of_cycles_is_an_error(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        run_minutes: int,
        stop_minutes: int,
    ) -> None:
        washer = {
            "load_profile_power_w": [600.0] * (run_minutes // 5),
            "load_profile_interval_seconds": 300,
        }
        task = await resolve_task(
            config_eos,
            {**house(), "home_appliances": {"washer": washer}},
            {"bat1": 50},
            interval=900,
            horizon=2,
            forecasts=flat_forecasts(48, 0.0, 0.0003),
            start="2026-09-16T10:00:00+02:00",
        )
        begin = task.grid.start.timestamp()
        assert appliance_starts_from_periods(task, 0, [(begin, begin + run_minutes * 60)]) == [0]
        with pytest.raises(ValueError, match="washer is no whole number of runs"):
            appliance_starts_from_periods(task, 0, [(begin, begin + stop_minutes * 60)])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("run_minutes", [61, 120])
    async def test_a_run_that_does_not_fit_the_horizon_is_an_error(
        self, config_eos: ConfigEOS, fake_measurement: Any, run_minutes: int
    ) -> None:
        """Only a late start in slot 0 may be cut at the end of the horizon."""
        washer = {
            "load_profile_power_w": [600.0] * run_minutes,
            "load_profile_interval_seconds": 60,
        }
        task = await resolve_task(
            config_eos,
            {**house(), "home_appliances": {"washer": washer}},
            {"bat1": 50},
            horizon=3,
            forecasts=flat_forecasts(24, 400.0, 0.0003),
            start="2026-09-16T10:00:30+02:00",
        )
        last = task.grid.slot_start(2).timestamp()
        with pytest.raises(ValueError, match="washer is no whole number of runs"):
            appliance_starts_from_periods(task, 0, [(last, last + 3600)])

    @pytest.mark.asyncio
    async def test_cycles_do_not_overlap_after_an_immediate_start(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The first two hours are the cheapest, but a run from 10:45 on blocks the second."""
        forecasts = flat_forecasts(24, 400.0, 0.0003)
        forecasts["electricity_price_per_wh"][10:12] = [0.0001, 0.0001]
        washer = {"consumption_wh": 1000, "duration_h": 1, "num_cycles": 2}
        task = await resolve_task(
            config_eos,
            {**house(), "home_appliances": {"washer": washer}},
            {"bat1": 0},
            horizon=6,
            forecasts=forecasts,
            start="2026-09-16T10:45:00+02:00",
        )
        overlapping = Plan.idle(task.problem)
        overlapping.appliance_starts[0] = [0, 1]
        assert check_plan(task.problem, overlapping, task.space)
        starts = run_planning(task).solution.controls["washer_starts"]
        assert starts[0] != 0 or starts[1] >= 2

    @staticmethod
    async def charged_in_slot_0(
        config_eos: ConfigEOS, start: str, soc: int
    ) -> tuple[PlanningTask, Plan]:
        """Return a task of two hourly slots and a plan that charges with full power in slot 0.

        10 kWh battery with 2000 W, no losses, 400 Wh base load per hour, no PV.
        """
        task = await resolve_task(
            config_eos,
            house(),
            {"bat1": soc},
            horizon=2,
            forecasts=flat_forecasts(12, 400.0, 0.0001),
            start=start,
        )
        battery = StorageParams(
            capacity_wh=10000.0,
            initial_soc_pct=soc,
            charging_efficiency=1.0,
            discharging_efficiency=1.0,
            max_charge_power_w=2000.0,
        )
        inverter = InverterParams(max_power_w=5000.0)
        problem = replace(task.problem, batteries=(battery,), inverters=(inverter,))
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[:] = 0.0
        plan.battery_grid_charge[0, 0] = 1.0
        return replace(task, problem=problem), plan

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("start", "fraction", "imported", "soc"),
        [
            # 15 minutes are left: 100 Wh load and 500 Wh charge energy, 5 % of the capacity.
            ("2026-09-16T10:45:00+02:00", 0.25, 600.0, 25.0),
            # A complete slot: 400 Wh load and 2000 Wh charge energy, 20 % of the capacity.
            ("2026-09-16T10:00:00+02:00", 1.0, 2400.0, 40.0),
        ],
    )
    async def test_load_and_charge_energy_shrink_to_the_time_left(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        start: str,
        fraction: float,
        imported: float,
        soc: float,
    ) -> None:
        task, plan = await self.charged_in_slot_0(config_eos, start, 20)
        assert task.grid.start == to_datetime("2026-09-16T10:00:00+02:00")
        assert task.grid.first_slot_fraction == pytest.approx(fraction)
        assert task.problem.first_slot_fraction == pytest.approx(fraction)
        result = simulate(task.problem, plan)
        # Slot 1 is complete in both cases and only has its load.
        assert result.grid_import_wh == pytest.approx([imported, 400.0])
        assert result.load_wh == pytest.approx([imported, 400.0])
        assert result.soc_pct[0] == pytest.approx([20.0, soc])

    @pytest.mark.asyncio
    async def test_the_charge_factor_follows_the_energy_of_the_time_left(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """At 90 % 1000 Wh fit, half of a full hour, but 15 minutes only charge 500 Wh."""
        task, plan = await self.charged_in_slot_0(config_eos, "2026-09-16T10:45:00+02:00", 90)
        assert simulate(task.problem, plan).soc_pct[0] == pytest.approx([90.0, 95.0])
        first = energy_management_plan_of(task, plan).instructions[0]
        assert isinstance(first, FRBCInstruction)
        assert first.resource_id == "bat1"
        assert first.operation_mode_id == BatteryOperationMode.FORCED_CHARGE
        assert first.operation_mode_factor == pytest.approx(1.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [5, 20])
async def test_appliance_runs_end_inside_slots_with_the_full_profile_energy(
    config_eos: ConfigEOS, fake_measurement: Any, minutes: int
) -> None:
    start = to_datetime("2026-09-16T00:00:00+02:00", in_timezone=BERLIN)
    devices = {
        **house(),
        "home_appliances": {
            "washer": {
                "num_cycles": 2,
                "load_profile_power_w": [600.0],
                "load_profile_interval_seconds": minutes * 60,
                "cycle_time_windows": {
                    "windows": [
                        {"start_time": "00:15", "duration": f"{minutes} minutes", "value": 0},
                        {"start_time": "00:45", "duration": f"{minutes} minutes", "value": 1},
                    ]
                },
                "deadline_policy": "STRICT",
                "deadline_datetime": start.add(minutes=45 + minutes),
            }
        },
    }
    task = await resolve_task(
        config_eos,
        devices,
        {"bat1": 50},
        interval=900,
        horizon=2,
        forecasts=flat_forecasts(8, 0.0, 0.0003),
        start=start.to_iso8601_string(),
    )
    slots = task.space.appliances[0].allowed_starts
    assert [option.tolist() for option in slots] == [[1], [3]]
    plan = Plan.idle(task.problem)
    plan.appliance_starts[0] = [1, 3]
    result = simulate(task.problem, plan)
    expected = np.zeros(8)
    for slot in (1, 3):
        expected[slot] += min(minutes, 15) * 10.0
        expected[slot + 1] += max(minutes - 15, 0) * 10.0
    np.testing.assert_allclose(result.appliance_wh, expected)
    instructions = energy_management_plan_of(task, plan)
    events = [
        ((i.execution_time - start).total_seconds() / 60, i.operation_mode_id)
        for i in instructions.get_instructions_for_resource("washer")
        if isinstance(i, DDBCInstruction)
    ]
    assert events == [
        (0, "OFF"),
        (15, "RUN"),
        (15 + minutes, "OFF"),
        (45, "RUN"),
        (45 + minutes, "OFF"),
    ]
    np.testing.assert_array_equal(
        plan_from_instructions(task, instructions).appliance_starts, [[1, 3]]
    )


@pytest.mark.asyncio
async def test_expired_plan_stops_offering_commands_to_adapters(
    config_eos: ConfigEOS, fake_measurement: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    devices = {
        **house(),
        "home_appliances": {
            "washer": {"load_profile_power_w": [600.0], "load_profile_interval_seconds": 900}
        },
    }
    task = await resolve_task(
        config_eos,
        devices,
        {"bat1": 50},
        interval=900,
        horizon=1,
        forecasts=flat_forecasts(4, 0.0, 0.0003),
        start="2026-09-16T00:00:00+02:00",
    )
    plan = Plan.idle(task.problem)
    plan.appliance_starts[0, 0] = task.problem.slots - 1
    plan.battery_discharge_limit[0, -1] = 0
    plan.battery_grid_charge[0, -1] = 1
    encoded = energy_management_plan_of(task, plan).model_dump_json()
    restored = EnergyManagementPlan.model_validate_json(encoded)
    end = task.grid.slot_start(task.problem.slots)
    assert restored.valid_until == end
    assert {
        i.operation_mode_id
        for i in restored.get_active_instructions(end.subtract(seconds=1))
        if isinstance(i, (FRBCInstruction, DDBCInstruction))
    } == {"RUN", "FORCED_CHARGE"}
    assert (
        restored.get_active_instructions(end)
        == restored.get_active_instructions(end.add(days=1))
        == []
    )

    ems = MagicMock()
    ems.stage.return_value = EnergyManagementStage.CONTROL_DISPATCH
    ems.plan.return_value = restored
    solution = ems.optimization_solution.return_value
    solution.valid_until = end
    solution.solution.to_dataframe.return_value = pd.DataFrame(
        {"bat1_soc_factor": [0.5]}, index=pd.DatetimeIndex([task.grid.start])
    )
    monkeypatch.setattr("akkudoktoreos.core.emplan.to_datetime", lambda: end)
    monkeypatch.setattr(pd.Timestamp, "now", lambda **kwargs: pd.Timestamp(end))

    config_eos.set_nested_value("adapter/provider", ["NodeRED"])
    node = NodeREDAdapter()
    monkeypatch.setitem(node.__dict__, "ems", ems)
    with patch("requests.post") as post:
        await node._update_data()
        assert post.call_args.kwargs["json"] == {}

    config_eos.set_nested_value("adapter/provider", ["HomeAssistant"])
    config_eos.set_nested_value(
        "adapter/homeassistant/solution_entity_ids", ["sensor.eos_bat1_soc_factor"]
    )
    config_eos.set_nested_value(
        "adapter/homeassistant/device_instruction_entity_ids",
        ["sensor.eos_bat1", "sensor.eos_washer"],
    )
    assistant = HomeAssistantAdapter()
    monkeypatch.setitem(assistant.__dict__, "ems", ems)
    with patch.object(HomeAssistantAdapter, "set_entity_state") as set_state:
        await assistant._update_data()
        set_state.assert_not_called()


class TestDeadlineSettings:
    """Deadlines of vehicles and appliances are moments, whatever the timezone of the host."""

    @pytest.mark.asyncio
    async def test_a_saved_vehicle_deadline_reaches_the_planning(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        settings = BatteriesCommonSettings.model_validate(
            {
                "device_id": "car",
                "profile_adjustment": {"nominal_capacity_wh": 10000, "max_charge_power_w": 4000},
                "min_soc_deadline_datetime": "2026-09-16T07:30:00+02:00",
                "min_soc_max_duration_h": 2.5,
                "min_soc_percentage": 50,
            }
        )
        restored = BatteriesCommonSettings.model_validate_json(settings.model_dump_json())
        assert restored.min_soc_max_duration_h == 2.5
        assert restored.min_soc_deadline_datetime == to_datetime("2026-09-16T07:30:00+02:00")
        saved = restored.model_dump(mode="json", include=set(restored.model_fields_set))
        task = await resolve_task(
            config_eos,
            {**house(), "electric_vehicles": {"car": saved}},
            {"bat1": 50, "car": 0},
            interval=900,
            horizon=4,
            start="2026-09-16T06:00:00+02:00",
        )
        vehicle = task.problem.vehicles[0]
        assert vehicle.capacity_wh == 10000
        assert vehicle.max_charge_power_w == pytest.approx(4000)
        # 1.5 h until 07:30 are six slots, the 2.5 h would be ten; the earlier one counts.
        target = task.objective.vehicle_targets[0]
        assert target is not None
        assert (target.target_soc_pct, target.deadline_slot) == (50.0, 6)

    @pytest.mark.parametrize("efficiency", [1.0, 0.9])
    def test_a_vehicle_slot_is_limited_by_the_charge_power(self, efficiency: float) -> None:
        """4000 W for 15 minutes take 1000 Wh, of which the efficiency is stored."""
        car = StorageParams(
            capacity_wh=10000.0,
            charging_efficiency=efficiency,
            max_charge_power_w=4000.0,
            is_vehicle=True,
        )
        problem = PlanningProblem(
            slot_duration_h=0.25,
            pv_wh=np.zeros(2),
            load_wh=np.zeros(2),
            import_price_per_wh=np.full(2, 3e-4),
            feed_in_tariff_per_wh=np.zeros(2),
            vehicles=(car,),
            inverters=(InverterParams(max_power_w=5000.0, battery_index=None),),
        )
        plan = Plan.idle(problem)
        plan.vehicle_charge[0, 0] = 1.0
        result = simulate(problem, plan)
        assert result.grid_import_wh == pytest.approx([1000.0, 0.0])
        assert result.charge_stored_wh[0] == pytest.approx([1000.0 * efficiency, 0.0])
        assert result.vehicle_loss_wh == pytest.approx([1000.0 * (1 - efficiency), 0.0])

    @pytest.mark.parametrize("duration", [0.0, -1.0, float("inf"), float("nan")])
    def test_invalid_durations_until_departure_are_rejected(self, duration: float) -> None:
        with pytest.raises(ValidationError, match="min_soc_max_duration_h"):
            BatteriesCommonSettings.model_validate(
                {
                    "device_id": "car",
                    "profile_adjustment": {"nominal_capacity_wh": 10000},
                    "min_soc_max_duration_h": duration,
                }
            )

    @pytest.mark.parametrize(
        "value", ["2026-09-16T07:30:00", "2026-09-16 07:30", datetime(2026, 9, 16, 7, 30)]
    )
    def test_a_moment_without_timezone_is_local_time_at_the_site(
        self, config_eos: ConfigEOS, set_other_timezone: Callable[[str], str], value: Any
    ) -> None:
        """The zone of the settings given together applies, else the one in use, never the host."""
        set_other_timezone("America/New_York")
        assert config_eos.general.timezone == BERLIN
        battery = {"profile_adjustment": {"nominal_capacity_wh": 10000}}
        car = {**battery, "min_soc_deadline_datetime": value, "charge_start_datetime": value}
        washer = {"consumption_wh": 1000, "duration_h": 1, "num_cycles": 1}
        devices = {
            "electric_vehicles": {"car": car},
            "home_appliances": {"washer": {**washer, "deadline_datetime": value}},
        }
        berlin = to_datetime("2026-09-16T07:30:00+02:00")
        tokyo = to_datetime("2026-09-16T07:30:00+09:00")

        def moments(settings: Any) -> set[Any]:
            vehicle = settings.devices.electric_vehicles["car"]
            appliance = settings.devices.home_appliances["washer"]
            return {
                vehicle.min_soc_deadline_datetime,
                vehicle.charge_start_datetime,
                appliance.deadline_datetime,
            }

        assert moments(SettingsEOS.model_validate({"devices": devices})) == {berlin}
        general = {"timezone_override": "Asia/Tokyo"}
        given = SettingsEOS.model_validate({"general": general, "devices": devices})
        assert moments(given) == {tokyo}
        config_eos.merge_settings_from_dict({"general": general, "devices": devices})
        assert moments(config_eos) == {tokyo}
        path = "devices/home_appliances/washer/earliest_start_datetime"
        config_eos.set_nested_value(path, "2026-09-16T01:00:00")
        appliance = config_eos.devices.home_appliances["washer"]
        assert appliance.earliest_start_datetime == to_datetime("2026-09-16T01:00:00+09:00")

    @pytest.mark.parametrize("host_timezone", [BERLIN, "America/New_York"])
    @pytest.mark.parametrize(
        ("model", "field", "data"),
        [
            (
                BatteriesCommonSettings,
                "min_soc_deadline_datetime",
                {"profile_adjustment": {"nominal_capacity_wh": 10000}},
            ),
            (HomeApplianceCommonSettings, "earliest_start_datetime", {}),
            (HomeApplianceCommonSettings, "deadline_datetime", {}),
        ],
    )
    def test_a_saved_moment_stays_the_same_on_another_host(
        self,
        set_other_timezone: Callable[[str], str],
        host_timezone: str,
        model: type[BatteriesCommonSettings] | type[HomeApplianceCommonSettings],
        field: str,
        data: dict[str, Any],
    ) -> None:
        set_other_timezone(host_timezone)
        moment = to_datetime("2026-09-16T09:30:00", in_timezone="Asia/Tokyo")
        settings = model.model_validate({"device_id": "device", **data, field: moment})
        assert getattr(settings, field) == moment
        saved = settings.model_dump_json()
        set_other_timezone("Asia/Singapore")
        assert getattr(model.model_validate_json(saved), field) == moment
