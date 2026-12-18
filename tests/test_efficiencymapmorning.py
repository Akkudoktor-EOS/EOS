"""A winter morning with quarter-hour prices that differ by tenths of a cent.

With an efficiency that does not depend on the power, full power in the cheapest quarter hour
is always a little cheaper than half the power in two: the plan charges with full power in
single quarter hours and not at all in between, and the full-power slots move with every
forecast. The efficiency curves of the device profiles prevent that, also where the profile
adjustment sets an efficiency: it scales the curve instead of flattening it.
"""

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.optimization.planner import run_planning

DIR_TESTDATA = Path(__file__).parent / "testdata"
# The data starts at 04:00; the forecasts of a request start at local midnight.
START = "2026-12-18T04:00:00+01:00"
SLOTS_BEFORE = 16
SLOTS = 192
RATED_CHARGE_KW = 24.0


def forecasts() -> dict[str, list[float]]:
    """Return the forecasts of the morning from midnight on for two days."""
    with (DIR_TESTDATA / "efficiencymap_morning.json").open("r") as handle:
        data = json.load(handle)

    def series(values: list[float], before: float, after: float) -> list[float]:
        filled = [before] * SLOTS_BEFORE + list(values)
        return filled + [after] * (SLOTS - len(filled))

    prices_ct = series(data["price_ct_per_kwh"], 45.0, 39.0)
    return {
        "pv_forecast_wh": series(data["pv_wh"], 0.0, 0.0),
        "total_load": series(data["load_wh"], 400.0, 400.0),
        "electricity_price_per_wh": [price_ct / 100_000.0 for price_ct in prices_ct],
        "feed_in_tariff_per_wh": [0.00007] * SLOTS,
    }


def devices(constant_efficiencies: bool) -> dict[str, Any]:
    """Return a 77 kWh battery with 24 kW in steps of 2.4 kW behind a 30 kW inverter."""
    battery: dict[str, Any] = {
        "nominal_capacity_wh": 77000,
        "max_charge_power_w": 24000,
        "max_discharge_power_w": 24000,
    }
    inverter: dict[str, Any] = {"nominal_power_w": 30000, "max_ac_charge_power_w": 26000}
    if constant_efficiencies:
        battery |= {"charge_efficiency": 0.95, "discharge_efficiency": 0.95}
        inverter |= {"ac_to_dc_efficiency": 0.96, "dc_to_ac_efficiency": 0.96}
    return {
        "batteries": {
            "storage": {
                "min_soc_percentage": 5,
                "charge_rates": [step / 10 for step in range(11)],
                "profile_adjustment": battery,
                "reserve_soc_percentage": 40,
                "reserve_soc_time_windows": {
                    "windows": [{"start_time": "06:00", "duration": "16 hours"}]
                },
            }
        },
        "inverters": {"inverter": {"battery_id": "storage", "profile_adjustment": inverter}},
        "grid_connection": {"import_limit_w": 28000},
    }


async def charge_kw(config_eos: ConfigEOS, constant_efficiencies: bool) -> np.ndarray:
    """Return the planned grid charge power per quarter hour from 04:00 on [kW]."""
    task = await resolve_task(
        config_eos,
        devices(constant_efficiencies),
        {"storage": 24.0},
        interval=900,
        horizon=19,
        forecasts=forecasts(),
        start=START,
    )
    outcome = run_planning(task)
    rated_kw = task.problem.batteries[0].max_charge_power_w / 1000.0
    assert rated_kw == pytest.approx(RATED_CHARGE_KW)
    return np.asarray(outcome.plan.battery_grid_charge[0] * rated_kw)


@pytest.mark.asyncio
class TestMorning:
    """The reserve of 40 % from 06:00 on needs about 13 kWh from the grid before."""

    @pytest.mark.parametrize("constant_efficiencies", [False, True])
    async def test_no_quarter_hour_charges_with_full_power(
        self, config_eos: ConfigEOS, fake_measurement: Any, constant_efficiencies: bool
    ) -> None:
        """The energy fits into three quarter hours at 60 % of the rated power."""
        charged = await charge_kw(config_eos, constant_efficiencies)
        assert charged[:8].sum() / 4 > 12.0
        assert charged.max() <= 0.6 * RATED_CHARGE_KW + 1e-6

    async def test_efficiencies_of_the_adjustment_plan_like_the_profiles(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The same quarter hours charge, with the same power."""
        profiles = await charge_kw(config_eos, False)
        constants = await charge_kw(config_eos, True)
        assert constants[:8].tolist() == pytest.approx(profiles[:8].tolist())
