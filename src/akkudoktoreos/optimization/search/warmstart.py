"""Start plans: empty, and the previous plan moved forward in time (rolling planning)."""

from typing import Optional

import numpy as np

from akkudoktoreos.devices.models.thermal import (
    RUN_TOLERANCE_W,
    ThermalParams,
    fit_electric_limit,
)
from akkudoktoreos.optimization.kernel.problem import Plan, PlanningProblem
from akkudoktoreos.optimization.kernel.simulate import simulate
from akkudoktoreos.optimization.objective import (
    VS_EUR_PER_WH,
    VS_LOWER_WH,
    VS_UPPER_WH,
    Objective,
    held_full_charge_soc,
)
from akkudoktoreos.optimization.search.actions import (
    ac_charge_possible,
    positive_levels,
)
from akkudoktoreos.optimization.search.checks import repair_plan
from akkudoktoreos.optimization.search.settings import SearchSettings, SearchSpace

# Two days at the shortest supported interval. The rolling windows bound the seed's work
# and scratch space as the control horizon grows.
HEAT_SEED_WINDOW_SLOTS = 192


def empty_plan(
    problem: PlanningProblem,
    space: Optional[SearchSpace] = None,
    settings: Optional[SearchSettings] = None,
) -> Plan:
    """Return the plan without any decision: batteries discharge and charge from PV, nothing else.

    Each appliance cycle starts in the earliest allowed slot.
    """
    return repair_plan(problem, Plan.idle(problem), space, settings)


def shift_plan(
    problem: PlanningProblem,
    previous: Plan,
    shift: int,
    space: Optional[SearchSpace] = None,
    settings: Optional[SearchSettings] = None,
) -> Plan:
    """Move a previous plan ``shift`` slots into the past and fill the end.

    Slot ``shift`` of the previous plan becomes slot 0; slots after its end take the values of
    the empty plan. Appliance cycles that had started before ``shift`` are over (their running
    remainder is the ``pinned_load`` of the new problem); the others keep their start, moved by
    ``shift`` and then repaired onto the allowed slots of the new problem.

    Args:
        problem: The new planning task (same slot length, horizon starting ``shift`` later).
        previous: The plan of the previous planning.
        shift: Number of slots between the two planning times.
        space: Appliance start slots of the new task.
        settings: Control levels.
    """
    if shift < 0:
        raise ValueError("shift must not be negative.")
    plan = Plan.idle(problem)
    slots = problem.slots
    previous_slots = max(
        (
            getattr(previous, name).shape[1]
            for name in (
                "battery_grid_charge",
                "vehicle_charge",
                "thermal_heat_w",
            )
            if getattr(previous, name).size
        ),
        default=0,
    )
    keep = max(min(slots, previous_slots - shift), 0)
    if keep > 0:
        for name in (
            "battery_grid_charge",
            "battery_discharge_limit",
            "battery_pv_charge",
            "battery_export",
            "vehicle_charge",
            "thermal_heat_w",
        ):
            target = getattr(plan, name)
            source = np.asarray(getattr(previous, name))
            if target.shape[0] == source.shape[0]:
                target[:, :keep] = source[:, shift : shift + keep]
    for appliance in range(min(plan.appliance_starts.shape[0], previous.appliance_starts.shape[0])):
        remaining = [int(s) - shift for s in previous.appliance_starts[appliance] if s >= shift]
        for cycle, start in enumerate(remaining[: plan.appliance_starts.shape[1]]):
            plan.appliance_starts[appliance, cycle] = start
    return repair_plan(problem, plan, space, settings)


def reserve_priority_plan(
    problem: PlanningProblem,
    objective: Objective,
    space: Optional[SearchSpace] = None,
    settings: Optional[SearchSettings] = None,
) -> Optional[Plan]:
    """Return the empty plan in which only the batteries with a soft reserve charge from PV.

    PV surplus goes to the batteries in inverter order, so the first battery takes it before a
    later one with a soft reserve (``reserve_mode = "planning_floor"``) can. Switching the PV
    charge of the first battery off only pays through the reserve of the other one, which the
    moves of a single battery do not see. In the slots with PV surplus the other batteries are
    therefore off (no PV charge; the operation modes only switch PV charging off together with
    discharging), elsewhere they discharge as in the empty plan. From this start the moves
    switch them on again wherever that pays. None without a soft reserve, with a single battery
    or where no other battery can switch its PV charge.
    """
    batteries = len(problem.batteries)
    if batteries < 2 or not objective.has_planning_floor:
        return None
    reserved = [objective.planning_floor(index) is not None for index in range(batteries)]
    if not any(reserved):
        return None
    surplus = np.asarray(problem.pv_wh, dtype=float) > np.asarray(problem.load_wh, dtype=float)
    if not surplus.any():
        return None
    plan = Plan.idle(problem)
    changed = False
    for index in range(batteries):
        if reserved[index] or (settings is not None and not settings.pv_switchable_of(index)):
            continue
        plan.battery_pv_charge[index, surplus] = 0.0
        plan.battery_discharge_limit[index, surplus] = 0.0
        changed = True
    if not changed:
        return None
    return repair_plan(problem, plan, space, settings)


def vehicle_rule_plan(
    problem: PlanningProblem,
    objective: Objective,
    space: Optional[SearchSpace] = None,
    settings: Optional[SearchSettings] = None,
    noise: float = 0.0,
    seed: int = 0,
) -> Optional[Plan]:
    """Return the empty plan with every vehicle charging in its cheapest slots, or None.

    A vehicle with a charge target takes its highest charge level in the slots with the lowest
    import price (while plugged in and before the deadline) until the target energy is covered.
    This is a second kind of start for the search: the single device planning of a vehicle
    against a battery plan that discharges into the vehicle sees charging as nearly free and
    spreads it thinly; a start with the cheap, concentrated charge ends in another local optimum.
    A vehicle with active value steps then also takes the cheapest slots left in which the energy
    costs less than it is worth. None if no vehicle charges in the plan.
    """
    plan = empty_plan(problem, space, settings)
    batteries = len(problem.batteries)
    available = np.asarray(problem.kernel_arrays()["storage_available"])
    price = np.asarray(problem.import_price_per_wh, dtype=float)
    any_rule = False
    rng = np.random.default_rng(seed)
    for index, unit in enumerate(problem.vehicles):
        wanted = objective.vehicle_target(index)
        values = objective.vehicle_value(index)
        rates = sorted(rate for rate in unit.charge_rates if rate > 0.0)
        if (wanted is None and not len(values)) or not rates:
            continue
        target_pct = unit.initial_soc_pct if wanted is None else wanted[0]
        deadline = objective.vehicle_deadline(index)
        need_wh = max(target_pct - unit.initial_soc_pct, 0.0) / 100.0 * unit.capacity_wh
        slots = np.nonzero(available[batteries + index] > 0.0)[0]
        if deadline is not None:
            slots = slots[slots <= deadline]
        top = rates[-1]
        order_price = (
            price * (1.0 + noise * rng.standard_normal(price.shape[0])) if noise else price
        )
        per_slot_wh = (
            top * unit.max_charge_power_w * problem.slot_duration_h * unit.charging_efficiency
        )
        if (need_wh <= 0.0 and not len(values)) or per_slot_wh <= 0.0 or not slots.size:
            continue
        cheapest = slots[np.argsort(order_price[slots], kind="stable")]
        for slot in cheapest:
            if need_wh <= 0.0:
                break
            level = (
                top
                if need_wh >= per_slot_wh
                else min(r for r in rates if r * per_slot_wh / top >= need_wh)
            )
            plan.vehicle_charge[index, slot] = level
            need_wh -= level * per_slot_wh / top
            any_rule = True
        if not len(values) or need_wh > 0.0:
            continue
        stored_wh = unit.initial_soc_pct / 100.0 * unit.capacity_wh
        stored_wh = max(stored_wh, target_pct / 100.0 * unit.capacity_wh) - need_wh
        for slot in cheapest:
            if plan.vehicle_charge[index, slot] > 0.0 or (
                deadline is not None and slot >= deadline
            ):
                continue
            ahead = values[values[:, VS_UPPER_WH] > stored_wh]
            if (
                not len(ahead)
                or ahead[0, VS_LOWER_WH] > stored_wh + 1e-6
                or order_price[slot] / unit.charging_efficiency >= ahead[0, VS_EUR_PER_WH]
            ):
                break
            room_wh = ahead[-1, VS_UPPER_WH] - stored_wh
            fitting = [rate for rate in rates if rate * per_slot_wh / top <= room_wh]
            level = fitting[-1] if fitting else rates[0]
            plan.vehicle_charge[index, slot] = level
            stored_wh += level * per_slot_wh / top
            any_rule = True
    return repair_plan(problem, plan, space, settings) if any_rule else None


def thermal_rule_heat(
    unit: ThermalParams, unheated_room_c: np.ndarray, electric_budget_wh: np.ndarray
) -> np.ndarray:
    """Return heat for an unheated room when time ran out before scheduling the source [W].

    Find the warmest reachable trajectory with the allowed heat of each slot, conservatively
    budgeting a fresh compressor start wherever it may run. Reduce its heat early to late while
    retaining enough to meet the future comfort and protection minima as far as reachable.
    This moves heat near the time it is needed and can preheat before a block. For long horizons,
    overlapping windows carry the actual temperature changes forward and bound the work per
    slot. The seed uses no iterative solver or full-house marginal cost curve.
    """
    slots = unit.slots
    band = np.minimum(np.arange(1, slots + 1), slots - 1)
    target = unit.comfort_min_c[band]
    if unit.protection_min_c is not None:
        # Leave room for rounding in the full simulation, which compares the floor directly.
        target = np.maximum(target, unit.protection_min_c[band] + 1e-6)
    heat = np.zeros(slots)
    top = unit.heat_limit_w
    if not top.any() or not np.any(unheated_room_c < target):
        return heat

    for slot in range(slots):
        if top[slot] > RUN_TOLERANCE_W and (
            np.isfinite(unit.max_electric_power_w) or np.isfinite(electric_budget_wh[slot])
        ):
            top[slot] = fit_electric_limit(
                unit,
                slot,
                float(top[slot]),
                float(slot == 0 and unit.initial_running),
                electric_budget_wh=float(electric_budget_wh[slot]),
            )

    added_temperature = np.zeros(unit.states)
    first = 0
    while first < slots:
        last = min(first + HEAT_SEED_WINDOW_SLOTS, slots)
        window = slice(first, last)
        next_first = last if last == slots else (first + last) // 2
        window_heat = _trim_heat_window(
            unit,
            window,
            unheated_room_c[window],
            target[window],
            top[window].copy(),
            added_temperature,
        )
        heat[first:next_first] = window_heat[: next_first - first]
        if next_first < slots:
            for slot in range(first, next_first):
                added_temperature = (
                    unit.dynamics_a[slot] @ added_temperature + unit.dynamics_b[slot] * heat[slot]
                )
        first = next_first
    return heat


def _trim_heat_window(
    unit: ThermalParams,
    window: slice,
    unheated_room_c: np.ndarray,
    target: np.ndarray,
    heat: np.ndarray,
    added_temperature: np.ndarray,
) -> np.ndarray:
    """Trim the maximum heat within a seed window, including the effect of earlier heat."""
    slots = heat.size
    # Each column gives the change in later room temperatures from one watt in that slot.
    room_gain = np.zeros((slots, slots))
    gain = np.zeros((unit.states, slots))
    room_c = unheated_room_c.copy()
    for slot, (dynamics_a, dynamics_b) in enumerate(
        zip(unit.dynamics_a[window], unit.dynamics_b[window], strict=True)
    ):
        added_temperature = dynamics_a @ added_temperature
        room_c[slot] += added_temperature[0]
        gain[:, :slot] = dynamics_a @ gain[:, :slot]
        gain[:, slot] = dynamics_b
        room_gain[slot, : slot + 1] = gain[0, : slot + 1]
    room_c += np.einsum("ij,j->i", room_gain, heat)
    minimum = np.minimum(target, room_c)
    for slot in range(slots):
        if heat[slot] <= RUN_TOLERANCE_W:
            continue
        response = room_gain[slot:, slot]
        affected = response > 0.0
        slack = np.maximum(room_c[slot:] - minimum[slot:], 0.0)
        removable = np.min(slack[affected] / response[affected], initial=heat[slot])
        heat[slot] -= removable
        room_c[slot:] -= removable * response
    heat[heat <= RUN_TOLERANCE_W] = 0.0
    return heat


def secure_full_charge(
    problem: PlanningProblem,
    objective: Objective,
    plan: Plan,
    space: Optional[SearchSpace] = None,
    settings: Optional[SearchSettings] = None,
    candidate_slots: Optional[int] = None,
    rounds: Optional[int] = None,
) -> Plan:
    """Prepare a grid-charge start plan for batteries with a full-charge deadline.

    A hard target (the battery must have been full once before its deadline) is worth far more
    than any saving, but reaching the exact target is narrow: a charge level that does not fit
    into the room left is dropped, so only some combinations of levels (and the PV surplus,
    which fills what fits) end exactly at full. A start plan that misses the target can leave
    the search without a move that finds such a combination. Here the plan is simulated and, one
    grid charge at a time (in the cheapest slots before the deadline, at every level), the one
    that brings the highest state of charge up to the deadline (then the state at its end) the
    highest is added (the battery then holds its charge from that slot to the deadline),
    until the target is reached or no charge helps. By default, twelve rounds compare the
    sixteen cheapest free slots. If that still leaves a shortfall, visit each remaining slot
    once in price order. Automatic charging must not increase the input plan's import excess
    in any slot. Supplying either effort limit retains the historical bounded search.
    """
    automatic = rounds is None and candidate_slots is None
    width = 16 if candidate_slots is None else candidate_slots
    slots = problem.slots
    secured = plan
    price = np.asarray(problem.import_price_per_wh, dtype=float)
    seed_excess: Optional[np.ndarray] = None
    for battery in range(len(problem.batteries)):
        target = objective.full_charge_target(battery)
        if target is None or not ac_charge_possible(problem, battery):
            continue
        target_pct, deadline = target
        last = min(deadline, slots)
        levels = positive_levels(problem.batteries[battery].charge_rates)
        if automatic and seed_excess is None and problem.grid.import_limit_w is not None:
            seed_excess = simulate(problem, plan).import_excess_wh

        def reach(candidate: Plan, battery: int = battery, last: int = last) -> tuple[float, float]:
            """Highest state of charge up to the deadline, and the state at its end."""
            result = simulate(problem, candidate)
            if seed_excess is not None and np.any(result.import_excess_wh > seed_excess + 1e-6):
                return -np.inf, -np.inf
            states = np.ascontiguousarray(result.soc_pct[battery][: last + 1])
            end = float(states[-1])
            final = np.nan
            if deadline >= slots:  # the state after the last slot counts as well
                capacity = problem.batteries[battery].capacity_wh
                end = final = float(result.final_soc_wh[battery]) / capacity * 100.0
            # With a hold window, the highest state held long enough counts.
            highest = float(
                held_full_charge_soc(
                    np.empty(0), states, len(states), final, objective.full_charge_window(battery)
                )
            )
            return highest, end

        current = reach(secured)
        cheapest = np.argsort(price[:last], kind="stable")
        comparisons_left = 12 if rounds is None else rounds
        remaining = iter(cheapest if automatic else ())
        while current[0] < target_pct - 1e-6:
            if comparisons_left > 0:
                free = [s for s in cheapest if secured.battery_grid_charge[battery, s] == 0.0][
                    :width
                ]
                comparisons_left -= 1
            else:
                slot = next(remaining, None)
                if slot is None:
                    break
                if secured.battery_grid_charge[battery, slot] != 0.0:
                    continue
                free = [slot]
            best: Optional[tuple[tuple[float, float], Plan]] = None
            for slot in free:
                for level in levels:
                    trial = secured.copy()
                    trial.battery_grid_charge[battery, slot] = level
                    # The battery holds its charge from here to the deadline.
                    trial.battery_discharge_limit[battery, slot:last] = 0.0
                    trial.battery_export[battery, slot:last] = 0.0
                    trial.battery_pv_charge[battery, slot] = 1.0
                    value = reach(trial)
                    if best is None or value > best[0]:
                        best = (value, trial)
            if best is not None and best[0] > current:
                current, secured = best
            else:
                comparisons_left = 0
    if secured is plan:
        return plan
    secured = repair_plan(problem, secured, space, settings)
    if seed_excess is not None and np.any(
        simulate(problem, secured).import_excess_wh > seed_excess + 1e-6
    ):
        return plan
    return secured
