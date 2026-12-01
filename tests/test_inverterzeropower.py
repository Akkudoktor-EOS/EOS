"""An inverter whose profile allows no power (e.g. because it is too hot) is planned with 0 W.

Its limit is never replaced by the one at another temperature. The simulation, the objective, the
search and both interfaces work with it, also if no inverter has any power.
"""

from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient
from test_kernelinvariants import battery, make_problem, random_plan, vehicle
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_ohmrakel42ems import (
    SIMPLE_DEVICES,
    SIMPLE_SOC,
    START,
    configure,
)
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.settings.inverterresolution import InverterOperatingPoint
from akkudoktoreos.devices.settings.invertersettings import InverterCommonSettings
from akkudoktoreos.optimization.kernel import (
    Plan,
    PlanningProblem,
    simulate,
    simulate_batch,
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
    shift_plan,
)
from akkudoktoreos.optimization.solution import battery_operation

CURVE = ((0.0, 0.85), (0.5, 0.96), (1.0, 0.95))


def site(powers: tuple[float, ...], batteries: int = 1, curve: bool = True) -> PlanningProblem:
    """The first inverters have a battery each, the others only PV; the first one has curves."""
    inverters = tuple(
        InverterParams(
            max_power_w=power,
            battery_index=index if index < batteries else None,
            dc_to_ac_efficiency=0.95,
            ac_to_dc_efficiency=0.94,
            dc_to_ac_efficiency_curve=CURVE if curve and index == 0 else None,
            ac_to_dc_efficiency_curve=CURVE if curve and index == 0 else None,
            max_ac_charge_power_w=min(power, 3500.0),
        )
        for index, power in enumerate(powers)
    )
    problem = make_problem(
        tuple(battery(soc=50.0 + 20.0 * index) for index in range(batteries)),
        (vehicle(20.0),),
        inverters=inverters,
        first_slot_fraction=0.6,
    )
    return replace(
        problem,
        pv_wh=problem.pv_wh[32:48],
        load_wh=problem.load_wh[32:48],
        import_price_per_wh=problem.import_price_per_wh[32:48],
        feed_in_tariff_per_wh=problem.feed_in_tariff_per_wh[32:48],
    )


# The power of each inverter, the number of batteries and whether the first one has curves.
SITES: list[tuple[tuple[float, ...], int, bool]] = [
    ((0.0,), 1, False),
    ((0.0,), 1, True),
    ((0.0,), 0, True),
    ((0.0, 0.0), 2, True),
    ((0.0, 3000.0), 1, True),
    ((3000.0, 0.0), 1, True),
    ((0.0, 3000.0), 2, True),
    ((3000.0, 0.0), 2, True),
    ((0.0, 0.0, 0.0), 2, True),
    ((0.0, 0.0, 3000.0), 2, True),
]


@pytest.mark.parametrize(("powers", "batteries", "curve"), SITES)
@pytest.mark.parametrize("seed", range(4))
def test_no_ac_energy_passes_an_inverter_without_power(
    powers: tuple[float, ...], batteries: int, curve: bool, seed: int
) -> None:
    problem = site(powers, batteries, curve)
    plan = random_plan(problem, seed)
    plan.vehicle_charge[:] = np.random.default_rng(seed).choice([0.0, 0.5, 1.0], problem.slots)
    result = simulate(problem, plan)
    assert np.isfinite(result.total_balance_eur)
    assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-9
    for inverter in problem.inverters:
        if inverter.max_power_w == 0.0 and inverter.battery_index is not None:
            index = inverter.battery_index
            assert result.battery_discharge_ac_wh[index].sum() == 0.0
            assert result.battery_grid_charge_ac_wh[index].sum() == 0.0
            assert result.discharge_raw_wh[index].sum() == 0.0
    if sum(powers) == 0.0:
        assert result.grid_export_wh.sum() == 0.0
        np.testing.assert_allclose(result.grid_import_wh, result.load_wh, rtol=0, atol=1e-9)
    # A tiny power gives the same flows, so there is no jump at zero.
    tiny = simulate(site(tuple(max(power, 1e-9) for power in powers), batteries, curve), plan)
    for name in ("grid_import_wh", "grid_export_wh", "soc_wh", "battery_pv_charge_wh"):
        np.testing.assert_allclose(getattr(result, name), getattr(tiny, name), rtol=0, atol=1e-4)
    batch = simulate_batch(problem, [plan, plan])
    np.testing.assert_allclose(batch.total_balance_eur, result.total_balance_eur, atol=1e-9)


@pytest.mark.parametrize(("powers", "batteries", "curve"), SITES)
def test_the_search_plans_an_inverter_without_power(
    powers: tuple[float, ...], batteries: int, curve: bool
) -> None:
    """From scratch and from the last plan, with all pair moves and a refined search."""
    problem = site(powers, batteries, curve)
    pairs = ("eb", "bb") if len(problem.batteries) > 1 else ("eb",)
    settings = SearchSettings(pair_moves=pairs, refine_factor=2, random_starts=1)
    chosen = ObjectiveSettings(vehicle_targets=(VehicleTarget(25.0, 12),))
    objective = Objective(problem, chosen)
    search = DeviceSearch(problem, objective, settings=settings)
    cold = search.solve()
    start = shift_plan(problem, cold.plan, 1)
    warm = DeviceSearch(problem, objective, settings=settings).solve(start)
    for found in (cold, warm):
        assert found.violations == []
        assert check_plan(problem, found.plan, search.space, settings) == []
        assert np.isfinite(found.objective.total_eur)
        result = simulate(problem, found.plan)
        for inverter in problem.inverters:
            if inverter.max_power_w == 0.0 and inverter.battery_index is not None:
                assert result.battery_discharge_ac_wh[inverter.battery_index].sum() == 0.0
                assert result.battery_grid_charge_ac_wh[inverter.battery_index].sum() == 0.0
                # The controls do not ask for it either.
                assert not found.plan.battery_grid_charge[inverter.battery_index].any()
                assert not found.plan.battery_export[inverter.battery_index].any()
        totals = objective.evaluate_batch([found.plan, found.plan]).total_eur
        np.testing.assert_allclose(totals, found.objective.total_eur, atol=1e-9)
    assert warm.objective.total_eur <= cold.objective.total_eur + 0.01 + 1e-9


@pytest.mark.parametrize(
    ("powers", "batteries", "curve"), [site_ for site_ in SITES if 0.0 in site_[0][: site_[1]]]
)
def test_a_plan_from_before_the_derating_exports_nothing(
    powers: tuple[float, ...], batteries: int, curve: bool
) -> None:
    """The last plan exported, with all inverters working. Other batteries keep their export."""

    def marketed(problem: PlanningProblem) -> PlanningProblem:
        tariff = np.full(problem.slots, 1e-3)
        return replace(problem, direct_marketing=True, feed_in_tariff_per_wh=tariff)

    before = marketed(site(tuple(3000.0 for _ in powers), batteries, curve))
    last = Plan.idle(before)
    last.battery_discharge_limit[:] = 1.0
    last.battery_pv_charge[:] = 0.0
    last.battery_export[:] = 1.0
    assert check_plan(before, last) == []

    problem = marketed(site(powers, batteries, curve))
    hot = [index for index in range(batteries) if powers[index] == 0.0]
    assert {found.index for found in check_plan(problem, last)} == set(hot)
    repaired = repair_plan(problem, last)
    for index in range(batteries):
        assert set(repaired.battery_export[index]) == ({0.0} if index in hot else {1.0})
        assert set(repaired.battery_discharge_limit[index]) == {1.0}
    found = DeviceSearch(problem, Objective(problem)).solve(last)
    assert found.violations == []
    for index in hot:
        controls = zip(
            found.plan.battery_grid_charge[index],
            found.plan.battery_discharge_limit[index],
            found.plan.battery_pv_charge[index],
            found.plan.battery_export[index],
        )
        modes = {battery_operation(*map(float, row))[0].value for row in controls}
        assert not modes & {"GRID_SUPPORT_EXPORT", "FORCED_CHARGE"}, modes


@pytest.mark.parametrize("path", ["/v1/energy-management/run", "/v1/optimize"])
def test_a_hot_inverter_is_planned_and_reported(
    path: str,
    ems_world: Any,  # noqa: F811
    config_eos: ConfigEOS,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Native runs publish actual zero power. Older clients require a positive inverter limit."""
    from akkudoktoreos.core import ems as ems_module
    from akkudoktoreos.server import eos

    async def hot(self: InverterCommonSettings, target_datetime: Any = None) -> Any:
        return InverterOperatingPoint(temperature_degC=70.0)

    monkeypatch.setattr(InverterCommonSettings, "measure_operating_point", hot)
    monkeypatch.setattr(ems_module, "notify_optimization_completed", Mock())
    clock = ems_module.to_datetime
    monkeypatch.setattr(
        ems_module,
        "to_datetime",
        lambda value=None, **kwargs: START if value is None else clock(value, **kwargs),
    )
    configure(config_eos, SIMPLE_DEVICES)
    body = {
        "soc": SIMPLE_SOC,
        "forecasts": {
            "total_load": [900.0] * 48,
            "pv_forecast_wh": [500.0] * 48,
            "electricity_price_per_wh": [0.0003] * 48,
            "feed_in_tariff_per_wh": [0.00008] * 48,
        },
    }
    client = TestClient(eos.app)
    for _ in range(2):
        response = client.post(path, json=body)
        if path == "/v1/optimize":
            assert response.status_code == 409, response.text
            assert "positive inverter power" in response.json()["detail"]
            assert "/v1/energy-management/run" in response.json()["detail"]
            assert ems_world.planning_outcome() is None
            return
        assert response.status_code == 200, response.text
        for algorithm in ("GENETIC", "GENETIC0"):
            assert (
                client.get(f"/v1/energy-management/optimization/solution/{algorithm}").status_code
                == 409
            )
        solution = ems_world.ohmrakel42_solution()
        warnings = [w for w in solution.warnings if w.code == "inverter_no_power"]
        assert [w.devices for w in warnings] == [["inv1"]]
        outcome = ems_world.planning_outcome()
        result = outcome.result
        assert result.battery_discharge_ac_wh.sum() == 0.0
        assert result.battery_grid_charge_ac_wh.sum() == 0.0
        assert result.grid_export_wh.sum() == 0.0
        # The instructions neither charge the battery from the grid nor export from it.
        assert not outcome.plan.battery_grid_charge.any()
        assert not outcome.plan.battery_export.any()
        modes = {
            instruction.operation_mode_id
            for instruction in ems_world.plan().instructions
            if getattr(instruction, "resource_id", None) == "bat1"
        }
        assert modes
        assert not any("GRID_SUPPORT" in mode or "FORCED" in mode for mode in modes), modes
        optimization = client.get("/v1/energy-management/optimization/solution")
        assert optimization.status_code == 200, optimization.text
    assert solution.warm_started
