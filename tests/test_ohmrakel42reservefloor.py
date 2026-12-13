"""Soft battery reserve ``reserve_mode = "planning_floor"`` in OHMRAKEL42 (issue 1683).

The window reserve (``test_ohmrakel42reserve.py``) is a target: reached by each window start and
kept by a discharge floor. The planning floor is a price instead: per window occurrence the largest
shortfall of the planned state of charge below the reserve costs ``battery_reserve_value`` per
kWh, once. The plan refills the reserve where that is cheaper than the value, never at a higher
price, and keeps discharging where the import price is higher than the value.

The planning tests follow the example of the issue: a 29.4 kWh battery with 10 % minimum, a floor
of 50 % worth 0.20 EUR/kWh, a fixed tariff of 16.5 ct (00-05 h) and 26.5 ct (05-24 h) and about
15 kWh of consumption per day.
"""

from typing import Any, Optional
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from pydantic import ValidationError
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configabc import TimeWindowSequence, ValueTimeWindowSequence
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.optimization.kernel import Plan, PlanningProblem, simulate
from akkudoktoreos.optimization.objective import Objective, ObjectiveSettings
from akkudoktoreos.optimization.planner import run_planning
from akkudoktoreos.optimization.reserve import (
    PlanningFloor,
    default_reserve_time_windows,
    planning_floor,
    planning_floor_shortfall,
    relax_running_occurrence,
)
from akkudoktoreos.optimization.search import check_plan
from akkudoktoreos.optimization.search.moves import planning_floor_requirement
from akkudoktoreos.utils.datetimeutil import to_datetime

DAY = "2026-11-20"  # a Friday in winter, no daylight saving change
BERLIN = "Europe/Berlin"


def _windows(*windows: dict[str, Any]) -> TimeWindowSequence:
    return TimeWindowSequence.model_validate({"windows": list(windows)})


# ---------------------------------------------------------------------------
# Periods and shortfall (pure functions)
# ---------------------------------------------------------------------------


def test_each_window_occurrence_is_one_period_with_its_end_boundary() -> None:
    slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
    floor = planning_floor(default_reserve_time_windows(), 50.0, slot0, 48, 3600)
    assert floor is not None
    assert floor.periods == 2
    # 06:00-22:00: slot starts 6 ... 21 and the end boundary 22.
    assert [b for b, p in enumerate(floor.period) if p == 0] == list(range(6, 23))
    assert [b for b, p in enumerate(floor.period) if p == 1] == list(range(30, 47))
    assert floor.floor_percent[5] == 0.0 and floor.floor_percent[6] == 50.0
    assert len(floor.floor_percent) == len(floor.period) == 49


def test_a_daily_24_hour_window_gives_one_period_per_day() -> None:
    """Back-to-back occurrences are not merged: each day has its own minimum."""
    slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
    windows = _windows({"start_time": "05:00", "duration": "24 hours"})
    floor = planning_floor(windows, 50.0, slot0, 48, 3600)
    assert floor is not None
    # 00:00-05:00 belongs to the occurrence of the day before, then one per day.
    assert floor.period[0] == 0 and floor.period[4] == 0
    assert floor.period[5] == 1 and floor.period[28] == 1
    assert floor.period[29] == 2 and floor.period[48] == 2
    assert floor.periods == 3


def test_planning_floor_on_quarter_hours_and_window_values() -> None:
    slot0 = to_datetime(f"{DAY}T04:00:00", in_timezone=BERLIN)
    windows = ValueTimeWindowSequence.model_validate(
        {"windows": [{"start_time": "05:00", "duration": "1 hour", "value": 30}]}
    )
    floor = planning_floor(windows, None, slot0, 12, 900, low_percent=10.0, high_percent=25.0)
    assert floor is not None
    # 05:00-06:00 are slots 4 ... 7, the end boundary is 8; the value is capped at 25 %.
    assert [b for b, p in enumerate(floor.period) if p == 0] == [4, 5, 6, 7, 8]
    assert floor.floor_percent[4] == 25.0


def test_no_occurrence_in_the_run() -> None:
    slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
    windows = _windows({"start_time": "06:00", "duration": "1 hour", "date": "2027-01-01"})
    assert planning_floor(windows, 50.0, slot0, 24, 3600) is None
    assert planning_floor(default_reserve_time_windows(), None, slot0, 24, 3600) is None


def test_shortfall_is_the_largest_per_period() -> None:
    floor = PlanningFloor(
        floor_percent=(50.0, 50.0, 50.0, 0.0, 50.0, 50.0), period=(0, 0, 0, -1, 1, 1)
    )
    assert planning_floor_shortfall(floor, [45.0, 30.0, 40.0, 5.0, 60.0, 55.0]) == [20.0, 0.0]


def test_running_occurrence_is_relaxed_to_the_free_minimum() -> None:
    floor = PlanningFloor(
        floor_percent=(50.0, 50.0, 50.0, 0.0, 50.0, 50.0), period=(0, 0, 0, -1, 1, 1)
    )
    relaxed = relax_running_occurrence(floor, [57.0, 48.0, 40.0, 35.0, 30.0, 25.0])
    # The running occurrence takes the lowest free SoC (40 %); the next one keeps 50 %.
    assert relaxed.floor_percent == (40.0, 40.0, 40.0, 0.0, 50.0, 50.0)
    assert relaxed.period == floor.period
    # Free minimum above the floor: nothing changes.
    assert relax_running_occurrence(floor, [80.0] * 6) == floor
    # No occurrence running at the start: nothing changes.
    later = PlanningFloor(floor_percent=(0.0, 50.0, 50.0), period=(-1, 0, 0))
    assert relax_running_occurrence(later, [20.0, 20.0, 20.0]) is later


def test_planner_requirement_sits_where_the_plan_is_closest_to_the_floor() -> None:
    floor_wh = np.array([0.0, 500.0, 500.0, 500.0, 0.0])
    period = np.array([-1, 0, 0, 0, -1])
    required = planning_floor_requirement(floor_wh, period, np.array([600.0, 700, 520, 650]), 600)
    assert required.tolist() == [0.0, 0.0, 500.0, 0.0, 0.0]


def test_planner_requirement_counts_the_measured_shortfall_once() -> None:
    """Started below the floor: only going lower than the start costs anything."""
    floor_wh = np.array([500.0, 500.0, 500.0])
    period = np.array([0, 0, 0])
    required = planning_floor_requirement(floor_wh, period, np.array([400.0, 380.0]), 450.0)
    # 100 Wh are missing at the start already; boundary 1 is the lowest after it.
    assert required.tolist() == [0.0, 400.0, 0.0]


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def _settings(**values: Any) -> BatteriesCommonSettings:
    return BatteriesCommonSettings(device_id="battery1", **values)


def test_reserve_mode_defaults_to_window() -> None:
    assert _settings().reserve_mode == "window"
    assert _settings(reserve_mode="planning_floor").reserve_mode == "planning_floor"
    with pytest.raises(ValidationError):
        _settings(reserve_mode="floor")


# ---------------------------------------------------------------------------
# Objective
# ---------------------------------------------------------------------------


def _problem(soc_pct: float, load_w: float, slots: int = 4) -> PlanningProblem:
    """A lossless 10 kWh battery without PV."""
    battery = StorageParams(
        capacity_wh=10_000.0,
        initial_soc_pct=soc_pct,
        min_soc_pct=10.0,
        charging_efficiency=1.0,
        discharging_efficiency=1.0,
        max_charge_power_w=5_000.0,
        max_discharge_power_w=5_000.0,
    )
    return PlanningProblem(
        slot_duration_h=1.0,
        pv_wh=np.zeros(slots),
        load_wh=np.full(slots, load_w),
        import_price_per_wh=np.full(slots, 3e-4),
        feed_in_tariff_per_wh=np.full(slots, 7e-5),
        batteries=(battery,),
        inverters=(InverterParams(10_000.0, 0, max_ac_charge_power_w=5_000.0),),
    )


def _discharging(problem: PlanningProblem) -> Plan:
    """Discharging allowed in every slot (the idle plan)."""
    return Plan.idle(problem)


def test_the_penalty_counts_the_largest_shortfall_once_per_period() -> None:
    """60 % start, 1 kWh per slot: 50, 40, 30, 20 % at the slot boundaries 1 ... 4."""
    problem = _problem(60.0, 1000.0)
    plan = _discharging(problem)
    result = simulate(problem, plan)
    soc = [*result.soc_pct[0].tolist(), result.final_soc_wh[0] / 100.0]
    floor = PlanningFloor(floor_percent=(45.0,) * 5, period=(0, 0, 1, 1, 1))
    settings = ObjectiveSettings(planning_floors=(floor,), reserve_value_eur_per_kwh=0.2)
    breakdown = Objective(problem, settings).evaluate(plan, result)
    # Period 0: 45 - 50 < 0, none. Period 1: 45 - soc[4] percent points of 10 kWh at 0.2 EUR.
    shortfall_kwh = (45.0 - soc[4]) / 100.0 * 10.0
    assert breakdown.reserve_penalty_eur == pytest.approx(0.2 * shortfall_kwh)
    without = Objective(problem, ObjectiveSettings()).evaluate(plan, result)
    assert breakdown.total_eur == pytest.approx(without.total_eur + breakdown.reserve_penalty_eur)
    batch = Objective(problem, settings).evaluate_batch([plan])
    assert batch.reserve_penalty_eur[0] == pytest.approx(breakdown.reserve_penalty_eur)
    assert batch.total_eur[0] == pytest.approx(breakdown.total_eur)


def test_partial_evaluation_counts_earlier_boundaries_of_the_period() -> None:
    """A partial run from slot 2 still sees the lower SoC before it in the same period."""
    problem = _problem(60.0, 1000.0)
    plan = _discharging(problem)
    # Discharge in slot 0, charge from the grid in slot 1, hold afterwards.
    plan.battery_discharge_limit[0, 1:] = 0.0
    plan.battery_grid_charge[0, 1] = 0.4
    full = simulate(problem, plan)
    soc = [*full.soc_pct[0].tolist(), full.final_soc_wh[0] / 100.0]
    assert soc[1] < min(soc[2:])  # the lowest point lies before slot 2
    floor = PlanningFloor(floor_percent=(55.0,) * 5, period=(0, 0, 0, 0, 0))
    objective = Objective(problem, ObjectiveSettings(planning_floors=(floor,)))
    whole = objective.evaluate(plan, full).reserve_penalty_eur
    assert whole == pytest.approx((55.0 - soc[1]) / 100.0 * 10.0 * 0.2)
    partial = simulate(problem, plan, 2, full.soc_wh[:, 2])
    tail = objective.evaluate(plan, partial, full.soc_pct[:, :2]).reserve_penalty_eur
    assert tail == pytest.approx(whole)


def test_without_planning_floor_the_objective_is_unchanged() -> None:
    problem = _problem(60.0, 1000.0)
    plan = _discharging(problem)
    result = simulate(problem, plan)
    empty = Objective(problem, ObjectiveSettings(planning_floors=(None,)))
    plain = Objective(problem, ObjectiveSettings())
    assert empty.evaluate(plan, result) == plain.evaluate(plan, result)
    assert not plain.has_planning_floor and plain.planning_floor(0) is None


# ---------------------------------------------------------------------------
# Planning from the configuration: the example of the issue
# ---------------------------------------------------------------------------

CHEAP, EXPENSIVE = 0.000165, 0.000265  # EUR/Wh
LOAD_W = 625.0  # 15 kWh per day
BATTERY: dict[str, Any] = {
    "min_soc_percentage": 10,
    "charge_rates": [0.0, 0.25, 0.5, 0.75, 1.0],
    "profile_adjustment": {"nominal_capacity_wh": 29400, "max_charge_power_w": 6000},
}
INVERTER: dict[str, Any] = {
    "battery_id": "storage",
    "profile_adjustment": {"nominal_power_w": 10000},
}
# The day from 05:00 (after the cheap charge) to midnight: its lowest point is the evening.
DAY_WINDOW = {"windows": [{"start_time": "05:00", "duration": "19 hours"}]}
FLOOR: dict[str, Any] = {
    "reserve_mode": "planning_floor",
    "reserve_soc_percentage": 50,
    "reserve_soc_time_windows": DAY_WINDOW,
}


def _forecasts(pv_w: Optional[dict[int, float]] = None) -> dict[str, Any]:
    """Hourly series from local midnight of DAY (the request reads them from there)."""
    hours = 48
    return {
        "pv_forecast_wh": [(pv_w or {}).get(hour % 24, 0.0) for hour in range(hours)],
        "total_load": [LOAD_W] * hours,
        "electricity_price_per_wh": [
            CHEAP if hour % 24 < 5 else EXPENSIVE for hour in range(hours)
        ],
        "feed_in_tariff_per_wh": [0.00007] * hours,
    }


async def _plan(
    config_eos: ConfigEOS,
    soc: float,
    *,
    hour: int = 0,
    battery: Optional[dict[str, Any]] = None,
    value: Optional[float] = None,
    pv_w: Optional[dict[int, float]] = None,
) -> Any:
    extra: dict[str, Any] = {}
    if value is not None:
        extra["optimization"] = {
            "algorithm": "OHMRAKEL42",
            "genetic": {
                "horizon_hours": 24,
                "tail_horizon_hours": 0,
                "terminal_value_mode": "FIXED",
                "interval_sec": 3600,
            },
            "penalties": {"battery_reserve_value": value},
        }
    task = await resolve_task(
        config_eos,
        {
            "batteries": {"storage": {**BATTERY, **(battery or {})}},
            "inverters": {"inverter": INVERTER},
        },
        {"storage": soc},
        horizon=24,
        forecasts=_forecasts(pv_w),
        start=f"{DAY}T{hour:02d}:00:00+01:00",
        extra=extra,
    )
    return task, run_planning(task)


def _soc(outcome: Any) -> list[float]:
    result = outcome.result
    capacity = outcome.task.problem.batteries[0].capacity_wh
    return [*result.soc_pct[0].tolist(), float(result.final_soc_wh[0] / capacity * 100)]


@pytest.mark.asyncio
async def test_planning_floor_reaches_the_task_without_a_discharge_floor(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task, _ = await _plan(config_eos, 30.0, battery=FLOOR)
    assert task.objective.reserve_targets == (None,)
    (floor,) = task.objective.planning_floors
    assert floor is not None and floor.periods == 1
    assert task.problem.batteries[0].discharge_floor_pct is None
    assert task.objective.reserve_value_eur_per_kwh == pytest.approx(0.2)


@pytest.mark.asyncio
async def test_window_mode_set_explicitly_plans_exactly_as_before(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Schutztest: reserve_mode "window" is the default and changes nothing."""
    window = {"reserve_soc_percentage": 50, "reserve_soc_time_windows": DAY_WINDOW}
    task_a, default = await _plan(config_eos, 30.0, battery=window)
    task_b, explicit = await _plan(config_eos, 30.0, battery={**window, "reserve_mode": "window"})
    assert task_a.objective == task_b.objective
    assert task_b.objective.planning_floors == (None,)
    for name in ("battery_grid_charge", "battery_discharge_limit", "battery_pv_charge"):
        assert np.array_equal(getattr(default.plan, name), getattr(explicit.plan, name))
    assert default.solution.objective == explicit.solution.objective


@pytest.mark.asyncio
async def test_without_reserve_the_night_charge_only_covers_the_day(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Schutztest of the scenario: the plan runs the battery down to its minimum."""
    _, outcome = await _plan(config_eos, 30.0)
    soc = _soc(outcome)
    assert min(soc[5:]) < 20.0
    assert "reserve_penalty_eur" not in outcome.solution.objective


@pytest.mark.asyncio
async def test_night_charge_keeps_the_lowest_point_of_the_day_at_the_floor(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task, outcome = await _plan(config_eos, 30.0, battery=FLOOR)
    soc = _soc(outcome)
    plan = outcome.plan
    # About 50 %: the charge levels are steps of 1.5 kWh (5 % of the battery).
    assert min(soc[5:]) >= 50.0 - 2.5
    # Charged at 16.5 ct only; never at 26.5 ct.
    assert plan.battery_grid_charge[0, :5].sum() > 0.0
    assert plan.battery_grid_charge[0, 5:].sum() == 0.0
    # The battery covers the load all day: the floor is no hold.
    assert (plan.battery_discharge_limit[0, 5:] > 0.0).all()
    # At most the 2.5 points of the tolerance above: 0.74 kWh at 0.20 EUR.
    assert outcome.solution.objective["reserve_penalty_eur"] <= 0.15
    assert check_plan(task.problem, plan, task.space, task.search) == []


@pytest.mark.asyncio
async def test_running_occurrence_floor_is_relaxed_in_the_task(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """At 16:00 with 57 % the battery covers the load down to about 40 % by midnight."""
    task, _ = await _plan(config_eos, 57.0, hour=16, battery=FLOOR)
    (floor,) = task.objective.planning_floors
    assert floor is not None and floor.periods == 2
    # 16:00 ... 24:00 (boundaries 0 ... 8): the free minimum; from 05:00 (13) the full floor.
    running = floor.floor_percent[:9]
    assert len(set(running)) == 1 and 35.0 < running[0] < 45.0
    assert floor.floor_percent[13:] == (50.0,) * (len(floor.floor_percent) - 13)


@pytest.mark.asyncio
async def test_used_floor_is_not_held_nor_refilled_at_the_expensive_price(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """The example of the issue: a 3 kWh dryer at 15:00, the run at 16:00 starts at 57 %.

    The battery keeps covering the load below the floor (no hold, no import at 26.5 ct to
    refill) and is refilled in the next night for the next day.
    """
    task, outcome = await _plan(config_eos, 57.0, hour=16, battery=FLOOR)
    soc = _soc(outcome)
    plan = outcome.plan
    # 16:00 ... 24:00 are slots 0 ... 7, the night 00:00-05:00 slots 8 ... 12.
    assert plan.battery_grid_charge[0, :8].sum() == 0.0
    assert (plan.battery_discharge_limit[0, :8] > 0.0).all()
    assert 35.0 < soc[8] < 45.0
    assert plan.battery_grid_charge[0, 8:13].sum() > 0.0
    assert min(soc[13:]) >= 50.0 - 2.5
    frame = outcome.optimization_solution.solution.to_dataframe()
    assert frame["storage_discharge_allowed"].iloc[:8].eq(1.0).all()
    assert check_plan(task.problem, plan, task.space, task.search) == []


@pytest.mark.asyncio
async def test_kept_floor_is_held_when_going_below_costs_more(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Started at the floor at 16:00 with no load left to cover: the floor stays."""
    _, outcome = await _plan(config_eos, 50.0, hour=16, battery=FLOOR)
    # The free minimum is below 50 % here too, so the running occurrence is relaxed ...
    assert (outcome.plan.battery_discharge_limit[0, :8] > 0.0).all()
    # ... but the next occurrence is refilled to the full floor.
    assert min(_soc(outcome)[13:]) >= 50.0 - 2.5


@pytest.mark.asyncio
async def test_a_value_below_the_refill_price_does_not_refill(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """The value decides: at 0.10 EUR/kWh a night refill at 16.5 ct / 0.9 does not pay."""
    _, cheap = await _plan(config_eos, 30.0, battery=FLOOR, value=0.10)
    _, plain = await _plan(config_eos, 30.0)
    assert min(_soc(cheap)[5:]) < 20.0
    assert cheap.plan.battery_grid_charge.sum() == pytest.approx(
        plain.plan.battery_grid_charge.sum(), abs=0.5
    )


@pytest.mark.asyncio
async def test_pv_surplus_refills_the_floor_instead_of_the_grid(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Before a sunny day the night charge leaves room for the PV that arrives later."""
    sunny = {hour: 4000.0 for hour in range(10, 15)}  # 20 kWh, 16.9 kWh surplus at 10-15 h
    _, dark = await _plan(config_eos, 30.0, battery=FLOOR)
    _, sun = await _plan(config_eos, 30.0, battery=FLOOR, pv_w=sunny)
    soc = _soc(sun)
    assert sun.plan.battery_grid_charge.sum() < dark.plan.battery_grid_charge.sum()
    assert min(soc[5:]) >= 50.0 - 0.5
    # The floor is reached by the PV: less charged in the night than without sun.
    assert soc[5] < _soc(dark)[5] - 5.0


@pytest.mark.asyncio
async def test_slots_held_only_for_the_floor_allow_discharging(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """A value above the import price holds the battery before the window opens.

    Window 12:00-24:00, run at 06:00 at 50 %: discharging before noon would cost more of the
    floor (0.60 EUR/kWh) than it saves (26.5 ct), so the plan holds. The hold is only for the
    floor, so the flag allows unplanned consumption to use it.
    """
    noon = {
        "reserve_mode": "planning_floor",
        "reserve_soc_percentage": 50,
        "reserve_soc_time_windows": {
            "windows": [{"start_time": "12:00", "duration": "12 hours"}]
        },
    }
    _, outcome = await _plan(config_eos, 50.0, hour=6, battery=noon, value=0.60)
    plan = outcome.plan
    frame = outcome.optimization_solution.solution.to_dataframe()
    held = (plan.battery_discharge_limit[0] == 0.0) & (plan.battery_grid_charge[0] == 0.0)
    assert held[:6].any()
    allowed = frame["storage_discharge_allowed"].to_numpy()
    assert (allowed[:6][held[:6]] == 1.0).all()
    # The instructions keep the mode of the plan; only the flag tells the executor.
    assert frame["storage_non_export_op_mode"].to_numpy()[:6][held[:6]].max() == 1.0


@pytest.mark.asyncio
async def test_no_discharge_flag_without_a_reserve(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    _, outcome = await _plan(config_eos, 30.0)
    frame = outcome.optimization_solution.solution.to_dataframe()
    assert "storage_discharge_allowed" not in frame.columns


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [1.0, 0.0, None])
async def test_home_assistant_battery_instruction_carries_the_flag(
    config_eos: ConfigEOS,
    fake_measurement: Any,
    monkeypatch: pytest.MonkeyPatch,
    allowed: Optional[float],
) -> None:
    """The battery entity gets ``discharge_allowed`` from the solution row of the current slot."""
    from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
    from akkudoktoreos.core.coreabc import get_ems
    from akkudoktoreos.core.emplan import FRBCInstruction
    from akkudoktoreos.core.ems import EnergyManagementStage
    from akkudoktoreos.core.pydantic import PydanticDateTimeDataFrame

    _, outcome = await _plan(config_eos, 57.0, hour=16, battery=FLOOR)
    frame = outcome.optimization_solution.solution.to_dataframe()
    if allowed is None:
        frame = frame.drop(columns=["storage_discharge_allowed"])
    else:
        frame["storage_discharge_allowed"] = allowed
    solution = outcome.optimization_solution.model_copy(
        update={
            "solution": PydanticDateTimeDataFrame.from_dataframe(frame),
            "valid_until": None,
        }
    )
    active = next(
        item
        for item in outcome.energy_management_plan.instructions
        if item.resource_id == "storage" and isinstance(item, FRBCInstruction)
    )
    fake_plan = MagicMock()
    fake_plan.get_active_instructions.return_value = [active]
    instances: dict[Any, Any] = HomeAssistantAdapter._instances
    monkeypatch.delitem(instances, HomeAssistantAdapter, raising=False)
    ems = get_ems()
    with (
        patch.object(type(ems), "plan", return_value=fake_plan),
        patch.object(type(ems), "optimization_solution", return_value=solution),
        patch.object(
            type(ems), "stage", return_value=EnergyManagementStage.CONTROL_DISPATCH
        ),
    ):
        adapter = HomeAssistantAdapter()
        entity = adapter._entity_id_from_resource_id("storage")
        config_eos.set_nested_value(
            "adapter/homeassistant/device_instruction_entity_ids", [entity]
        )
        with patch.object(HomeAssistantAdapter, "set_entity_state") as state:
            await adapter._update_data()
    calls = [call for call in state.call_args_list if call.args[0] == entity]
    assert calls
    attributes = calls[-1].args[2]
    if allowed is None:
        assert "discharge_allowed" not in attributes
    else:
        assert attributes["discharge_allowed"] is (allowed == 1.0)
