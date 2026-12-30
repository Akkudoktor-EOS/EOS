"""Battery reserve for unplanned consumption in OHMRAKEL42 (after Akkudoktor-EOS PR 1552).

The settings and their meaning are those of the reserve of the GENETIC optimizer (issue 1550):
``reserve_soc_percentage`` and ``reserve_soc_time_windows`` of a battery. The plan reaches the
reserve by each window start, charging from the grid in the cheapest slots before it if needed,
and planned discharge stops at the reserve inside the windows. With an executor that applies
the import threshold of the instructions (``adapter_supports_peak_shaving``) the instructions
inside a window carry the planned grid import as that threshold and hold the
battery where the reserve limits the planned discharge: the reserve covers only what the house
draws beyond the plan. Without such an executor a slot the plan only holds at the reserve is sent
as "discharge allowed" so that the real battery covers unplanned consumption.

Tests marked "Schutztest" guard behaviour that must not change; they also pass without the
reserve. All other tests fail without it.
"""

import dataclasses
from typing import Any, Optional

import numpy as np
import pytest
from pydantic import ValidationError
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configabc import TimeWindowSequence, ValueTimeWindowSequence
from akkudoktoreos.devices.devicesabc import BatteryOperationMode
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.profile.batteryprofile import BatteryProfileSettings
from akkudoktoreos.devices.profile.profilestore import get_profile_store
from akkudoktoreos.devices.settings.batterysettings import (
    BatteriesCommonSettings,
    BatteryProfileAdjustment,
)
from akkudoktoreos.optimization.kernel import Plan, PlanningProblem, simulate
from akkudoktoreos.optimization.kernel.problem import GridConnection
from akkudoktoreos.optimization.objective import Objective, ObjectiveSettings
from akkudoktoreos.optimization.planner import run_planning
from akkudoktoreos.optimization.reserve import (
    ReserveTargets,
    default_reserve_time_windows,
    reserve_import_threshold_w,
    reserve_load_margin_wh,
    reserve_targets,
    reserve_window_mask,
    reserve_window_percent,
)
from akkudoktoreos.optimization.search import DeviceSearch, check_plan, repair_plan
from akkudoktoreos.optimization.search.actions import slot_scale
from akkudoktoreos.optimization.solution import (
    battery_import_thresholds,
    energy_management_plan_of,
    planned_import_w,
    reserve_limited_slots,
)
from akkudoktoreos.utils.datetimeutil import to_datetime

# A fixed winter day without a daylight saving change.
DAY = "2026-11-20"
BERLIN = "Europe/Berlin"


def _windows(*windows: dict[str, Any]) -> TimeWindowSequence:
    return TimeWindowSequence.model_validate({"windows": list(windows)})


# ---------------------------------------------------------------------------
# Windows and targets (pure functions)
# ---------------------------------------------------------------------------


def test_default_window_is_six_to_ten_pm() -> None:
    slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
    mask = reserve_window_mask(default_reserve_time_windows(), slot0, 0, 24, 3600)
    assert [hour for hour, inside in enumerate(mask) if inside] == list(range(6, 22))


def test_window_mask_on_quarter_hours_from_the_current_slot() -> None:
    slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
    windows = _windows({"start_time": "05:30", "duration": "1 hour"})
    # Slots 20 ... 27 are 05:00 ... 06:45.
    mask = reserve_window_mask(windows, slot0, 20, 28, 900)
    assert mask == [False, False, True, True, True, True, False, False]


def test_window_mask_follows_local_time_across_daylight_saving_change() -> None:
    """On the 25 h day of the autumn change, 06:00 local is 7 h after midnight."""
    slot0 = to_datetime("2026-10-25T00:00:00+02:00", in_timezone=BERLIN)
    mask = reserve_window_mask(default_reserve_time_windows(), slot0, 0, 25, 3600)
    assert mask.index(True) == 7
    assert sum(mask) == 16


def test_window_restricted_to_a_weekday() -> None:
    slot0 = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)  # a Friday
    # Saturdays only (0 = Monday), so the window is on the second day.
    windows = _windows({"start_time": "17:00", "duration": "4 hours", "day_of_week": 5})
    mask = reserve_window_mask(windows, slot0, 0, 48, 3600)
    assert [slot for slot, inside in enumerate(mask) if inside] == [41, 42, 43, 44]


def test_targets_require_the_reserve_from_window_start_to_end() -> None:
    targets = reserve_targets(40.0, [False, False, True, True, False], start_soc_percent=10.0)
    assert targets.floor_percent == (0.0, 0.0, 40.0, 40.0, 0.0)
    # Boundary 2 opens the window, boundary 4 closes it.
    assert targets.required_percent == (0.0, 0.0, 40.0, 40.0, 40.0, 0.0)
    assert targets.relaxed_slots == 0


def test_targets_hold_the_start_soc_in_an_active_window_below_the_reserve() -> None:
    targets = reserve_targets(40.0, [True, True, False, False, True], start_soc_percent=15.0)
    assert targets.relaxed_slots == 2
    assert targets.floor_percent == (15.0, 15.0, 0.0, 0.0, 40.0)
    assert targets.required_percent == (0.0, 15.0, 15.0, 0.0, 40.0, 40.0)


def test_used_reserve_refills_in_the_cheap_zone_for_the_expensive_one() -> None:
    """Time-of-use tariff: standard, low (noon), high (evening) inside one window."""
    in_window = [True] * 6
    std, low, high = 3.292e-4, 2.591e-4, 3.791e-4
    prices = [std, std, low, low, high, high]
    targets = reserve_targets(
        40.0,
        in_window,
        start_soc_percent=15.0,
        import_price_per_wh=prices,
        round_trip_efficiency=0.9,
    )
    # Hold the start SoC up to and through the cheap zone, the reserve again for the high zone.
    assert targets.floor_percent == (15.0, 15.0, 15.0, 15.0, 40.0, 40.0)
    assert targets.required_percent == (0.0, 15.0, 15.0, 15.0, 40.0, 40.0, 40.0)
    assert targets.relaxed_slots == 6


def test_used_reserve_is_not_refilled_when_the_saving_is_below_the_losses() -> None:
    """2.591 / 0.77 = 3.36 ct > 3.292 ct: refilling for the standard zone does not pay."""
    in_window = [True] * 4
    prices = [2.591e-4, 2.591e-4, 3.292e-4, 3.292e-4]
    targets = reserve_targets(
        40.0,
        in_window,
        start_soc_percent=15.0,
        import_price_per_wh=prices,
        round_trip_efficiency=0.77,
    )
    assert targets.floor_percent == (15.0, 15.0, 15.0, 15.0)


def test_used_reserve_without_prices_keeps_the_start_soc() -> None:
    targets = reserve_targets(40.0, [True, True, True], start_soc_percent=15.0)
    assert targets.floor_percent == (15.0, 15.0, 15.0)


def test_window_values_set_the_reserve_per_slot() -> None:
    windows = ValueTimeWindowSequence.model_validate(
        {
            "windows": [
                {"start_time": "06:00", "duration": "2 hours", "value": 30},
                {"start_time": "08:00", "duration": "2 hours"},
            ]
        }
    )
    start = to_datetime(f"{DAY}T05:00:00+01:00", in_timezone=BERLIN)
    assert reserve_window_percent(windows, 20.0, start, 0, 6, 3600) == [
        None,
        30.0,
        30.0,
        20.0,
        20.0,
        None,
    ]
    # Without a reserve of its own, a window without value has none.
    assert reserve_window_percent(windows, None, start, 0, 6, 3600) == [
        None,
        30.0,
        30.0,
        None,
        None,
        None,
    ]


def test_window_values_follow_the_month() -> None:
    windows = ValueTimeWindowSequence.model_validate(
        {
            "windows": [
                {"start_time": "06:00", "duration": "16 hours", "month": 11, "value": 40},
                {"start_time": "06:00", "duration": "16 hours", "month": 7, "value": 10},
            ]
        }
    )
    november = to_datetime(f"{DAY}T06:00:00+01:00", in_timezone=BERLIN)
    july = to_datetime("2026-07-20T06:00:00+02:00", in_timezone=BERLIN)
    april = to_datetime("2026-04-20T06:00:00+02:00", in_timezone=BERLIN)
    assert reserve_window_percent(windows, None, november, 0, 1, 3600) == [40.0]
    assert reserve_window_percent(windows, None, july, 0, 1, 3600) == [10.0]
    assert reserve_window_percent(windows, None, april, 0, 1, 3600) == [None]


def test_targets_with_a_reserve_per_slot() -> None:
    targets = reserve_targets(
        [0.0, 40.0, 40.0, 20.0, 0.0], [False, True, True, True, False], start_soc_percent=50.0
    )
    assert targets.floor_percent == (0.0, 40.0, 40.0, 20.0, 0.0)
    assert targets.required_percent == (0.0, 40.0, 40.0, 40.0, 20.0, 0.0)
    # Started below the reserve: each held slot keeps at most its own reserve.
    used = reserve_targets([30.0, 10.0], [True, True], start_soc_percent=15.0)
    assert used.floor_percent == (15.0, 10.0)


def test_targets_in_an_active_window_at_the_reserve_are_not_relaxed() -> None:
    targets = reserve_targets(40.0, [True, True], start_soc_percent=40.0)
    assert targets.relaxed_slots == 0
    assert targets.floor_percent == (40.0, 40.0)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def _settings(**values: Any) -> BatteriesCommonSettings:
    return BatteriesCommonSettings(
        device_id="storage",
        profile_adjustment=BatteryProfileAdjustment(nominal_capacity_wh=10000),
        **values,
    )


def test_reserve_is_off_by_default() -> None:
    settings = _settings()
    assert settings.reserve_soc_percentage is None
    assert settings.reserve_soc_time_windows is None


@pytest.mark.parametrize("reserve", [5, 91, -1, 101])
def test_rejects_reserve_outside_soc_range(reserve: int) -> None:
    with pytest.raises(ValidationError):
        _settings(min_soc_percentage=10, max_soc_percentage=90, reserve_soc_percentage=reserve)


@pytest.mark.parametrize("reserve", [10, 40, 90])
def test_accepts_reserve_within_soc_range(reserve: int) -> None:
    settings = _settings(
        min_soc_percentage=10, max_soc_percentage=90, reserve_soc_percentage=reserve
    )
    assert settings.reserve_soc_percentage == reserve


def test_reserve_windows_are_time_windows() -> None:
    settings = _settings(
        reserve_soc_percentage=40,
        reserve_soc_time_windows={"windows": [{"start_time": "17:00", "duration": "4 hours"}]},
    )
    assert settings.reserve_soc_time_windows is not None
    assert settings.reserve_soc_time_windows.windows[0].start_time.hour == 17


def test_reserve_window_values_alone_enable_the_reserve() -> None:
    settings = _settings(
        reserve_soc_time_windows={
            "windows": [{"start_time": "06:00", "duration": "16 hours", "month": 12, "value": 40}]
        }
    )
    assert settings.reserve_soc_percentage is None
    assert settings.reserve_soc_time_windows is not None
    assert settings.reserve_soc_time_windows.windows[0].value == 40


def test_rejects_reserve_window_value_outside_soc_range() -> None:
    with pytest.raises(ValidationError, match="reserve_soc_time_windows values"):
        _settings(
            min_soc_percentage=10,
            reserve_soc_time_windows={
                "windows": [{"start_time": "06:00", "duration": "16 hours", "value": 5}]
            },
        )


# ---------------------------------------------------------------------------
# Simulation: planned discharge stops at the floor
# ---------------------------------------------------------------------------


def _problem(
    slots: int,
    floor: Optional[tuple[float, ...]],
    load_wh: float = 1000.0,
    **update: Any,
) -> PlanningProblem:
    """A lossless 10 kWh battery at 50 % without PV."""
    battery_values: dict[str, Any] = dict(
        capacity_wh=10_000.0,
        initial_soc_pct=50.0,
        min_soc_pct=10.0,
        charging_efficiency=1.0,
        discharging_efficiency=1.0,
        max_charge_power_w=5_000.0,
        max_discharge_power_w=5_000.0,
        discharge_floor_pct=floor,
    )
    battery_values.update(update.pop("battery", {}))
    battery = StorageParams(**battery_values)
    values: dict[str, Any] = dict(
        slot_duration_h=1.0,
        pv_wh=np.zeros(slots),
        load_wh=np.full(slots, load_wh),
        import_price_per_wh=np.full(slots, 3e-4),
        feed_in_tariff_per_wh=np.full(slots, 7e-5),
        batteries=(battery,),
        inverters=(InverterParams(10_000.0, 0, max_ac_charge_power_w=5_000.0),),
    )
    values.update(update)
    return PlanningProblem(**values)


def test_planned_discharge_stops_at_the_floor_and_resumes_after_it() -> None:
    floor = (0.0, 40.0, 40.0, 40.0, 0.0, 0.0, 0.0, 0.0)
    result = simulate(_problem(8, floor), Plan.idle(_problem(8, floor)))
    # 1 kWh per slot: 50, 40, held at 40 in slots 1 ... 3, then down to the minimum.
    assert result.soc_pct[0] == pytest.approx([50.0, 40.0, 40.0, 40.0, 40.0, 30.0, 20.0, 10.0])
    assert result.final_soc_wh[0] == pytest.approx(1_000.0)
    assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-9


def test_a_floor_below_the_minimum_changes_nothing() -> None:
    """Schutztest: the minimum SoC stays the limit where the floor is lower."""
    with_floor = _problem(8, (5.0,) * 8)
    without = _problem(8, None)
    a = simulate(with_floor, Plan.idle(with_floor))
    b = simulate(without, Plan.idle(without))
    assert np.array_equal(a.soc_wh, b.soc_wh)
    assert np.array_equal(a.grid_import_wh, b.grid_import_wh)


def test_battery_export_stops_at_the_floor() -> None:
    problem = _problem(4, (40.0,) * 4, load_wh=0.0, direct_marketing=True)
    plan = Plan.idle(problem)
    plan.battery_export[0] = 1.0
    plan.battery_pv_charge[0] = 0.0
    result = simulate(problem, plan)
    assert result.soc_pct[0] == pytest.approx([50.0, 40.0, 40.0, 40.0])


def test_peak_shaving_stops_at_the_floor() -> None:
    """A held battery that shaves peaks does not go below the floor for it either."""
    problem = _problem(
        3,
        (40.0,) * 3,
        load_wh=4_000.0,
        grid=GridConnection(import_limit_w=1_000.0),
        battery={"peak_shaving": True},
    )
    plan = Plan.idle(problem)
    plan.battery_discharge_limit[0] = 0.0
    result = simulate(problem, plan)
    # Slot 0 shaves 1 kWh (to the floor), then the battery is held at the floor.
    assert result.soc_pct[0] == pytest.approx([50.0, 40.0, 40.0])
    assert result.import_excess_wh == pytest.approx([2_000.0, 3_000.0, 3_000.0])


# ---------------------------------------------------------------------------
# Objective
# ---------------------------------------------------------------------------


def test_the_penalty_counts_every_required_boundary_below_the_reserve() -> None:
    """Required 40 % at the starts of slots 2 and 3 and after slot 3; 10 EUR per % and hour."""
    problem = _problem(4, None, load_wh=500.0)
    plan = Plan.idle(problem)
    result = simulate(problem, plan)
    # SoC at the slot starts: 50, 45, 40, 35; after the last slot 30.
    assert result.soc_pct[0] == pytest.approx([50.0, 45.0, 40.0, 35.0])
    reserve = ReserveTargets(
        floor_percent=(0.0, 0.0, 40.0, 40.0),
        required_percent=(0.0, 0.0, 40.0, 40.0, 40.0),
        relaxed_slots=0,
    )
    objective = Objective(problem, ObjectiveSettings(reserve_targets=(reserve,)))
    breakdown = objective.evaluate(plan, result)
    assert breakdown.reserve_penalty_eur == pytest.approx(10.0 * (5.0 + 10.0))
    without = Objective(problem, ObjectiveSettings()).evaluate(plan, result)
    assert breakdown.total_eur == pytest.approx(without.total_eur + 150.0)
    # The batch evaluation counts the same.
    batch = objective.evaluate_batch([plan])
    assert batch.reserve_penalty_eur[0] == pytest.approx(150.0)
    assert batch.total_eur[0] == pytest.approx(breakdown.total_eur)


# ---------------------------------------------------------------------------
# Planning from the configuration
# ---------------------------------------------------------------------------

BATTERY: dict[str, Any] = {
    "min_soc_percentage": 10,
    "charge_rates": [0.0, 0.25, 0.5, 0.75, 1.0],
    "profile_adjustment": {"nominal_capacity_wh": 10000, "max_charge_power_w": 5000},
}
INVERTER: dict[str, Any] = {
    "battery_id": "storage",
    "profile_adjustment": {"nominal_power_w": 10000},
}

# Nearly flat prices: charging is not worth the conversion losses on its own.
# 03:00-05:00 is a little cheaper, so a required charge goes there.
WINTER_PRICES = [0.000300 if 3 <= hour % 24 < 5 else 0.000310 for hour in range(48)]


def _forecasts(prices: list[float], per_hour: int = 1, load_w: float = 200.0) -> dict[str, Any]:
    """Hourly prices from local midnight on the grid, no PV and a constant load."""
    slots = len(prices) * per_hour
    return {
        "pv_forecast_wh": [0.0] * slots,
        "total_load": [load_w / per_hour] * slots,
        "electricity_price_per_wh": [price for price in prices for _ in range(per_hour)],
        "feed_in_tariff_per_wh": [0.00007] * slots,
    }


def _devices(
    battery: Optional[dict[str, Any]] = None,
    inverter: Optional[dict[str, Any]] = None,
    grid: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    devices = {
        "batteries": {"storage": {**BATTERY, **(battery or {})}},
        "inverters": {"inverter": {**INVERTER, **(inverter or {})}},
    }
    if grid is not None:
        devices["grid_connection"] = grid
    return devices


async def _plan(
    config_eos: ConfigEOS,
    soc: float = 10.0,
    *,
    start: str = f"{DAY}T00:00:00+01:00",
    prices: list[float] = WINTER_PRICES,
    interval: int = 3600,
    load_w: float = 200.0,
    battery: Optional[dict[str, Any]] = None,
    inverter: Optional[dict[str, Any]] = None,
    grid: Optional[dict[str, Any]] = None,
) -> Any:
    """Resolve the request and plan it; return the task and the outcome."""
    task = await resolve_task(
        config_eos,
        _devices(battery, inverter, grid),
        {"storage": soc},
        interval=interval,
        horizon=24,
        forecasts=_forecasts(prices, 3600 // interval, load_w),
        start=start,
    )
    return task, run_planning(task)


def _soc(outcome: Any) -> list[float]:
    """State of charge at every slot start and after the last slot [%]."""
    result = outcome.result
    capacity = outcome.task.problem.batteries[0].capacity_wh
    return [*result.soc_pct[0].tolist(), float(result.final_soc_wh[0] / capacity * 100)]


@pytest.mark.asyncio
async def test_configured_reserve_reaches_the_task(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task = await resolve_task(
        config_eos,
        _devices(
            {
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": {
                    "windows": [{"start_time": "17:00", "duration": "5 hours"}]
                },
            }
        ),
        {"storage": 30},
        forecasts=_forecasts(WINTER_PRICES),
        start=f"{DAY}T10:00:00+01:00",
    )
    (reserve,) = task.objective.reserve_targets
    assert reserve is not None
    # Slot 0 is 10:00: the window 17:00-22:00 covers slots 7 ... 11.
    window = [slot for slot, floor in enumerate(reserve.floor_percent) if floor > 0.0]
    assert window == list(range(7, 12))
    assert reserve.required_percent[7] == 40.0 and reserve.required_percent[12] == 40.0
    assert task.problem.batteries[0].discharge_floor_pct == reserve.floor_percent


@pytest.mark.asyncio
async def test_reserve_without_window_in_the_horizon_or_without_reserve(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    outside = {"windows": [{"start_time": "06:00", "duration": "1 hour", "date": "2027-01-01"}]}
    for battery in ({}, {"reserve_soc_percentage": 40, "reserve_soc_time_windows": outside}):
        task = await resolve_task(
            config_eos, _devices(battery), {"storage": 30}, forecasts=_forecasts(WINTER_PRICES)
        )
        assert task.objective.reserve_targets == (None,)
        assert task.problem.batteries[0].discharge_floor_pct is None


@pytest.mark.asyncio
async def test_reserve_is_kept_within_the_soc_range_of_the_battery(
    config_eos: ConfigEOS, fake_measurement: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A profile that allows up to 95 % only: a configured 98 % becomes 95 %."""
    profile = dataclasses.replace(
        get_profile_store().get(BatteryProfileSettings, "generic-lfp"),
        technical_max_soc_percent=95.0,
    )
    monkeypatch.setattr(BatteriesCommonSettings, "get_battery_profile", lambda self: profile)
    task = await resolve_task(
        config_eos,
        _devices(
            {"min_soc_percentage": 0, "max_soc_percentage": 100, "reserve_soc_percentage": 98}
        ),
        {"storage": 30},
        forecasts=_forecasts(WINTER_PRICES),
        start=f"{DAY}T00:00:00+01:00",
    )
    unit = task.problem.batteries[0]
    (reserve,) = task.objective.reserve_targets
    assert reserve is not None
    assert unit.max_soc_pct == 95.0
    assert max(reserve.floor_percent) == 95.0


@pytest.mark.asyncio
async def test_without_reserve_the_battery_is_not_charged_for_nothing(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Schutztest of the scenario: on a flat winter day grid charging does not pay."""
    task, outcome = await _plan(config_eos)
    assert max(_soc(outcome)) < 15.0
    assert "reserve_penalty_eur" not in outcome.solution.objective


@pytest.mark.asyncio
async def test_reserve_is_charged_before_the_window_and_kept(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task, outcome = await _plan(config_eos, battery={"reserve_soc_percentage": 40})
    soc = _soc(outcome)
    plan = outcome.plan
    # The reserve is there when the window opens at 06:00 and until it closes at 22:00.
    assert soc[6] >= 40.0 - 1e-6
    assert min(soc[6:23]) >= 40.0 - 1e-6
    # Charged in the cheaper slots before the window, not inside it.
    assert plan.battery_grid_charge[0, 3:5].sum() > 0.0
    assert plan.battery_grid_charge[0, :3].sum() == 0.0
    assert plan.battery_grid_charge[0, 5:].sum() == 0.0
    assert outcome.solution.objective["reserve_penalty_eur"] == pytest.approx(0.0)
    # No window slot is held at the reserve: it would allow discharging (see below).
    for slot in range(6, 22):
        if abs(soc[slot] - 40.0) <= 1e-6:
            assert plan.battery_discharge_limit[0, slot] > 0.0, slot
    assert check_plan(task.problem, plan, task.space, task.search) == []


@pytest.mark.asyncio
async def test_reserve_per_month(config_eos: ConfigEOS, fake_measurement: Any) -> None:
    """A smaller reserve in the window of the current month charges less; none outside."""

    def months(november: Optional[int]) -> dict[str, Any]:
        windows = [{"start_time": "06:00", "duration": "16 hours", "month": 7, "value": 80}]
        if november is not None:
            windows.append(
                {"start_time": "06:00", "duration": "16 hours", "month": 11, "value": november}
            )
        return {"reserve_soc_time_windows": {"windows": windows}}

    _, large = await _plan(config_eos, battery=months(40))
    _, small = await _plan(config_eos, battery=months(20))
    soc_large, soc_small = _soc(large), _soc(small)
    assert min(soc_large[6:23]) >= 40.0 - 1e-6
    assert min(soc_small[6:23]) >= 20.0 - 1e-6
    assert small.plan.battery_grid_charge.sum() < large.plan.battery_grid_charge.sum()
    # Only the July window: no reserve in November, the plan is the one without reserve.
    task, summer = await _plan(config_eos, battery=months(None))
    _, plain = await _plan(config_eos)
    assert task.objective.reserve_targets == (None,)
    assert np.array_equal(summer.result.soc_pct, plain.result.soc_pct)


@pytest.mark.asyncio
async def test_slots_held_at_the_reserve_allow_discharging(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """At the reserve when the window opens: the plan holds, the instructions allow discharging.

    The real battery knows only its minimum SoC, so it covers unplanned consumption from the
    reserve; the plan itself does not go below the reserve.
    """
    task, outcome = await _plan(
        config_eos,
        soc=40.0,
        start=f"{DAY}T06:00:00+01:00",
        prices=[0.000310] * 48,
        battery={
            "reserve_soc_percentage": 40,
            "reserve_soc_time_windows": {
                "windows": [{"start_time": "06:00", "duration": "16 hours"}]
            },
        },
    )
    soc = _soc(outcome)
    plan = outcome.plan
    assert soc[:17] == pytest.approx([40.0] * 17)
    assert not plan.battery_grid_charge[0, :16].any()
    assert (plan.battery_discharge_limit[0, :16] > 0.0).all()
    frame = outcome.optimization_solution.solution.to_dataframe()
    assert frame["genetic_discharge_allowed_factor"].iloc[:16].gt(0.0).all()
    assert check_plan(task.problem, plan, task.space, task.search) == []


@pytest.mark.asyncio
async def test_used_reserve_is_not_refilled_at_the_window_price(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Started at 18:00 below the reserve: hold until 22:00, refill for 06:00."""
    # Expensive day and evening, cheap night 22:00-06:00.
    prices = [0.000250 if (hour % 24 < 6 or hour % 24 >= 22) else 0.000400 for hour in range(48)]
    task, outcome = await _plan(
        config_eos,
        soc=15.0,
        start=f"{DAY}T18:00:00+01:00",
        prices=prices,
        battery={"reserve_soc_percentage": 40},
    )
    soc = _soc(outcome)
    plan = outcome.plan
    # No refill at the evening price, no planned discharge below the start SoC.
    assert plan.battery_grid_charge[0, :4].sum() == 0.0
    assert min(soc[:5]) >= 15.0 - 1e-6
    # Refilled in the night for the window from 06:00 (slot 12).
    assert soc[12] >= 40.0 - 1e-6
    # The held evening slots allow discharging for unplanned consumption.
    assert (plan.battery_discharge_limit[0, :4] > 0.0).all()


def _time_of_use(hour: int) -> float:
    """Zone tariff: night 02-06 cheapest, low 12-16, high 18-21, standard otherwise [EUR/Wh].

    The night is cheaper than noon, so without refilling inside the window the plan would wait
    for the night and miss the reserve in the evening.
    """
    h = hour % 24
    if 2 <= h < 6:
        return 0.0002000
    if 12 <= h < 16:
        return 0.0002591
    if 18 <= h < 21:
        return 0.0003791
    return 0.0003292


@pytest.mark.asyncio
async def test_used_reserve_is_refilled_at_noon_for_the_evening(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Started at 08:00 below the reserve: refill in the low zone 12-16 for the high zone 18-21."""
    task, outcome = await _plan(
        config_eos,
        soc=15.0,
        start=f"{DAY}T08:00:00+01:00",
        prices=[_time_of_use(hour) for hour in range(48)],
        battery={"reserve_soc_percentage": 40},
    )
    soc = _soc(outcome)
    plan = outcome.plan
    # Slots from 08:00: 12:00 is slot 4, 16:00 slot 8, 18:00 slot 10.
    assert plan.battery_grid_charge[0, 4:8].sum() > 0.0
    assert plan.battery_grid_charge[0, 0:4].sum() == 0.0
    assert plan.battery_grid_charge[0, 10:13].sum() == 0.0
    assert soc[10] >= 40.0 - 1e-6 and min(soc[10:14]) >= 40.0 - 1e-6
    assert outcome.solution.objective["reserve_penalty_eur"] == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_reserve_on_quarter_hours(config_eos: ConfigEOS, fake_measurement: Any) -> None:
    """15 min slots and a window from 05:30: the reserve is there at slot 22."""
    task, outcome = await _plan(
        config_eos,
        interval=900,
        battery={
            "reserve_soc_percentage": 40,
            "reserve_soc_time_windows": {
                "windows": [{"start_time": "05:30", "duration": "16 hours"}]
            },
        },
    )
    soc = _soc(outcome)
    assert soc[22] >= 40.0 - 1e-6
    assert min(soc[22:86]) >= 40.0 - 1e-6
    # Charged in the cheaper quarter hours from 03:00 to 05:00 only.
    charge = outcome.plan.battery_grid_charge[0]
    assert charge[12:20].sum() > 0.0
    assert charge[:12].sum() == 0.0 and charge[20:].sum() == 0.0


@pytest.mark.asyncio
async def test_reserve_on_the_day_of_the_daylight_saving_change(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """25 October 2026 has 25 hours: the window opens at 06:00 local time, slot 7."""
    task, outcome = await _plan(
        config_eos,
        start="2026-10-25T00:00:00+02:00",
        prices=[0.000300 if 4 <= hour < 6 else 0.000310 for hour in range(50)],
        battery={"reserve_soc_percentage": 40},
    )
    (reserve,) = task.objective.reserve_targets
    assert reserve is not None
    assert reserve.floor_percent.index(40.0) == 7
    soc = _soc(outcome)
    assert soc[7] >= 40.0 - 1e-6
    assert min(soc[7:23]) >= 40.0 - 1e-6
    assert outcome.plan.battery_grid_charge[0, 7:].sum() == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize("peak_shaving", [True, False])
async def test_reserve_keeps_the_grid_import_limit(
    config_eos: ConfigEOS, fake_measurement: Any, peak_shaving: bool
) -> None:
    """A 4 kW load leaves 1 kW of the 5 kW import limit: the reserve is charged within it."""
    task, outcome = await _plan(
        config_eos,
        load_w=4000.0,
        grid={"import_limit_w": 5000},
        battery={
            "reserve_soc_percentage": 40,
            "adapter_supports_peak_shaving": peak_shaving,
            # 500 W is the smallest charge power: charging fits into the 1 kW headroom.
            "charge_rates": [0.0, 0.1, 1.0],
            "charge_power_step_w": 250,
        },
    )
    result = outcome.result
    assert float(np.max(result.import_excess_wh)) <= 1e-6
    assert float(np.max(result.grid_import_wh)) <= 5000.0 + 1e-6
    assert _soc(outcome)[6] >= 40.0 - 1e-6


@pytest.mark.asyncio
async def test_reserve_does_not_lift_a_grid_charging_lock(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """The inverter may not charge from the grid: the reserve stays a wish, never a grid charge."""
    task, outcome = await _plan(
        config_eos,
        soc=30.0,
        battery={"reserve_soc_percentage": 40},
        inverter={"profile_adjustment": {"nominal_power_w": 10000, "max_ac_charge_power_w": 0}},
    )
    assert not outcome.plan.battery_grid_charge.any()
    assert not outcome.result.battery_grid_charge_ac_wh.any()
    # Without grid charging the plan keeps what it has for the window.
    assert min(_soc(outcome)[6:23]) >= 30.0 - 1e-6
    assert outcome.solution.objective["reserve_penalty_eur"] > 0.0


@pytest.mark.asyncio
async def test_reserve_outside_the_horizon_plans_exactly_as_without(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Schutztest: a reserve that applies nowhere in the horizon changes nothing."""
    outside = {"windows": [{"start_time": "06:00", "duration": "1 hour", "date": "2027-01-01"}]}
    _, without = await _plan(config_eos, soc=60.0)
    _, unused = await _plan(
        config_eos,
        soc=60.0,
        battery={"reserve_soc_percentage": 40, "reserve_soc_time_windows": outside},
    )
    for name in ("battery_grid_charge", "battery_discharge_limit", "battery_pv_charge"):
        assert np.array_equal(getattr(without.plan, name), getattr(unused.plan, name)), name
    assert without.solution.objective == unused.solution.objective


def test_the_search_reaches_the_reserve_with_a_single_battery() -> None:
    """Planning without the request: floor and targets from ``reserve_targets``."""
    slots = 12
    in_window = [False] * 6 + [True] * 6
    targets = reserve_targets(60.0, in_window, start_soc_percent=10.0)
    problem = _problem(
        slots,
        targets.floor_percent,
        load_wh=300.0,
        battery={"initial_soc_pct": 10.0},
        import_price_per_wh=np.array([3.1e-4] * 2 + [3.0e-4] * 2 + [3.1e-4] * 8),
    )
    objective = Objective(problem, ObjectiveSettings(reserve_targets=(targets,)))
    found = DeviceSearch(problem, objective).solve()
    assert found.violations == []
    soc = simulate(problem, found.plan).soc_pct[0]
    assert soc[6] >= 60.0 - 1e-6 and soc[6:].min() >= 60.0 - 1e-6
    assert found.objective.reserve_penalty_eur == pytest.approx(0.0)
    assert found.plan.battery_grid_charge[0, 2:4].sum() > 0.0


def test_release_allows_discharging_only_where_the_plan_holds_at_the_floor() -> None:
    """A held slot at the floor is released, a held slot above it keeps its energy."""
    from akkudoktoreos.optimization.search.actions import release_reserve
    from akkudoktoreos.optimization.search.settings import SearchSettings

    # 50 % at the start, floor 40 % from slot 1; 1 kWh per slot (10 %).
    floor = (0.0, 40.0, 40.0, 40.0)
    problem = _problem(4, floor)
    plan = Plan.idle(problem)
    plan.battery_discharge_limit[0] = 0.0
    plan.battery_pv_charge[0] = 0.0
    # Discharge in slot 2 only: 50, 50, 50 -> 40, then held at 40 in slot 3.
    plan.battery_discharge_limit[0, 2] = 1.0
    settings = SearchSettings(discharge_levels=(1.0,))
    before = simulate(problem, plan)
    released = release_reserve(problem, plan, settings)
    after = simulate(problem, released)
    # Slots 0 and 1 hold above the floor (slot 0 has none): unchanged; slot 3 is released.
    assert released.battery_discharge_limit[0].tolist() == [0.0, 0.0, 1.0, 1.0]
    assert released.battery_pv_charge[0].tolist() == [0.0, 0.0, 0.0, 1.0]
    assert np.array_equal(before.soc_wh, after.soc_wh)
    assert np.array_equal(before.grid_import_wh, after.grid_import_wh)


def test_release_keeps_the_mandatory_hold_of_a_full_charge() -> None:
    """Without grid charging the hold only bars discharging, like a hold at the reserve."""
    from akkudoktoreos.optimization.search.actions import release_reserve
    from akkudoktoreos.optimization.search.settings import SearchSettings

    problem = _problem(
        3,
        (40.0, 40.0, 40.0),
        load_wh=0.0,
        battery={"initial_soc_pct": 100.0, "full_charge_hold_slots": 1},
        inverters=(InverterParams(10_000.0, 0, max_ac_charge_power_w=0.0),),
    )
    plan = repair_plan(problem, Plan.idle(problem))
    plan.battery_discharge_limit[0] = 0.0
    released = release_reserve(problem, plan, SearchSettings(discharge_levels=(1.0,)))
    assert released.battery_discharge_limit[0].tolist() == [0.0, 1.0, 1.0]
    assert check_plan(problem, released) == []


# ---------------------------------------------------------------------------
# Reserve with an executor that applies the import threshold
# ---------------------------------------------------------------------------

SHAVING: dict[str, Any] = {"adapter_supports_peak_shaving": True}
NO_SHAVING: dict[str, Any] = {"adapter_supports_peak_shaving": False}
DAY_WINDOW: dict[str, Any] = {"windows": [{"start_time": "06:00", "duration": "16 hours"}]}
EVENING_WINDOW: dict[str, Any] = {"windows": [{"start_time": "17:00", "duration": "4 hours"}]}


def _instructed(
    task: Any, outcome: Any, device: str = "storage"
) -> list[tuple[str, float, Optional[float]]]:
    """Mode, factor and import threshold of the battery instruction that applies in each slot."""
    plan = getattr(outcome, "energy_management_plan", outcome)
    rows: list[tuple[str, float, Optional[float]]] = []
    for slot in range(task.problem.slots):
        active = {
            i.resource_id: i for i in plan.get_active_instructions(task.grid.slot_start(slot))
        }
        chosen = active[device]
        rows.append(
            (
                str(chosen.operation_mode_id),
                float(chosen.operation_mode_factor),
                chosen.peak_shaving_threshold_w,
            )
        )
    return rows


def test_the_import_threshold_is_the_planned_import() -> None:
    assert reserve_import_threshold_w(180.2) == 181.0
    assert reserve_import_threshold_w(181.0) == 181.0
    assert reserve_import_threshold_w(0.0) == 0.0
    assert reserve_import_threshold_w(-5.0) == 0.0


class TestReserveInstructions:
    """Instructions of a battery with a reserve, with and without threshold peak shaving."""

    @pytest.mark.asyncio
    async def test_at_the_reserve_the_instructions_hold_and_carry_the_planned_import(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """With threshold peak shaving the reserve is left to what the plan does not contain."""
        task, outcome = await _plan(
            config_eos,
            soc=40.0,
            start=f"{DAY}T06:00:00+01:00",
            prices=[0.000310] * 48,
            battery={
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": DAY_WINDOW,
                **SHAVING,
            },
        )
        rows = _instructed(task, outcome)
        planned_w = outcome.result.grid_import_wh / task.problem.slot_duration_h
        assert float(planned_w[0]) > 0.0
        for slot in range(16):
            mode, _, threshold = rows[slot]
            assert mode == BatteryOperationMode.NON_EXPORT
            # Held by the reserve: every watt beyond the plan is unplanned.
            assert threshold == reserve_import_threshold_w(float(planned_w[slot]))
        # After the window: no threshold of the reserve.
        assert rows[16][2] is None
        # The control values, and the series derived from them alone, stay "discharge allowed".
        assert (outcome.plan.battery_discharge_limit[0, :16] > 0.0).all()
        frame = outcome.optimization_solution.solution.to_dataframe()
        assert frame["genetic_discharge_allowed_factor"].iloc[:16].gt(0.0).all()

    @pytest.mark.asyncio
    async def test_without_threshold_peak_shaving_the_instructions_allow_discharging(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """An executor that ignores the threshold could not use a held reserve at all."""
        task, outcome = await _plan(
            config_eos,
            soc=40.0,
            start=f"{DAY}T06:00:00+01:00",
            prices=[0.000310] * 48,
            battery={
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": DAY_WINDOW,
                **NO_SHAVING,
            },
        )
        for mode, _, threshold in _instructed(task, outcome)[:16]:
            assert mode == BatteryOperationMode.SELF_CONSUMPTION
            assert threshold is None

    @pytest.mark.asyncio
    async def test_threshold_peak_shaving_does_not_change_the_plan(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The reserve is used by the executor: the plan and its objective stay the same."""
        plans = []
        for support in (NO_SHAVING, SHAVING):
            _, outcome = await _plan(
                config_eos,
                soc=15.0,
                start=f"{DAY}T12:00:00+01:00",
                prices=[_time_of_use(hour) for hour in range(48)],
                battery={
                    "reserve_soc_percentage": 40,
                    "reserve_soc_time_windows": DAY_WINDOW,
                    **support,
                },
            )
            plans.append(outcome)
        first, second = plans
        for name in (
            "battery_grid_charge",
            "battery_discharge_limit",
            "battery_pv_charge",
            "battery_export",
        ):
            assert np.array_equal(getattr(first.plan, name), getattr(second.plan, name))
        assert second.breakdown.total_eur == pytest.approx(first.breakdown.total_eur)

    @pytest.mark.asyncio
    async def test_a_discharge_down_to_the_reserve_is_sent_as_the_planned_import(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Above the reserve by less than a slot of load: hold, and import what the plan imports.

        Told to discharge for the house, the real battery would go on below the reserve. With the
        planned import as threshold it delivers what the plan discharges.
        """
        prices = [0.000500 if hour == 6 else 0.000310 for hour in range(48)]
        task, outcome = await _plan(
            config_eos,
            soc=42.0,
            start=f"{DAY}T06:00:00+01:00",
            prices=prices,
            load_w=1000.0,
            battery={
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": DAY_WINDOW,
                **SHAVING,
            },
        )
        result = outcome.result
        hours = task.problem.slot_duration_h
        # The plan discharges the 2 % above the reserve in the dear first slot and imports the rest.
        assert _soc(outcome)[1] == pytest.approx(40.0, abs=1e-6)
        assert 0.0 < float(result.grid_import_wh[0]) < 1000.0
        rows = _instructed(task, outcome)
        assert rows[0][0] == BatteryOperationMode.NON_EXPORT
        assert rows[0][2] == reserve_import_threshold_w(float(result.grid_import_wh[0]) / hours)
        # At the reserve: hold, and cover the import above the planned one.
        assert rows[1][0] == BatteryOperationMode.NON_EXPORT
        assert rows[1][2] == reserve_import_threshold_w(float(result.grid_import_wh[1]) / hours)
        # Both slots hold: the second instruction exists because of its threshold alone.
        assert rows[1][2] != rows[0][2]

    @pytest.mark.asyncio
    async def test_the_threshold_of_the_reserve_applies_inside_the_windows_only(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task, outcome = await _plan(
            config_eos,
            soc=60.0,
            start=f"{DAY}T12:00:00+01:00",
            prices=[0.000310] * 48,
            battery={
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": EVENING_WINDOW,
                **SHAVING,
            },
        )
        thresholds = [row[2] for row in _instructed(task, outcome)]
        assert all(value is None for value in thresholds[:5])  # 12:00-17:00
        assert all(value is not None for value in thresholds[5:9])  # 17:00-21:00
        assert all(value is None for value in thresholds[9:])  # until 12:00 the next day

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit_w", [5000, 100])
    async def test_the_lower_of_connection_limit_and_planned_import_applies(
        self, config_eos: ConfigEOS, fake_measurement: Any, limit_w: int
    ) -> None:
        """Outside the windows the connection limit stays the threshold."""
        task, outcome = await _plan(
            config_eos,
            soc=40.0,
            start=f"{DAY}T06:00:00+01:00",
            prices=[0.000310] * 48,
            grid={"import_limit_w": limit_w},
            battery={
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": DAY_WINDOW,
                **SHAVING,
            },
        )
        thresholds = [row[2] for row in _instructed(task, outcome)]
        planned_w = outcome.result.grid_import_wh / task.problem.slot_duration_h
        reserve_w = reserve_import_threshold_w(float(planned_w[0]))
        assert 100.0 < reserve_w < 5000.0
        assert thresholds[0] == min(float(limit_w), reserve_w)
        assert thresholds[16] == float(limit_w)

    @pytest.mark.asyncio
    async def test_every_battery_at_its_reserve_is_held(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Two batteries with a reserve: the first one must not take the load of the second.

        Told to discharge for the house, the second battery would spend its reserve on the
        planned load. The batteries share one grid meter, so both carry the same threshold.
        """
        reserve = {
            "reserve_soc_percentage": 40,
            "reserve_soc_time_windows": DAY_WINDOW,
            **SHAVING,
        }
        second = {
            "min_soc_percentage": 10,
            "charge_rates": [0.0, 0.5, 1.0],
            "profile_adjustment": {"nominal_capacity_wh": 5000, "max_charge_power_w": 3000},
        }
        task = await resolve_task(
            config_eos,
            {
                "batteries": {"storage": {**BATTERY, **reserve}, "second": {**second, **reserve}},
                "inverters": {
                    "inverter": INVERTER,
                    "inverter2": {
                        "battery_id": "second",
                        "profile_adjustment": {"nominal_power_w": 5000},
                    },
                },
            },
            {"storage": 40.0, "second": 40.0},
            horizon=24,
            forecasts=_forecasts([0.000310] * 48),
            start=f"{DAY}T06:00:00+01:00",
        )
        outcome = run_planning(task)
        first = _instructed(task, outcome, "storage")
        other = _instructed(task, outcome, "second")
        for slot in range(16):
            assert first[slot][0] == BatteryOperationMode.NON_EXPORT
            assert other[slot][0] == BatteryOperationMode.NON_EXPORT
            assert first[slot][2] is not None
            assert first[slot][2] == other[slot][2]

    @pytest.mark.asyncio
    async def test_a_battery_at_its_reserve_is_held_where_pv_covers_the_load(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Nothing to discharge in the forecast: still a hold at the planned import."""
        forecasts = _forecasts([0.000310] * 48)
        forecasts["pv_forecast_wh"] = [1000.0 if 6 <= hour < 8 else 0.0 for hour in range(48)]
        task = await resolve_task(
            config_eos,
            _devices(
                {
                    "reserve_soc_percentage": 40,
                    "reserve_soc_time_windows": DAY_WINDOW,
                    **SHAVING,
                }
            ),
            {"storage": 40.0},
            horizon=24,
            forecasts=forecasts,
            start=f"{DAY}T06:00:00+01:00",
        )
        outcome = run_planning(task)
        planned_w = float(outcome.result.grid_import_wh[0]) / task.problem.slot_duration_h
        assert planned_w < 10.0
        assert float(outcome.result.discharge_raw_wh[0, 0]) == pytest.approx(0.0, abs=1e-6)
        mode, _, threshold = _instructed(task, outcome)[0]
        assert mode == BatteryOperationMode.NON_EXPORT
        assert threshold == reserve_import_threshold_w(planned_w)

    @pytest.mark.asyncio
    async def test_the_threshold_is_a_power_also_in_a_first_slot_already_running(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The energy of the part of the first slot still ahead is not read as a full slot."""
        task, outcome = await _plan(
            config_eos,
            soc=40.0,
            start=f"{DAY}T06:20:00+01:00",
            prices=[0.000310] * 48,
            battery={
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": DAY_WINDOW,
                **SHAVING,
            },
        )
        assert task.grid.first_slot_fraction == pytest.approx(2.0 / 3.0)
        rows = _instructed(task, outcome)
        assert rows[0][0] == BatteryOperationMode.NON_EXPORT
        assert rows[0][2] == rows[1][2]

    @pytest.mark.asyncio
    async def test_a_vehicle_counts_with_its_charge_power(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A vehicle that is full after a part of the slot draws more than the mean of the slot.

        With the mean import as threshold the held battery would feed the vehicle from the
        reserve while it charges.
        """
        vehicle = {
            "profile_adjustment": {"nominal_capacity_wh": 60000, "max_charge_power_w": 7000},
            "charge_rates": [0.0, 1.0],
            "min_soc_percentage": 100,
            "min_soc_max_duration_h": 2.0,
        }
        task = await resolve_task(
            config_eos,
            {
                **_devices(
                    {
                        "reserve_soc_percentage": 40,
                        "reserve_soc_time_windows": DAY_WINDOW,
                        **SHAVING,
                    }
                ),
                "electric_vehicles": {"car": vehicle},
            },
            {"storage": 40.0, "car": 97.0},
            horizon=24,
            forecasts=_forecasts([0.000310] * 48),
            start=f"{DAY}T06:00:00+01:00",
        )
        outcome = run_planning(task)
        charging = np.flatnonzero(outcome.plan.vehicle_charge[0] > 0.0)
        assert len(charging) == 1
        slot = int(charging[0])
        result = outcome.result
        mean_w = float(result.grid_import_wh[slot]) / task.problem.slot_duration_h
        assert float(result.charge_raw_wh[1, slot]) < 7000.0  # full before the slot ends
        mode, _, threshold = _instructed(task, outcome)[slot]
        assert mode == BatteryOperationMode.NON_EXPORT
        assert threshold is not None and threshold > 7000.0 > mean_w

    @pytest.mark.asyncio
    async def test_an_export_to_the_grid_keeps_its_instruction(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Only "discharge for the house" becomes a hold; an export is no house load."""
        task = await resolve_task(
            config_eos,
            _devices(
                {
                    "reserve_soc_percentage": 40,
                    "reserve_soc_time_windows": DAY_WINDOW,
                    **SHAVING,
                }
            ),
            {"storage": 45.0},
            horizon=24,
            forecasts=_forecasts([0.000310] * 48),
            start=f"{DAY}T06:00:00+01:00",
        )
        plan = repair_plan(task.problem, Plan.idle(task.problem), task.space, task.search)
        plan.battery_discharge_limit[0, 0] = 1.0
        plan.battery_pv_charge[0, 0] = 0.0
        plan.battery_export[0, 0] = 1.0
        mode, factor, threshold = _instructed(task, energy_management_plan_of(task, plan))[0]
        assert (mode, factor) == (BatteryOperationMode.GRID_SUPPORT_EXPORT, 1.0)
        assert threshold is not None

    @pytest.mark.asyncio
    async def test_a_battery_held_without_pv_charging_is_idle(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The hold keeps the PV charge ceiling of the plan: none here, so IDLE."""
        task = await resolve_task(
            config_eos,
            _devices(
                {
                    "reserve_soc_percentage": 40,
                    "reserve_soc_time_windows": DAY_WINDOW,
                    "adapter_supports_pv_charge_limit": True,
                    **SHAVING,
                }
            ),
            {"storage": 40.0},
            horizon=24,
            forecasts=_forecasts([0.000310] * 48),
            start=f"{DAY}T06:00:00+01:00",
        )
        plan = repair_plan(task.problem, Plan.idle(task.problem), task.space, task.search)
        plan.battery_discharge_limit[0, :2] = 1.0
        plan.battery_pv_charge[0, 0] = 0.0
        plan.battery_pv_charge[0, 1] = 1.0
        rows = _instructed(task, energy_management_plan_of(task, plan))
        assert rows[0][0] == BatteryOperationMode.IDLE
        assert rows[1][0] == BatteryOperationMode.NON_EXPORT


class TestLoadMarginWithThreshold:
    """``reserve_mode = "load_margin"`` with an executor that applies the import threshold.

    The reserve stays a margin on the load forecast of the windows ahead: no floor, no import
    threshold of the reserve, no hold, also in the window the run starts in.
    """

    MARGIN_SHAVING: dict[str, Any] = {
        "reserve_soc_percentage": 40,
        "reserve_soc_time_windows": DAY_WINDOW,
        "reserve_mode": "load_margin",
        **SHAVING,
    }

    @pytest.mark.asyncio
    async def test_the_running_window_keeps_no_reserve(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A run at 10:00: today's window runs to slot 12, tomorrow's begins in slot 20."""
        task = await resolve_task(
            config_eos,
            _devices(self.MARGIN_SHAVING, None, None),
            {"storage": 60.0},
            horizon=24,
            forecasts=_forecasts(WINTER_PRICES, 1, 200.0),
            start=f"{DAY}T10:00:00+01:00",
        )
        assert task.problem.batteries[0].discharge_floor_pct is None
        assert task.objective.reserve_targets == (None,)
        # Tomorrow's window is planned as a margin on the load.
        margin = np.asarray(task.problem.load_margin_wh)
        assert margin[:20] == pytest.approx([0.0] * 20)
        assert (margin[20:] > 0.0).all()

    @pytest.mark.asyncio
    async def test_before_a_window_the_reserve_is_only_a_margin(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task = await resolve_task(
            config_eos,
            _devices(self.MARGIN_SHAVING, None, None),
            {"storage": 10.0},
            horizon=24,
            forecasts=_forecasts(WINTER_PRICES, 1, 200.0),
            start=f"{DAY}T00:00:00+01:00",
        )
        assert task.problem.batteries[0].discharge_floor_pct is None
        assert task.objective.reserve_targets == (None,)
        assert (np.asarray(task.problem.load_margin_wh)[6:22] > 0.0).all()

    @pytest.mark.asyncio
    async def test_the_instructions_carry_no_threshold_of_the_reserve(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """At the reserve inside a running window with one price: discharge allowed, no hold."""
        task, outcome = await _plan(
            config_eos,
            soc=40.0,
            start=f"{DAY}T06:00:00+01:00",
            prices=[0.000310] * 48,
            battery=self.MARGIN_SHAVING,
        )
        rows = _instructed(task, outcome)
        assert all(threshold is None for _, _, threshold in rows)
        assert rows[0][0] != BatteryOperationMode.NON_EXPORT

    @pytest.mark.parametrize(
        ("windows", "expected_wh"),
        [
            # The running window is listed first: it covers the evening window.
            (
                [("06:00", "16 hours"), ("17:00", "4 hours")],
                [0.0] * 4,
            ),
            # The evening window is listed first: it applies for its time, as with "window".
            (
                [("17:00", "4 hours"), ("06:00", "16 hours")],
                [750.0] * 4,
            ),
        ],
    )
    def test_a_window_inside_the_running_one_follows_the_order_of_the_windows(
        self, windows: list[tuple[str, str]], expected_wh: list[float]
    ) -> None:
        """06:00-22:00 runs at 10:00, 17:00-21:00 lies inside it (30 % of 10 kWh)."""
        sequence = ValueTimeWindowSequence.model_validate(
            {"windows": [{"start_time": start, "duration": length} for start, length in windows]}
        )
        margin = reserve_load_margin_wh(
            windows=sequence,
            reserve_percent=40.0,
            min_soc_percent=10.0,
            max_soc_percent=90.0,
            capacity_wh=10_000.0,
            slot0_datetime=to_datetime(f"{DAY}T10:00:00", in_timezone="Europe/Berlin"),
            start_slot=0,
            end_slot=24,
            slot_seconds=3600,
        )
        assert margin[:7] == pytest.approx([0.0] * 7)
        assert margin[7:11] == pytest.approx(expected_wh)
        assert margin[11:20] == pytest.approx([0.0] * 9)

    def test_a_window_that_starts_in_the_slot_the_running_one_ends_in_keeps_its_margin(
        self,
    ) -> None:
        """06:00-12:30 runs at 10:00, 12:30-14:30 follows with 4 kWh: 1 kWh from 12:00."""
        sequence = ValueTimeWindowSequence.model_validate(
            {
                "windows": [
                    {"start_time": "06:00", "duration": "6 hours 30 minutes"},
                    {"start_time": "12:30", "duration": "2 hours"},
                ]
            }
        )
        margin = reserve_load_margin_wh(
            windows=sequence,
            reserve_percent=50.0,
            min_soc_percent=10.0,
            max_soc_percent=90.0,
            capacity_wh=10_000.0,
            slot0_datetime=to_datetime(f"{DAY}T10:00:00", in_timezone="Europe/Berlin"),
            start_slot=0,
            end_slot=24,
            slot_seconds=3600,
        )
        assert margin[:2] == pytest.approx([0.0, 0.0])
        assert margin[2:5] == pytest.approx([1000.0, 2000.0, 1000.0])
        assert margin[5:20] == pytest.approx([0.0] * 15)  # tomorrow's 06:00 window from slot 20


class TestPlannedImportPower:
    """Grid import power the plan expects while its devices run."""

    @pytest.mark.asyncio
    async def test_an_appliance_started_right_away_counts_over_a_whole_slot(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Its first slot keeps the full energy also when only a part of the slot is ahead."""
        task = await resolve_task(
            config_eos,
            {
                **_devices(
                    {
                        "reserve_soc_percentage": 40,
                        "reserve_soc_time_windows": DAY_WINDOW,
                        **SHAVING,
                    }
                ),
                "home_appliances": {"washer": {"consumption_wh": 1500, "duration_h": 1}},
            },
            {"storage": 40.0},
            horizon=24,
            forecasts=_forecasts([0.000310] * 48),
            start=f"{DAY}T06:45:00+01:00",
        )
        problem = task.problem
        fraction = task.grid.first_slot_fraction
        assert fraction == pytest.approx(0.25)
        plan = repair_plan(problem, Plan.idle(problem), task.space, task.search)
        plan.appliance_starts[0, 0] = 0
        simulation = simulate(problem, plan)
        energy_wh = float(problem.appliances[0].run_energy_wh[0])
        rest_wh = float(simulation.grid_import_wh[0]) - energy_wh
        assert energy_wh == pytest.approx(1500.0)
        assert rest_wh == pytest.approx(200.0 * fraction, rel=0.1)
        # A load margin changes nothing in the corrected slot.
        margin = np.full(problem.slots, 1000.0 * fraction)
        padded = dataclasses.replace(
            problem, load_wh=problem.load_wh + margin, load_margin_wh=margin
        )
        assert planned_import_w(padded, plan, simulate(padded, plan))[0] == pytest.approx(
            planned_import_w(problem, plan, simulation)[0]
        )
        expected_w = rest_wh / fraction + energy_wh
        assert float(planned_import_w(problem, plan, simulation)[0]) == pytest.approx(expected_w)
        threshold = _instructed(task, energy_management_plan_of(task, plan, simulation))[0][2]
        assert threshold == reserve_import_threshold_w(expected_w)

    @pytest.mark.asyncio
    async def test_a_load_margin_is_not_part_of_the_planned_import(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The margin stands for another battery's reserve, not for consumption to expect."""
        task = await resolve_task(
            config_eos,
            _devices(
                {"reserve_soc_percentage": 40, "reserve_soc_time_windows": DAY_WINDOW, **SHAVING}
            ),
            {"storage": 40.0},
            horizon=24,
            forecasts=_forecasts([0.000310] * 48),
            start=f"{DAY}T06:00:00+01:00",
        )
        margin = np.full(task.problem.slots, 1000.0)
        problem = dataclasses.replace(
            task.problem, load_wh=task.problem.load_wh + margin, load_margin_wh=margin
        )
        plan = repair_plan(problem, Plan.idle(problem), task.space, task.search)
        simulation = simulate(problem, plan)
        hours = problem.slot_duration_h * slot_scale(problem)
        expected_w = np.maximum(simulation.grid_import_wh - margin, 0.0) / hours
        assert np.any(expected_w > 0.0)
        assert planned_import_w(problem, plan, simulation) == pytest.approx(expected_w)

    def test_a_load_margin_is_removed_before_the_import_limit(self) -> None:
        """A margin that the import limit cuts off is not subtracted a second time."""
        problem = _problem(
            1,
            (40.0,),
            load_wh=1500.0,
            load_margin_wh=np.array([1000.0]),
            grid=GridConnection(import_limit_w=1200.0),
            battery={"initial_soc_pct": 60.0, "peak_shaving": True},
        )
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_discharge_limit[0] = 0.0
        plan.battery_pv_charge[0] = 0.0
        simulation = simulate(problem, plan)

        assert planned_import_w(problem, plan, simulation) == pytest.approx([500.0])

    @pytest.mark.asyncio
    async def test_a_vehicle_charging_from_pv_surplus_adds_no_import(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Its charge power counts against the surplus of the slot, not on top of an import of 0."""
        vehicle = {
            "profile_adjustment": {"nominal_capacity_wh": 60000, "max_charge_power_w": 7000},
            "charge_rates": [0.0, 1.0],
            "min_soc_percentage": 100,
            "min_soc_max_duration_h": 2.0,
        }
        forecasts = _forecasts([0.000310] * 48)
        forecasts["pv_forecast_wh"] = [6000.0 if 6 <= hour < 9 else 0.0 for hour in range(48)]
        task = await resolve_task(
            config_eos,
            {
                **_devices(
                    {
                        "reserve_soc_percentage": 40,
                        "reserve_soc_time_windows": DAY_WINDOW,
                        **SHAVING,
                    },
                    {"profile_adjustment": {"nominal_power_w": 10000}},
                ),
                "electric_vehicles": {"car": vehicle},
            },
            {"storage": 45.0, "car": 97.0},
            horizon=24,
            forecasts=forecasts,
            start=f"{DAY}T06:00:00+01:00",
        )
        outcome = run_planning(task)
        charging = np.flatnonzero(outcome.plan.vehicle_charge[0] > 0.0)
        assert len(charging) == 1
        slot = int(charging[0])
        result = outcome.result
        assert float(result.charge_raw_wh[1, slot]) < 7000.0
        # The battery stores the surplus of the slot: nothing is fed in, nothing imported.
        assert float(result.battery_pv_charge_wh[0, slot]) > 0.0
        assert float(result.grid_import_wh[slot]) == pytest.approx(0.0, abs=1.0)
        # While the vehicle charges, PV covers all but 7000 + 200 - 6000 W.
        expected = planned_import_w(task.problem, outcome.plan, result)
        assert float(expected[slot]) == pytest.approx(1200.0, abs=50.0)

    def test_a_vehicle_limited_in_power_counts_with_its_mean(self) -> None:
        """It charges the whole slot with the reduced power: there is nothing above the mean."""
        vehicle = StorageParams(
            capacity_wh=60_000.0,
            initial_soc_pct=50.0,
            charging_efficiency=1.0,
            max_charge_power_w=7_000.0,
            charge_power_limit_w_by_soc=(3_000.0,) * 101,
            is_vehicle=True,
        )
        problem = _problem(2, None, vehicles=(vehicle,))
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_discharge_limit[0] = 0.0
        plan.vehicle_charge[0] = 1.0
        simulation = simulate(problem, plan)
        assert simulation.charge_raw_wh[1].tolist() == pytest.approx([3000.0, 3000.0])
        assert planned_import_w(problem, plan, simulation).tolist() == pytest.approx(
            (simulation.grid_import_wh / problem.slot_duration_h).tolist()
        )


class TestReserveLimitedSlots:
    """Slots in which the reserve limits what a battery gives the house."""

    def test_only_a_discharge_for_the_house_is_limited(self) -> None:
        """The reserve limits the slot that reaches it and the ones that start at it.

        An export to the grid is no house load: such a slot keeps its instruction.
        """
        problem = _problem(
            3,
            (40.0, 40.0, 40.0),
            battery={"initial_soc_pct": 45.0, "peak_shaving": True},
            direct_marketing=True,
        )
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_discharge_limit[0] = 1.0
        limited = reserve_limited_slots(problem, plan, simulate(problem, plan))
        assert limited.tolist() == [[True, True, True]]
        # Without threshold peak shaving the battery cannot be held without losing the reserve.
        plain = dataclasses.replace(
            problem, batteries=(dataclasses.replace(problem.batteries[0], peak_shaving=False),)
        )
        assert not reserve_limited_slots(plain, plan, simulate(plain, plan)).any()
        plan.battery_pv_charge[0] = 0.0
        plan.battery_export[0] = 1.0
        assert not reserve_limited_slots(problem, plan, simulate(problem, plan)).any()

    def test_every_battery_is_compared_with_only_its_own_floor(self) -> None:
        """Without all floors at once the first battery would take the load of the second."""
        first = StorageParams(
            capacity_wh=10_000.0,
            initial_soc_pct=42.0,
            min_soc_pct=10.0,
            charging_efficiency=1.0,
            discharging_efficiency=1.0,
            discharge_floor_pct=(40.0, 40.0),
            peak_shaving=True,
        )
        second = dataclasses.replace(first, capacity_wh=5_000.0)
        problem = _problem(
            2,
            None,
            batteries=(first, second),
            inverters=(
                InverterParams(10_000.0, 0, max_ac_charge_power_w=5_000.0),
                InverterParams(5_000.0, 1, max_ac_charge_power_w=3_000.0),
            ),
        )
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_discharge_limit[:] = 1.0
        simulation = simulate(problem, plan)
        # Both reach their reserve in the first slot and start the second one at it.
        assert simulation.discharge_raw_wh[:, 0].tolist() == pytest.approx([200.0, 100.0])
        limited = reserve_limited_slots(problem, plan, simulation)
        assert limited.tolist() == [[True, True], [True, True]]

    def test_a_battery_at_its_reserve_is_limited_without_a_load_to_cover(self) -> None:
        """Nothing to discharge in the forecast: still no "discharge for the house"."""
        problem = _problem(
            2,
            (40.0, 40.0),
            load_wh=0.0,
            battery={"initial_soc_pct": 40.0, "peak_shaving": True},
        )
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_discharge_limit[0] = 1.0
        limited = reserve_limited_slots(problem, plan, simulate(problem, plan))
        assert limited.tolist() == [[True, True]]


class TestBatteryImportThresholds:
    """Import thresholds of the reserve per battery and slot."""

    def test_a_floor_at_the_minimum_soc_is_no_reserve(self) -> None:
        """A used reserve of an empty battery keeps the minimum SoC: nothing to keep."""
        problem = _problem(
            2,
            (10.0, 10.0),
            battery={"initial_soc_pct": 10.0, "peak_shaving": True},
        )
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_discharge_limit[0] = 1.0
        simulation = simulate(problem, plan)
        limited = reserve_limited_slots(problem, plan, simulation)
        assert not limited.any()
        assert battery_import_thresholds(problem, plan, simulation) == [[None, None]]

    def test_every_reserve_slot_carries_the_planned_import(self) -> None:
        """Held or discharging for the house: the threshold is the planned import alone."""
        problem = _problem(
            2,
            (40.0, 40.0),
            battery={"initial_soc_pct": 80.0, "peak_shaving": True},
        )
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_discharge_limit[0, 0] = 0.0
        plan.battery_discharge_limit[0, 1] = 1.0
        simulation = simulate(problem, plan)
        limited = reserve_limited_slots(problem, plan, simulation)
        assert not limited.any()
        thresholds = battery_import_thresholds(problem, plan, simulation)
        # Held by the plan above the reserve: what the house draws beyond the plan.
        assert thresholds[0][0] == 1000.0
        # Discharging for the house: the battery covers the load, the threshold changes nothing.
        assert thresholds[0][1] == 0.0

    def test_grid_charging_carries_no_threshold_of_the_reserve(self) -> None:
        """An executor would cut the refill of the reserve for what the house draws meanwhile."""
        problem = _problem(
            2,
            (40.0, 40.0),
            battery={"initial_soc_pct": 30.0, "peak_shaving": True},
        )
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_grid_charge[0, 0] = 1.0
        plan.battery_discharge_limit[0] = 0.0
        plan.battery_pv_charge[0] = 1.0
        simulation = simulate(problem, plan)
        thresholds = battery_import_thresholds(problem, plan, simulation)
        # Charging in the first slot, held in the second one with the house on the grid.
        assert thresholds[0][0] is None
        assert thresholds[0][1] == reserve_import_threshold_w(1000.0)
        # The connection limit stays the threshold of the charging slot.
        limited_grid = dataclasses.replace(problem, grid=GridConnection(import_limit_w=9000.0))
        simulation = simulate(limited_grid, plan)
        thresholds = battery_import_thresholds(limited_grid, plan, simulation)
        assert thresholds[0] == [9000.0, reserve_import_threshold_w(1000.0)]

    def test_a_held_full_charge_carries_no_threshold_of_the_reserve(self) -> None:
        """Without grid charging the hold is a plain hold: the battery must still not discharge."""
        problem = _problem(
            2,
            (40.0, 40.0),
            battery={"initial_soc_pct": 100.0, "full_charge_hold_slots": 1, "peak_shaving": True},
            inverters=(InverterParams(10_000.0, 0, max_ac_charge_power_w=0.0),),
        )
        plan = repair_plan(problem, Plan.idle(problem))
        plan.battery_discharge_limit[0, 1] = 0.0
        simulation = simulate(problem, plan)
        thresholds = battery_import_thresholds(problem, plan, simulation)
        assert thresholds[0] == [None, reserve_import_threshold_w(1000.0)]


def test_held_start_soc_may_fall_by_the_passive_losses() -> None:
    """A battery that only holds its start SoC is not refilled for its standby power."""
    targets = reserve_targets(
        40.0, [True, True, False], start_soc_percent=15.0, passive_loss_percent=[1.0, 1.0, 1.0]
    )
    assert targets.floor_percent == (15.0, 15.0, 0.0)
    assert targets.required_percent == (0.0, 14.0, 13.0, 0.0)


def test_start_at_the_reserve_may_fall_by_the_passive_losses() -> None:
    """The first run of a window that starts at the reserve plans like the ones after it."""
    losses = [1.0] * 4
    window = [True, True, True, False]
    targets = reserve_targets(40.0, window, start_soc_percent=40.5, passive_loss_percent=losses)
    assert targets.floor_percent == (40.0, 40.0, 40.0, 0.0)
    assert targets.required_percent == (0.0, 39.5, 38.5, 37.5, 0.0)
    # A cheaper slot of the window makes up the loss for the expensive ones after it.
    refilled = reserve_targets(
        40.0,
        window,
        start_soc_percent=40.0,
        import_price_per_wh=[3e-4, 2e-4, 4e-4, 2e-4],
        round_trip_efficiency=0.9,
        passive_loss_percent=losses,
    )
    assert refilled.required_percent == (0.0, 39.0, 40.0, 40.0, 0.0)
    # Later windows are still ahead: their reserve is charged in time.
    later = reserve_targets(
        [40.0, 60.0, 0.0, 40.0],
        [True, True, False, True],
        start_soc_percent=40.0,
        passive_loss_percent=losses,
    )
    assert later.required_percent == (0.0, 60.0, 60.0, 40.0, 40.0)


@pytest.mark.parametrize(("start", "kept"), [(40.0, 40.0), (15.0, 15.0)])
def test_a_reserve_without_an_end_does_not_drain(start: float, kept: float) -> None:
    """Without a cheaper slot in or after the window nothing would ever make up the loss."""
    targets = reserve_targets(
        40.0,
        [True] * 3,
        start_soc_percent=start,
        import_price_per_wh=[3e-4] * 3,
        passive_loss_percent=[1.0] * 3,
    )
    assert targets.required_percent == (0.0, kept, kept, kept)


@pytest.mark.asyncio
@pytest.mark.parametrize("soc", [15.0, 40.0])
@pytest.mark.parametrize("losses", [(50.0, 0.0), (0.0, 0.5)])
async def test_passive_losses_are_not_bought_at_the_window_price(
    config_eos: ConfigEOS, fake_measurement: Any, soc: float, losses: tuple[float, float]
) -> None:
    """The run starts inside the first slot of the window, at or below the reserve."""
    store = get_profile_store()
    profile = store.load(BatteryProfileSettings, "generic-lfp")
    standby, self_discharge = losses
    update = {"standby_power_w": standby, "self_discharge_per_day": self_discharge}
    store.save("lossy", profile.model_copy(update=update))
    prices = [0.000250 if (hour % 24 < 6 or hour % 24 >= 22) else 0.000400 for hour in range(48)]
    _, outcome = await _plan(
        config_eos,
        soc=soc,
        start=f"{DAY}T18:30:00+01:00",
        prices=prices,
        battery={"reserve_soc_percentage": 40, "battery_profile": "lossy"},
    )
    assert outcome.plan.battery_grid_charge[0, :4].sum() == 0.0
    assert outcome.solution.objective["reserve_penalty_eur"] == pytest.approx(0.0, abs=1e-9)
    assert _soc(outcome)[12] >= 40.0 - 1e-6
