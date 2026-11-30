"""A former import limit of an inverter is the limit of peak shaving and of the fine steps."""

from typing import Any

import numpy as np
import pytest
from test_requestfixtures import fake_measurement_fixture  # noqa: F401  (registers the fixture)
from test_requestfixtures import (
    BATTERY,
    INVERTER,
    resolve_task,
)

from akkudoktoreos.config import configmigrate
from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.emplan import FRBCInstruction
from akkudoktoreos.optimization.kernel import Plan, simulate
from akkudoktoreos.optimization.objective import Objective
from akkudoktoreos.optimization.search import SearchSettings
from akkudoktoreos.optimization.search.actions import battery_actions
from akkudoktoreos.optimization.solution import energy_management_plan_of

LIMIT_W = 5010.0
# Large enough to be charged in both slots.
BIG = {"nominal_capacity_wh": 20000, "max_charge_power_w": 5000}
SWITCHES = {"adapter_supports_peak_shaving": True, "charge_power_step_w": 100}


@pytest.mark.parametrize("source", ["new", "file", "client"])
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.asyncio
async def test_the_lowest_former_limit_applies(
    enabled: bool,
    source: str,
    config_eos: ConfigEOS,
    fake_measurement: Any,  # noqa: F811
) -> None:
    former = {"max_grid_import_power_w": LIMIT_W}
    battery = {"device_id": "bat1", **BATTERY, "profile_adjustment": BIG}
    devices: dict[str, Any] = {
        "batteries": {"bat1": {**battery, **(SWITCHES if enabled else {})}},
        "inverters": {"inv1": {"device_id": "inv1", **INVERTER}},
        "grid_connection": {"import_limit_w": LIMIT_W if source == "new" else 6000.0},
    }
    if source == "file":
        devices["inverters"]["inv1"] |= former
        devices = configmigrate.migrate_file_data({"devices": devices})["devices"]
    elif source == "client":
        config_eos.merge_settings_from_dict({"devices": devices})
        config_eos.set_nested_value("devices/inverters/inv1/max_grid_import_power_w", LIMIT_W)
        devices = {}
    forecasts = {
        "pv_forecast_wh": [0.0] * 48,
        "total_load": [7000.0, 1000.0] * 24,
        "electricity_price_per_wh": [0.0003] * 48,
        "feed_in_tariff_per_wh": [0.0] * 48,
    }
    task = await resolve_task(config_eos, devices, {"bat1": 55}, forecasts=forecasts, horizon=2)
    problem = task.problem
    assert problem.grid.import_limit_w == LIMIT_W
    assert problem.load_wh.tolist() == [7000.0, 1000.0]

    # Held and charged from the grid at full power in both slots.
    plan = Plan.idle(problem)
    plan.battery_discharge_limit[:] = 0.0
    plan.battery_pv_charge[:] = 1.0
    plan.battery_grid_charge[:] = 1.0
    grid_import = simulate(problem, plan).grid_import_wh
    if enabled:
        np.testing.assert_allclose(grid_import, [LIMIT_W, LIMIT_W])
    else:
        assert grid_import[0] > LIMIT_W

    # In the second slot 4010 W are left. After the losses of the inverter these are 3800 W
    # with the steps (a level of 0.76) and 3750 W with the rates (0.75).
    plan.battery_grid_charge[:] = 0.0
    actions = battery_actions(problem, Objective(problem), SearchSettings(), plan, 0)
    allowed = actions.values[1][actions.valid[1] > 0, 0]
    assert (0.76 in allowed.round(9).tolist()) is enabled

    instructions = [
        instruction
        for instruction in energy_management_plan_of(task, plan).instructions
        if instruction.resource_id == "bat1"
    ]
    thresholds = set()
    for instruction in instructions:
        assert isinstance(instruction, FRBCInstruction)
        thresholds.add(instruction.peak_shaving_threshold_w)
    assert thresholds == {LIMIT_W if enabled else None}
