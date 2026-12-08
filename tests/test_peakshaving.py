"""``adapter_supports_peak_shaving``: a held battery keeps the import within the limit.

It covers only the load above the limit, and its grid charging is cut to what is left of it.
"""

from dataclasses import replace
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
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
from akkudoktoreos.core.emplan import FRBCInstruction
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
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
)
from akkudoktoreos.optimization.search.actions import (
    battery_actions,
    drop_cut_charge,
    import_headroom,
    vehicle_actions,
)

LIMIT_W = 8000.0
CURVE = ((0.05, 0.85), (0.3, 0.97), (1.0, 0.93))


def unit(shaves: bool = True, **update: Any) -> StorageParams:
    base = {
        "max_charge_power_w": 10000.0,
        "max_discharge_power_w": 30000.0,
        "peak_shaving": shaves,
    }
    return battery(100000.0, 60.0, **{**base, **update})


def site(
    load_w: list[float],
    batteries: tuple[StorageParams, ...],
    limit_w: Optional[float] = LIMIT_W,
    vehicles: tuple[StorageParams, ...] = (),
    **inverter: Any,
) -> PlanningProblem:
    base = {"max_power_w": 30000.0, "dc_to_ac_efficiency": 0.96, "ac_to_dc_efficiency": 0.95}
    problem = make_problem(
        batteries,
        vehicles,
        inverters=tuple(
            InverterParams(**{**base, **inverter, "battery_index": index})
            for index in range(len(batteries))
        ),
        grid=GridConnection(limit_w, None),
        direct_marketing=False,
    )
    slots = len(load_w)
    return replace(
        problem,
        pv_wh=np.zeros(slots),
        load_wh=np.array(load_w) * problem.slot_duration_h,
        import_price_per_wh=np.full(slots, 3e-4),
        feed_in_tariff_per_wh=np.zeros(slots),
    )


def held(problem: PlanningProblem, charge: float = 0.0) -> Plan:
    plan = Plan.idle(problem)
    plan.battery_discharge_limit[:] = 0.0
    plan.battery_pv_charge[:] = 1.0
    plan.battery_grid_charge[:] = charge
    return plan


def power(problem: PlanningProblem, energy_wh: np.ndarray) -> list[float]:
    return list(energy_wh / problem.slot_duration_h)


def test_import_headroom_requires_a_grid_import_limit() -> None:
    """Reject requests for import headroom when the connection has no limit."""
    problem = site([1000.0], (unit(),), limit_w=None)
    baseline = simulate(problem, held(problem))
    with pytest.raises(ValueError, match="requires a grid import limit"):
        import_headroom(problem, baseline)


def test_a_held_battery_covers_only_the_load_above_the_limit() -> None:
    """With 15 kW load and a limit of 8 kW it delivers 7 kW. It was held before."""
    load = [15000.0, 8000.0, 3000.0]
    problem = site(load, (unit(),))
    result = simulate(problem, held(problem))
    assert power(problem, result.grid_import_wh) == [8000.0, 8000.0, 3000.0]
    np.testing.assert_allclose(
        power(problem, result.battery_discharge_ac_wh[0]), [7000.0, 0.0, 0.0], atol=1e-9
    )
    assert result.total_import_excess_wh == 0.0
    assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-9
    for other in (site(load, (unit(False),)), site(load, (unit(),), limit_w=None)):
        result = simulate(other, held(other))
        np.testing.assert_allclose(power(other, result.grid_import_wh), load)
        assert result.discharge_raw_wh.sum() == 0.0


def test_the_battery_never_goes_below_its_minimum_or_above_its_power() -> None:
    problem = site([40000.0, 20000.0], (unit(),))
    result = simulate(problem, held(problem))
    assert result.grid_import_wh[0] > LIMIT_W * problem.slot_duration_h  # 30 kW is not enough
    assert result.battery_discharge_ac_wh[0, 0] <= 30000.0 * problem.slot_duration_h + 1e-9
    empty = site([20000.0] * 4, (replace(unit(), initial_soc_pct=10.5),))
    result = simulate(empty, held(empty))
    assert result.final_soc_wh[0] >= 0.1 * 100000.0 - 1e-6
    assert result.total_import_excess_wh > 0.0


def test_a_released_battery_works_as_before() -> None:
    problem = site([15000.0, 3000.0], (unit(),))
    plan = held(problem)
    plan.battery_discharge_limit[:] = 1.0
    plain = site([15000.0, 3000.0], (unit(False),))
    for name in ("grid_import_wh", "soc_wh"):
        np.testing.assert_array_equal(
            getattr(simulate(problem, plan), name), getattr(simulate(plain, plan), name)
        )


@pytest.mark.parametrize("total", [False, True])
@pytest.mark.parametrize("curve", [None, CURVE])
def test_grid_charging_is_cut_to_what_is_left_of_the_limit(
    curve: Optional[tuple[tuple[float, float], ...]], total: bool
) -> None:
    load = [1000.0, 5000.0, 8000.0, 12000.0]
    options: dict[str, Any] = {
        "ac_to_dc_efficiency_curve": curve,
        "ac_charge_limits_total_charge": total,
    }
    problem = site(load, (unit(),), **options)
    result = simulate(problem, held(problem, 1.0))
    imports = power(problem, result.grid_import_wh)
    assert max(imports) <= LIMIT_W
    np.testing.assert_allclose(imports, [LIMIT_W] * 4, atol=1e-6)
    charged = power(problem, result.battery_grid_charge_ac_wh[0])
    np.testing.assert_allclose(charged, [7000.0, 3000.0, 0.0, 0.0], atol=1e-6)
    # The battery gets what is drawn less the conversion losses. The energy balance does not
    # show a difference, as the losses are calculated from it.
    drawn, stored = result.battery_grid_charge_ac_wh[0], result.charge_raw_wh[0]
    if curve is None:
        np.testing.assert_allclose(stored, drawn * 0.95, atol=1e-6)
    assert np.all((stored <= drawn * 0.97 + 1e-6) & (stored >= drawn * 0.85 - 1e-6))
    assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-6
    # Charging that fits is not changed at all.
    small, plain = (site([500.0, 900.0], (unit(shaves),), **options) for shaves in (True, False))
    for name in ("soc_wh", "grid_import_wh", "charge_raw_wh"):
        np.testing.assert_array_equal(
            getattr(simulate(small, held(small, 0.5)), name),
            getattr(simulate(plain, held(plain, 0.5)), name),
        )


@pytest.mark.parametrize("total", [False, True])
def test_the_cut_without_a_rated_power_converts_like_the_charging(total: bool) -> None:
    """Without a rated power the curve counts with its last point, also for the cut.

    The cut converted the headroom with the constant efficiency (1.0) and the charging drew the
    AC energy with the curve (0.8), so the import rose above the limit.
    """
    problem = site(
        [1000.0, 5000.0],
        (unit(),),
        max_power_w=0.0,
        ac_to_dc_efficiency=1.0,
        ac_to_dc_efficiency_curve=((0.1, 0.8), (1.0, 0.8)),
        ac_charge_limits_total_charge=total,
    )
    result = simulate(problem, held(problem, 1.0))
    np.testing.assert_allclose(power(problem, result.grid_import_wh), [LIMIT_W] * 2, atol=1e-6)
    np.testing.assert_allclose(result.import_excess_wh, 0.0, atol=1e-6)
    np.testing.assert_allclose(
        result.charge_raw_wh[0], result.battery_grid_charge_ac_wh[0] * 0.8, atol=1e-6
    )


@pytest.mark.parametrize("first", [True, False])
def test_the_vehicle_and_batteries_without_peak_shaving_go_first(first: bool) -> None:
    """Only the battery that shaves peaks is cut, in both orders of the batteries."""
    other = unit(False, max_charge_power_w=2000.0)
    car = vehicle(20.0, max_charge_power_w=3000.0, charge_rates=(0.0, 1.0))
    units = (unit(), other) if first else (other, unit())
    problem = site([1000.0], units, vehicles=(car,))
    plan = held(problem, 1.0)
    plan.vehicle_charge[:] = 1.0
    result = simulate(problem, plan)
    other_ac = 2000.0 / 0.95
    expected = [8000.0 - 1000.0 - 3000.0 - other_ac, other_ac]
    charged = power(problem, result.battery_grid_charge_ac_wh[:, 0])
    np.testing.assert_allclose(charged, expected if first else expected[::-1], atol=1e-6)
    np.testing.assert_allclose(power(problem, result.grid_import_wh), [8000.0], atol=1e-6)


@pytest.mark.parametrize("charge", [0.0, 1.0])
def test_pv_feed_in_never_takes_the_power_for_the_peak(charge: float) -> None:
    """Both batteries are full, so the grid charging of the other one draws nothing."""
    full = replace(unit(), initial_soc_pct=95.0, max_charge_power_w=5000.0)
    units = (full, replace(full, peak_shaving=False))
    problem = site([25000.0], units, max_power_w=10000.0)
    problem = replace(problem, pv_wh=np.array([15000.0]) * problem.slot_duration_h)
    plan = held(problem)
    plan.battery_grid_charge[1] = charge
    result = simulate(problem, plan)
    assert result.battery_grid_charge_ac_wh.sum() == 0.0
    assert power(problem, result.grid_import_wh) == [LIMIT_W]
    assert result.total_import_excess_wh == 0.0


def test_the_search_keeps_the_limit_with_a_second_battery_without_peak_shaving() -> None:
    """The full battery could cover the charging of the empty one, but the plan needs none of it."""
    other = replace(unit(False), initial_soc_pct=10.0, capacity_wh=20000.0)
    problem = site([6000.0] * 4 + [2000.0] * 12, (unit(initial_soc_pct=10.0), other))
    prices = np.where(np.arange(16) < 4, 5e-5, 9e-4)
    problem = replace(problem, import_price_per_wh=prices)
    found = DeviceSearch(problem, Objective(problem)).solve()
    assert found.violations == []
    result = simulate(problem, found.plan)
    assert result.total_import_excess_wh <= 1e-6
    assert result.battery_grid_charge_ac_wh[:, :4].sum() > 0.0

    # The charging of the other battery stays an excess. It is not covered or cut.
    plan = held(problem)
    plan.battery_grid_charge[1, 0] = 1.0
    result = simulate(problem, plan)
    expected = 6000.0 + 10000.0 / 0.95
    np.testing.assert_allclose(power(problem, result.grid_import_wh)[0], expected, atol=1e-6)
    assert result.discharge_raw_wh.sum() == 0.0


def test_pv_charging_in_the_slot_keeps_the_maximum() -> None:
    """The battery is full, and its discharge power is 0 above its maximum."""
    limits = tuple(400.0 if percent <= 95 else 0.0 for percent in range(101))
    small = battery(
        10000.0,
        95.0,
        charging_efficiency=1.0,
        discharging_efficiency=1.0,
        discharge_power_limit_w_by_soc=limits,
        peak_shaving=True,
    )
    other = unit(False, max_charge_power_w=3000.0)
    problem = site([5000.0], (small, other), limit_w=0.0)
    problem = replace(problem, pv_wh=np.array([5500.0]) * problem.slot_duration_h)
    for charge in (0.0, 1.0):
        plan = held(problem)
        plan.battery_pv_charge[1] = 0.0
        plan.battery_grid_charge[1] = charge
        result = simulate(problem, plan)
        assert result.final_soc_wh[0] <= 9500.0 + 1e-6
        assert result.discharge_raw_wh[0, 0] <= 400.0 * problem.slot_duration_h + 1e-6
        assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-6


def test_a_nearly_full_battery_still_charges_with_the_cut_level() -> None:
    """The full level no longer fits into the battery, the cut one does."""
    small = battery(
        10000.0,
        90.0,
        max_charge_power_w=10000.0,
        charge_rates=(0.0, 1.0),
        peak_shaving=True,
    )
    problem = site([0.0], (small,), limit_w=1000.0)
    plan = held(problem, 1.0)
    result = simulate(problem, plan)
    charged = power(problem, result.battery_grid_charge_ac_wh[0])
    np.testing.assert_allclose(charged, [1000.0], atol=1e-6)
    assert drop_cut_charge(problem, plan) is plan
    # What does not fit into the battery either is not charged, as without peak shaving.
    full = site([0.0], (replace(small, initial_soc_pct=94.9),), limit_w=1000.0)
    assert simulate(full, held(full, 1.0)).battery_grid_charge_ac_wh.sum() == 0.0


CAR = vehicle(20.0, max_charge_power_w=6000.0, charge_rates=(0.0, 0.25, 0.5, 0.75, 1.0))


def test_the_battery_gives_way_to_the_vehicle() -> None:
    """Both do not fit into the limit: only the grid charging of the battery is cut."""
    problem = site([1000.0, 3000.0], (unit(),), vehicles=(CAR,))
    plan = held(problem, 1.0)
    plan.vehicle_charge[:] = 1.0
    result = simulate(problem, plan)
    alone = held(problem)
    alone.vehicle_charge[:] = 1.0
    without = simulate(problem, alone)
    np.testing.assert_array_equal(result.charge_raw_wh[1], without.charge_raw_wh[1])
    np.testing.assert_allclose(power(problem, result.charge_raw_wh[1]), [6000.0] * 2)
    charged = power(problem, result.battery_grid_charge_ac_wh[0])
    np.testing.assert_allclose(charged, [1000.0, 0.0], atol=1e-6)  # 8 - 1 - 6 kW, then none
    assert max(power(problem, result.grid_import_wh)) <= LIMIT_W
    # In the second slot, the battery even covers what the vehicle needs above the limit.
    np.testing.assert_allclose(
        power(problem, result.battery_discharge_ac_wh[0]), [0.0, 1000.0], atol=1e-6
    )


def test_charging_of_the_battery_leaves_the_vehicle_its_levels() -> None:
    """The thinned list lacks the 75 % that fits next to the load: the fill action has it."""
    problem = site([3000.0], (unit(),), vehicles=(CAR,))
    fills = []
    for charge in (0.0, 1.0):
        table = vehicle_actions(problem, held(problem, charge), 0, levels_count=1)
        assert table.valid[0, -1] == 1
        fills.append(float(table.values[0, -1, 0]))
    assert fills == [0.75, 0.75]


def test_the_search_charges_the_vehicle_before_the_battery() -> None:
    """Both want the same cheap hour. The vehicle needs all of it, the battery gets the rest."""
    load = [1000.0] * 16
    prices = np.where(np.arange(16) < 4, 5e-5, 9e-4)
    # It is empty and needs 3 kWh for the expensive hours, but only 1 kWh fits.
    small = replace(unit(), initial_soc_pct=10.0, capacity_wh=30000.0)
    problem = replace(site(load, (small,), vehicles=(CAR,)), import_price_per_wh=prices)
    # One hour with 6 kW and an efficiency of 90 % is 5.4 kWh, i.e. 10.8 % of 50 kWh.
    settings = ObjectiveSettings(vehicle_targets=(VehicleTarget(30.7, 4),))
    found = DeviceSearch(problem, Objective(problem, settings)).solve()
    assert found.violations == []
    result = simulate(problem, found.plan)
    assert float(result.vehicle_soc_pct[0, 4]) >= 30.7
    assert found.plan.vehicle_charge[0, :4].tolist() == [1.0] * 4
    assert result.total_import_excess_wh <= 1e-6
    # The battery wanted more than the 1 kW that the load and the vehicle leave.
    assert np.all(found.plan.battery_grid_charge[0, :4] * 10000.0 / 0.95 > 1000.0)
    charged = power(problem, result.battery_grid_charge_ac_wh[0, :4])
    np.testing.assert_allclose(charged, [1000.0] * 4, atol=1e-6)


@pytest.mark.parametrize("seed", range(8))
def test_random_plans_keep_the_energy_balance(seed: int) -> None:
    """With PV, export, vehicles, two batteries and an import limit that often binds."""
    problem = make_problem(
        (
            battery(soc=50.0, peak_shaving=True),
            battery(12000.0, 70.0, peak_shaving=bool(seed % 2)),
        ),
        (vehicle(20.0),),
        grid=GridConnection(900.0, None),
        first_slot_fraction=0.6,
    )
    result = simulate(problem, random_plan(problem, seed))
    assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-6
    for index, storage in enumerate(problem.batteries):
        low, high = storage.min_soc_pct, storage.max_soc_pct
        assert np.all(result.soc_pct[index] >= min(low, storage.initial_soc_pct) - 1e-6)
        assert np.all(result.soc_pct[index] <= max(high, storage.initial_soc_pct) + 1e-6)


def test_the_search_holds_the_battery_and_keeps_the_limit() -> None:
    """A price peak later makes it worth holding the energy in the load peak."""
    load = [12000.0] * 4 + [4000.0] * 12
    prices = np.where(np.arange(16) < 8, 1e-4, 9e-4)

    def solve(shaves: bool) -> tuple[PlanningProblem, Any]:
        small = replace(unit(shaves), capacity_wh=20000.0, initial_soc_pct=60.0)
        problem = replace(site(load, (small,)), import_price_per_wh=prices)
        return problem, DeviceSearch(problem, Objective(problem)).solve()

    problem, found = solve(True)
    assert found.violations == [] and check_plan(problem, found.plan) == []
    result = simulate(problem, found.plan)
    assert result.total_import_excess_wh <= 1e-6
    held_peak = (found.plan.battery_discharge_limit[0] == 0.0) & (np.array(load) > LIMIT_W)
    assert held_peak.any()
    assert np.all(result.battery_discharge_ac_wh[0, held_peak] > 0.0)
    assert found.objective.total_eur < solve(False)[1].objective.total_eur - 1e-3


def test_the_actions_count_neither_their_own_shaving_nor_charging_that_is_cut() -> None:
    """Otherwise discharge levels are missing, and the other devices cannot fill the limit."""
    load = [15000.0]
    levels = SearchSettings(battery_discharge_levels=((0.1, 0.4, 1.0),))
    tables = [
        battery_actions(problem, Objective(problem), levels, held(problem), 0)
        for problem in (site(load, (unit(),)), site(load, (unit(False),)))
    ]
    np.testing.assert_array_equal(tables[0].valid[0, :-1], tables[1].valid[0, :-1])

    other = unit(False, max_charge_power_w=4000.0, charge_rates=(0.0, 0.5, 1.0))
    problem = site([3500.0], (unit(), other))
    plan = held(problem)
    plan.battery_grid_charge[0] = 1.0  # it takes all that is left of the limit, but is cut
    table = battery_actions(problem, Objective(problem), SearchSettings(), plan, 1, 1)
    assert table.values[0, -1, 0] == 1.0
    plan.battery_grid_charge[1] = 1.0
    assert simulate(problem, plan).total_import_excess_wh == 0.0


def test_grid_charging_cut_to_nothing_becomes_a_hold() -> None:
    problem = site([12000.0, 3000.0], (unit(),))
    plan = held(problem, 1.0)
    final = drop_cut_charge(problem, plan)
    assert final.battery_grid_charge.tolist() == [[0.0, 1.0]]
    before, after = simulate(problem, plan), simulate(problem, final)
    np.testing.assert_array_equal(before.grid_import_wh, after.grid_import_wh)
    np.testing.assert_array_equal(before.soc_wh, after.soc_wh)
    plain = site([12000.0, 3000.0], (unit(False),))
    assert drop_cut_charge(plain, plan) is plan


def test_a_cut_level_that_changes_the_stored_energy_stays() -> None:
    """The level is kept if dropping it would change what the battery stores.

    With a charging curve and ``ac_charge_limits_total_charge`` the cut level (0 Wh from the
    grid) still lowers the power the PV charges with, which the curve stores more efficiently.
    Raw charge and import stay the same, the stored energy does not.
    """
    storage = StorageParams(
        capacity_wh=1000.0,
        initial_soc_pct=55.0,
        charging_efficiency=0.9,
        discharging_efficiency=1.0,
        max_charge_power_w=1000.0,
        max_discharge_power_w=1000.0,
        peak_shaving=True,
        charging_efficiency_curve=((0.5, 0.8), (1.0, 0.9)),
    )
    inverter = InverterParams(
        max_power_w=5000.0,
        battery_index=0,
        ac_to_dc_efficiency=1.0,
        dc_to_ac_efficiency=1.0,
        ac_charge_limits_total_charge=True,
    )
    problem = PlanningProblem(
        slot_duration_h=1.0,
        pv_wh=np.array([1000.0, 0.0]),
        load_wh=np.zeros(2),
        import_price_per_wh=np.full(2, 3e-4),
        feed_in_tariff_per_wh=np.zeros(2),
        batteries=(storage,),
        vehicles=(),
        inverters=(inverter,),
        grid=GridConnection(0.0, None),
    )
    plan = held(problem)
    plan.battery_grid_charge[0, 0] = 0.5
    before = simulate(problem, plan)
    assert before.battery_grid_charge_ac_wh[0, 0] == 0.0  # cut to nothing
    after = simulate(problem, drop_cut_charge(problem, plan))
    np.testing.assert_array_equal(after.charge_stored_wh, before.charge_stored_wh)
    np.testing.assert_array_equal(after.soc_wh, before.soc_wh)
    np.testing.assert_array_equal(after.final_soc_wh, before.final_soc_wh)


@pytest.mark.parametrize(("price", "above"), [(10.0, True), (100.0, False)])
def test_a_vehicle_target_can_outweigh_the_price_of_the_limit(price: float, above: bool) -> None:
    """The limit is priced, not hard: the default lets a vehicle target exceed it.

    House 22 kW, limit 28 kW, an empty battery and a 60 kWh vehicle that wants 50 percentage
    points in 3 hours: a missed point costs 10 EUR, i.e. 16.67 EUR per kWh, more than the
    default price of the limit. A higher price keeps the limit (see ``import_limit_w``).
    """
    slots, rates = 16, tuple(round(0.1 * i, 1) for i in range(11))
    storage = StorageParams(
        capacity_wh=77000.0,
        initial_soc_pct=5.0,
        min_soc_pct=5.0,
        max_charge_power_w=27000.0,
        max_discharge_power_w=27000.0,
        charge_rates=rates,
    )
    car = StorageParams(
        capacity_wh=60000.0,
        initial_soc_pct=30.0,
        charging_efficiency=0.95,
        max_charge_power_w=11000.0,
        max_discharge_power_w=0.0,
        charge_rates=rates,
        is_vehicle=True,
    )
    problem = PlanningProblem(
        slot_duration_h=0.25,
        pv_wh=np.zeros(slots),
        load_wh=np.full(slots, 22000.0 * 0.25),
        import_price_per_wh=np.full(slots, 3e-4),
        feed_in_tariff_per_wh=np.full(slots, 8e-5),
        batteries=(storage,),
        vehicles=(car,),
        inverters=(InverterParams(max_power_w=24000.0, battery_index=0),),
        grid=GridConnection(28000.0, None),
    )
    objective = Objective(
        problem,
        ObjectiveSettings(
            import_limit_eur_per_kwh=price, vehicle_targets=(VehicleTarget(80.0, 12),)
        ),
    )
    found = DeviceSearch(problem, objective, None, SearchSettings(discharge_levels=(1.0,))).solve()
    result = simulate(problem, found.plan)
    assert (result.total_import_excess_wh > 1.0) is above


@pytest.mark.parametrize("path", ["/v1/energy-management/run", "/v1/optimize"])
@pytest.mark.parametrize("supports", [True, False])
def test_the_instructions_carry_the_threshold(
    supports: bool,
    path: str,
    ems_world: Any,  # noqa: F811
    config_eos: ConfigEOS,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each battery instruction has the field, also as null. The adapters omit null."""
    from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
    from akkudoktoreos.adapter.nodered import NodeREDAdapter
    from akkudoktoreos.core import ems as ems_module
    from akkudoktoreos.core.ems import EnergyManagementStage
    from akkudoktoreos.server import eos

    # Other tests leave an adapter with a mocked energy management.
    for adapter_class in (HomeAssistantAdapter, NodeREDAdapter):
        monkeypatch.delitem(adapter_class._instances, adapter_class, raising=False)
    monkeypatch.setattr(ems_module, "notify_optimization_completed", MagicMock())
    clock = ems_module.to_datetime
    monkeypatch.setattr(
        ems_module,
        "to_datetime",
        lambda value=None, **kwargs: START if value is None else clock(value, **kwargs),
    )
    setting = {"adapter_supports_peak_shaving": supports}
    batteries = {"bat1": {**SIMPLE_DEVICES["batteries"]["bat1"], **setting}}
    grid = {"import_limit_w": 5000.0}
    configure(config_eos, {**SIMPLE_DEVICES, "batteries": batteries, "grid_connection": grid})
    client = TestClient(eos.app)
    body = {
        "soc": SIMPLE_SOC,
        "forecasts": {
            "pv_forecast_wh": [0.0] * 48,
            "total_load": [5500.0] * 48,
            "electricity_price_per_wh": [0.0003] * 48,
            "feed_in_tariff_per_wh": [0.00008] * 48,
        },
    }
    answer = client.post(path, json=body)
    assert answer.status_code == 200, answer.text
    expected = 5000.0 if supports else None
    if path == "/v1/optimize":
        for family in ("GENETIC", "GENETIC0"):
            previous = client.get(f"/v1/energy-management/optimization/solution/{family}")
            assert previous.status_code == 200, previous.text
            result = previous.json()
            assert result.get("peak_shaving_threshold_w") == expected
            assert ("peak_shaving_threshold_w" in result) == supports
            assert set(result["discharge_allowed"]) <= {0, 1}
            if family == "GENETIC":
                assert answer.json() == result
    plan = client.get("/v1/energy-management/plan").json()
    found = [entry for entry in plan["instructions"] if entry.get("resource_id") == "bat1"]
    assert found
    for entry in found:
        assert "peak_shaving_threshold_w" in entry
        assert entry["peak_shaving_threshold_w"] == expected

    active = next(item for item in ems_world.plan().instructions if item.resource_id == "bat1")
    name = "peak_shaving_threshold_w"
    assert isinstance(active, FRBCInstruction)
    fake = MagicMock()
    fake.get_active_instructions.return_value = [active]
    with (
        patch.object(type(ems_world), "plan", return_value=fake),
        patch.object(type(ems_world), "stage", return_value=EnergyManagementStage.CONTROL_DISPATCH),
        patch("requests.post") as post,
    ):
        config_eos.set_nested_value("adapter/provider", ["NodeRED"])
        import asyncio

        asyncio.run(NodeREDAdapter()._update_data())
        sent = post.call_args.kwargs["json"]
        assert sent.get(f"bat1_{name}") == expected and (f"bat1_{name}" in sent) == supports
        adapter = HomeAssistantAdapter()
        entity = adapter._entity_id_from_resource_id("bat1")
        config_eos.set_nested_value("adapter/homeassistant/device_instruction_entity_ids", [entity])
        with patch.object(HomeAssistantAdapter, "set_entity_state") as state:
            asyncio.run(adapter._update_data())
        attributes = state.call_args.args[2]
        assert attributes.get(name) == expected and (name in attributes) == supports


def test_the_threshold_is_a_power() -> None:
    fields: dict[str, Any] = {
        "resource_id": "bat1",
        "execution_time": START,
        "actuator_id": "bat1",
        "operation_mode_id": "IDLE",
        "operation_mode_factor": 1.0,
    }
    for value in (True, False, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            FRBCInstruction(**fields, peak_shaving_threshold_w=value)
    assert FRBCInstruction(**fields).model_dump()["peak_shaving_threshold_w"] is None
