"""Moves that re-plan one device or a pair of storages against the rest of the house.

A move builds the action tables and the state grid, runs the compiled planner of ``dpkernel``
(a thermal device: the linear program of ``heatplan``) and returns a candidate plan. Whether the candidate is taken is decided by the guard of the
search with the exact objective, not here.
"""

import math
from collections.abc import Mapping
from typing import Any, Optional

import numpy as np
from loguru import logger

from akkudoktoreos.optimization.kernel.problem import Plan, PlanningProblem
from akkudoktoreos.optimization.kernel.simulate import SimulationResult, simulate
from akkudoktoreos.optimization.objective import (
    N_VALUE_COLUMNS,
    VS_LOWER_WH,
    VS_UPPER_WH,
    Objective,
    stored_energy_value,
)
from akkudoktoreos.optimization.search import dpkernel, heatplan
from akkudoktoreos.optimization.search.actions import (
    ActionTable,
    battery_actions,
    vehicle_actions,
)
from akkudoktoreos.optimization.search.settings import SearchSettings

# Geometry columns of a storage in a pair move.
G_LOW = 0
G_WIDTH = 1
G_HIGH = 2
G_TARGET = 3
G_PENALTY = 4
G_VEHICLE = 5


# Placements of the requirement of a soft reserve: where the plan is at its lowest at several
# boundaries the first of them, the last of them or all of them; or every boundary of the
# occurrence (the plan that keeps the floor all the way).
FLOOR_PLACEMENTS = ("first", "last", "all", "period")

# Level scan of a soft reserve: the largest shortfall of an occurrence is a maximum, which the
# dynamic program cannot price. Besides the placements above it therefore also plans for a few
# accepted depths below the floor, with every boundary of the occurrences held at the floor less
# that depth (``planning_floor_requirement`` with a depth): the depth the current plan has and
# one step on either side, a step being ``1 / FLOOR_DEPTH_DIVISIONS`` of the range from the
# minimum state of charge to the floor. The steps let the search walk to the best depth pass by
# pass. The requirement of a depth is priced ``FLOOR_DEPTH_STEEPNESS`` times the higher of the
# reserve value and the highest import price, so the program treats it as a limit.
FLOOR_DEPTH_STEPS = (-1, 0, 1)
FLOOR_DEPTH_DIVISIONS = 8
FLOOR_DEPTH_STEEPNESS = 20.0


def planning_floor_requirement(
    boundary: np.ndarray,
    period: np.ndarray,
    floor_wh: np.ndarray,
    soc_wh: np.ndarray,
    final_soc_wh: float,
    placement: str = "first",
    tie_wh: float = 1.0,
    depth_wh: Optional[float] = None,
) -> np.ndarray:
    """Return the requirements of a soft reserve for the planners, one value per boundary [Wh].

    The objective charges the largest shortfall below the floor per window occurrence. Around the
    current plan this is the shortfall where the plan comes closest to the floor (or lies furthest
    below it): that boundary gets the floor as requirement, less the shortfall already measured
    at boundary 0, which no plan can change. Where several boundaries are within ``tie_wh`` of the
    largest gap (the plan holds its lowest state), ``placement`` picks the first, the last or all
    of them; ``"period"`` puts the requirement on every boundary of the occurrence. One boundary
    alone lets the planner discharge right after it, which the exact objective rejects; the
    whole occurrence offers the plan that refills once and holds.

    With ``depth_wh`` every boundary of every occurrence gets the floor less that depth (and
    less the shortfall measured at boundary 0, where it is larger): the plan that accepts a
    largest shortfall of that depth (``FLOOR_DEPTH_STEPS``). ``placement`` is then ignored.

    Args:
        boundary: Slot boundary of each floor entry (see ``PlanningFloor``).
        period: Window occurrence of each entry.
        floor_wh: Floor of each entry [Wh].
        soc_wh: State of charge of the current plan at every slot start [Wh] (``slots``).
        final_soc_wh: State of charge after the last slot [Wh].
        placement: ``"first"``, ``"last"``, ``"all"`` or ``"period"``.
        tie_wh: Gaps within this of the largest one count as equal [Wh].
        depth_wh: Accepted largest shortfall below the floor [Wh], None for a placement.

    Returns:
        The requirement per boundary (``slots + 1``), 0 for none.
    """
    slots = int(np.asarray(soc_wh).shape[0])
    soc = np.append(np.asarray(soc_wh, dtype=float), final_soc_wh)
    required = np.zeros(slots + 1)
    for occurrence in np.unique(period):
        if occurrence < 0:
            continue
        members = np.flatnonzero(period == occurrence)
        measured = 0.0
        start = members[boundary[members] == 0]
        if len(start):
            measured = max(float(np.max(floor_wh[start])) - soc[0], 0.0)
            members = members[boundary[members] > 0]
        members = members[boundary[members] <= slots]
        if not len(members):
            continue
        if depth_wh is not None:
            for entry in members:
                at = int(boundary[entry])
                level = float(floor_wh[entry]) - max(depth_wh, measured)
                required[at] = max(required[at], level)
            continue
        gaps = floor_wh[members] - soc[boundary[members]]
        largest = float(np.max(gaps))
        tied = members[gaps >= largest - tie_wh]
        if placement == "period":
            chosen = members
        elif placement == "last":
            chosen = tied[-1:]
        elif placement == "all":
            chosen = tied
        else:
            chosen = tied[:1]
        for entry in chosen:
            at = int(boundary[entry])
            required[at] = max(required[at], float(floor_wh[entry]) - measured)
    return required


class MoveContext:
    """The constant data of the compiled planners, prepared once per problem."""

    def __init__(self, problem: PlanningProblem, objective: Objective, settings: SearchSettings):
        """Collect the kernel arrays and the one-slot constants.

        Args:
            problem: The planning task.
            objective: The objective of the task.
            settings: Control levels and effort limits.
        """
        self.problem = problem
        self.objective = objective
        self.settings = settings
        data = problem.kernel_arrays()
        constants_rest = np.array(data["constants"], dtype=float)
        constants_rest[1] = 1.0  # first_slot_fraction applies to slot 0 only
        self.kern: tuple[Any, ...] = (
            data["constants"],
            constants_rest,
            data["load_axis"],
            data["load_levels"],
            data["load_values"],
            data["storage_fields"],
            data["storage_tables"],
            data["storage_rates"],
            data["inverter_fields"],
            data["curve_x"],
            data["curve_y"],
            data["storage_floor"],
        )
        self.available = np.ascontiguousarray(data["storage_available"])
        self.batteries = len(problem.batteries)
        self.import_penalty_per_wh = objective.settings.import_limit_eur_per_kwh / 1000.0
        self.clipped_slots = 0

    # ------------------------------------------------------------------ helpers

    def _plan_arrays(self, plan: Plan) -> tuple[np.ndarray, ...]:
        return (
            np.ascontiguousarray(plan.battery_grid_charge, dtype=float),
            np.ascontiguousarray(plan.battery_discharge_limit, dtype=float),
            np.ascontiguousarray(plan.battery_pv_charge, dtype=float),
            np.ascontiguousarray(plan.battery_export, dtype=float),
            np.ascontiguousarray(plan.vehicle_charge, dtype=float),
        )

    def _load(self, sim: SimulationResult, without_thermal: Optional[int] = None) -> np.ndarray:
        """Return the load of the house: base, appliances and the thermal devices' electricity.

        ``without_thermal`` leaves out one thermal device (the one that is being planned).
        """
        load = self.problem.load_wh + sim.appliance_wh
        if sim.thermal is not None:
            for device in range(sim.thermal.electric_wh.shape[0]):
                if device != without_thermal:
                    load = load + sim.thermal.electric_wh[device]
        return np.ascontiguousarray(load)

    def full_wh(self, storage: int) -> float:
        """Return the state of charge from which on a storage is not charged [Wh]."""
        units = (*self.problem.batteries, *self.problem.vehicles)
        return units[storage].max_soc_pct / 100.0 * units[storage].capacity_wh

    def storage_range(self, storage: int, sim: SimulationResult) -> Optional[tuple[float, float]]:
        """Return the lowest and highest state of charge a storage can reach, None if it is fixed.

        A battery can start above its operating ceiling; its range then begins there.
        """
        problem = self.problem
        if storage < self.batteries:
            unit = problem.batteries[storage]
            low = unit.min_soc_pct / 100.0 * unit.capacity_wh
            low = min(low, float(sim.soc_wh[storage, 0]))
            high = max(self.full_wh(storage), float(sim.soc_wh[storage, 0]))
        else:
            unit = problem.vehicles[storage - self.batteries]
            low = float(sim.soc_wh[storage, 0])
            high = self.full_wh(storage)
        if unit.capacity_wh <= 0.0 or high - low < 1.0:
            return None
        return low, high

    def target_penalty(self, storage: int) -> tuple[int, float, float]:
        """Return ``(deadline, target_wh, penalty_per_wh)`` of the target of a storage.

        A vehicle's charge target; for a battery the periodic full charge, whose "highest state of
        charge before the deadline" is approximated by the state at the deadline. The deadline is
        -1 for the end of the horizon, and the penalty per Wh is 0 where there is no target. The
        value of the energy of a vehicle (``vehicle_value``) counts at the same deadline.
        """
        miss = self.objective.settings
        if storage < self.batteries:
            full = self.objective.full_charge_target(storage)
            capacity = self.problem.batteries[storage].capacity_wh
            if full is None or capacity <= 0.0:
                return -1, 0.0, 0.0
            pct, deadline = full
            return (
                deadline,
                pct / 100.0 * capacity,
                miss.full_charge_miss_eur_per_pct * 100.0 / capacity,
            )
        index = storage - self.batteries
        target = self.objective.vehicle_target(index)
        vehicle_deadline = self.objective.vehicle_deadline(index)
        deadline = -1 if vehicle_deadline is None else vehicle_deadline
        capacity = self.problem.vehicles[index].capacity_wh
        if target is None or capacity <= 0.0:
            return deadline, 0.0, 0.0
        per_wh = miss.vehicle_miss_eur_per_pct * 100.0 / capacity
        return deadline, target[0] / 100.0 * capacity, per_wh

    def reserve(
        self,
        storage: int,
        sim: Optional[SimulationResult] = None,
        placement: str = "first",
        depth_wh: Optional[float] = None,
    ) -> tuple[np.ndarray, float]:
        """Return the reserve of a storage per slot start and at the end [Wh] and its price.

        The price is the penalty of a missing Wh at one slot start [EUR]. Empty for a vehicle
        or where no battery of the problem has a reserve.

        A soft reserve (``reserve_mode = "planning_floor"``) counts only the largest shortfall
        of each window occurrence, which a dynamic program over the state of charge cannot
        express. In its place each occurrence gets a requirement where the current plan ``sim``
        comes closest to (or furthest below) the floor (``placement`` among tied boundaries, see
        ``planning_floor_requirement``). The exact objective then judges the candidate. With
        ``depth_wh`` every boundary is held at the floor less that depth instead, priced as a
        limit (``FLOOR_DEPTH_STEPS``).
        """
        if storage >= self.batteries:
            return np.zeros(0), 0.0
        if sim is not None:
            soft = self.objective.planning_floor(storage)
            if soft is not None:
                boundary, period, floor_wh, per_wh = soft
                required = planning_floor_requirement(
                    boundary,
                    period,
                    floor_wh,
                    sim.soc_wh[storage],
                    float(sim.final_soc_wh[storage]),
                    placement,
                    depth_wh=depth_wh,
                )
                if depth_wh is not None:
                    prices = np.asarray(self.problem.import_price_per_wh, dtype=float)
                    finite = prices[np.isfinite(prices)]
                    highest = float(np.max(np.abs(finite))) if len(finite) else 0.0
                    per_wh = FLOOR_DEPTH_STEEPNESS * max(per_wh, highest)
                return required, per_wh
        if not self.objective.has_reserve:
            return np.zeros(0), 0.0
        return (
            np.ascontiguousarray(self.objective.reserve_wh(storage)),
            self.objective.reserve_miss_per_wh(storage),
        )

    def vehicle_value(self, storage: int) -> np.ndarray:
        """Return the value of the energy of a storage, no rows for a battery or without value."""
        if storage < self.batteries:
            return np.zeros((0, N_VALUE_COLUMNS))
        return self.objective.vehicle_value(storage - self.batteries)

    def actions(self, plan: Plan, storage: int, thinned: bool) -> ActionTable:
        """Return the action table of a storage."""
        count = self.settings.pair_levels if thinned else None
        if storage < self.batteries:
            return battery_actions(
                self.problem, self.objective, self.settings, plan, storage, count
            )
        return vehicle_actions(self.problem, plan, storage - self.batteries, count)

    def terminal_energy(self, final_soc_wh: np.ndarray, states: dict[int, float]) -> float:
        """Return the negative terminal credit of the final states, with ``states`` replaced."""
        final = np.array(final_soc_wh, dtype=float)
        for storage, value in states.items():
            final[storage] = value
        return -self.objective.terminal_credit(final)

    # ------------------------------------------------------------------ single storage

    def plan_single(self, plan: Plan, sim: SimulationResult, storage: int) -> Optional[Plan]:
        """Re-plan one storage by dynamic programming over its state of charge.

        For a battery with a soft reserve the program runs once per placement of its requirement
        (``FLOOR_PLACEMENTS``) and once per accepted depth below the floor (``floor_depths``),
        and the candidate with the lowest exact objective is returned.

        Returns the candidate plan, or None if the storage cannot change anything.
        """
        if storage >= self.batteries or self.objective.planning_floor(storage) is None:
            return self._plan_single(plan, sim, storage, "first")
        best: Optional[Plan] = None
        best_total = math.inf
        trials: list[tuple[str, Optional[float]]] = [(p, None) for p in FLOOR_PLACEMENTS]
        trials += [("first", depth) for depth in self.floor_depths(storage, sim)]
        for placement, depth in trials:
            candidate = self._plan_single(plan, sim, storage, placement, depth)
            if candidate is None:
                continue
            total = self.objective.evaluate(candidate, simulate(self.problem, candidate)).total_eur
            if total < best_total:
                best, best_total = candidate, total
        return best

    def floor_depths(self, storage: int, sim: SimulationResult) -> list[float]:
        """Return the accepted depths below a soft reserve to plan for [Wh].

        See ``FLOOR_DEPTH_STEPS``: the depth of the current plan (its largest shortfall over all
        occurrences, at least half a step) and one step on either side, within the range from
        the floor to the minimum state of charge. Empty without a soft reserve or that range.
        """
        soft = self.objective.planning_floor(storage)
        if soft is None:
            return []
        boundary, _, floor_wh, _ = soft
        unit = self.problem.batteries[storage]
        top = float(np.max(floor_wh)) - unit.min_soc_pct / 100.0 * unit.capacity_wh
        if top <= 1.0:
            return []
        soc = np.append(sim.soc_wh[storage], sim.final_soc_wh[storage])
        inner = (boundary > 0) & (boundary < len(soc))
        gaps = floor_wh[inner] - soc[boundary[inner]]
        current = max(0.0, float(np.max(gaps))) if len(gaps) else 0.0
        step = top / FLOOR_DEPTH_DIVISIONS
        return sorted({min(top, max(step / 2.0, current + k * step)) for k in FLOOR_DEPTH_STEPS})

    def _plan_single(
        self,
        plan: Plan,
        sim: SimulationResult,
        storage: int,
        placement: str,
        depth_wh: Optional[float] = None,
    ) -> Optional[Plan]:
        """Run the dynamic program of ``plan_single`` with one placement of a soft reserve."""
        bounds = self.storage_range(storage, sim)
        if bounds is None:
            return None
        low, high = bounds
        settings = self.settings
        deadline, target_wh, per_wh = self.target_penalty(storage)
        slots = self.problem.slots
        # The full charge of a battery is counted as the objective counts it: the highest state
        # of charge up to the deadline, with the extra state "target reached so far".
        flag_target_wh, flag_last = 0.0, 0
        if storage < self.batteries and target_wh > 0.0 and per_wh > 0.0:
            flag_target_wh = target_wh
            flag_last = slots if deadline < 0 or deadline >= slots else deadline
            deadline, target_wh = -1, 0.0
        table = self.actions(plan, storage, thinned=False)
        effort = settings.dp_transitions // max(int(np.count_nonzero(table.valid)), 1)
        count = int(min(max(effort, settings.soc_nodes), settings.soc_nodes_max))
        nodes = np.linspace(low, high, count)
        if deadline != -1 and low < target_wh < high:
            nodes = np.unique(np.append(nodes, target_wh))
        if flag_target_wh > 0.0 and low < flag_target_wh < high:
            nodes = np.unique(np.append(nodes, flag_target_wh))
        full = self.full_wh(storage)
        if low < full < high:
            nodes = np.unique(np.append(nodes, full))
        # The penalty of the reserve changes its slope at the reserve: its levels are nodes.
        reserve_wh, reserve_per_wh = self.reserve(storage, sim, placement, depth_wh)
        if len(reserve_wh):
            levels = np.unique(reserve_wh[(reserve_wh > low) & (reserve_wh < high)])
            nodes = np.unique(np.append(nodes, levels))
        # The value changes its slope at the bounds of its segments: they are nodes as well.
        vehicle_value = self.vehicle_value(storage)
        if len(vehicle_value):
            kinks = vehicle_value[:, [VS_LOWER_WH, VS_UPPER_WH]].ravel()
            nodes = np.unique(np.append(nodes, kinks[(kinks > low) & (kinks < high)]))
        at_end = deadline == -1 or deadline >= slots
        value_end = np.zeros(nodes.shape[0])
        for index, node in enumerate(nodes):
            if storage < self.batteries:
                value_end[index] = self.terminal_energy(sim.final_soc_wh, {storage: float(node)})
            if target_wh > 0.0 and at_end:
                value_end[index] += max(target_wh - node, 0.0) * per_wh
            if len(vehicle_value) and at_end:
                value_end[index] -= stored_energy_value(vehicle_value, float(node))
            if len(reserve_wh):
                value_end[index] += max(reserve_wh[slots] - node, 0.0) * reserve_per_wh
        # A deadline at or after the end of the horizon is a penalty of the final state.
        dp_deadline = deadline if 0 < deadline < slots else -1
        grid, discharge, pv_charge, export, vehicle = self._plan_arrays(plan)
        chosen = np.zeros((slots, 4))
        value = dpkernel.solve_single(
            self.kern,
            storage,
            self.batteries,
            self.problem.pv_wh,
            self._load(sim),
            self.problem.import_price_per_wh,
            self.problem.feed_in_tariff_per_wh,
            self.available,
            np.ascontiguousarray(sim.soc_wh),
            grid,
            discharge,
            pv_charge,
            export,
            vehicle,
            nodes,
            value_end,
            table.values,
            table.valid,
            table.extra,
            low,
            full,
            dp_deadline,
            target_wh,
            per_wh,
            vehicle_value,
            self.import_penalty_per_wh,
            float(sim.soc_wh[storage, 0]),
            flag_target_wh,
            flag_last,
            reserve_wh,
            reserve_per_wh,
            chosen,
        )
        if not np.isfinite(value):
            return None
        return self._with_rows(plan, {storage: chosen})

    # ------------------------------------------------------------------ thermal device

    def plan_thermal(
        self,
        plan: Plan,
        sim: SimulationResult,
        device: int,
        time_limit_s: Optional[float] = None,
    ) -> Optional[Plan]:
        """Re-plan a thermal device as the exact solution of a linear program.

        The cost curve of the house at a dozen heat levels is computed against the current plans
        of the other devices (once per slot and level, the start at the top level), with the
        consequences of the changed load followed to the end of the horizon, and ``heatplan.plan_heat`` solves
        the heat against it with the dynamics of the building, the comfort band and the end
        value of the heat. Whether the candidate is taken is decided by the guard of the search.
        ``time_limit_s`` bounds the solver (the rest of the time budget of the search).
        ``clipped_slots`` is set to the number of slots the cut back to the electric power
        limit changed.

        Returns:
            The candidate plan, or None if the device can never run, the simulation has no
            thermal result or the program fails.
        """
        problem = self.problem
        unit = problem.thermal[device]
        levels, counts = heatplan.heat_levels(unit)
        grid, discharge, pv_charge, export, vehicle = self._plan_arrays(plan)
        soc_path = np.ascontiguousarray(sim.soc_wh)
        if sim.thermal is None:  # no thermal result to plan against: no candidate
            logger.warning("The heat plan of device {} has no simulation to plan against.", device)
            return None
        final_soc = np.zeros((problem.slots, levels.shape[1], 2, soc_path.shape[0]))
        curve = dpkernel.thermal_cost_curve(
            self.kern,
            self.batteries,
            problem.pv_wh,
            self._load(sim),
            problem.import_price_per_wh,
            problem.feed_in_tariff_per_wh,
            self.available,
            soc_path,
            grid,
            discharge,
            pv_charge,
            export,
            vehicle,
            unit.arrays(),
            levels,
            counts,
            self.import_penalty_per_wh,
            np.ascontiguousarray(sim.thermal.electric_wh[device]),
            final_soc,
        )
        self._add_end_value(curve, final_soc)
        comfort_price, protection_price = self.objective.thermal_prices()
        found = heatplan.plan_heat(
            unit,
            levels,
            counts,
            curve,
            comfort_price=comfort_price,
            protection_price=protection_price,
            heat_value_per_wh=self.objective.heat_value_per_wh(device),
            time_limit_s=time_limit_s,
        )
        if found is None:
            return None
        heat, self.clipped_slots = found
        if unit.unsupported_heat(heat).any():  # the simulation cannot take it: no candidate
            logger.warning("The heat plan of device {} is not finite or above the table.", device)
            return None
        candidate = plan.copy()
        candidate.thermal_heat_w[device] = heat
        return candidate

    def _add_end_value(self, curve: np.ndarray, final_soc: np.ndarray) -> None:
        """Add the end value of the battery energy to the computed entries of a heat cost curve."""
        computed = np.isfinite(curve)
        curve[computed] -= self.objective.terminal_credit_many(final_soc[computed])

    # ------------------------------------------------------------------ pair of storages

    def plan_pair(
        self, plan: Plan, sim: SimulationResult, first: int, second: int
    ) -> Optional[Plan]:
        """Re-plan two storages together with labels on the product of their state grids."""
        ranges = [self.storage_range(first, sim), self.storage_range(second, sim)]
        if ranges[0] is None or ranges[1] is None:
            return None
        settings = self.settings
        slots = self.problem.slots
        members = (first, second)
        geometry = np.zeros((2, 6))
        deadlines = np.full(2, -1, dtype=np.int64)
        final_penalty = [False, False]  # the vehicle's target is checked after the last slot
        final_value = [False, False]  # the vehicle's value counts after the last slot
        values = [self.vehicle_value(storage) for storage in members]
        reserves = [self.reserve(storage, sim) for storage in members]
        reserve_wh = np.zeros((2, slots + 1 if any(len(wh) for wh, _ in reserves) else 0))
        if reserve_wh.shape[1]:
            for row, (wh, _) in enumerate(reserves):
                reserve_wh[row, : len(wh)] = wh
        reserve_per_wh = np.array([per_wh for _, per_wh in reserves])
        vehicle_values = np.zeros((2, max(len(rows) for rows in values), N_VALUE_COLUMNS))
        for row, storage in enumerate(members):
            vehicle_values[row, : len(values[row])] = values[row]
            low, high = ranges[row]  # type: ignore[misc]
            geometry[row, G_LOW] = low
            geometry[row, G_HIGH] = self.full_wh(storage)
            geometry[row, G_WIDTH] = (high - low) / settings.pair_cells
            if storage >= self.batteries:
                deadline, target_wh, per_wh = self.target_penalty(storage)
                geometry[row, G_VEHICLE] = 1.0
                geometry[row, G_TARGET] = target_wh
                geometry[row, G_PENALTY] = per_wh
                deadlines[row] = deadline if 0 < deadline < slots else -1
                at_end = deadline == -1 or deadline >= slots
                final_penalty[row] = target_wh > 0.0 and at_end
                final_value[row] = len(values[row]) > 0 and at_end
        tables = [self.actions(plan, storage, thinned=True) for storage in members]
        grid, discharge, pv_charge, export, vehicle = self._plan_arrays(plan)
        width = 2 * settings.pair_corridor + 1
        labels = width * width
        cost = np.full((slots + 1, labels), np.inf)
        state_a = np.zeros((slots + 1, labels))
        state_b = np.zeros((slots + 1, labels))
        back_label = np.zeros((slots + 1, labels), dtype=np.int64)
        back_a = np.zeros((slots + 1, labels), dtype=np.int64)
        back_b = np.zeros((slots + 1, labels), dtype=np.int64)
        dpkernel.solve_pair(
            self.kern,
            first,
            second,
            self.batteries,
            self.problem.pv_wh,
            self._load(sim),
            self.problem.import_price_per_wh,
            self.problem.feed_in_tariff_per_wh,
            self.available,
            np.ascontiguousarray(sim.soc_wh),
            np.ascontiguousarray(sim.final_soc_wh),
            grid,
            discharge,
            pv_charge,
            export,
            vehicle,
            tables[0].values,
            tables[0].valid,
            tables[0].extra,
            tables[1].values,
            tables[1].valid,
            tables[1].extra,
            geometry,
            settings.pair_corridor,
            deadlines,
            vehicle_values,
            self.import_penalty_per_wh,
            reserve_wh,
            reserve_per_wh,
            cost,
            state_a,
            state_b,
            back_label,
            back_a,
            back_b,
        )
        best_label, best_total = -1, np.inf
        for label in range(labels):
            if not np.isfinite(cost[slots, label]):
                continue
            finals = {first: float(state_a[slots, label]), second: float(state_b[slots, label])}
            total = cost[slots, label] + self.terminal_energy(sim.final_soc_wh, finals)
            for row, storage in enumerate(members):
                if final_penalty[row]:
                    missing = max(geometry[row, G_TARGET] - finals[storage], 0.0)
                    total += missing * geometry[row, G_PENALTY]
                if final_value[row]:
                    total -= stored_energy_value(values[row], finals[storage])
                if reserve_wh.shape[1] > 0:
                    missing = max(reserve_wh[row, slots] - finals[storage], 0.0)
                    total += missing * reserve_per_wh[row]
            if total < best_total:
                best_total, best_label = total, label
        if best_label < 0:
            return None
        rows = {first: np.zeros((slots, 4)), second: np.zeros((slots, 4))}
        label = best_label
        for slot in range(slots, 0, -1):
            rows[first][slot - 1] = tables[0].values[slot - 1, back_a[slot, label]]
            rows[second][slot - 1] = tables[1].values[slot - 1, back_b[slot, label]]
            label = int(back_label[slot, label])
        return self._with_rows(plan, rows)

    # ------------------------------------------------------------------ candidate plans

    def _with_rows(self, plan: Plan, rows: Mapping[int, np.ndarray]) -> Plan:
        """Return a copy of ``plan`` with the chosen rows of the given storages."""
        candidate = plan.copy()
        for storage, chosen in rows.items():
            if storage < self.batteries:
                candidate.battery_grid_charge[storage] = chosen[:, 0]
                candidate.battery_discharge_limit[storage] = chosen[:, 1]
                candidate.battery_pv_charge[storage] = chosen[:, 2]
                candidate.battery_export[storage] = chosen[:, 3]
            else:
                candidate.vehicle_charge[storage - self.batteries] = chosen[:, 0]
        return candidate
