"""Guard, allowed values, repeatability, warm start and event re-planning of the search."""

from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest
import test_searchscenarios as sc

from akkudoktoreos.devices.models.appliance import ApplianceParams
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.optimization.kernel import (
    GridConnection,
    Plan,
    PlanningProblem,
    simulate,
)
from akkudoktoreos.optimization.objective import (
    FullChargeTarget,
    Objective,
    ObjectiveSettings,
    TerminalValueSettings,
    VehicleTarget,
)
from akkudoktoreos.optimization.search import (
    ApplianceSchedule,
    DeviceRef,
    DeviceSearch,
    SearchResult,
    SearchSettings,
    SearchSpace,
    check_plan,
    empty_plan,
    repair_plan,
)
from akkudoktoreos.optimization.search import search as search_module
from akkudoktoreos.optimization.search import (
    shift_plan,
)
from akkudoktoreos.optimization.search.actions import (
    battery_actions,
    has_to_idle,
    normalize_discharge,
    release_free_holds,
    resting_plan,
)
from akkudoktoreos.optimization.search.search import SearchStats
from akkudoktoreos.optimization.search.warmstart import (
    secure_full_charge,
    vehicle_rule_plan,
)

TOLERANCE_EUR = 1e-9

PLANTS = [
    ("A", "winter_clear"),
    ("A", "negative_prices"),
    ("A", "price_spike"),
    ("B", "price_spike"),
]


def solve(
    plant: str, scenario: str, slots: int = 96, **kwargs: Any
) -> tuple[PlanningProblem, Objective, DeviceSearch, SearchResult]:
    """Search a plant on the first ``slots`` slots of a scenario."""
    problem, objective = sc.build(sc.make_series(scenario), plant, slots=slots)
    settings = kwargs.pop("settings", SearchSettings())
    search = DeviceSearch(problem, objective, settings=settings)
    return problem, objective, search, search.solve(**kwargs)


@pytest.mark.parametrize(("plant", "scenario"), PLANTS)
def test_objective_falls_monotonically_and_plan_is_valid(plant: str, scenario: str) -> None:
    """The objective falls with every accepted move, never ends above the start, no violations."""
    problem, objective, _, result = solve(plant, scenario)
    assert result.violations == []
    assert result.trace[0] == pytest.approx(result.start_objective.total_eur)
    assert all(b < a for a, b in zip(result.trace, result.trace[1:]))
    assert result.objective.total_eur <= result.start_objective.total_eur
    assert result.objective.total_eur == pytest.approx(result.trace[-1], abs=1e-12)
    # The reported objective is the one of an independent simulation of the plan.
    check = objective.evaluate(result.plan, simulate(problem, result.plan))
    assert check.total_eur == pytest.approx(result.objective.total_eur, abs=1e-12)
    assert check_plan(problem, result.plan) == []


def test_two_runs_give_bit_identical_plans() -> None:
    """Same input, same plan, to the last bit."""
    _, _, _, first = solve("B", "winter_clear", slots=48)
    _, _, _, second = solve("B", "winter_clear", slots=48)
    for name in (
        "battery_grid_charge",
        "battery_discharge_limit",
        "battery_pv_charge",
        "battery_export",
        "vehicle_charge",
        "appliance_starts",
    ):
        assert np.array_equal(getattr(first.plan, name), getattr(second.plan, name))
    assert first.objective.total_eur == second.objective.total_eur


def test_a_given_plan_is_never_made_worse() -> None:
    """Start from a poor, valid plan and from the result: the objective does not rise."""
    problem, _, search, first = solve("A", "winter_clear", slots=96)
    again = search.solve(first.plan)
    assert again.objective.total_eur <= first.objective.total_eur
    start = empty_plan(problem)
    start.vehicle_charge[0, :] = 1.0
    worse = search.solve(repair_plan(problem, start))
    assert worse.objective.total_eur <= worse.start_objective.total_eur


def test_pair_moves_do_not_hurt_and_are_counted() -> None:
    """Pair moves (off by default) are tried and counted; the result is not worse than without."""
    pairs = SearchSettings(pair_moves=("ee", "eb", "bb"))
    _, _, _, with_pairs = solve("B", "price_spike", slots=96, settings=pairs)
    _, _, _, without = solve("B", "price_spike", slots=96, settings=SearchSettings(pair_moves=()))
    tried = sum(
        v
        for k, v in {**with_pairs.stats.accepted, **with_pairs.stats.rejected}.items()
        if k.startswith("pair")
    )
    assert tried > 0
    assert with_pairs.objective.total_eur <= without.objective.total_eur + 1e-9


def test_check_plan_finds_every_kind_of_violation() -> None:
    """Values outside the allowed set are reported."""
    away = sc.Vehicle(40000.0, 30.0, 11000.0, 0, 40, 80.0)
    problem, _ = sc.build(sc.make_series("winter_clear"), "A", slots=48, vehicles=(away,))
    plan = empty_plan(problem)
    assert check_plan(problem, plan) == []
    plan.battery_grid_charge[0, 3] = 0.37  # not a level
    plan.battery_grid_charge[0, 5] = 0.5  # grid charging together with discharging (ceiling 1.0)
    plan.battery_discharge_limit[0, 6] = 0.33
    plan.battery_export[0, 7] = 0.5  # no direct marketing
    plan.vehicle_charge[0, 45] = 0.5  # vehicle away (departs at slot 40)
    reasons = {v.reason for v in check_plan(problem, plan)}
    assert "grid charge level not allowed" in reasons
    assert "grid charging together with discharging" in reasons
    assert "discharge ceiling not allowed" in reasons
    assert "export level not allowed" in reasons
    assert "charging while away" in reasons
    repaired = repair_plan(problem, plan)
    assert check_plan(problem, repaired) == []


def test_vehicle_is_not_charged_while_away_or_full() -> None:
    """Charging outside the plug-in window or at full state of charge is a violation."""
    vehicle = sc.Vehicle(10000.0, 95.0, 11000.0, 4, 20, 100.0)
    problem, _ = sc.build(sc.make_series("winter_clear"), "A", slots=32, vehicles=(vehicle,))
    plan = empty_plan(problem)
    plan.vehicle_charge[0, 0] = 1.0  # away
    plan.vehicle_charge[0, 8:12] = 1.0  # fills up, the later slots start full
    reasons = {v.reason for v in check_plan(problem, plan)}
    assert "charging while away" in reasons
    assert "charging at full state of charge" in reasons
    assert check_plan(problem, repair_plan(problem, plan)) == []


def test_levels_of_the_variants_are_respected() -> None:
    """Plain on/off discharging and a fine raster give plans that pass their own check."""
    series = sc.make_series("price_spike")
    for settings, rates in (
        (SearchSettings(discharge_levels=(1.0,), pv_charge_switchable=False), sc.STD_RATES),
        (
            SearchSettings(discharge_levels=tuple(j / 20 for j in range(1, 21))),
            tuple(j / 20 for j in range(21)),
        ),
    ):
        problem, objective = sc.build(series, "A", slots=96, battery_rates=rates)
        result = DeviceSearch(problem, objective, settings=settings).solve()
        assert result.violations == []
        if len(settings.discharge_levels) == 1:
            assert set(np.unique(result.plan.battery_discharge_limit)) <= {0.0, 1.0}
            assert set(np.unique(result.plan.battery_pv_charge)) == {1.0}


def test_fill_the_grid_limit_is_an_action_when_the_raster_lacks_the_level() -> None:
    """With a thinned raster and an import limit the action fills the headroom with a listed level."""
    problem, objective = sc.build(sc.make_series("winter_clear"), "B", slots=96)
    plan = empty_plan(problem)
    table = battery_actions(problem, objective, SearchSettings(), plan, 4, levels_count=2)
    fill = table.values.shape[1] - 1
    levels = table.values[table.valid[:, fill] == 1, fill, 0]
    assert levels.size > 0
    allowed = set(problem.batteries[4].charge_rates)
    assert set(levels) <= allowed
    listed = set(table.values[:, 2:4, 0].ravel())  # the thinned grid levels
    assert not set(levels) & listed
    full = battery_actions(problem, objective, SearchSettings(), plan, 4)
    assert not full.valid[:, full.values.shape[1] - 1].any()  # all levels listed: nothing to add


@pytest.mark.parametrize("ac_limit_w", [24000.0, 12000.0, None])
@pytest.mark.parametrize("ac_efficiency", [1.0, 0.95])
def test_fill_the_grid_limit_uses_the_grid_energy_of_the_simulation(
    ac_limit_w: Any, ac_efficiency: float
) -> None:
    """The level fits below the import limit, and the next larger one would not.

    The simulation caps the power of a level at the AC charge limit of the inverter, not the
    rated power before the level: level 0.9 of 27 kW with a limit of 24 kW draws 24 kW.
    """
    slots = 40
    load_w = np.linspace(500.0, 30000.0, slots)
    rates = tuple(round(0.1 * step, 1) for step in range(11))
    problem = PlanningProblem(
        slot_duration_h=0.25,
        pv_wh=np.zeros(slots),
        load_wh=load_w * 0.25,
        import_price_per_wh=np.full(slots, 1e-4),
        feed_in_tariff_per_wh=np.full(slots, 5e-5),
        batteries=(
            StorageParams(
                capacity_wh=1e6,
                initial_soc_pct=50.0,
                max_charge_power_w=27000.0,
                max_discharge_power_w=27000.0,
                charge_rates=rates,
            ),
        ),
        inverters=(
            InverterParams(
                max_power_w=24000.0,
                ac_to_dc_efficiency=ac_efficiency,
                max_ac_charge_power_w=ac_limit_w,
            ),
        ),
        grid=GridConnection(import_limit_w=28000.0),
        first_slot_fraction=0.4,
    )
    plan = empty_plan(problem)
    table = battery_actions(problem, Objective(problem), SearchSettings(), plan, 0, levels_count=2)
    fill = table.values.shape[1] - 1
    filled = np.nonzero(table.valid[:, fill] == 1)[0]
    assert filled.size > 0

    def excess_wh(slot: int, level: float) -> float:
        trial = empty_plan(problem)
        trial.battery_discharge_limit[0] = 0.0
        trial.battery_grid_charge[0, slot] = level
        return float(simulate(problem, trial).import_excess_wh[slot])

    for slot in filled.tolist():
        level = float(table.values[slot, fill, 0])
        assert excess_wh(slot, level) <= 1e-6
        assert excess_wh(slot, rates[rates.index(level) + 1]) > 1.0
    # Where no level is added, none of the list fits that the thinned raster lacks.
    listed = {float(level) for level in table.values[0, :fill, 0]}
    for slot in set(range(slots)) - set(filled.tolist()):
        largest = max(level for level in rates if excess_wh(slot, level) <= 1e-6 or level == 0.0)
        assert largest in listed


def test_warm_start_and_event() -> None:
    """A shifted plan is valid; an event is answered by re-planning the affected vehicle first."""
    series = sc.make_series("winter_clear")
    problem, objective = sc.build(series, "A", slots=96)
    first = DeviceSearch(problem, objective).solve()
    shifted_problem, shifted_objective = sc.build(series, "A", offset=4, slots=96)
    start = shift_plan(shifted_problem, first.plan, 4)
    assert check_plan(shifted_problem, start) == []
    assert np.array_equal(start.battery_grid_charge[:, :92], first.plan.battery_grid_charge[:, 4:])
    warm = DeviceSearch(shifted_problem, shifted_objective).solve(start)
    assert warm.violations == []

    # The vehicle leaves two hours earlier than planned.
    early = sc.Vehicle(40000.0, 30.0, 11000.0, 0, 68, 80.0)
    event_problem, event_objective = sc.build(series, "A", slots=96, vehicles=(early,))
    event_search = DeviceSearch(event_problem, event_objective)
    response = event_search.solve(first.plan, affected=[DeviceRef("vehicle", 0)])
    scratch = event_search.solve()
    assert response.violations == []
    assert response.objective.total_eur <= response.start_objective.total_eur
    assert "event" in response.stats.seconds
    assert response.objective.total_eur <= scratch.objective.total_eur + 1.0


def test_battery_failure_keeps_plan_valid() -> None:
    """A battery that fails (capacity 0) is skipped by the search."""
    problem, _ = sc.build(sc.make_series("winter_clear"), "B", slots=48)
    broken = replace(problem.batteries[4], capacity_wh=0.0)
    batteries = problem.batteries[:4] + (broken,)
    inverters = problem.inverters[:4] + (replace(problem.inverters[4], max_power_w=0.0),)
    new = replace(problem, batteries=batteries, inverters=inverters)
    objective = Objective(new)
    result = DeviceSearch(new, objective).solve()
    assert result.violations == []
    assert result.objective.total_eur <= result.start_objective.total_eur
    assert isinstance(result.plan, Plan)


def test_limits_stop_the_search() -> None:
    """A zero time budget returns the start plan; one pass stops after one pass."""
    _, _, _, immediate = solve(
        "A", "winter_clear", slots=48, settings=SearchSettings(time_budget_s=0.0)
    )
    assert immediate.stats.stop == "time"
    assert immediate.objective.total_eur == immediate.start_objective.total_eur
    assert immediate.violations == []
    _, _, _, once = solve("A", "winter_clear", slots=48, settings=SearchSettings(max_passes=1))
    assert once.stats.passes == once.stats.starts  # one pass per start
    assert once.stats.stop in ("max_passes", "converged")
    assert once.objective.total_eur <= once.start_objective.total_eur


def test_periodic_full_charge_is_planned() -> None:
    """A battery with a full charge target before a deadline reaches it where it can."""
    problem, objective = sc.build(sc.make_series("winter_dark"), "A", slots=64)
    settings = replace(
        objective.settings,
        full_charge_targets=(FullChargeTarget(target_soc_pct=95.0, deadline_slot=30),),
    )
    objective = Objective(problem, settings)
    start = objective.evaluate(empty_plan(problem), simulate(problem, empty_plan(problem)))
    assert start.full_charge_penalty_eur > 0.0
    result = DeviceSearch(problem, objective).solve()
    assert result.objective.full_charge_penalty_eur == 0.0
    assert result.violations == []


def test_appliances_with_batteries_and_vehicles() -> None:
    """Appliance starts are chosen from their windows together with the storages."""
    problem, objective = sc.build(sc.make_series("winter_clear"), "A", slots=96)
    problem = replace(
        problem,
        appliances=(
            ApplianceParams(run_energy_wh=(1200.0, 900.0, 600.0, 300.0)),
            ApplianceParams(run_energy_wh=(800.0, 800.0), pinned_load_wh=(400.0, 400.0)),
        ),
        appliance_cycles=(2, 1),
    )
    objective = Objective(problem, objective.settings)
    space = SearchSpace(
        (
            ApplianceSchedule((np.arange(8, 40), np.arange(50, 90)), min_gap_slots=4),
            ApplianceSchedule((np.arange(0, 96, 2),), min_gap_slots=0),
        )
    )
    result = DeviceSearch(problem, objective, space=space).solve()
    assert result.violations == []
    starts = result.plan.appliance_starts
    assert 8 <= starts[0, 0] < 40
    assert 50 <= starts[0, 1] < 90
    assert starts[1, 0] % 2 == 0
    assert result.objective.total_eur <= result.start_objective.total_eur
    assert result.stats.accepted.get("appliance", 0) + result.stats.rejected.get("appliance", 0) > 0


def test_full_charge_counts_the_highest_state_before_the_end() -> None:
    """With a deadline beyond the horizon the battery must have been full once, not at the end."""
    problem, objective = sc.build(sc.make_series("winter_dark"), "A", slots=64)
    settings = replace(
        objective.settings,
        full_charge_targets=(FullChargeTarget(target_soc_pct=95.0, deadline_slot=10_000),),
    )
    objective = Objective(problem, settings)
    result = DeviceSearch(problem, objective).solve()
    soc = simulate(problem, result.plan).soc_pct[0]
    assert result.objective.full_charge_penalty_eur == 0.0
    assert soc.max() >= 95.0 - 1e-6
    assert soc[-1] < 95.0 - 1.0  # it does not have to stay full to the end
    assert result.violations == []


def test_vehicle_rule_plan_charges_in_the_cheapest_slots() -> None:
    """The rule start charges a vehicle at its top level in the cheapest slots until the target."""
    problem, objective = sc.build(sc.make_series("price_spike"), "A", slots=96)
    rule = vehicle_rule_plan(problem, objective)
    assert rule is not None
    charge = rule.vehicle_charge[0]
    chosen = np.nonzero(charge > 0.0)[0]
    assert chosen.size > 0
    price = np.asarray(problem.import_price_per_wh)
    available = np.asarray(problem.kernel_arrays()["storage_available"])[len(problem.batteries)]
    others = np.nonzero((charge == 0.0) & (available > 0.0))[0]
    assert price[chosen].max() <= price[others].min() + 1e-12 or others.size == 0
    assert check_plan(problem, rule) == []


@pytest.mark.parametrize("deadline", [None, 60])
def test_vehicle_rule_plan_takes_the_slots_cheaper_than_the_value(deadline: Any) -> None:
    """After the target the rule start charges where the energy costs less than it is worth."""
    problem, objective = sc.build(sc.make_series("price_spike"), "A", slots=96)
    price = np.array(problem.import_price_per_wh)
    if deadline is not None:
        price[deadline] = 0.5 * price.min()  # the cheapest slot comes too late for the value
    unit = replace(
        problem.vehicles[0], initial_soc_pct=60.0, available=None, max_charge_power_w=2000.0
    )
    problem = replace(problem, vehicles=(unit,), import_price_per_wh=price)
    worth = float(np.quantile(price[: deadline or 96], 0.3)) / unit.charging_efficiency * 1000.0
    for target_pct in (50.0, 62.0):
        target = VehicleTarget(target_pct, deadline, ((100.0, worth),))
        settings = replace(objective.settings, vehicle_targets=(target,))
        rule = vehicle_rule_plan(problem, Objective(problem, settings))
        assert rule is not None
        charge = rule.vehicle_charge[0]
        cheap = price / unit.charging_efficiency < worth / 1000.0 - 1e-12
        if deadline is not None:
            assert not charge[deadline + 1 :].any()
            cheap[deadline:] = False
        chosen = charge > 0.0
        assert chosen[cheap].all() and 0 < cheap.sum() < 96
        if target_pct < unit.initial_soc_pct:
            assert not chosen[~cheap].any()
        assert check_plan(problem, rule) == []
    # Worth less than every slot costs: there is nothing to start from.
    target = VehicleTarget(50.0, deadline, ((100.0, 1e-6),))
    settings = replace(objective.settings, vehicle_targets=(target,))
    assert vehicle_rule_plan(problem, Objective(problem, settings)) is None


@pytest.mark.parametrize("plant", ["A", "B"])
def test_value_steps_keep_the_guard_and_the_plan_valid(plant: str) -> None:
    """A whole plant with value steps: never rising, valid, repeatable and with a warm start."""
    problem, objective = sc.build(sc.make_series("winter_clear"), plant, slots=96)
    targets = tuple(
        None if t is None else replace(t, value_steps=((90.0, 0.35), (100.0, 0.15)))
        for t in objective.settings.vehicle_targets
    )
    valued = Objective(problem, replace(objective.settings, vehicle_targets=targets))
    first = DeviceSearch(problem, valued).solve()
    again = DeviceSearch(problem, valued).solve()
    assert first.violations == []
    assert all(b < a for a, b in zip(first.trace, first.trace[1:]))
    assert np.array_equal(first.plan.vehicle_charge, again.plan.vehicle_charge)
    assert np.array_equal(first.plan.battery_grid_charge, again.plan.battery_grid_charge)
    # It is worth more than the plan that does not know the value.
    plain = DeviceSearch(problem, objective).solve()
    ignorant = valued.evaluate(plain.plan, simulate(problem, plain.plan))
    assert first.objective.total_eur < ignorant.total_eur - 0.01
    assert first.objective.vehicle_value_eur > ignorant.vehicle_value_eur
    warm = DeviceSearch(problem, valued).solve(first.plan)
    assert warm.objective.total_eur <= first.objective.total_eur + 1e-9
    # No vehicle charges after its departure for a value it can no longer earn.
    for index, target in enumerate(targets):
        if target is not None and target.deadline_slot is not None:
            assert not first.plan.vehicle_charge[index, target.deadline_slot :].any()


def test_the_start_variants_never_beat_the_guard() -> None:
    """The search with all starts is at least as good as the one from the empty plan only."""
    _, _, _, full = solve("A", "winter_clear", slots=96)
    _, _, _, plain = solve(
        "A",
        "winter_clear",
        slots=96,
        settings=SearchSettings(rule_starts=False, vehicle_frozen_view=False),
    )
    assert full.objective.total_eur <= plain.objective.total_eur + 1e-9


def two_battery_house(
    pv_wh: list[float],
    load_wh: list[float],
    tariff_ct: list[float],
    soc_pct: tuple[float, ...],
    **options: Any,
) -> PlanningProblem:
    """Return hourly slots with lossless batteries (4 kWh, 2 kW); grid energy costs 30 ct/kWh."""
    return PlanningProblem(
        slot_duration_h=1.0,
        pv_wh=np.array(pv_wh),
        load_wh=np.array(load_wh),
        import_price_per_wh=np.full(len(pv_wh), 30e-5),
        feed_in_tariff_per_wh=np.array(tariff_ct) * 1e-5,
        batteries=tuple(
            StorageParams(
                capacity_wh=4000.0,
                initial_soc_pct=soc,
                charging_efficiency=1.0,
                discharging_efficiency=1.0,
                max_charge_power_w=2000.0,
                max_discharge_power_w=2000.0,
                charge_rates=(0.0, 1.0),
                **options,
            )
            for soc in soc_pct
        ),
        inverters=tuple(
            InverterParams(
                max_power_w=5000.0,
                battery_index=index,
                dc_to_ac_efficiency=1.0,
                ac_to_dc_efficiency=1.0,
            )
            for index in range(len(soc_pct))
        ),
    )


class TestStartsForSeveralBatteries:
    """Two more starts, because batteries that are planned one at a time block each other."""

    SETTINGS = SearchSettings(discharge_levels=(1.0,), export_levels=(1.0,))

    def best(self, problem: PlanningProblem) -> float:
        """Return the objective of the plan found from scratch; stored energy has no value."""
        objective = Objective(problem, ObjectiveSettings())
        result = DeviceSearch(problem, objective, settings=self.SETTINGS).solve()
        assert result.violations == []
        return result.objective.total_eur

    def test_batteries_leave_the_surplus_to_the_feed_in(self) -> None:
        """2 kWh of PV are worth 10 ct/kWh, the next 2 kWh 2 ct. They are enough for the evening.

        A battery that waits gains nothing while the other one takes the surplus.
        """
        problem = two_battery_house(
            [2000.0, 2000.0, 0.0], [0.0, 0.0, 2000.0], [10.0, 2.0, 2.0], (0.0, 0.0)
        )
        empty = empty_plan(problem)
        for waiting in ([0], [0, 1]):
            alone = replace(empty, battery_pv_charge=empty.battery_pv_charge.copy())
            alone.battery_pv_charge[0, waiting] = 0.0
            assert simulate(problem, alone).grid_export_wh.sum() == 0.0

        assert self.best(problem) == pytest.approx(-0.20)

    def test_all_controls_reach_what_always_charging_reaches(self) -> None:
        """The full battery makes room before the PV, both are full again before the evening.

        4 kWh at 20 ct in slot 1, 8 kWh at 20 ct in the last two slots and the 2 kWh of slot 0
        that do not fit at 2 ct: no plan can earn more.
        """
        problem = replace(
            two_battery_house(
                [4000.0, 0.0, 4000.0, 2000.0, 0.0, 0.0],
                [0.0] * 6,
                [2.0, 20.0, 10.0, 10.0, 20.0, 20.0],
                (100.0, 0.0),
            ),
            direct_marketing=True,
        )

        assert self.best(problem) == pytest.approx(-2.44)
        # The configuration sets the switch for each battery, the result is the same.
        own = replace(self.SETTINGS, battery_pv_switchable=(True, True))
        found = DeviceSearch(problem, Objective(problem, ObjectiveSettings()), settings=own).solve()
        assert found.objective.total_eur == pytest.approx(-2.44)
        # The start and the trace of the winner cover both of its searches, from the empty plan on.
        objective = Objective(problem, ObjectiveSettings())
        found = DeviceSearch(problem, objective, settings=self.SETTINGS).solve()
        empty = empty_plan(problem)
        start = objective.evaluate(empty, simulate(problem, empty)).total_eur
        assert found.start_objective.total_eur == pytest.approx(start)
        assert found.trace[0] == pytest.approx(start)
        assert all(later < earlier for earlier, later in zip(found.trace, found.trace[1:]))

    @pytest.mark.parametrize("modes", [{"IDLE"}, {"IDLE", "GRID_SUPPORT_EXPORT"}])
    def test_a_battery_that_can_not_keep_charging_from_pv_is_planned(self, modes: set[str]) -> None:
        """Without NON_EXPORT and SELF_CONSUMPTION it has to be off when it does nothing else."""
        problem = two_battery_house([0.0, 2000.0], [1000.0, 0.0], [0.0, 0.0], (100.0, 50.0))
        first, second = problem.batteries
        problem = replace(problem, batteries=(first, replace(second, charge_rates=(0.0,))))
        settings = replace(
            self.SETTINGS, pv_charge_switchable=True, battery_modes=(None, frozenset(modes))
        )

        found = DeviceSearch(problem, Objective(problem, ObjectiveSettings()), settings=settings)

        assert not found.solve().violations

    def test_a_rounding_error_does_not_hold_the_batteries(self) -> None:
        """At a flat price plain self-consumption is the best plan, and none is cheaper.

        A plan of a further start that holds the batteries costs the same up to a rounding error,
        but covers no unplanned consumption.
        """
        pv_wh = [2400, 3000, 3400, 3500, 3200, 2800, 2000, 1200, 500, 100] + [0] * 11
        load_wh = [500, 500, 900, 1300, 600, 500, 500, 600, 1000, 1700, 1900, 1500, 900, 500, 400]
        problem = PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.array(pv_wh + [200, 800, 1600], dtype=float),
            load_wh=np.array(load_wh + [300] * 5 + [400, 700, 1100, 600], dtype=float),
            import_price_per_wh=np.full(24, 30e-5),
            feed_in_tariff_per_wh=np.full(24, 8e-5),
            batteries=tuple(
                StorageParams(
                    capacity_wh=10000.0,
                    initial_soc_pct=soc,
                    min_soc_pct=10.0,
                    charging_efficiency=0.95,
                    discharging_efficiency=0.95,
                    max_charge_power_w=3000.0,
                    max_discharge_power_w=3000.0,
                )
                for soc in (20.0, 30.0)
            ),
            inverters=tuple(
                InverterParams(
                    max_power_w=6000.0,
                    battery_index=index,
                    dc_to_ac_efficiency=0.96,
                    ac_to_dc_efficiency=0.96,
                )
                for index in range(2)
            ),
        )
        value = TerminalValueSettings(mode="FIXED", fixed_price_per_wh=15e-5)
        objective = Objective(problem, ObjectiveSettings(terminal_value=value))

        plan = DeviceSearch(problem, objective).solve().plan

        assert (plan.battery_discharge_limit > 0.0).all()

    @pytest.mark.parametrize(
        ("tariff_ct", "gain_eur"),
        [(0.9, 0.0), (1.0, 0.0), (1.2, 0.012)],
        ids=["below 1 ct", "exactly 1 ct", "above 1 ct"],
    )
    def test_a_further_start_needs_a_real_gain(
        self, tariff_ct: float, gain_eur: float, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Selling another 1 kWh of PV instead of storing it has to bring more than 1 ct."""
        problem = two_battery_house([0.0, 2000.0], [1000.0, 0.0], [0.0, tariff_ct], (100.0, 100.0))
        found = self.best(problem)
        monkeypatch.setattr(search_module, "resting_plan", lambda *_: None)

        assert self.best(problem) - found == pytest.approx(gain_eur, abs=TOLERANCE_EUR)

    @pytest.mark.parametrize("further_first", [True, False])
    @pytest.mark.parametrize(
        ("further_eur", "valid", "winner"),
        [
            (-3000 * 1e-5, {"usual", "further"}, "usual"),  # with 1 ct added: below -2000 * 1e-5
            (-0.0301, {"usual", "further"}, "further"),
            (-0.0301, {"usual"}, "usual"),
            (0.0, {"further"}, "further"),
            (-3000 * 1e-5, set(), "usual"),
            (-0.0301, set(), "further"),
        ],
    )
    def test_the_order_of_the_starts_does_not_decide(
        self,
        further_eur: float,
        valid: set[str],
        winner: str,
        further_first: bool,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The usual start costs -2 ct. Exactly 1 ct less is not enough for the further one."""
        problem = two_battery_house([0.0], [0.0], [0.0], (50.0, 50.0))
        search = DeviceSearch(problem, Objective(problem, ObjectiveSettings()))
        usual = Mock(further=False, breakdown=Mock(total_eur=-2000 * 1e-5))
        further = Mock(further=True, breakdown=Mock(total_eur=further_eur))
        names = {id(usual): "usual", id(further): "further"}
        monkeypatch.setattr(search, "_passes_check", lambda outcome: names[id(outcome)] in valid)
        candidates = [further, usual] if further_first else [usual, further]

        best, passes = search._cheapest_valid(candidates, search_module.FURTHER_MARGIN_EUR)

        assert names[id(best)] == winner
        assert passes is bool(valid)

    def test_batteries_are_only_held_where_that_gains_something(self) -> None:
        """Battery 1 keeps its energy for the high price, nothing is gained by the other holds."""
        problem = replace(
            two_battery_house([0.0] * 4, [0.0, 2000.0, 2000.0, 0.0], [0.0] * 4, (50.0, 0.0)),
            import_price_per_wh=np.array([20, 20, 40, 20]) * 1e-5,
        )
        objective = Objective(problem, ObjectiveSettings())
        plan = empty_plan(problem)
        plan.battery_discharge_limit[:] = 0.0
        plan.battery_discharge_limit[0, 2] = 1.0
        plan.battery_pv_charge[:] = 0.0

        released = release_free_holds(problem, objective, plan, self.SETTINGS)

        np.testing.assert_array_equal(released.battery_discharge_limit, [[1, 0, 1, 1], [1] * 4])
        np.testing.assert_array_equal(released.battery_pv_charge[0, [0, 1, 3]], [1, 0, 1])
        late = release_free_holds(problem, objective, plan, self.SETTINGS, deadline=0.0)
        np.testing.assert_array_equal(late.battery_discharge_limit, plan.battery_discharge_limit)
        # A grid charge and the hold of a full charge are no holds to release.
        plan.battery_grid_charge[1, 0] = 1.0
        kept = replace(problem.batteries[1], full_charge_hold_slots=2)
        held = replace(problem, batteries=(problem.batteries[0], kept))
        released = release_free_holds(
            problem, Objective(problem, ObjectiveSettings()), plan, self.SETTINGS
        )
        assert released.battery_discharge_limit[1].tolist() == [0, 1, 1, 1]
        plan.battery_grid_charge[1, 0] = 0.0
        released = release_free_holds(
            held, Objective(held, ObjectiveSettings()), plan, self.SETTINGS
        )
        assert released.battery_discharge_limit[1].tolist() == [0, 0, 1, 1]

    def test_a_release_keeps_a_pv_ceiling_that_feeds_in(self) -> None:
        """Storing only the PV above the export limit in slot 0 leaves room for the cheap PV.

        Without that ceiling 1.5 kWh would be sold at 2 ct instead of 10 ct. Covering the house
        costs nothing beside it. Slot 2 has no PV, so nothing keeps the ceiling there.
        """
        problem = replace(
            two_battery_house([2000.0, 1500.0, 0.0], [0.0] * 3, [10.0, 2.0, 2.0], (50.0,)),
            grid=GridConnection(export_limit_w=1500.0),
        )
        settings = replace(self.SETTINGS, battery_pv_limitable=(True,), pv_charge_switchable=True)
        objective = Objective(problem, ObjectiveSettings())
        plan = empty_plan(problem)
        plan.battery_discharge_limit[:] = 0.0
        plan.battery_pv_charge[0] = [0.25, 1.0, 0.0]
        held = simulate(problem, plan)
        assert held.grid_export_wh.tolist() == pytest.approx([1500.0, 0.0, 0.0])

        released = release_free_holds(problem, objective, plan, settings)

        assert released.battery_discharge_limit.tolist() == [[1.0, 1.0, 1.0]]
        assert released.battery_pv_charge.tolist() == [[0.25, 1.0, 1.0]]
        assert check_plan(problem, released, settings=settings) == []
        before = objective.evaluate(plan, held).total_eur
        after = objective.evaluate(released, simulate(problem, released)).total_eur
        assert before == pytest.approx(-0.15)
        assert after <= before + TOLERANCE_EUR

    def test_a_battery_that_can_not_discharge_keeps_its_hold(self) -> None:
        """It is too cold, for example, or its mode forbids it. It can still charge from PV."""
        soc_pct = (100.0, 50.0, 50.0, 50.0)
        problem = two_battery_house([0.0, 500.0], [500.0, 0.0], [0.0, 0.0], soc_pct)
        first, cold, *others = problem.batteries
        cold = replace(cold, max_discharge_power_w=0.0)
        problem = replace(problem, batteries=(first, cold, *others))
        modes = (None, None, frozenset({"IDLE", "NON_EXPORT"}), frozenset({"IDLE"}))
        settings = replace(
            self.SETTINGS,
            discharge_levels=(0.5, 1.0),
            pv_charge_switchable=True,
            battery_modes=modes,
        )
        plan = empty_plan(problem)
        plan.battery_discharge_limit[:] = plan.battery_pv_charge[:] = 0.0

        released = release_free_holds(
            problem, Objective(problem, ObjectiveSettings()), plan, settings
        )

        assert released.battery_discharge_limit.tolist() == [[1.0, 1.0]] + [[0.0, 0.0]] * 3
        assert released.battery_pv_charge[:, 1].tolist() == [1.0, 1.0, 1.0, 0.0]
        assert check_plan(problem, released, settings=settings) == []

    def test_a_release_can_free_another_hold(self) -> None:
        """Battery 1 covers the house once battery 2 does not take the PV of the first slot."""
        problem = two_battery_house([2000.0, 2000.0], [1000.0, 2000.0], [0.0, 40.0], (100.0, 0.0))
        objective = Objective(problem, ObjectiveSettings())
        plan = empty_plan(problem)
        plan.battery_discharge_limit[:] = plan.battery_pv_charge[:] = 0.0

        released = release_free_holds(problem, objective, plan, self.SETTINGS)

        assert released.battery_discharge_limit.tolist() == [[1.0, 0.0], [1.0, 0.0]]

    def test_a_release_that_is_not_allowed_is_not_used(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        problem = two_battery_house([0.0], [1000.0], [0.0], (100.0, 100.0))
        search = DeviceSearch(
            problem, Objective(problem, ObjectiveSettings()), settings=self.SETTINGS
        )
        outcome = search._search_from(empty_plan(problem), "batteries_first", (), None)
        wrong = outcome.plan.copy()
        wrong.battery_discharge_limit[:] = 0.7
        release = Mock(return_value=wrong)
        monkeypatch.setattr(search_module, "release_free_holds", release)

        assert search._without_free_holds(outcome, 5.0) is outcome
        assert release.call_args.args[-1] == 5.0

    def test_many_releases_do_not_add_up_to_a_loss(self) -> None:
        problem = two_battery_house([0.0], [1000.0], [0.0], (100.0, 100.0))
        plan = empty_plan(problem)
        plan.battery_discharge_limit[:] = 0.0
        objective = Mock()
        objective.evaluate = lambda trial, sim: Mock(
            total_eur=0.9e-9 * float(trial.battery_discharge_limit.sum())
        )

        released = release_free_holds(problem, objective, plan, self.SETTINGS)

        assert released.battery_discharge_limit.sum() == 1.0

    @pytest.mark.parametrize(
        ("modes", "discharge_w", "idle"),
        [
            (None, 2000.0, False),
            (None, 0.0, False),
            ({"IDLE", "NON_EXPORT"}, 2000.0, False),
            ({"IDLE", "SELF_CONSUMPTION"}, 2000.0, False),
            ({"IDLE", "SELF_CONSUMPTION"}, 0.0, True),
            ({"IDLE", "GRID_SUPPORT_EXPORT"}, 2000.0, True),
        ],
    )
    def test_when_a_battery_can_only_be_off(
        self, modes: set[str] | None, discharge_w: float, idle: bool
    ) -> None:
        problem = two_battery_house([0.0], [0.0], [0.0], (50.0,))
        battery = replace(problem.batteries[0], max_discharge_power_w=discharge_w)
        own = None if modes is None else frozenset(modes)
        settings = replace(self.SETTINGS, battery_modes=(own,))

        assert has_to_idle(replace(problem, batteries=(battery,)), settings, 0) is idle

    def test_one_order_of_the_devices_has_the_further_starts_too(self) -> None:
        problem = two_battery_house([2000.0], [0.0], [10.0], (0.0, 0.0))
        settings = replace(self.SETTINGS, start_orders=("batteries_first",), refine_factor=1)
        objective = Objective(problem, ObjectiveSettings())

        found = DeviceSearch(problem, objective, settings=settings).solve()

        assert found.objective.total_eur == pytest.approx(-0.20)

    def test_the_effort_of_all_searches_is_added(self) -> None:
        first = SearchStats(passes=1, clipped_slots=1, failed_heat_sources={0})
        first.excess_max_eur.update({"pair": 0.3, "battery": 0.1})
        second = SearchStats(passes=2, clipped_slots=3, failed_heat_sources={1})
        second.excess_max_eur.update({"pair": 0.2, "battery": 0.4})

        first.add(second)

        assert (first.passes, first.clipped_slots, first.failed_heat_sources) == (3, 4, {0, 1})
        assert first.excess_max_eur == {"pair": 0.3, "battery": 0.4}

    def test_the_plan_of_a_further_start_has_no_needless_hold(self) -> None:
        """Selling the PV of slot 1 needs a hold there, the slots without PV and load need none."""
        problem = two_battery_house(
            [0.0, 2000.0, 0.0, 0.0], [1000.0, 0.0, 0.0, 0.0], [2.0, 10.0, 2.0, 2.0], (100.0, 100.0)
        )
        objective = Objective(problem, ObjectiveSettings())

        found = DeviceSearch(problem, objective, settings=self.SETTINGS).solve()

        assert found.objective.total_eur == pytest.approx(-0.20)
        assert (found.plan.battery_discharge_limit[:, 2:] > 0.0).all()

    def test_a_further_start_is_compared_after_its_release(self) -> None:
        """Held, the batteries sell PV but do not cover the house: a gain of 0.5 ct, released 15.5."""
        problem = two_battery_house([0.0, 2000.0], [500.0, 0.0], [0.0, 7.75], (50.0, 50.0))
        objective = Objective(problem, ObjectiveSettings())
        settings = replace(self.SETTINGS, max_passes=0, refine_factor=1)

        found = DeviceSearch(problem, objective, settings=settings).solve()

        assert found.objective.total_eur == pytest.approx(-0.155)
        assert found.trace[-1] == pytest.approx(found.objective.total_eur)

    def test_a_release_that_lowers_the_objective_is_in_the_trace(self) -> None:
        """Out of time the held batteries do not cover the house, the release still does."""
        problem = two_battery_house([0.0], [1000.0], [0.0], (100.0, 100.0))
        objective = Objective(problem, ObjectiveSettings())
        resting = resting_plan(problem, empty_plan(problem), self.SETTINGS)
        assert resting is not None
        search = DeviceSearch(problem, objective, settings=self.SETTINGS)
        outcome = search._search_from(resting, "batteries_first", (), 0.0)
        assert outcome.breakdown.total_eur == pytest.approx(0.30)

        released = search._without_free_holds(outcome, None)

        assert released.breakdown.total_eur == pytest.approx(0.0)
        assert released.trace == [*outcome.trace, released.breakdown.total_eur]

    def test_a_warm_start_covers_unplanned_consumption_from_the_reserve(self) -> None:
        """A battery that is only held at its reserve is released in a plan of the last run too."""
        problem = two_battery_house(
            [0.0, 0.0], [500.0, 500.0], [2.0, 2.0], (50.0, 50.0), discharge_floor_pct=(50.0, 50.0)
        )
        start = empty_plan(problem)
        start.battery_discharge_limit[:] = 0.0
        settings = replace(self.SETTINGS, time_budget_s=1e-9)
        search = DeviceSearch(problem, Objective(problem, ObjectiveSettings()), settings=settings)

        found = search.solve(start)

        assert found.stats.winner == "warm"
        assert (found.plan.battery_discharge_limit == 1.0).all()

    def test_the_further_starts_keep_the_time_budget_and_the_changed_devices(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every search of a start ends at the same deadline, and its effort is counted."""
        problem = two_battery_house([0.0, 2000.0], [1000.0, 0.0], [2.0, 10.0], (100.0, 100.0))
        calls: list[tuple[Any, Any]] = []
        passes: list[int] = []
        original = DeviceSearch._search_from

        def spy(search: DeviceSearch, plan: Plan, order: str, affected: Any, deadline: Any) -> Any:
            outcome = original(search, plan, order, affected, deadline)
            calls.append((tuple(affected), deadline))
            passes.append(outcome.stats.passes)
            return outcome

        monkeypatch.setattr(DeviceSearch, "_search_from", spy)
        settings = replace(self.SETTINGS, time_budget_s=60.0, refine_factor=1)
        changed = (DeviceRef("battery", 1),)
        search = DeviceSearch(problem, Objective(problem, ObjectiveSettings()), settings=settings)
        found = search.solve(affected=changed)

        assert len({deadline for _, deadline in calls}) == 1
        assert None not in {deadline for _, deadline in calls}
        # Only the second search of the start that charges first goes on from a finished plan.
        assert [affected for affected, _ in calls].count(()) == 1
        assert found.stats.passes == sum(passes)

    def test_plans_are_compared_as_they_are_emitted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Dropping the charging an import limit cuts lowers an objective after the search.

        A further start that was cheaper only before that step must not win.
        """
        house = two_battery_house(
            [4000, 0, 0, 0, 500, 0, 0, 0, 2500, 1500, 1000],
            [0, 1500, 2000, 3000, 2500, 2500, 0, 2000, 3000, 2000, 2500],
            [7, 2, 21, 0, 18, 23, 2, 0, 7, 1, 18],
            (50.0, 100.0, 50.0),
            peak_shaving=True,
        )
        sizes = ((2000.0, 2000.0), (6000.0, 2000.0), (6000.0, 1000.0))
        price_ct = [30, 25, 28, 30, 35, 16, 28, 23, 19, 25, 41]
        problem = replace(
            house,
            import_price_per_wh=np.array(price_ct) * 1e-5,
            batteries=tuple(
                replace(
                    battery,
                    capacity_wh=capacity_wh,
                    max_charge_power_w=charge_w,
                    charge_rates=(0.0, 0.5, 1.0),
                    charging_efficiency=0.95,
                    discharging_efficiency=0.95,
                )
                for battery, (capacity_wh, charge_w) in zip(house.batteries, sizes)
            ),
            direct_marketing=True,
            grid=GridConnection(import_limit_w=500.0),
        )
        objective = Objective(
            problem,
            ObjectiveSettings(
                terminal_value=TerminalValueSettings(mode="FIXED", fixed_price_per_wh=1e-4),
                full_charge_targets=(FullChargeTarget(100.0, 5), None, None),
            ),
        )
        settings = replace(self.SETTINGS, dp_transitions=2000)
        found = DeviceSearch(problem, objective, settings=settings).solve()
        monkeypatch.setattr(search_module, "resting_plan", lambda *_: None)
        usual = DeviceSearch(problem, objective, settings=settings).solve()

        assert found.objective.total_eur <= usual.objective.total_eur + TOLERANCE_EUR

    def test_a_secured_full_charge_stays_in_the_further_start(self) -> None:
        """The battery that charges from the grid for its full charge keeps its actions."""
        problem = two_battery_house([0.0, 2000.0], [1000.0, 0.0], [2.0, 10.0], (50.0, 50.0))
        plan = empty_plan(problem)
        plan.battery_grid_charge[1, 0] = 1.0

        resting = resting_plan(problem, plan, self.SETTINGS)

        assert resting is not None
        assert not resting.battery_pv_charge[0].any()
        assert not resting.battery_discharge_limit[0].any()
        np.testing.assert_array_equal(resting.battery_grid_charge, plan.battery_grid_charge)
        np.testing.assert_array_equal(resting.battery_pv_charge[1], plan.battery_pv_charge[1])

    def test_a_short_hold_of_a_full_charge_keeps_the_further_starts(self) -> None:
        """The battery is free after its hold, and both would recharge at the high tariff."""
        problem = two_battery_house(
            [0.0, 0.0, 0.0, 2000.0], [0.0, 0.0, 1000.0, 0.0], [2.0, 2.0, 2.0, 10.0], (100.0, 100.0)
        )
        held = replace(problem.batteries[1], full_charge_hold_slots=1)
        problem = replace(problem, batteries=(problem.batteries[0], held))
        plan = empty_plan(problem)

        resting = resting_plan(problem, plan, self.SETTINGS)
        found = DeviceSearch(
            problem, Objective(problem, ObjectiveSettings()), settings=self.SETTINGS
        ).solve()

        assert resting is not None
        assert resting.battery_pv_charge.tolist() == [[0, 0, 0, 0], [1, 0, 0, 0]]
        assert resting.battery_discharge_limit[1].tolist() == [0, 0, 0, 0]
        assert found.violations == []
        assert found.objective.total_eur == pytest.approx(0.40)  # 0.50 without them

    def test_the_further_starts_never_make_the_plan_worse(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A further start leads on the coarse grid, a usual one is cheaper on the fine grid."""
        problem, objective = sc.build(
            sc.make_series("negative_prices"),
            "A",
            offset=16,
            slots=32,
            battery_rates=(0.0, 1.0),
            batteries=((5000.0, 40.0, 10.0, 2500.0), (10000.0, 30.0, 10.0, 5000.0)),
            vehicles=(),
        )
        settings = replace(self.SETTINGS, dp_transitions=2000)
        found = DeviceSearch(problem, objective, settings=settings).solve()
        monkeypatch.setattr(
            "akkudoktoreos.optimization.search.search.resting_plan", lambda *_: None
        )
        usual = DeviceSearch(problem, objective, settings=settings).solve()

        assert found.stats.starts > usual.stats.starts
        assert found.objective.total_eur <= usual.objective.total_eur + TOLERANCE_EUR

    @pytest.mark.parametrize(
        ("batteries", "switchable", "hold_slots"),
        [(1, (), 0), (2, (True, False), 0), (2, (), 2)],
        ids=["one battery", "one switchable battery", "full charge held"],
    )
    def test_no_further_start(
        self, batteries: int, switchable: tuple[bool, ...], hold_slots: int
    ) -> None:
        """Fewer than two batteries that can be switched off get no further start."""
        problem = two_battery_house(
            [0.0, 2000.0],
            [1000.0, 0.0],
            [2.0, 10.0],
            (100.0,) * batteries,
            full_charge_hold_slots=hold_slots,
        )
        settings = replace(self.SETTINGS, battery_pv_switchable=switchable)

        assert resting_plan(problem, empty_plan(problem), settings) is None


class TestSecureFullCharge:
    """Full-charge start plans before any cost improvement passes run."""

    def test_the_start_plan_reaches_a_reachable_full_charge_target(self) -> None:
        """A hard full charge target is met by the start plan itself, not left to the search."""
        problem, objective = sc.build(sc.make_series("winter_dark"), "A", slots=96)
        settings = replace(
            objective.settings,
            full_charge_targets=(FullChargeTarget(target_soc_pct=100.0, deadline_slot=10_000),),
        )
        objective = Objective(problem, settings)
        empty = empty_plan(problem)
        assert simulate(problem, empty).soc_pct[0].max() < 100.0 - 1e-6
        secured = secure_full_charge(problem, objective, empty)
        assert simulate(problem, secured).soc_pct[0].max() >= 100.0 - 1e-6
        assert check_plan(problem, secured) == []
        # Without a target, nothing changes.
        plain = Objective(problem, replace(settings, full_charge_targets=(None,)))
        assert secure_full_charge(problem, plain, empty) is empty

    @pytest.mark.parametrize(
        ("deadline", "ac_power_w", "grid_limit_w", "saturated_slots", "expected_pct"),
        [
            (24, 1000, 1000, None, 100),
            (16, 1000, 1000, None, 90),
            (24, 0, 1000, None, 50),
            (24, 1000, 500, None, 80),
            (24, 1000, 1000, (12, 24), 80),
            (37, 1000, 1000, (0, 17), 100),
            (24, 1000, 1000, (0, 24), 50),
        ],
    )
    def test_cold_start_at_zero_time_budget(
        self,
        deadline: int,
        ac_power_w: int,
        grid_limit_w: int,
        saturated_slots: tuple[int, int] | None,
        expected_pct: int,
    ) -> None:
        """A 20-slot top-up respects the deadline, inverter and shared grid limit."""
        battery = StorageParams(
            capacity_wh=10_000,
            initial_soc_pct=50,
            max_charge_power_w=1000,
            max_discharge_power_w=0,
            charging_efficiency=1.0,
            charge_rates=(0.0, 0.5, 1.0),
            peak_shaving=saturated_slots is None,
        )
        load_wh = np.zeros(96)
        prices = np.r_[np.full(deadline, 0.0002), np.zeros(96 - deadline)]
        if saturated_slots is not None:
            blocked = slice(*saturated_slots)
            load_wh[blocked] = grid_limit_w * 0.25
            load_wh[saturated_slots[0]] += 25.0  # an existing overload in one slot
            prices[blocked] = 0.0001  # cheaper than the slots with room for charging
        problem = PlanningProblem(
            slot_duration_h=0.25,
            pv_wh=np.zeros(96),
            load_wh=load_wh,
            import_price_per_wh=prices,
            feed_in_tariff_per_wh=np.zeros(96),
            batteries=(battery,),
            inverters=(InverterParams(max_power_w=1000, max_ac_charge_power_w=ac_power_w),),
            grid=GridConnection(import_limit_w=grid_limit_w),
        )
        objective = Objective(
            problem, ObjectiveSettings(full_charge_targets=(FullChargeTarget(100, deadline),))
        )
        result = DeviceSearch(
            problem, objective, settings=SearchSettings(time_budget_s=0.0)
        ).solve()
        sim = simulate(problem, result.plan)
        assert result.stats.stop == "time"
        assert result.violations == []
        assert sim.soc_pct[0, : deadline + 1].max() == pytest.approx(expected_pct)
        assert not result.plan.battery_grid_charge[0, deadline:].any()
        seed_excess = simulate(problem, empty_plan(problem)).import_excess_wh
        assert np.all(sim.import_excess_wh <= seed_excess + 1e-6)
        if saturated_slots is not None:
            assert not result.plan.battery_grid_charge[0, slice(*saturated_slots)].any()
        if expected_pct == 100:
            assert np.count_nonzero(result.plan.battery_grid_charge) == 20
            limited = secure_full_charge(problem, objective, empty_plan(problem), rounds=12)
            assert np.count_nonzero(limited.battery_grid_charge) == 12
            limited = secure_full_charge(problem, objective, empty_plan(problem), candidate_slots=1)
            assert np.count_nonzero(limited.battery_grid_charge) == 12
            seed = empty_plan(problem)
            assert secure_full_charge(problem, objective, seed, rounds=0) is seed


def test_the_guard_prefilter_remembers_a_full_charge_reached_before_the_changed_slot() -> None:
    """Dropping a later grid charge is no loss when the full charge was reached earlier."""
    problem, objective = sc.build(sc.make_series("winter_clear"), "A", slots=96)
    settings = replace(
        objective.settings,
        full_charge_targets=(FullChargeTarget(target_soc_pct=100.0, deadline_slot=10_000),),
    )
    objective = Objective(problem, settings)
    candidate = empty_plan(problem)
    candidate.battery_grid_charge[0, :12] = 1.0  # full at slot 5
    # The current plan also charges from the grid long after the battery was full.
    current = candidate.copy()
    current.battery_grid_charge[0, 20] = 0.5
    result = simulate(problem, current)
    assert objective.evaluate(current, result).full_charge_penalty_eur == 0.0
    assert objective.evaluate(candidate, simulate(problem, candidate)).total_eur < (
        objective.evaluate(current, result).total_eur - 0.01
    )
    search = DeviceSearch(problem, objective)
    search._adopt(current)
    assert search._consider(candidate, "test")
    assert search._stats.pruned == {}
    assert search._breakdown.full_charge_penalty_eur == 0.0


def test_a_warm_start_is_checked_against_the_cold_search() -> None:
    """The plan from a given start never ends worse than the cold search beyond the margin."""
    problem, objective = sc.build(sc.make_series("winter_clear"), "A", slots=48)
    quick = SearchSettings(max_passes=0, refine_factor=1, random_starts=0)
    bad = empty_plan(problem)
    bad.vehicle_charge[0, :] = 1.0  # charges whenever it can, at any price
    only_warm = DeviceSearch(
        problem, objective, settings=replace(quick, warm_start_compare=False)
    ).solve(bad)
    cold = DeviceSearch(problem, objective, settings=quick).solve()
    compared = DeviceSearch(problem, objective, settings=quick).solve(bad)
    assert only_warm.stats.winner == "warm" and only_warm.stats.starts == 1
    assert cold.objective.total_eur < only_warm.objective.total_eur - 0.01  # the premise
    assert compared.stats.winner == "cold" and compared.stats.starts > 1
    assert compared.objective.total_eur == pytest.approx(cold.objective.total_eur)
    assert compared.violations == []
    # A margin larger than the gap keeps the warm start (the calm plan).
    kept = DeviceSearch(
        problem, objective, settings=replace(quick, warm_start_keep_margin_eur=1e6)
    ).solve(bad)
    assert kept.stats.winner == "warm"
    assert np.array_equal(kept.plan.vehicle_charge, only_warm.plan.vehicle_charge)
    with pytest.raises(ValueError, match="must not be negative"):
        SearchSettings(warm_start_keep_margin_eur=-0.1)


def test_a_good_warm_start_is_kept_and_its_full_charge_target_is_secured() -> None:
    problem, objective = sc.build(sc.make_series("winter_clear"), "A", slots=48)
    full = DeviceSearch(problem, objective).solve()
    again = DeviceSearch(problem, objective).solve(full.plan)
    assert again.stats.winner == "warm"  # the best plan stands unless a cold plan beats it
    assert np.array_equal(again.plan.battery_grid_charge, full.plan.battery_grid_charge)
    assert again.objective.total_eur <= full.objective.total_eur + 1e-9
    # A warm start that misses a reachable full charge target is repaired before the search.
    problem, objective = sc.build(sc.make_series("winter_dark"), "A", slots=96)
    target = replace(
        objective.settings,
        full_charge_targets=(FullChargeTarget(target_soc_pct=100.0, deadline_slot=10_000),),
    )
    objective = Objective(problem, target)
    result = DeviceSearch(
        problem,
        objective,
        settings=SearchSettings(max_passes=0, warm_start_compare=False, refine_factor=1),
    ).solve(empty_plan(problem))
    assert simulate(problem, result.plan).soc_pct[0].max() >= 100.0 - 1e-6


@pytest.mark.parametrize("reverse_inverters", [False, True])
def test_discharge_normalization_preserves_each_batterys_delivery(reverse_inverters: bool) -> None:
    """Lift equivalent ceilings independently, keeping deliberate limits even in the last slot."""
    problem, _ = sc.build(sc.make_series("winter_clear"), "A", slots=3)
    battery = StorageParams(
        capacity_wh=5000.0,
        initial_soc_pct=60.0,
        max_discharge_power_w=1000.0,
        discharging_efficiency=0.8,
    )
    inverters = tuple(
        InverterParams(
            max_power_w=1000.0,
            battery_index=index,
            dc_to_ac_efficiency_curve=((0.0, 0.6), (0.5, 0.9), (1.0, 0.9)),
        )
        for index in ((1, 0) if reverse_inverters else (0, 1))
    )
    problem = replace(
        problem,
        batteries=(battery, battery),
        inverters=inverters,
        vehicles=(),
        pv_wh=np.zeros(3),
        load_wh=np.array([5.0, 25.0, 300.0]),
        first_slot_fraction=0.5,
    )
    plan = Plan.idle(problem)
    plan.battery_discharge_limit[:] = [[0.3, 0.0, 0.2], [0.2, 0.3, 0.3]]
    normalized = normalize_discharge(problem, plan, SearchSettings())
    np.testing.assert_array_equal(
        normalized.battery_discharge_limit, [[1.0, 0.0, 0.2], [1.0, 1.0, 0.3]]
    )
    before, after = simulate(problem, plan), simulate(problem, normalized)
    np.testing.assert_array_equal(before.grid_import_wh, after.grid_import_wh)
    np.testing.assert_array_equal(before.battery_discharge_ac_wh, after.battery_discharge_ac_wh)
    np.testing.assert_array_equal(before.soc_wh, after.soc_wh)
    np.testing.assert_array_equal(before.final_soc_wh, after.final_soc_wh)


def test_a_found_plan_holds_back_only_where_it_limits() -> None:
    """A search result already uses the largest equivalent levels."""
    problem, _, _, result = solve("A", "winter_clear", slots=96)
    assert normalize_discharge(problem, result.plan, SearchSettings()) is result.plan


def test_a_plan_taken_over_from_an_earlier_forecast_is_normalized() -> None:
    """Warm start: ceilings that no longer limit under the new forecast become "no limit"."""
    problem, _ = sc.build(sc.make_series("winter_clear"), "A", slots=96)
    previous = Plan.idle(problem)
    previous.battery_discharge_limit[0] = 0.3
    lower = replace(problem, load_wh=np.asarray(problem.load_wh) * 0.1)
    taken = shift_plan(lower, previous, 0)
    active = taken.battery_discharge_limit[0] > 0.0
    assert active.any()
    assert np.all(taken.battery_discharge_limit[0][active] == 1.0)
    # Under the old forecast the same ceilings limit in some slots and stay.
    kept = shift_plan(problem, previous, 0)
    assert np.any(kept.battery_discharge_limit[0] == 0.3)
