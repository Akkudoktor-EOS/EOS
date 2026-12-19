"""Battery reserve as a margin on the load forecast (``reserve_mode = "load_margin"``).

The energy between the minimum SoC and the reserve of a battery is consumption the forecast may
miss inside the reserve windows. It is added to the load forecast, spread evenly over each
window; the plan then provides for it as for any other consumption. The battery has no discharge
floor, the objective no reserve penalty, and a run keeps nothing for the next one.

Tests marked "Schutztest" guard behaviour that must not change; they also pass without the
mode. All other tests fail without it.
"""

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
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.optimization.planner import run_planning
from akkudoktoreos.optimization.reserve import (
    default_reserve_time_windows,
    reserve_load_margin_wh,
)
from akkudoktoreos.utils.datetimeutil import to_datetime

# A fixed winter day without a daylight saving change.
DAY = "2026-11-20"
BERLIN = "Europe/Berlin"


def _windows(*windows: dict[str, Any]) -> ValueTimeWindowSequence:
    return ValueTimeWindowSequence.model_validate({"windows": list(windows)})


def _margin(
    windows: TimeWindowSequence,
    reserve: Optional[float] = 50.0,
    *,
    start_slot: int = 0,
    end_slot: int = 24,
    slot_seconds: float = 3600,
    day: str = f"{DAY}T00:00:00",
) -> list[float]:
    """Margin of a 10 kWh battery between 10 and 90 % [Wh]."""
    slot0 = to_datetime(day, in_timezone=BERLIN)
    return reserve_load_margin_wh(
        windows, reserve, 10.0, 90.0, 10_000.0, slot0, start_slot, end_slot, slot_seconds
    )


# ---------------------------------------------------------------------------
# The margin (pure function)
# ---------------------------------------------------------------------------


def test_the_reserve_energy_is_spread_evenly_over_the_window() -> None:
    """50 % with a minimum of 10 % of 10 kWh are 4 kWh; 06:00-22:00 are 16 hours."""
    margin = _margin(default_reserve_time_windows())
    assert margin[:6] == [0.0] * 6 and margin[22:] == [0.0] * 2
    assert margin[6:22] == pytest.approx([250.0] * 16)
    assert sum(margin) == pytest.approx(4000.0)


def test_a_quarter_hour_slot_carries_a_quarter_of_the_hour() -> None:
    margin = _margin(default_reserve_time_windows(), end_slot=96, slot_seconds=900)
    assert margin[24:88] == pytest.approx([62.5] * 64)
    assert sum(margin) == pytest.approx(4000.0)


def test_a_run_inside_the_window_plans_only_the_part_still_ahead() -> None:
    """From 14:00 eight of the sixteen hours are left: half of the margin."""
    margin = _margin(default_reserve_time_windows(), start_slot=14, end_slot=24)
    assert sum(margin) == pytest.approx(2000.0)
    assert margin[:8] == pytest.approx([250.0] * 8)


def test_a_window_over_midnight_keeps_its_share_per_hour() -> None:
    """22:00 for 8 hours: the hours after midnight belong to the window of the day before."""
    margin = _margin(_windows({"start_time": "22:00", "duration": "8 hours"}), end_slot=48)
    inside = [slot for slot, value in enumerate(margin) if value > 0.0]
    assert inside == [0, 1, 2, 3, 4, 5, 22, 23, 24, 25, 26, 27, 28, 29, 46, 47]
    assert [margin[slot] for slot in inside] == pytest.approx([500.0] * 16)


def test_the_value_of_a_window_sets_its_own_reserve() -> None:
    """The first window that contains a slot applies, as for the reserve itself."""
    windows = _windows(
        {"start_time": "06:00", "duration": "4 hours", "value": 30},
        {"start_time": "06:00", "duration": "16 hours"},
    )
    margin = _margin(windows)
    # 30 % are 2 kWh over 4 hours, 50 % are 4 kWh over 16 hours.
    assert margin[6:10] == pytest.approx([500.0] * 4)
    assert margin[10:22] == pytest.approx([250.0] * 12)


def test_no_margin_without_a_reserve_or_at_the_minimum_soc() -> None:
    assert sum(_margin(default_reserve_time_windows(), None)) == 0.0
    assert sum(_margin(default_reserve_time_windows(), 10.0)) == 0.0
    # A reserve below the minimum SoC of the resolved battery counts as the minimum.
    assert sum(_margin(default_reserve_time_windows(), 5.0)) == 0.0


def test_the_reserve_is_kept_within_the_soc_range() -> None:
    """A reserve above the maximum SoC of 90 % counts as 90 %: 8 kWh over 16 hours."""
    margin = _margin(default_reserve_time_windows(), 98.0)
    assert margin[6:22] == pytest.approx([500.0] * 16)


def test_the_margin_follows_local_time_across_the_daylight_saving_change() -> None:
    """On the 25 h day of the autumn change 06:00 local is 7 h after midnight."""
    margin = _margin(default_reserve_time_windows(), end_slot=25, day="2026-10-25T00:00:00+02:00")
    assert [slot for slot, value in enumerate(margin) if value > 0.0] == list(range(7, 23))
    assert sum(margin) == pytest.approx(4000.0)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def _settings(**values: Any) -> BatteriesCommonSettings:
    return BatteriesCommonSettings(device_id="storage", **values)


def test_the_reserve_mode_is_window_by_default() -> None:
    """Schutztest: the reserve keeps its behaviour unless the mode is set."""
    assert _settings().reserve_mode == "window"


def test_rejects_an_unknown_reserve_mode() -> None:
    with pytest.raises(ValidationError):
        _settings(reserve_mode="penalty")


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
MARGIN: dict[str, Any] = {"reserve_soc_percentage": 50, "reserve_mode": "load_margin"}

# A cheap night (00:00-05:00) and an expensive day.
NIGHT_PRICES = [0.000165 if hour % 24 < 5 else 0.000265 for hour in range(48)]


def _forecasts(prices: list[float], per_hour: int = 1, load_w: float = 200.0) -> dict[str, Any]:
    """Hourly prices from local midnight on the grid, no PV and a constant load."""
    slots = len(prices) * per_hour
    return {
        "pv_forecast_wh": [0.0] * slots,
        "total_load": [load_w / per_hour] * slots,
        "electricity_price_per_wh": [price for price in prices for _ in range(per_hour)],
        "feed_in_tariff_per_wh": [0.00007] * slots,
    }


async def _task(
    config_eos: ConfigEOS,
    battery: Optional[dict[str, Any]] = None,
    *,
    soc: float = 10.0,
    start: str = f"{DAY}T00:00:00+01:00",
    interval: int = 3600,
    prices: list[float] = NIGHT_PRICES,
) -> Any:
    devices = {
        "batteries": {"storage": {**BATTERY, **(battery or {})}},
        "inverters": {"inverter": INVERTER},
    }
    return await resolve_task(
        config_eos,
        devices,
        {"storage": soc},
        interval=interval,
        horizon=24,
        forecasts=_forecasts(prices, 3600 // interval),
        start=start,
    )


@pytest.mark.asyncio
async def test_the_margin_reaches_the_load_of_the_task(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task = await _task(config_eos, MARGIN)
    load = np.asarray(task.problem.load_wh)
    # 200 W of forecast load, and 4 kWh over the 16 hours of the default window on top.
    assert load[:6] == pytest.approx([200.0] * 6)
    assert load[6:22] == pytest.approx([450.0] * 16)
    assert load[22:] == pytest.approx([200.0] * 2)


@pytest.mark.asyncio
async def test_the_battery_has_no_floor_and_the_objective_no_reserve(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task = await _task(config_eos, MARGIN)
    assert task.problem.batteries[0].discharge_floor_pct is None
    assert task.objective.reserve_targets == (None,)
    outcome = run_planning(task)
    assert "reserve_penalty_eur" not in outcome.solution.objective


@pytest.mark.asyncio
async def test_the_current_slot_carries_the_part_of_its_margin_still_ahead(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """A run at 10:30 on hourly slots: half of the load and of the margin of slot 0."""
    task = await _task(config_eos, MARGIN, start=f"{DAY}T10:30:00+01:00")
    load = np.asarray(task.problem.load_wh)
    assert load[0] == pytest.approx(225.0)
    assert load[1] == pytest.approx(450.0)


@pytest.mark.asyncio
async def test_the_margin_of_two_batteries_adds_up(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = {
        "batteries": {
            "storage": {**BATTERY, **MARGIN},
            "storage2": {**BATTERY, **MARGIN, "reserve_soc_percentage": 30},
        },
        "inverters": {
            "inverter": INVERTER,
            "inverter2": {**INVERTER, "battery_id": "storage2"},
        },
    }
    task = await resolve_task(
        config_eos,
        devices,
        {"storage": 10, "storage2": 10},
        forecasts=_forecasts(NIGHT_PRICES),
        start=f"{DAY}T00:00:00+01:00",
    )
    # 4 kWh and 2 kWh over 16 hours on top of 200 W.
    assert np.asarray(task.problem.load_wh)[6:22] == pytest.approx([575.0] * 16)


@pytest.mark.asyncio
async def test_no_margin_without_a_window_in_the_horizon(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    outside = {"windows": [{"start_time": "06:00", "duration": "1 hour", "date": "2027-01-01"}]}
    task = await _task(config_eos, {**MARGIN, "reserve_soc_time_windows": outside})
    assert np.asarray(task.problem.load_wh) == pytest.approx([200.0] * 24)


@pytest.mark.asyncio
async def test_the_reserve_is_charged_in_the_cheap_night(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """The night charge covers the forecast load and the margin of the day."""
    without = run_planning(await _task(config_eos))
    margin = run_planning(await _task(config_eos, MARGIN))

    def charged(outcome: Any) -> float:
        return float(outcome.result.battery_grid_charge_ac_wh[0].sum())

    def charged_by_day(outcome: Any) -> float:
        return float(outcome.result.battery_grid_charge_ac_wh[0, 5:].sum())

    # About 4 kWh more into the battery, all of it at the night price.
    assert charged(margin) - charged(without) > 3500.0
    assert charged_by_day(margin) == 0.0 and charged_by_day(without) == 0.0


@pytest.mark.asyncio
async def test_no_window_slot_is_held_while_the_battery_covers_load_and_margin(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """A reserve of 30 % (2 kWh) and the forecast load of the day fit into the battery.

    The plan holds a battery only where its energy does not last for all slots of a price; a
    reserve it cannot provide for has that effect like any load above the capacity.
    """
    outcome = run_planning(await _task(config_eos, {**MARGIN, "reserve_soc_percentage": 30}))
    capacity = outcome.task.problem.batteries[0].capacity_wh
    for slot in range(6, 22):
        if outcome.result.soc_wh[0, slot] > 0.105 * capacity:
            assert outcome.plan.battery_discharge_limit[0, slot] > 0.0, slot


@pytest.mark.asyncio
async def test_a_used_reserve_is_not_refilled_at_the_day_price(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """A run at 15:00 with an empty battery: buying for the margin would only add losses."""
    outcome = run_planning(await _task(config_eos, MARGIN, start=f"{DAY}T15:00:00+01:00"))
    day_slots = 9  # 15:00 ... 24:00 at the day price
    assert float(outcome.result.battery_grid_charge_ac_wh[0, :day_slots].sum()) == 0.0


@pytest.mark.asyncio
async def test_the_window_mode_plans_without_a_margin(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Schutztest: the reserve of the default mode stays a floor, the load is the forecast."""
    task = await _task(config_eos, {"reserve_soc_percentage": 50})
    assert np.asarray(task.problem.load_wh) == pytest.approx([200.0] * 24)
    assert task.problem.batteries[0].discharge_floor_pct is not None
