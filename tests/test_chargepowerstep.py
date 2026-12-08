"""``charge_power_step_w``: fill the grid import limit in fine steps.

Only the simulated import counts here, not the formula of the action table.
"""

from dataclasses import replace
from typing import Any, Optional

import numpy as np
import pytest
from pydantic import ValidationError
from test_kernelinvariants import battery, make_problem, vehicle
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
)
from test_solutioncolumns import task_of

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.optimization.kernel import (
    GridConnection,
    Plan,
    PlanningProblem,
    simulate,
)
from akkudoktoreos.optimization.objective import (
    Objective,
    ObjectiveSettings,
    VehicleTarget,
)
from akkudoktoreos.optimization.search import (
    DeviceSearch,
    SearchSettings,
    check_plan,
    repair_plan,
)
from akkudoktoreos.optimization.search.actions import (
    COL_GRID,
    battery_actions,
    planned_levels,
    vehicle_actions,
)

LIMIT_W = 4000.0
STEP_W = 100.0
CURVE = ((0.05, 0.85), (0.3, 0.97), (1.0, 0.93))


def site(
    step_w: Optional[float] = STEP_W,
    limit_w: Optional[float] = LIMIT_W,
    curve: bool = False,
    ac_limit_w: Optional[float] = None,
) -> PlanningProblem:
    """16 slots with 600 W to 3600 W load; nothing is full. Each device can exceed the limit."""
    unit = battery(60000.0, 20.0, max_charge_power_w=6000.0, charge_power_step_w=step_w)
    car = vehicle(
        10.0, max_charge_power_w=11000.0, charge_rates=(0.0, 0.2, 1.0), charge_power_step_w=step_w
    )
    inverter = InverterParams(
        max_power_w=8000.0,
        battery_index=0,
        dc_to_ac_efficiency=0.96,
        ac_to_dc_efficiency=0.95,
        ac_to_dc_efficiency_curve=CURVE if curve else None,
        max_ac_charge_power_w=ac_limit_w,
    )
    problem = make_problem(
        (unit,),
        (car,),
        inverters=(inverter,),
        grid=GridConnection(limit_w, None),
        first_slot_fraction=0.6,
    )
    slot_h = problem.slot_duration_h
    load = np.linspace(600.0, 3600.0, 16) * slot_h
    load[0] *= 0.6
    return replace(
        problem,
        pv_wh=np.zeros(16),
        load_wh=load,
        import_price_per_wh=np.where(np.arange(16) < 8, 1e-4, 4e-4),
        feed_in_tariff_per_wh=np.zeros(16),
    )


def held(problem: PlanningProblem) -> Plan:
    """The battery neither charges from the grid nor discharges."""
    plan = Plan.idle(problem)
    plan.battery_discharge_limit[:] = 0.0
    plan.battery_pv_charge[:] = 1.0
    return plan


def filled(problem: PlanningProblem, device: str) -> tuple[np.ndarray, np.ndarray]:
    """Return the fill levels of a device and the import above the load with them [W]."""
    plan = held(problem)
    if device == "battery":
        table = battery_actions(problem, Objective(problem), SearchSettings(), plan, 0)
    else:
        table = vehicle_actions(problem, plan, 0)
    fill = table.values[:, -1, COL_GRID]
    if device == "battery":
        plan.battery_grid_charge[0] = fill
    else:
        plan.vehicle_charge[0] = fill
    result = simulate(problem, plan)
    scale = np.ones(problem.slots)
    scale[0] = problem.first_slot_fraction
    return fill, result.grid_import_wh / (problem.slot_duration_h * scale)


@pytest.mark.parametrize("curve", [False, True])
def test_a_battery_fills_the_limit_up_to_one_step(curve: bool) -> None:
    fill, import_w = filled(site(curve=curve), "battery")
    assert np.all(import_w <= LIMIT_W + 1e-6)
    # One more step, with the worst efficiency, would not have fitted.
    below = fill > 0.1  # the smallest charge rate is 0.25, see below
    assert below.any()
    assert np.all(import_w[below] + STEP_W / 0.85 > LIMIT_W)
    power = fill * 6000.0 / STEP_W
    listed = np.isin(fill, (0.0, 0.25, 0.5, 0.75, 1.0))
    np.testing.assert_allclose(power[~listed], np.round(power[~listed]), atol=1e-6)
    assert (~listed).any()
    # Below the smallest charge rate the battery does not charge.
    assert np.all((fill == 0.0) | (fill >= 0.25))
    assert (fill == 0.0).any()


def test_the_ac_charge_limit_of_the_inverter_still_counts() -> None:
    """The limit of 1500 W caps the energy of higher levels, so they all fit."""
    fill, import_w = filled(site(ac_limit_w=1500.0), "battery")
    assert np.all(import_w <= LIMIT_W + 1e-6)
    roomy = np.linspace(600.0, 3600.0, 16) + 1500.0 <= LIMIT_W
    assert set(fill[roomy]) == {1.0}


def test_a_vehicle_fills_the_limit_but_not_below_its_smallest_rate() -> None:
    fill, import_w = filled(site(), "vehicle")
    assert np.all(import_w <= LIMIT_W + 1e-6)
    charging = fill > 0.0
    assert charging.any() and not charging.all()
    assert np.all(fill[charging] >= 0.2)
    assert np.all(import_w[charging] + STEP_W > LIMIT_W)


def test_with_peak_shaving_the_vehicle_still_comes_first() -> None:
    """The vehicle gets its fine step as if the battery did not charge. Only that one is cut."""
    plain = site()
    problem = replace(plain, batteries=(replace(plain.batteries[0], peak_shaving=True),))
    plan = held(problem)
    expected = vehicle_actions(problem, plan, 0).values[:, -1, COL_GRID]
    assert set(expected) - {0.0, 0.2, 1.0}
    plan.battery_grid_charge[0] = 1.0
    table = vehicle_actions(problem, plan, 0)
    np.testing.assert_array_equal(table.values[:, -1, COL_GRID], expected)
    plan.vehicle_charge[0] = expected
    result = simulate(problem, plan)
    scale = np.ones(problem.slots)
    scale[0] = problem.first_slot_fraction
    hours = problem.slot_duration_h * scale
    assert result.total_import_excess_wh <= 1e-6
    np.testing.assert_allclose(result.charge_raw_wh[1] / hours, expected * 11000.0, atol=1e-6)
    np.testing.assert_allclose(result.grid_import_wh / hours, LIMIT_W, atol=1e-6)


@pytest.mark.parametrize(("limit_w", "charged_wh"), [(2300.0, 2100.0), (None, 1500.0)])
def test_a_nearly_full_battery_falls_back_to_a_fine_step(
    limit_w: Optional[float], charged_wh: float
) -> None:
    """2100 Wh are missing. Without a limit it falls back to the charge rates as before."""
    unit = battery(
        6000.0,
        65.0,
        max_soc_pct=100.0,
        charging_efficiency=1.0,
        max_charge_power_w=6000.0,
        charge_power_step_w=STEP_W,
    )
    problem = replace(
        make_problem(
            (unit,),
            inverters=(InverterParams(max_power_w=8000.0, battery_index=0),),
            grid=GridConnection(limit_w, None),
        ),
        slot_duration_h=1.0,
        pv_wh=np.zeros(1),
        load_wh=np.zeros(1),
        import_price_per_wh=np.full(1, 1e-4),
        feed_in_tariff_per_wh=np.zeros(1),
    )
    plan = held(problem)
    plan.battery_grid_charge[0] = 2300.0 / 6000.0
    result = simulate(problem, plan)
    np.testing.assert_allclose(result.charge_raw_wh[0], [charged_wh], atol=1e-6)


def test_the_search_uses_the_steps_and_costs_no_more() -> None:
    settings = ObjectiveSettings(vehicle_targets=(VehicleTarget(20.0, 16),))

    def solve(problem: PlanningProblem) -> Any:
        return DeviceSearch(problem, Objective(problem, settings)).solve()

    fine, coarse = solve(site()), solve(site(step_w=None))
    assert fine.violations == [] and coarse.violations == []
    assert fine.objective.total_eur < coarse.objective.total_eur - 1e-3
    used = {*fine.plan.battery_grid_charge[0], *fine.plan.vehicle_charge[0]}
    assert used - {0.0, 0.2, 0.25, 0.5, 0.75, 1.0}
    assert simulate(site(), fine.plan).total_import_excess_wh <= 1e-6


def test_without_a_limit_or_a_step_nothing_changes() -> None:
    rates = (0.25, 0.5, 0.75, 1.0)
    for problem in (site(limit_w=None), site(step_w=None)):
        assert planned_levels(problem, problem.batteries[0]) == rates
    free, plain = site(limit_w=None), site(step_w=None, limit_w=None)
    found = [DeviceSearch(problem, Objective(problem)).solve() for problem in (free, plain)]
    assert found[0].objective.total_eur == found[1].objective.total_eur
    for name in ("battery_grid_charge", "vehicle_charge", "battery_discharge_limit"):
        np.testing.assert_array_equal(getattr(found[0].plan, name), getattr(found[1].plan, name))


def test_a_fine_level_of_the_last_plan_stays_valid() -> None:
    """Otherwise a level below the limit could be rounded up to one above it."""
    problem = site()
    plan = held(problem)
    plan.battery_grid_charge[0, 0] = 2300.0 / 6000.0
    plan.vehicle_charge[0, 1] = 2300.0 / 11000.0
    assert check_plan(problem, plan) == []
    repaired = repair_plan(problem, plan)
    np.testing.assert_allclose(repaired.battery_grid_charge, plan.battery_grid_charge, atol=1e-9)
    np.testing.assert_allclose(repaired.vehicle_charge, plan.vehicle_charge, atol=1e-9)
    assert len(check_plan(site(step_w=None), plan)) == 2


@pytest.mark.asyncio
async def test_the_setting_reaches_the_planning_task(
    config_eos: ConfigEOS,
    fake_measurement: Any,
) -> None:
    assert (await task_of(config_eos, 3600)).problem.batteries[0].charge_power_step_w is None
    task = await task_of(config_eos, 3600, charge_power_step_w=230)
    assert task.problem.batteries[0].charge_power_step_w == 230.0
    for value in (0, -100, 5, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            BatteriesCommonSettings(charge_power_step_w=value)
