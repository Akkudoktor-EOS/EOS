"""PV charge limit of a battery under a grid export limit (issue 1636).

With ``adapter_supports_pv_charge_limit`` the plan sets the power a battery takes from PV surplus
per slot. PV is then fed in up to the export limit first, and the battery takes the rest.
"""

from dataclasses import replace
from typing import Any, Optional, Union
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_ohmrakel42ems import SIMPLE_DEVICES, START, configure
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
    resolve_task,
)
from test_searchscenarios import build, make_series

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.emplan import FRBCInstruction
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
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
    TerminalValueSettings,
)
from akkudoktoreos.optimization.planner import run_planning, warm_start_of
from akkudoktoreos.optimization.search import (
    DeviceSearch,
    SearchSettings,
    check_plan,
    repair_plan,
    shift_plan,
)
from akkudoktoreos.optimization.search.actions import (
    battery_actions,
    release_pv_limit,
    release_reserve,
)
from akkudoktoreos.optimization.solution import (
    battery_operation,
    plan_from_frames,
    plan_from_instructions,
    solution_frames,
)
from akkudoktoreos.utils.datetimeutil import to_datetime

PRICE = 0.30e-3
TARIFF = 0.08e-3
EXPORT_LIMIT_W = 6000.0


def sun_w(per_hour: int, peak_w: float = 10_000.0, days: int = 1) -> np.ndarray:
    """PV power of clear days, sunrise 06:00 and sunset 20:00."""
    hours = (np.arange(24 * per_hour) + 0.5) / per_hour
    height = np.sin(np.pi * (hours - 6.0) / 14.0)
    day = np.where((hours > 6.0) & (hours < 20.0), np.clip(height, 0.0, None) ** 1.5, 0.0)
    return np.tile(peak_w * day, days)


def home(
    pv_w: np.ndarray,
    per_hour: int = 1,
    *,
    batteries: int = 1,
    export_limit_w: Optional[float] = EXPORT_LIMIT_W,
    load_w: float = 500.0,
    inverter_w: float = 20_000.0,
    tariff: Union[float, np.ndarray] = TARIFF,
    direct_marketing: bool = False,
    **storage: Any,
) -> PlanningProblem:
    """The house of the measurement in issue 481: 10 kWh, 5 kW, half a kilowatt of load."""
    slots = len(pv_w)
    unit: dict[str, Any] = dict(
        capacity_wh=10_000.0 / batteries,
        initial_soc_pct=10.0,
        min_soc_pct=10.0,
        max_charge_power_w=5000.0 / batteries,
        max_discharge_power_w=5000.0 / batteries,
        charging_efficiency=1.0,
        discharging_efficiency=1.0,
    )
    unit.update(storage)
    return PlanningProblem(
        slot_duration_h=1.0 / per_hour,
        pv_wh=pv_w / per_hour,
        load_wh=np.full(slots, load_w / per_hour),
        import_price_per_wh=np.full(slots, PRICE),
        feed_in_tariff_per_wh=np.broadcast_to(np.asarray(tariff, dtype=float), slots).copy(),
        batteries=tuple(StorageParams(**unit) for _ in range(batteries)),
        inverters=tuple(
            InverterParams(max_power_w=inverter_w / batteries, battery_index=index)
            for index in range(batteries)
        ),
        grid=GridConnection(None, export_limit_w),
        direct_marketing=direct_marketing,
    )


def settings(problem: PlanningProblem, limits: bool = True, **update: Any) -> SearchSettings:
    values: dict[str, Any] = dict(
        pv_charge_switchable=False, battery_pv_limitable=(limits,) * len(problem.batteries)
    )
    values.update(update)
    return SearchSettings(**values)


def solve(problem: PlanningProblem, limits: bool = True, **update: Any) -> tuple[Plan, float]:
    """Plan the problem; return the plan and its objective."""
    objective = Objective(
        problem, ObjectiveSettings(terminal_value=TerminalValueSettings(fixed_price_per_wh=2e-4))
    )
    found = DeviceSearch(problem, objective, settings=settings(problem, limits, **update)).solve()
    assert found.violations == []
    return found.plan, found.objective.total_eur


def curtailed_kwh(problem: PlanningProblem, plan: Plan) -> float:
    return float(simulate(problem, plan).export_curtailed_wh.sum()) / 1000.0


def least_curtailed_kwh(problem: PlanningProblem) -> float:
    """What no plan can store: the PV above load and limit that exceeds the free capacity."""
    slot_h = problem.slot_duration_h
    limit_w = problem.grid.export_limit_w or np.inf
    excess = np.clip(problem.pv_wh - problem.load_wh - limit_w * slot_h, 0.0, None).sum()
    room = sum(
        (b.max_soc_pct - b.initial_soc_pct) / 100.0 * b.capacity_wh / b.charging_efficiency
        for b in problem.batteries
    )
    return float(max(excess - room, 0.0)) / 1000.0


class TestKernel:
    """PV charging up to a ceiling in the simulation."""

    def plan(self, problem: PlanningProblem, ceiling: float) -> Plan:
        plan = Plan.idle(problem)
        plan.battery_pv_charge[:] = ceiling
        return plan

    @pytest.mark.parametrize("per_hour", [1, 4])
    def test_the_battery_takes_at_most_the_ceiling_and_the_rest_is_fed_in(
        self, per_hour: int
    ) -> None:
        problem = home(np.full(per_hour, 8500.0), per_hour)
        result = simulate(problem, self.plan(problem, 0.4))
        # 8 kW of surplus: 2 kW (0.4 of 5 kW) into the battery, 6 kW into the grid.
        assert result.battery_pv_charge_wh.sum() == pytest.approx(2000.0)
        assert result.grid_export_wh.sum() == pytest.approx(6000.0)
        assert result.export_curtailed_wh.sum() == pytest.approx(0.0)

    def test_a_ceiling_above_the_surplus_changes_nothing(self) -> None:
        problem = home(np.full(4, 2000.0))
        limited = simulate(problem, self.plan(problem, 0.5))
        free = simulate(problem, self.plan(problem, 1.0))
        assert np.array_equal(limited.soc_wh, free.soc_wh)

    def test_the_first_slot_counts_its_part_only(self) -> None:
        problem = replace(home(np.full(2, 8500.0)), first_slot_fraction=0.25)
        result = simulate(problem, self.plan(problem, 0.4))
        assert result.battery_pv_charge_wh[0].tolist() == pytest.approx([500.0, 2000.0])

    def test_a_ceiling_below_zero_takes_nothing_out_of_the_battery(self) -> None:
        problem = home(np.full(2, 8500.0), initial_soc_pct=50.0)
        negative = simulate(problem, self.plan(problem, -0.5))
        assert np.array_equal(negative.soc_wh, simulate(problem, self.plan(problem, 0.0)).soc_wh)

    def test_the_energy_balance_holds_for_any_ceiling(self) -> None:
        problem = home(sun_w(4), 4, batteries=2, charging_efficiency=0.93)
        plan = Plan.idle(problem)
        plan.battery_pv_charge = np.random.default_rng(1).random(plan.battery_pv_charge.shape)
        assert np.abs(simulate(problem, plan).energy_balance_residual_wh).max() < 1e-6


class TestSearch:
    """The plan feeds in up to the export limit first and stores the rest."""

    @pytest.mark.parametrize("per_hour", [1, 4])
    def test_the_example_of_the_issue_reaches_the_least_curtailment(self, per_hour: int) -> None:
        """10 kWp, 6 kW limit, 10 kWh: 8.5 kWh were curtailed, 5.7 kWh is the least."""
        problem = home(sun_w(per_hour), per_hour)
        least = least_curtailed_kwh(problem)
        assert least == pytest.approx(5.7, abs=0.1)
        before, before_eur = solve(problem, limits=False, pv_charge_switchable=True)
        assert curtailed_kwh(problem, before) > least + 2.0
        plan, eur = solve(problem)
        assert curtailed_kwh(problem, plan) <= least + 0.15
        assert eur < before_eur - 0.15
        result = simulate(problem, plan)
        assert result.soc_pct.max() == pytest.approx(100.0)

    @pytest.mark.parametrize("per_hour", [1, 4])
    def test_a_plan_that_starts_with_an_empty_battery_in_the_sun(self, per_hour: int) -> None:
        """A battery at its minimum cannot discharge, but its PV charging can be limited."""
        problem = home(sun_w(per_hour)[9 * per_hour :], per_hour)
        plan, _ = solve(problem)
        assert curtailed_kwh(problem, plan) <= least_curtailed_kwh(problem) + 0.2
        assert plan.battery_pv_charge[0, 0] < 1.0

    def test_a_battery_that_may_not_discharge(self) -> None:
        """Its profile can forbid discharging at a temperature; the plan stays valid."""
        problem = home(sun_w(4), 4, max_discharge_power_w=0.0)
        before, _ = solve(problem, limits=False)
        plan, _ = solve(problem)
        assert curtailed_kwh(problem, plan) < curtailed_kwh(problem, before)

    def test_nothing_is_curtailed_where_the_battery_is_large_enough(self) -> None:
        problem = home(sun_w(4), 4, capacity_wh=20_000.0)
        plan, _ = solve(problem)
        assert curtailed_kwh(problem, plan) == pytest.approx(0.0, abs=0.05)

    def test_a_small_inverter_cuts_off_pv_like_the_export_limit(self) -> None:
        """PV above load, export limit and inverter reaches the battery as well."""
        problem = home(sun_w(4), 4, capacity_wh=40_000.0, inverter_w=7000.0)
        plan, _ = solve(problem)
        result = simulate(problem, plan)
        lost = result.losses_wh.sum()  # all efficiencies are 1
        assert lost == pytest.approx(0.0, abs=50.0)

    def test_two_batteries_share_the_surplus(self) -> None:
        problem = home(sun_w(4), 4, batteries=2)
        plan, _ = solve(problem)
        assert curtailed_kwh(problem, plan) <= least_curtailed_kwh(problem) + 0.3

    @pytest.mark.parametrize("efficiency", [1.0, 0.95])
    def test_a_ceiling_stays_only_where_it_feeds_pv_in(self, efficiency: float) -> None:
        """A full battery and one without surplus stay free to charge what was not forecast."""
        problem = home(sun_w(4), 4, charging_efficiency=efficiency)
        plan, _ = solve(problem)
        result = simulate(problem, plan)
        full = result.soc_pct[0] >= 100.0 - 1e-9
        full[:-1] &= full[1:]  # full in the whole slot
        assert full.any() and (plan.battery_pv_charge[0, full] == 1.0).all()
        assert (plan.battery_pv_charge[0, problem.pv_wh == 0.0] == 1.0).all()

    def test_two_batteries_that_take_the_surplus_of_each_other_both_wait(self) -> None:
        # One battery that waits alone gains nothing: the other one takes what it leaves.
        problem = home(
            np.array([3000.0, 12_000.0]),
            batteries=2,
            load_w=0.0,
            capacity_wh=3000.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
            max_charge_power_w=3000.0,
        )
        plan, _ = solve(problem)
        assert curtailed_kwh(problem, plan) == pytest.approx(0.0, abs=0.01)
        assert simulate(problem, plan).final_soc_wh == pytest.approx([3000.0, 3000.0], abs=3.0)

    def test_two_batteries_that_only_charge_wait_for_the_peak(self) -> None:
        # Without discharging a battery waits in the idle mode, which needs a switchable one.
        problem = home(
            np.array([3000.0, 12_000.0]),
            batteries=2,
            load_w=0.0,
            capacity_wh=3000.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
            max_charge_power_w=3000.0,
            max_discharge_power_w=0.0,
        )
        plan, _ = solve(problem, pv_charge_switchable=True)
        assert curtailed_kwh(problem, plan) == pytest.approx(0.0, abs=0.01)

    def test_no_battery_waits_after_the_last_curtailed_pv(self) -> None:
        # Stored energy is worth less than the tariff here, so charging later gains nothing.
        problem = home(
            np.array([9000.0, 3000.0]),
            batteries=2,
            load_w=0.0,
            capacity_wh=5000.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
        )
        worth = TerminalValueSettings(fixed_price_per_wh=0.03e-3)
        objective = Objective(problem, ObjectiveSettings(terminal_value=worth))
        found = DeviceSearch(problem, objective, settings=settings(problem)).solve()
        assert found.plan.battery_pv_charge[:, 1].tolist() == [1.0, 1.0]

    def test_the_starts_are_compared_as_the_plans_they_become(self) -> None:
        # Out of time, the start that waits is the cheapest one only after its ceilings are raised.
        problem = home(
            np.array([3000.0, 12_000.0]),
            batteries=2,
            load_w=0.0,
            capacity_wh=3000.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
            max_charge_power_w=3000.0,
        )
        plan, _ = solve(problem, time_budget_s=0.0)
        assert curtailed_kwh(problem, plan) == pytest.approx(0.0, abs=0.01)

    def test_a_warm_start_stops_waiting_when_the_peak_is_gone(self) -> None:
        # Storing and feeding in are worth the same, so the old plan would win with its ceilings.
        problem = home(
            np.array([3000.0, 4000.0]),
            load_w=0.0,
            capacity_wh=5000.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
        )
        worth = TerminalValueSettings(fixed_price_per_wh=TARIFF)
        objective = Objective(problem, ObjectiveSettings(terminal_value=worth))
        start = Plan.idle(problem)
        start.battery_discharge_limit[:] = 1.0
        start.battery_pv_charge[:] = [[0.0, 0.6]]
        found = DeviceSearch(problem, objective, settings=settings(problem)).solve(start)
        assert found.plan.battery_pv_charge.tolist() == [[1.0, 1.0]]

    def test_a_warm_start_is_compared_as_the_plan_it_becomes(self) -> None:
        # Out of time, only the released ceilings tell the warm start from the cold ones.
        problem = home(
            np.array([3000.0, 12_000.0]),
            batteries=2,
            load_w=0.0,
            capacity_wh=3000.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
            max_charge_power_w=3000.0,
        )
        worth = TerminalValueSettings(fixed_price_per_wh=0.03e-3)
        objective = Objective(problem, ObjectiveSettings(terminal_value=worth))
        own = settings(problem, time_budget_s=0.0)
        cold = DeviceSearch(problem, objective, settings=own).solve()
        start = Plan.idle(problem)
        start.battery_pv_charge[:] = [[0.0, 1.0], [0.5, 1.0]]
        start.battery_discharge_limit[:] = 1.0
        warm = DeviceSearch(problem, objective, settings=own).solve(start)
        margin = own.warm_start_keep_margin_eur
        assert warm.objective.total_eur <= cold.objective.total_eur + margin + 1e-9

    def test_the_first_of_the_curtailed_pv_is_stored(self) -> None:
        """It costs the same to store the last of it, but the forecast may be wrong by then."""
        problem = home(sun_w(4), 4)
        plan, _ = solve(problem)
        result = simulate(problem, plan)
        curtailed = np.flatnonzero(result.export_curtailed_wh > 1.0)
        charging = np.flatnonzero(result.battery_pv_charge_wh[0] > 200.0)
        assert charging.max() <= curtailed.min() + 1

    def test_direct_marketing_also_sells_stored_energy_to_make_room(self) -> None:
        """Two sunny days and a small load: the battery is empty again before the second peak."""
        pv = sun_w(4, days=2)
        kept = home(pv, 4, load_w=100.0, capacity_wh=16_000.0)
        sold = replace(kept, direct_marketing=True)
        kept_kwh = curtailed_kwh(kept, solve(kept)[0])
        # 16 kWh is stored once where the energy is kept, and on both days where it is sold.
        assert kept_kwh - curtailed_kwh(sold, solve(sold)[0]) > 10.0

    def test_a_cloudy_day_charges_the_battery_as_before(self) -> None:
        problem = home(0.3 * sun_w(4), 4)
        limited, limited_eur = solve(problem)
        free, free_eur = solve(problem, limits=False)
        assert limited_eur == pytest.approx(free_eur, abs=0.01)
        final = [simulate(problem, plan).final_soc_wh[0] for plan in (limited, free)]
        assert final[0] == pytest.approx(final[1], abs=100.0)

    @pytest.mark.parametrize("share", [0.7, 0.5])
    def test_the_battery_still_fills_where_less_pv_arrives(self, share: float) -> None:
        """The limit is a power, not "only the excess": it also charges below the export limit."""
        problem = home(sun_w(4), 4)
        plan, _ = solve(problem)
        result = simulate(replace(problem, pv_wh=share * problem.pv_wh), plan)
        assert result.soc_pct.max() >= 95.0

    def test_slots_with_a_negative_tariff_under_direct_marketing_fill_the_battery(self) -> None:
        tariff = np.full(96, TARIFF)
        tariff[48:60] = -0.05e-3  # 12:00 ... 15:00: nothing is fed in
        problem = home(sun_w(4), 4, tariff=tariff, direct_marketing=True)
        plan, _ = solve(problem)
        result = simulate(problem, plan)
        assert result.grid_export_wh[48:60].sum() == 0.0
        assert result.soc_pct[0, 60] == pytest.approx(100.0, abs=0.5)

    def test_a_reserve_is_kept(self) -> None:
        floor = tuple(40.0 if slot < 28 or slot >= 72 else 0.0 for slot in range(192))
        problem = home(
            sun_w(4, days=2), 4, initial_soc_pct=50.0, discharge_floor_pct=floor, load_w=400.0
        )
        plan, _ = solve(problem)
        soc = simulate(problem, plan).soc_pct[0]
        assert min(soc[slot] for slot in range(1, 29)) >= 40.0 - 1e-6

    def test_a_held_full_charge_is_not_limited(self) -> None:
        problem = home(sun_w(4)[40:], 4, initial_soc_pct=100.0, full_charge_hold_slots=8)
        plan, _ = solve(problem)
        assert (plan.battery_pv_charge[0, :8] == 1.0).all()

    @pytest.mark.parametrize(("limits", "export_limit_w"), [(False, EXPORT_LIMIT_W), (True, None)])
    def test_without_support_or_export_limit_the_plan_stays_as_it_was(
        self, limits: bool, export_limit_w: Optional[float]
    ) -> None:
        problem = home(sun_w(1), export_limit_w=export_limit_w)
        plan, eur = solve(problem, limits)
        default, default_eur = solve(problem, battery_pv_limitable=())
        assert eur == default_eur
        assert np.array_equal(plan.battery_pv_charge, default.battery_pv_charge)
        assert set(np.unique(plan.battery_pv_charge)) <= {0.0, 1.0}


class TestActionsAndRelease:
    """The offered ceiling and the last step, which lifts ceilings the plan does not need."""

    def test_the_offered_ceiling_takes_what_is_cut_while_the_battery_discharges(self) -> None:
        """Covering the load between PV peaks takes inverter capacity away from the feed-in."""
        problem = home(
            np.full(4, 3500.0),
            initial_soc_pct=50.0,
            export_limit_w=2000.0,
            load_w=3000.0,
            inverter_w=3250.0,
        )
        objective = Objective(problem)
        chosen = settings(problem)
        table = battery_actions(problem, objective, chosen, Plan.idle(problem), 0)
        plan = Plan.idle(problem)
        grid, discharge, ceiling, export = table.values[0, -1]
        assert table.valid[0, -1] and (grid, export) == (0.0, 0.0) and discharge > 0.0
        # An empty battery leaves the inverter to the feed-in: the lower ceiling is offered too.
        assert table.valid[0, -2] and table.values[0, -2, 2] == pytest.approx(250.0 / 5000.0)
        plan.battery_discharge_limit[0, 0], plan.battery_pv_charge[0, 0] = discharge, ceiling
        result = simulate(problem, plan)
        assert result.battery_discharge_ac_wh[0, 0] > 100.0
        lost = (
            problem.pv_wh
            + result.grid_import_wh
            + result.battery_discharge_ac_wh[0]
            - result.load_wh
            - result.battery_pv_charge_wh[0]
            - result.grid_export_wh
        )
        assert lost[0] == pytest.approx(0.0, abs=1.0)

    def test_the_offered_ceiling_leaves_the_other_battery_as_planned(self) -> None:
        """A battery left out of the plan must not empty the other one, which then has room."""
        problem = home(
            np.array([0.0, 8000.0, 9000.0]),
            batteries=2,
            load_w=0.0,
            initial_soc_pct=100.0,
            min_soc_pct=0.0,
            max_charge_power_w=5000.0,
            max_discharge_power_w=5000.0,
        )
        problem = replace(problem, load_wh=np.array([5000.0, 0.0, 0.0]))
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[:, 0] = 1.0
        assert simulate(problem, plan).soc_wh[1, 1] == 5000.0  # the first one covers the load
        table = battery_actions(problem, Objective(problem), settings(problem), plan, 0)
        offered = table.values[1, table.valid[1].astype(bool), 2]
        assert np.isclose(offered, 0.4).any()

    def test_a_ceiling_is_offered_without_discharging(self) -> None:
        """Storing what is curtailed must not oblige the battery to cover the load."""
        problem = home(
            np.full(4, 3500.0),
            initial_soc_pct=50.0,
            export_limit_w=2000.0,
            load_w=3000.0,
            inverter_w=3250.0,
        )
        chosen = settings(problem)
        table = battery_actions(problem, Objective(problem), chosen, Plan.idle(problem), 0)
        offered = table.values[0][table.valid[0].astype(bool)]
        ceilings = offered[(offered[:, 2] > 0.0) & (offered[:, 2] < 1.0)]
        assert [row[2] for row in ceilings if row[1] == 0.0] == [pytest.approx(250.0 / 5000.0)]

    @pytest.mark.parametrize("ceiling", [0.0, 0.4])
    def test_the_reserve_is_released_below_a_ceiling(self, ceiling: float) -> None:
        """A battery held at its reserve may cover unplanned consumption, its ceiling stays."""
        problem = home(
            np.array([8000.0, 8000.0]),
            load_w=0.0,
            capacity_wh=5000.0,
            initial_soc_pct=40.0,
            discharge_floor_pct=(40.0, 40.0),
        )
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0] = 0.0
        plan.battery_pv_charge[0] = [ceiling, 0.2]
        released = release_reserve(problem, plan, settings(problem))
        assert released.battery_discharge_limit[0, 0] == 1.0
        assert released.battery_pv_charge[0, 0] == ceiling

    def test_an_idle_battery_that_is_full_is_released(self) -> None:
        """Idling on a tie would keep a battery from charging that holds less than planned."""
        problem = home(
            np.array([5000.0, 8000.0, 8000.0, 8000.0, 8000.0, 3000.0, 3000.0]),
            load_w=0.0,
            capacity_wh=5000.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
        )
        chosen = settings(problem, pv_charge_switchable=True)
        plan = Plan.idle(problem)
        plan.battery_pv_charge[0] = [0.0, 0.4, 0.4, 0.4, 0.4, 0.0, 0.0]
        plan.battery_discharge_limit[0, [0, -2, -1]] = 0.0
        released = release_pv_limit(problem, Objective(problem), plan, chosen)
        assert released.battery_pv_charge[0, 0] == 0.0  # binds: it keeps the room for the peak
        assert np.array_equal(released.battery_pv_charge[0, -2:], [1.0, 1.0])

    def test_the_settings_keep_the_order_of_their_fields(self) -> None:
        assert SearchSettings((1.0,), (), False, (), (), (), 21).soc_nodes == 21

    def test_a_ceiling_that_changes_the_stored_energy_stays(self) -> None:
        """The same energy into a battery is not the same stored with a charge efficiency curve."""
        problem = home(
            np.array([1000.0, 0.0]),
            load_w=0.0,
            capacity_wh=1000.0,
            initial_soc_pct=55.0,
            max_charge_power_w=1000.0,
            charging_efficiency_curve=((0.0, 0.8), (0.5, 0.8), (1.0, 0.9)),
        )
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0, 0], plan.battery_pv_charge[0, 0] = 1.0, 0.5
        before = simulate(problem, plan)
        released = release_pv_limit(problem, Objective(problem), plan, settings(problem))
        after = simulate(problem, released)
        assert after.charge_raw_wh[0, 0] == pytest.approx(before.charge_raw_wh[0, 0])
        assert after.charge_stored_wh[0, 0] == before.charge_stored_wh[0, 0]

    def test_the_release_never_raises_the_objective(self) -> None:
        """The threshold of the search is a saving a move needs, not a loss the last step may make."""
        problem = replace(
            home(np.array([1500.0, 0.0]), capacity_wh=1000.0, initial_soc_pct=10.0),
            import_price_per_wh=np.array([PRICE, -0.03e-3]),
            grid=GridConnection(None, 0.0),
        )
        objective = Objective(problem)
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0, 0], plan.battery_pv_charge[0, 0] = 1.0, 0.0
        plan.battery_grid_charge[0, 1] = 1.0
        before = objective.evaluate(plan, simulate(problem, plan)).total_eur
        chosen = settings(problem, min_improvement_eur=0.04)
        released = release_pv_limit(problem, objective, plan, chosen)
        after = objective.evaluate(released, simulate(problem, released)).total_eur
        assert after <= before + 1e-9

    def test_the_release_counts_the_slots_that_follow(self) -> None:
        """A rounding error more in the battery can leave no room for a whole charge level."""
        problem = replace(
            home(
                np.array([500.0000000000001, 0.0]),
                load_w=0.0,
                capacity_wh=1500.0,
                initial_soc_pct=0.0,
                min_soc_pct=0.0,
                max_charge_power_w=1000.0,
                charge_rates=(0.0, 1.0),
            ),
            import_price_per_wh=np.array([PRICE, -0.3e-3]),
        )
        objective = Objective(problem)
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0, 0], plan.battery_pv_charge[0, 0] = 1.0, 0.5
        plan.battery_grid_charge[0, 1] = 1.0
        before = objective.evaluate(plan, simulate(problem, plan)).total_eur
        released = release_pv_limit(problem, objective, plan, settings(problem))
        after = objective.evaluate(released, simulate(problem, released)).total_eur
        assert after <= before + 1e-9

    def test_a_slot_that_cannot_be_released_does_not_hold_the_others(self) -> None:
        # As above, with sun after the grid charge: the battery is full, its ceiling not needed.
        problem = replace(
            home(
                np.array([500.0000000000001, 0.0, 6500.0]),
                load_w=0.0,
                capacity_wh=1500.0,
                initial_soc_pct=0.0,
                min_soc_pct=0.0,
                max_charge_power_w=1000.0,
                charge_rates=(0.0, 1.0),
            ),
            import_price_per_wh=np.array([PRICE, -0.3e-3, PRICE]),
        )
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0, [0, 2]] = 1.0
        plan.battery_pv_charge[0, [0, 2]] = 0.5
        plan.battery_grid_charge[0, 1] = 1.0
        released = release_pv_limit(problem, Objective(problem), plan, settings(problem))
        assert released.battery_pv_charge[0, 2] == 1.0

    def test_a_small_surplus_is_stored_like_a_large_one(self) -> None:
        # Stored energy is worth less than the tariff, so only what is cut off is stored.
        problem = home(np.array([6005.0]), load_w=0.0, initial_soc_pct=0.0, min_soc_pct=0.0)
        worth = TerminalValueSettings(fixed_price_per_wh=0.03e-3)
        objective = Objective(problem, ObjectiveSettings(terminal_value=worth))
        found = DeviceSearch(problem, objective, settings=settings(problem)).solve()
        result = simulate(problem, found.plan)
        assert result.grid_export_wh[0] == pytest.approx(6000.0)
        assert result.battery_pv_charge_wh[0, 0] == pytest.approx(5.0)

    def test_an_empty_battery_that_shaves_peaks_gets_the_exact_ceiling(self) -> None:
        problem = home(
            np.array([3500.0]),
            load_w=3000.0,
            inverter_w=3250.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
            peak_shaving=True,
        )
        problem = replace(problem, grid=GridConnection(100.0, 2000.0))
        table = battery_actions(problem, Objective(problem), settings(problem), Plan.idle(problem), 0)
        offered = table.values[0, table.valid[0] > 0]
        resting = offered[(offered[:, 1] == 0.0) & (offered[:, 2] > 0.0) & (offered[:, 2] < 1.0)]
        assert resting[:, 2] * 5000.0 == pytest.approx([250.0])

    def test_one_ceiling_that_must_stay_does_not_hold_the_others(self) -> None:
        """Waiting for the last of the curtailed PV has no reason where the first costs the same."""
        problem = replace(
            home(
                np.array([8000.0, 0.0, 0.0, 8000.0, 8000.0]),
                load_w=0.0,
                capacity_wh=2000.0,
                initial_soc_pct=0.0,
                min_soc_pct=0.0,
                max_charge_power_w=2000.0,
                max_discharge_power_w=2000.0,
            ),
            load_wh=np.array([0.0, 0.0, 2000.0, 0.0, 0.0]),
            import_price_per_wh=np.array([PRICE, -PRICE, PRICE, PRICE, PRICE]),
        )
        objective = Objective(problem)
        plan = Plan.idle(problem)
        plan.battery_pv_charge[0] = [0.0, 1.0, 1.0, 0.0, 1.0]
        plan.battery_grid_charge[0, 1] = 1.0
        before = objective.evaluate(plan, simulate(problem, plan)).total_eur
        released = release_pv_limit(problem, objective, plan, settings(problem))
        after = objective.evaluate(released, simulate(problem, released)).total_eur
        assert released.battery_pv_charge[0, 0] == 0.0  # keeps the room for the paid grid energy
        assert released.battery_pv_charge[0, 3] == 1.0
        assert after <= before + 1e-9
        # Out of time, no ceiling is tried on its own.
        late = release_pv_limit(problem, objective, plan, settings(problem), deadline=0.0)
        assert late.battery_pv_charge[0, 3] == 0.0

    def test_a_release_does_not_undo_the_savings_of_the_one_before(self) -> None:
        """One slot of curtailed PV fits beside the paid grid energy, the second displaces it."""
        problem = home(
            np.array([7000.0, 7000.0, 7000.0, 0.0]),
            load_w=0.0,
            capacity_wh=3000.0,
            initial_soc_pct=0.0,
            min_soc_pct=0.0,
            max_charge_power_w=2000.0,
        )
        problem = replace(
            problem, import_price_per_wh=np.array([PRICE, PRICE, PRICE, -PRICE / 2.0])
        )
        objective = Objective(
            problem,
            ObjectiveSettings(terminal_value=TerminalValueSettings(fixed_price_per_wh=2e-4)),
        )
        plan = Plan.idle(problem)
        plan.battery_pv_charge[0, :3] = 0.0
        plan.battery_grid_charge[0, 3] = 1.0
        released = release_pv_limit(problem, objective, plan, settings(problem))
        np.testing.assert_allclose(released.battery_pv_charge[0, :3], [0.5, 0.0, 0.0])

    def test_the_trace_ends_at_the_reported_objective(self) -> None:
        """Without time for a move only the last step stores the newly curtailed PV."""
        problem = home(np.full(4, 8500.0))
        start = Plan.idle(problem)
        start.battery_discharge_limit[0], start.battery_pv_charge[0] = 1.0, 0.0
        objective = Objective(
            problem,
            ObjectiveSettings(terminal_value=TerminalValueSettings(fixed_price_per_wh=2e-4)),
        )
        search = DeviceSearch(
            problem, objective, settings=settings(problem, time_budget_s=0.0, warm_start_compare=False)
        )
        found = search.solve(start)
        assert found.objective.total_eur < found.start_objective.total_eur - 0.1
        assert found.trace[-1] == pytest.approx(found.objective.total_eur, abs=1e-12)
        assert all(later < earlier for earlier, later in zip(found.trace, found.trace[1:]))


def test_a_heat_pump_in_the_house() -> None:
    """The heat pump is planned beside the limited battery, which takes what is left over."""
    problem, objective = build(make_series("winter_clear"), "C", slots=96)
    problem = replace(problem, pv_wh=3.0 * problem.pv_wh, grid=GridConnection(None, 3000.0))
    objective = Objective(problem, objective.settings)
    before, after = (
        DeviceSearch(problem, objective, settings=settings(problem, limits, max_passes=3)).solve()
        for limits in (False, True)
    )
    assert after.violations == []
    assert curtailed_kwh(problem, before.plan) > 1.0
    assert curtailed_kwh(problem, after.plan) < 0.5 * curtailed_kwh(problem, before.plan)
    assert after.objective.total_eur < before.objective.total_eur


class TestCheckAndRepair:
    """Which PV charge ceilings a plan may contain."""

    def plan(self, problem: PlanningProblem, **slot: float) -> Plan:
        plan = Plan.idle(problem)
        for name, value in slot.items():
            getattr(plan, name)[0, 12] = value
        return plan

    @pytest.mark.parametrize("ceiling", [0.0, 0.3, 0.8])
    def test_a_ceiling_needs_a_battery_that_supports_it(self, ceiling: float) -> None:
        problem = home(sun_w(1))
        plan = self.plan(problem, battery_pv_charge=ceiling)
        assert check_plan(problem, plan, settings=settings(problem)) == []
        reasons = {v.reason for v in check_plan(problem, plan, settings=settings(problem, False))}
        assert "PV charge value not allowed" in reasons
        kept = repair_plan(problem, plan, settings=settings(problem))
        assert kept.battery_pv_charge[0, 12] == ceiling
        free = repair_plan(problem, plan, settings=settings(problem, False))
        assert free.battery_pv_charge[0, 12] == 1.0

    def test_grid_charging_and_export_allow_no_ceiling(self) -> None:
        problem = home(sun_w(1), direct_marketing=True)
        allowed = settings(problem)
        charging = self.plan(
            problem, battery_pv_charge=0.3, battery_grid_charge=1.0, battery_discharge_limit=0.0
        )
        export = self.plan(problem, battery_pv_charge=0.3, battery_export=1.0)
        for plan, fixed in ((charging, 1.0), (export, 0.0)):
            assert check_plan(problem, plan, settings=allowed)
            repaired = repair_plan(problem, plan, settings=allowed)
            assert check_plan(problem, repaired, settings=allowed) == []
            assert repaired.battery_pv_charge[0, 12] == fixed

    @pytest.mark.parametrize("discharge", [0.0, 1.0])
    def test_a_missing_ceiling_is_repaired(self, discharge: float) -> None:
        problem = home(sun_w(1))
        plan = self.plan(
            problem, battery_pv_charge=float("nan"), battery_discharge_limit=discharge
        )
        repaired = repair_plan(problem, plan, settings=settings(problem))
        assert check_plan(problem, repaired, settings=settings(problem)) == []
        assert repaired.battery_pv_charge[0, 12] == 1.0

    def test_a_warm_start_keeps_the_ceilings(self) -> None:
        problem = home(sun_w(1))
        plan, _ = solve(problem)
        later = home(np.append(sun_w(1)[2:], [0.0, 0.0]))
        moved = shift_plan(later, plan, 2, settings=settings(later))
        assert np.array_equal(moved.battery_pv_charge[0, :-2], plan.battery_pv_charge[0, 2:])


def test_the_operation_modes_carry_a_ceiling_only_with_the_limit() -> None:
    assert battery_operation(0.0, 1.0, 0.0, 0.0, carries_pv_limit=True)[0] == "SELF_CONSUMPTION"
    assert battery_operation(0.0, 0.0, 0.3, 0.0, carries_pv_limit=True)[0] == "NON_EXPORT"
    for ceiling in (0.0, 0.3):
        with pytest.raises(ValueError, match="PV charg"):
            battery_operation(0.0, 1.0, ceiling, 0.0)
    with pytest.raises(ValueError, match="illegal"):
        battery_operation(1.0, 0.0, 0.3, 0.0, carries_pv_limit=True)


def test_the_limit_is_a_power() -> None:
    fields: dict[str, Any] = dict(
        resource_id="bat1",
        actuator_id="bat1",
        execution_time=to_datetime("2026-06-17T00:00:00+02:00"),
        operation_mode_id="SELF_CONSUMPTION",
        operation_mode_factor=1.0,
    )
    assert FRBCInstruction(**fields, pv_charge_limit_w=0).pv_charge_limit_w == 0.0
    assert FRBCInstruction(**fields).model_dump()["pv_charge_limit_w"] is None
    for value in (-1.0, float("nan"), True):
        with pytest.raises(ValidationError):
            FRBCInstruction(**fields, pv_charge_limit_w=value)


def test_the_setting_is_off_by_default() -> None:
    battery = BatteriesCommonSettings(device_id="bat1")
    assert battery.adapter_supports_pv_charge_limit is False


class TestConfiguredPlan:
    """From the configuration to the instructions."""

    async def task(
        self,
        config_eos: ConfigEOS,
        supports: bool = True,
        interval: int = 900,
        start: str = "2026-06-17T00:00:00+02:00",
        devices: Optional[dict[str, Any]] = None,
        soc: Optional[dict[str, float]] = None,
    ) -> Any:
        per_hour = 3600 // interval
        slots = 50 * per_hour
        pv = np.resize(sun_w(per_hour, days=2) / per_hour, slots)
        battery = {
            "profile_adjustment": {"nominal_capacity_wh": 10_000, "max_charge_power_w": 5000},
            "min_soc_percentage": 10,
            "adapter_supports_pv_charge_limit": supports,
        }
        inverter = {"battery_id": "bat1", "profile_adjustment": {"nominal_power_w": 12_000}}
        return await resolve_task(
            config_eos,
            {
                "batteries": {"bat1": battery},
                "inverters": {"inv1": inverter},
                "grid_connection": {"export_limit_w": EXPORT_LIMIT_W},
                **(devices or {}),
            },
            {"bat1": 10, **(soc or {})},
            interval=interval,
            forecasts={
                "pv_forecast_wh": pv.tolist(),
                "total_load": [500.0 / per_hour] * slots,
                "electricity_price_per_wh": [PRICE] * slots,
                "feed_in_tariff_per_wh": [TARIFF] * slots,
            },
            start=start,
            extra={
                "optimization": {
                    "horizon_hours": 24,
                    "tail_horizon_hours": 0,
                    "interval_sec": interval,
                    "terminal_value_mode": "FIXED",
                    "terminal_value_euro_per_kwh": 0.2,
                }
            },
        )

    @pytest.mark.asyncio
    async def test_every_instruction_carries_a_power_to_apply(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        outcome = run_planning(await self.task(config_eos))
        instructions = outcome.energy_management_plan.instructions
        limits = [i.pv_charge_limit_w for i in instructions if isinstance(i, FRBCInstruction)]
        assert len(limits) == len(instructions)
        assert all(limit is not None and 0.0 <= limit <= 5000.0 for limit in limits)
        assert any(limit is not None and 100.0 < limit < 4900.0 for limit in limits)
        column = outcome.optimization_solution.solution.to_dataframe()["bat1_pv_charge_limit_w"]
        wanted = outcome.plan.battery_pv_charge[0] * 5000.0
        assert column.tolist() == pytest.approx(wanted.tolist())
        result = outcome.result
        assert result.grid_export_wh.max() <= EXPORT_LIMIT_W / 4 + 1e-6

    @pytest.mark.asyncio
    async def test_without_support_the_output_names_no_limit(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        outcome = run_planning(await self.task(config_eos, supports=False))
        for instruction in outcome.energy_management_plan.instructions:
            assert isinstance(instruction, FRBCInstruction)
            assert instruction.pv_charge_limit_w is None
        frame = outcome.optimization_solution.solution.to_dataframe()
        assert not [name for name in frame if "pv_charge_limit" in str(name)]

    @pytest.mark.asyncio
    async def test_the_plan_reads_back_from_the_outputs(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task = await self.task(config_eos)
        outcome = run_planning(task)
        solution, prediction = solution_frames(task, outcome.plan, outcome.result)
        for plan in (
            plan_from_frames(task, solution, prediction),
            plan_from_instructions(task, outcome.energy_management_plan),
        ):
            for name in ("battery_pv_charge", "battery_discharge_limit", "battery_grid_charge"):
                wanted = getattr(outcome.plan, name)
                assert np.allclose(getattr(plan, name), wanted, rtol=0.0, atol=1e-12), name

    @pytest.mark.asyncio
    async def test_an_instruction_without_a_limit_leaves_the_others_limited(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task = await self.task(config_eos)
        outcome = run_planning(task)
        wanted = outcome.plan.battery_pv_charge[0]
        instructions = outcome.energy_management_plan
        free = [
            one
            for one in instructions.instructions
            if isinstance(one, FRBCInstruction)
            and one.operation_mode_id == "SELF_CONSUMPTION"
            and one.pv_charge_limit_w == 5000.0
        ]
        assert free and (wanted < 1.0).any()
        free[0].pv_charge_limit_w = None
        read = plan_from_instructions(task, instructions)
        assert np.allclose(read.battery_pv_charge[0], wanted, rtol=0.0, atol=1e-12)

    @pytest.mark.asyncio
    async def test_a_second_run_starts_from_the_limited_plan(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        first_task = await self.task(config_eos, interval=3600)
        first = run_planning(first_task)
        later = await self.task(config_eos, interval=3600, start="2026-06-17T01:00:00+02:00")
        second = run_planning(later, warm_start_of(first_task, first.plan))
        assert second.solution.warm_started
        assert second.breakdown.total_eur <= second.solution.start_objective_eur + 1e-9
        assert curtailed_kwh(later.problem, second.plan) <= 6.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("start", ["2026-10-25T00:00:00+02:00", "2027-03-28T00:00:00+01:00"])
    async def test_the_days_of_the_daylight_saving_changes(
        self, config_eos: ConfigEOS, fake_measurement: Any, start: str
    ) -> None:
        task = await self.task(config_eos, start=start)
        outcome = run_planning(task)
        least = least_curtailed_kwh(task.problem)
        assert curtailed_kwh(task.problem, outcome.plan) <= least + 0.5

    @pytest.mark.asyncio
    async def test_a_vehicle_in_the_house(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        vehicle = {
            "profile_adjustment": {"nominal_capacity_wh": 40_000, "max_charge_power_w": 7000},
            "min_soc_percentage": 30,
        }
        devices = {"electric_vehicles": {"ev1": vehicle}}
        outcomes = [
            run_planning(
                await self.task(config_eos, supports, 3600, devices=devices, soc={"ev1": 20})
            )
            for supports in (False, True)
        ]
        before, after = (outcome.breakdown.total_eur for outcome in outcomes)
        assert after <= before + 1e-9
        assert outcomes[1].result.final_soc_wh[1] >= 0.3 * 40_000 - 1.0


class TestInterfaces:
    """What leaves EOS: the HTTP API with the formats of the former optimizers, and the adapters."""

    SUPPORTS = {"adapter_supports_pv_charge_limit": True}

    def run(
        self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch, setting: dict[str, bool]
    ) -> tuple[TestClient, dict[str, Any]]:
        """Plan a sunny day with ``POST /v1/optimize``; return the client and the answer."""
        from akkudoktoreos.core import ems as ems_module
        from akkudoktoreos.server import eos

        monkeypatch.setattr(ems_module, "notify_optimization_completed", MagicMock())
        clock = ems_module.to_datetime
        monkeypatch.setattr(
            ems_module,
            "to_datetime",
            lambda value=None, **kwargs: START if value is None else clock(value, **kwargs),
        )
        batteries = {"bat1": {**SIMPLE_DEVICES["batteries"]["bat1"], **setting}}
        grid = {"export_limit_w": 2000.0}
        devices = {"batteries": batteries, "inverters": SIMPLE_DEVICES["inverters"]}
        configure(config_eos, {**devices, "grid_connection": grid})
        client = TestClient(eos.app)
        body = {
            "soc": {"bat1": 20},
            "forecasts": {
                "pv_forecast_wh": sun_w(1, 6000.0, days=2).tolist(),
                "total_load": [300.0] * 48,
                "electricity_price_per_wh": [PRICE] * 48,
                "feed_in_tariff_per_wh": [TARIFF] * 48,
            },
        }
        answer = client.post("/v1/optimize", json=body)
        assert answer.status_code == 200, answer.text
        return client, answer.json()

    def test_the_former_formats_carry_the_share_of_the_rated_power(
        self,
        ems_world: Any,  # noqa: F811
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        client, answer = self.run(config_eos, monkeypatch, self.SUPPORTS)
        assert all(0.0 <= share <= 1.0 for share in answer["dc_charge"])
        assert any(0.0 < share < 1.0 for share in answer["dc_charge"])
        for family in ("GENETIC", "GENETIC0"):
            path = f"/v1/energy-management/optimization/solution/{family}"
            assert client.get(path).status_code == 200
        plan = client.get("/v1/energy-management/plan").json()
        limits = [
            entry["pv_charge_limit_w"]
            for entry in plan["instructions"]
            if entry["resource_id"] == "bat1"
        ]
        assert limits and all(limit >= 0.0 for limit in limits)

    def test_the_former_formats_stay_binary_without_the_setting(
        self,
        ems_world: Any,  # noqa: F811
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, answer = self.run(config_eos, monkeypatch, {})
        assert set(answer["dc_charge"]) <= {0, 1}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit", [None, 0.0, 2500.0])
    async def test_the_adapters_send_the_limit_also_if_it_is_zero(
        self,
        limit: Optional[float],
        ems_world: Any,  # noqa: F811
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
        from akkudoktoreos.adapter.nodered import NodeREDAdapter
        from akkudoktoreos.core.ems import EnergyManagementStage

        # Other tests leave an adapter with a mocked energy management.
        for adapter_class in (HomeAssistantAdapter, NodeREDAdapter):
            monkeypatch.delitem(adapter_class._instances, adapter_class, raising=False)
        active = FRBCInstruction(
            resource_id="bat1",
            actuator_id="bat1",
            execution_time=START,
            operation_mode_id="SELF_CONSUMPTION",
            operation_mode_factor=1.0,
            pv_charge_limit_w=limit,
        )
        plan = MagicMock()
        plan.get_active_instructions.return_value = [active]
        dispatch = EnergyManagementStage.CONTROL_DISPATCH
        with (
            patch.object(type(ems_world), "plan", return_value=plan),
            patch.object(type(ems_world), "stage", return_value=dispatch),
            patch("requests.post") as post,
            patch.object(HomeAssistantAdapter, "set_entity_state") as state,
        ):
            config_eos.set_nested_value("adapter/provider", ["NodeRED"])
            await NodeREDAdapter()._update_data()
            adapter = HomeAssistantAdapter()
            entity = adapter._entity_id_from_resource_id("bat1")
            config_eos.set_nested_value(
                "adapter/homeassistant/device_instruction_entity_ids", [entity]
            )
            await adapter._update_data()
        sent, attributes = post.call_args.kwargs["json"], state.call_args.args[2]
        assert sent.get("bat1_pv_charge_limit_w") == limit
        assert attributes.get("pv_charge_limit_w") == limit
        assert ("bat1_pv_charge_limit_w" in sent) == (limit is not None)
        assert ("pv_charge_limit_w" in attributes) == (limit is not None)
