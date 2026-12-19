"""A day with the reserve as a load margin, planned every hour and run against the real load.

Each run plans from the measured state of charge; its first slot is then simulated with the load
that really occurs, which may contain consumption the forecast does not. The cost of the day is
what the grid really delivered, less the energy left in the battery at the night price.

A cheap night (16.5 ct until 05:00) and an expensive day (26.5 ct), no PV, 200 W of forecast
load, a 10 kWh battery. The reserve is 50 % (4 kWh above the minimum of 10 %) from 05:00 to
24:00.
"""

import dataclasses
from typing import Any, Optional

import numpy as np
import pytest
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.optimization.kernel import simulate
from akkudoktoreos.optimization.planner import run_planning, warm_start_of
from akkudoktoreos.utils.datetimeutil import to_datetime

DAY = "2026-11-20"
BERLIN = "Europe/Berlin"
NIGHT_EUR_PER_WH = 0.000165
DAY_EUR_PER_WH = 0.000265
LOAD_W = 200.0
CAPACITY_WH = 10_000.0

BATTERY: dict[str, Any] = {
    "min_soc_percentage": 10,
    "charge_rates": [0.0, 0.25, 0.5, 0.75, 1.0],
    "profile_adjustment": {"nominal_capacity_wh": CAPACITY_WH, "max_charge_power_w": 5000},
}
INVERTER: dict[str, Any] = {
    "battery_id": "storage",
    "profile_adjustment": {"nominal_power_w": 10000},
}
MARGIN: dict[str, Any] = {
    "reserve_soc_percentage": 50,
    "reserve_soc_time_windows": {"windows": [{"start_time": "05:00", "duration": "19 hours"}]},
    "reserve_mode": "load_margin",
}
FORECASTS: dict[str, Any] = {
    "pv_forecast_wh": [0.0] * 72,
    "total_load": [LOAD_W] * 72,
    "electricity_price_per_wh": [
        NIGHT_EUR_PER_WH if hour % 24 < 5 else DAY_EUR_PER_WH for hour in range(72)
    ],
    "feed_in_tariff_per_wh": [0.00007] * 72,
}


@dataclasses.dataclass
class Day:
    """What a day really cost and how the battery was used."""

    cost_eur: float
    final_soc_pct: float
    day_price_import_wh: float
    day_price_charge_wh: float

    @property
    def net_eur(self) -> float:
        """Cost less the energy left above the minimum SoC at the night price [EUR]."""
        left_wh = (self.final_soc_pct - 10.0) / 100.0 * CAPACITY_WH
        return self.cost_eur - left_wh * NIGHT_EUR_PER_WH


async def _day(
    config_eos: ConfigEOS,
    battery: Optional[dict[str, Any]] = None,
    unexpected_wh: Optional[dict[int, float]] = None,
) -> Day:
    """Plan every hour from midnight and run the first slot against the real load."""
    devices = {
        "batteries": {"storage": {**BATTERY, **(battery or {})}},
        "inverters": {"inverter": INVERTER},
    }
    midnight = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
    soc = 10.0
    previous = None
    day = Day(0.0, soc, 0.0, 0.0)
    for hour in range(24):
        task = await resolve_task(
            config_eos,
            devices,
            {"storage": soc},
            horizon=24,
            forecasts=FORECASTS,
            start=midnight.add(hours=hour).isoformat(),
            extra={"prediction": {"hours": 72}},
        )
        outcome = run_planning(task, previous)
        real = np.asarray(outcome.task.problem.load_wh, dtype=float).copy()
        real[0] = LOAD_W + (unexpected_wh or {}).get(hour, 0.0)
        result = simulate(dataclasses.replace(outcome.task.problem, load_wh=real), outcome.plan)
        day.cost_eur += float(result.cost_eur[0] - result.revenue_eur[0])
        if hour >= 5:
            day.day_price_import_wh += float(result.grid_import_wh[0])
            day.day_price_charge_wh += float(result.battery_grid_charge_ac_wh[0, 0])
        previous = warm_start_of(outcome.task, outcome.plan)
        soc = float(result.soc_wh[0, 1] / CAPACITY_WH * 100.0)
    day.final_soc_pct = soc
    return day


@pytest.mark.asyncio
async def test_unexpected_consumption_is_covered_from_the_night_charge(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """2 kWh more at 15:00: without a reserve they are missing in the evening."""
    unexpected = {15: 2000.0}
    without = await _day(config_eos, None, unexpected)
    margin = await _day(config_eos, MARGIN, unexpected)
    # Without a reserve the evening is imported at the day price; with the margin nothing is.
    assert without.day_price_import_wh > 1500.0
    assert margin.day_price_import_wh < 100.0
    # 1.39 instead of 1.47 EUR: the night price and the losses instead of the day price.
    assert margin.net_eur < without.net_eur - 0.05


@pytest.mark.asyncio
async def test_a_day_as_forecast_costs_only_the_losses_of_the_reserve(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Nothing unexpected: the reserve stays in the battery, bought at the night price."""
    without = await _day(config_eos)
    margin = await _day(config_eos, MARGIN)
    assert margin.final_soc_pct > without.final_soc_pct + 30.0
    assert margin.day_price_charge_wh == 0.0
    # 1.06 instead of 0.97 EUR: the losses of 4 kWh more through the battery.
    assert 0.0 < margin.net_eur - without.net_eur < 0.12
