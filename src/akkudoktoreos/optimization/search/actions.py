"""Action sets of the single device planning: the control values a device may take per slot.

An action is one row of four numbers ``(grid charge level, discharge ceiling, PV charging,
export level)`` for a battery and ``(charge level, 0, 0, 0)`` for a vehicle. The set follows the
decided control levels.

Battery
    Off (no PV charging, no discharging); PV charging only; grid charging at every level; a
    discharge ceiling at every level; with direct marketing export at every export level (with
    the full discharge ceiling); and "fill the grid limit", the largest grid charge level that
    keeps the import below the connection limit (also a multiple of ``charge_power_step_w``). Grid charging never comes with discharging.
    Local discharge and grid charging allow PV charging. Idling with PV charging off requires
    a switchable battery. Battery export disables PV charging and allows full discharge.
    While a full charge is being held (``StorageParams.full_charge_hold_slots``), the held
    slots allow only the held action: grid charging at the highest level (PV charging only
    where the inverter cannot charge from the grid), no discharging, no export.
Vehicle
    Every charge level while it is plugged in, and "fill the grid limit".

The action table can omit discharge ceilings that cover the same forecast load as the largest
level. Finished plans also use the largest equivalent level, leaving room to cover higher
actual demand while preserving deliberate limits on forecast discharge.
"""

import dataclasses
from dataclasses import dataclass
from typing import Optional

import numpy as np

from akkudoktoreos.devices.models.storage import StorageParams, levels_with_steps
from akkudoktoreos.optimization.kernel.problem import (
    BatteryControls,
    Plan,
    PlanningProblem,
)
from akkudoktoreos.optimization.kernel.simulate import SimulationResult, simulate
from akkudoktoreos.optimization.objective import Objective
from akkudoktoreos.optimization.search.dpkernel import MANDATORY
from akkudoktoreos.optimization.search.settings import SearchSettings

COL_GRID = 0
COL_DISCHARGE = 1
COL_PV = 2
COL_EXPORT = 3
N_COLUMNS = 4


@dataclass(frozen=True, eq=False)
class ActionTable:
    """The actions of one device for every slot.

    Attributes:
        values: ``(slots, actions, 4)`` control values.
        valid: ``(slots, actions)`` 1 where the action is worth trying in the slot, ``MANDATORY``
            for the held action of a full charge, the only one of its slot.
        extra: ``(slots, actions)`` cost of the action that the simulation does not report
            (the break-even penalty of grid charging) [EUR].
    """

    values: np.ndarray
    valid: np.ndarray
    extra: np.ndarray


def thin(levels: tuple[float, ...], count: int) -> tuple[float, ...]:
    """Return ``count`` levels spread evenly over the levels; the largest one stays."""
    ordered = tuple(sorted(levels))
    if count >= len(ordered):
        return ordered
    picks = {max(round((j + 1) * len(ordered) / count) - 1, 0) for j in range(count)}
    return tuple(ordered[i] for i in sorted(picks))


def positive_levels(rates: tuple[float, ...]) -> tuple[float, ...]:
    """Return the positive charge levels of a storage, ascending."""
    return tuple(sorted({float(rate) for rate in rates if rate > 0.0}))


def planned_levels(problem: PlanningProblem, unit: StorageParams) -> tuple[float, ...]:
    """Return the positive charge levels a plan may have, ascending.

    With a grid import limit these are the charge levels and, between the smallest and the
    largest of them, the multiples of ``charge_power_step_w``.
    """
    if problem.grid.import_limit_w is None:
        return positive_levels(unit.charge_rates)
    return positive_levels(levels_with_steps(unit))


def ac_charge_possible(problem: PlanningProblem, battery: int) -> bool:
    """Return whether the inverter of the battery can charge it from the grid."""
    for inverter in problem.inverters:
        if inverter.battery_index == battery:
            return inverter.ac_to_dc_efficiency > 0.0 and (
                inverter.max_ac_charge_power_w is None or inverter.max_ac_charge_power_w > 0.0
            )
    return False


def export_possible(problem: PlanningProblem, battery: int) -> bool:
    """Return whether the battery can be exported to the grid through its inverter."""
    unit = problem.batteries[battery]
    limit = problem.grid.export_limit_w
    return (
        problem.direct_marketing
        and (limit is None or limit > 0.0)
        and unit.max_discharge_power_w > 0.0
        and unit.capacity_wh > 0.0
        and any(
            inverter.battery_index == battery and inverter.max_power_w > 0.0
            for inverter in problem.inverters
        )
    )


def held_slots(problem: PlanningProblem, battery: int) -> int:
    """Return the number of slots from slot 0 in which a battery holds its full charge."""
    hold = int(problem.batteries[battery].full_charge_hold_slots)
    return min(max(hold, 0), problem.slots)


def held_action(problem: PlanningProblem, battery: int) -> BatteryControls:
    """Return the control values of a held full charge.

    Grid charging at the highest level with PV charging, or PV charging only where the
    inverter cannot charge from the grid; never discharging or export.
    """
    unit = problem.batteries[battery]
    levels = positive_levels(unit.charge_rates) if ac_charge_possible(problem, battery) else ()
    return BatteryControls(
        grid_charge=levels[-1] if levels else 0.0, discharge_limit=0.0, pv_charge=1.0, export=0.0
    )


def slot_scale(problem: PlanningProblem) -> np.ndarray:
    """Return the part of each slot that is simulated (below 1 only for slot 0)."""
    scale = np.ones(problem.slots)
    if problem.slots:
        scale[0] = problem.first_slot_fraction
    return scale


def _fill_level(
    levels: tuple[float, ...],
    energy_per_level_wh: np.ndarray | float,
    headroom_wh: np.ndarray,
    max_energy_wh: np.ndarray | float = np.inf,
) -> np.ndarray:
    """Return per slot the largest level whose grid energy fits the headroom, 0 for none.

    The grid energy of a level is its share of the rated charge energy, at most
    ``max_energy_wh``: the simulation caps the level, not the rated energy.
    """
    fill = np.zeros(headroom_wh.shape[0])
    for level in levels:
        energy_wh = np.minimum(level * energy_per_level_wh, max_energy_wh)
        fill = np.where(energy_wh <= headroom_wh, level, fill)
    return fill


def _fill_step(
    levels: tuple[float, ...],
    energy_per_level_wh: np.ndarray,
    headroom_wh: np.ndarray,
    max_energy_wh: np.ndarray | float = np.inf,
) -> np.ndarray:
    """Return the same as ``_fill_level``, fast for many ascending levels."""
    ordered = np.asarray(levels)
    fitting = np.searchsorted(ordered, headroom_wh / energy_per_level_wh, side="right")
    # Rounding of the division must not give a level that does not fit.
    above = ordered[np.maximum(fitting - 1, 0)] * energy_per_level_wh > headroom_wh
    fitting = np.where((fitting > 0) & above, fitting - 1, fitting)
    fitting = np.where(max_energy_wh <= headroom_wh, len(ordered), fitting)
    return np.concatenate(([0.0], ordered))[fitting]


def import_headroom(
    problem: PlanningProblem, baseline: SimulationResult, shaves_peaks: bool = False
) -> np.ndarray:
    """Return per slot the energy a device can draw within the grid import limit [Wh].

    Grid charging of the batteries that shave peaks is cut for every other device.

    Raises:
        ValueError: If the problem has no grid import limit.
    """
    limit_w = problem.grid.import_limit_w
    if limit_w is None:
        raise ValueError("Import headroom requires a grid import limit.")
    used_wh = baseline.grid_import_wh
    cut = [index for index, unit in enumerate(problem.batteries) if unit.peak_shaving]
    if cut and not shaves_peaks:
        used_wh = used_wh - baseline.battery_grid_charge_ac_wh[cut].sum(axis=0)
    return limit_w * problem.slot_duration_h * slot_scale(problem) - used_wh


def drop_cut_charge(problem: PlanningProblem, plan: Plan) -> Plan:
    """Return ``plan`` without grid charging that the import limit cuts to nothing.

    Such a slot is held. It is only changed if its simulation stays the same.
    """
    cut = [index for index, unit in enumerate(problem.batteries) if unit.peak_shaving]
    if problem.grid.import_limit_w is None or not plan.battery_grid_charge[cut].any():
        return plan
    candidate = plan
    reference = simulate(problem, plan)
    for battery in cut:
        level = candidate.battery_grid_charge[battery]
        empty = (level > 0.0) & (reference.battery_grid_charge_ac_wh[battery] == 0.0)
        empty[: held_slots(problem, battery)] = False  # a held full charge keeps its action
        if not empty.any():
            continue
        trial = candidate.copy()
        trial.battery_grid_charge[battery, empty] = 0.0
        result = simulate(problem, trial, slot_soc_wh=reference.soc_wh)
        same = empty & (result.grid_import_wh == reference.grid_import_wh)
        for name in ("charge_raw_wh", "charge_stored_wh", "discharge_raw_wh"):
            same &= np.all(getattr(result, name) == getattr(reference, name), axis=0)
        if same.any():
            trial.battery_grid_charge[battery] = np.where(same, 0.0, level)
            candidate = trial
    return candidate


def neutral_plan(
    plan: Plan,
    *,
    battery: Optional[int] = None,
    vehicle: Optional[int] = None,
) -> Plan:
    """Return a copy of ``plan`` in which one device does nothing.

    A battery then neither charges from the grid, exports nor discharges.
    """
    copy = plan.copy()
    if vehicle is not None:
        copy.vehicle_charge[vehicle] = 0.0
    if battery is not None:
        copy.battery_grid_charge[battery] = 0.0
        copy.battery_export[battery] = 0.0
        copy.battery_discharge_limit[battery] = 0.0
    return copy


def normalize_discharge(
    problem: PlanningProblem,
    plan: Plan,
    settings: SearchSettings,
    reference: Optional[SimulationResult] = None,
) -> Plan:
    """Raise positive discharge ceilings where the largest level delivers the same energy.

    Probe one battery at a time from the original state of charge of each slot. Matching
    its raw withdrawal and DC and AC delivery preserves its state and the power available
    to downstream inverters. Zero ceilings and export directives retain their meaning.
    """
    candidate = plan
    for battery in range(len(problem.batteries)):
        levels = settings.discharge_levels_of(battery)
        if not levels:
            continue
        ceiling = plan.battery_discharge_limit[battery]
        eligible = (ceiling > 0.0) & (ceiling < levels[-1]) & (plan.battery_export[battery] == 0.0)
        if not eligible.any():
            continue
        if reference is None:
            reference = simulate(problem, plan)
        trial = candidate.copy()
        trial.battery_discharge_limit[battery, eligible] = levels[-1]
        result = simulate(problem, trial, slot_soc_wh=reference.soc_wh)
        equivalent = (
            eligible
            & (result.discharge_raw_wh[battery] == reference.discharge_raw_wh[battery])
            & (result.discharge_dc_wh[battery] == reference.discharge_dc_wh[battery])
            & (
                result.battery_discharge_ac_wh[battery]
                == reference.battery_discharge_ac_wh[battery]
            )
        )
        if equivalent.any():
            trial.battery_discharge_limit[battery] = np.where(equivalent, levels[-1], ceiling)
            candidate = trial
    return candidate


def release_reserve(
    problem: PlanningProblem,
    plan: Plan,
    settings: SearchSettings,
    reference: Optional[SimulationResult] = None,
) -> Plan:
    """Allow discharging where the plan only holds a battery at its reserve.

    Inside a reserve window the simulation stops planned discharge at the reserve (the
    discharge floor, ``StorageParams.discharge_floor_pct``), so a held slot that starts at the
    floor simulates the same as "discharge allowed". Only the latter lets the real battery,
    which knows only its minimum SoC, cover unplanned consumption from the reserve. A held slot
    (no grid charging, no export, no discharging) where a floor applies gets the largest
    discharge ceiling with PV charging on; it is only changed if its simulation stays the same,
    so a hold that keeps energy above the reserve for later stays a hold. The mandatory hold of a
    full charge keeps its action as well.
    """
    floors = np.asarray(problem.kernel_arrays()["storage_floor"])
    candidate = plan
    for battery, unit in enumerate(problem.batteries):
        levels = settings.discharge_levels_of(battery)
        if not levels or unit.max_discharge_power_w <= 0.0 or unit.capacity_wh <= 0.0:
            continue
        min_soc_wh = unit.min_soc_pct / 100.0 * unit.capacity_wh
        held = (
            (floors[battery] > min_soc_wh)
            & (plan.battery_discharge_limit[battery] == 0.0)
            & (plan.battery_grid_charge[battery] == 0.0)
            & (plan.battery_export[battery] == 0.0)
        )
        held[: held_slots(problem, battery)] = False  # a held full charge keeps its action
        if not held.any():
            continue
        if reference is None:
            reference = simulate(problem, plan)
        trial = candidate.copy()
        trial.battery_discharge_limit[battery, held] = levels[-1]
        trial.battery_pv_charge[battery, held] = 1.0
        result = simulate(problem, trial, slot_soc_wh=reference.soc_wh)
        same = held.copy()
        for name in ("charge_raw_wh", "discharge_raw_wh", "discharge_dc_wh"):
            same &= np.all(getattr(result, name) == getattr(reference, name), axis=0)
        for name in ("battery_discharge_ac_wh", "battery_grid_charge_ac_wh"):
            same &= np.all(getattr(result, name) == getattr(reference, name), axis=0)
        same &= (result.grid_import_wh == reference.grid_import_wh) & (
            result.grid_export_wh == reference.grid_export_wh
        )
        if same.any():
            released = candidate.copy()
            released.battery_discharge_limit[battery] = np.where(
                same, levels[-1], candidate.battery_discharge_limit[battery]
            )
            released.battery_pv_charge[battery] = np.where(
                same, 1.0, candidate.battery_pv_charge[battery]
            )
            candidate = released
    return candidate


# Energy a trial has to discharge more than the plan for a tie to count [Wh].
TIE_DISCHARGE_WH = 1.0


def reserve_discharge_allowed(
    problem: PlanningProblem,
    objective: Objective,
    plan: Plan,
    settings: SearchSettings,
    tolerance_eur: float = 1e-6,
) -> dict[int, np.ndarray]:
    """Return per slot whether a battery with a reserve may discharge for unplanned consumption.

    True where the plan lets the battery discharge (a discharge ceiling above 0), and where the
    plan holds the battery (no grid charging, no discharging, no export) only for its reserve:
    discharging in that slot alone would not raise the objective without its reserve part. A tie
    counts where the trial really discharges, as discharging costs nothing there; where it
    discharges nothing (no load to serve, an empty battery), the slot stays False. An
    executor that only sees the operation mode (``NON_EXPORT`` / ``IDLE``) would block discharge
    there and import at the full price while the reserve waits for consumption the forecast does
    not contain; this flag tells it otherwise. Holds that keep energy for a more expensive later
    slot stay False, and so do the slots of a full charge hold (``held_slots``).

    The executor may follow every flag, so the released slots are checked together: in time
    order, each slot that passes alone is released on top of the slots released before it and
    kept only if it still does not raise the objective. Two early slots that each tie alone do
    not both take the energy the plan keeps for a later, more expensive slot. On top of the
    released slots a tie counts without further discharge: two batteries held in the same slot
    both keep their flag although the first one already covers the forecast load there.

    The trials run without the discharge floor of a window reserve
    (``StorageParams.discharge_floor_pct``): with it, discharging in a slot held at or near the
    reserve would change nothing, so the hold could not be told from one for the reserve.

    Args:
        problem: The planning task.
        objective: Its objective.
        plan: The plan to judge.
        settings: Control levels (the largest discharge ceiling is tried).
        tolerance_eur: Extra cost of discharging up to which a hold still counts as one for the
            reserve only [EUR]; it absorbs rounding, so a tie is not lost to it.

    Returns:
        One flag array per battery index with a reserve (either reserve mode); no entry for the
        other batteries.
    """
    reserved = [
        battery
        for battery in range(len(problem.batteries))
        if (
            battery < len(objective.settings.reserve_targets)
            and objective.settings.reserve_targets[battery] is not None
        )
        or (
            battery < len(objective.settings.planning_floors)
            and (floor := objective.settings.planning_floors[battery]) is not None
            and floor.boundaries
        )
    ]
    flags: dict[int, np.ndarray] = {}
    if not reserved:
        return flags
    # The real battery knows only its minimum SoC: judge the holds without a discharge floor.
    if any(unit.discharge_floor_pct is not None for unit in problem.batteries):
        problem = dataclasses.replace(
            problem,
            batteries=tuple(
                dataclasses.replace(unit, discharge_floor_pct=None) for unit in problem.batteries
            ),
        )
        objective = Objective(problem, objective.settings)
    trials: list[Plan] = []
    tried: list[tuple[int, int]] = []
    for battery in reserved:
        allowed = plan.battery_discharge_limit[battery] > 0.0
        flags[battery] = allowed.copy()
        levels = settings.discharge_levels_of(battery)
        unit = problem.batteries[battery]
        if not levels or unit.max_discharge_power_w <= 0.0:
            continue
        held = (
            (plan.battery_discharge_limit[battery] == 0.0)
            & (plan.battery_grid_charge[battery] == 0.0)
            & (plan.battery_export[battery] == 0.0)
        )
        held[: held_slots(problem, battery)] = False  # a full charge hold must not discharge
        for slot in np.flatnonzero(held):
            trial = plan.copy()
            trial.battery_discharge_limit[battery, slot] = levels[-1]
            trial.battery_pv_charge[battery, slot] = 1.0
            trials.append(trial)
            tried.append((battery, int(slot)))
    if not trials:
        return flags
    base = objective.evaluate_batch([plan])
    base_total = float(base.total_eur[0] - base.reserve_penalty_eur[0])
    batch = objective.evaluate_batch(trials)
    totals = batch.total_eur - batch.reserve_penalty_eur
    discharged = simulate(problem, plan).battery_discharge_ac_wh

    def passes(
        trial: Plan,
        total: float,
        reference: float,
        before: np.ndarray,
        key: tuple,
        tie_needs_discharge: bool = True,
    ) -> bool:
        """Whether releasing the slot ``key`` costs nothing without the reserve part."""
        if total < reference - tolerance_eur:
            return True
        if total > reference + tolerance_eur:
            return False
        if not tie_needs_discharge:
            return True
        # A tie counts only where the trial really discharges. A trial that changes nothing
        # (no load to serve, an empty battery) says nothing about what the energy is kept for.
        more_wh = simulate(problem, trial).battery_discharge_ac_wh[key] - before[key]
        return bool(more_wh > TIE_DISCHARGE_WH)

    candidates = [
        key
        for key, total, trial in zip(tried, totals, trials)
        if passes(trial, float(total), base_total, discharged, key)
    ]
    # Released together: in time order, each on top of the slots released before it.
    released = plan
    released_total = base_total
    released_discharged = discharged
    for battery, index in sorted(candidates, key=lambda key: (key[1], key[0])):
        trial = released.copy()
        trial.battery_discharge_limit[battery, index] = settings.discharge_levels_of(battery)[-1]
        trial.battery_pv_charge[battery, index] = 1.0
        result = objective.evaluate_batch([trial])
        total = float(result.total_eur[0] - result.reserve_penalty_eur[0])
        # The slot passed alone, so it discharges for the load. On top of the released slots a
        # tie that discharges nothing more only means another battery already covers the
        # forecast load in that slot: releasing it costs nothing, and the executor may need it
        # for consumption the forecast does not contain.
        if not passes(
            trial,
            total,
            released_total,
            released_discharged,
            (battery, index),
            tie_needs_discharge=False,
        ):
            continue
        flags[battery][index] = True
        released = trial
        released_total = total
        released_discharged = simulate(problem, trial).battery_discharge_ac_wh
    return flags


def battery_actions(
    problem: PlanningProblem,
    objective: Objective,
    settings: SearchSettings,
    plan: Plan,
    battery: int,
    levels_count: Optional[int] = None,
) -> ActionTable:
    """Build the action table of a battery against the current plan of the other devices.

    Args:
        problem: The planning task.
        objective: The objective (for the break-even penalty of grid charging).
        settings: Control levels.
        plan: The current plan; the other devices stay as they are.
        battery: Index of the battery.
        levels_count: Thin each list of levels to this many entries (pair moves); None keeps all.
    """
    slots = problem.slots
    unit = problem.batteries[battery]
    scale = slot_scale(problem)
    slot_h = problem.slot_duration_h
    inverter = next(i for i in problem.inverters if i.battery_index == battery)

    grid_levels = positive_levels(unit.charge_rates) if ac_charge_possible(problem, battery) else ()
    can_discharge = unit.max_discharge_power_w > 0.0 and unit.capacity_wh > 0.0
    discharge_levels = settings.discharge_levels_of(battery) if can_discharge else ()
    export_levels = settings.export_levels_of(battery) if export_possible(problem, battery) else ()
    all_grid_levels = grid_levels
    if levels_count is not None:
        grid_levels = thin(grid_levels, levels_count)
        discharge_levels = thin(discharge_levels, levels_count)
        export_levels = thin(export_levels, levels_count)
    pv_switchable = settings.pv_switchable_of(battery)

    # (grid, discharge, pv, export), plus the index of the discharge level for the mask.
    rows: list[tuple[float, float, float, float]] = []
    discharge_rank: list[int] = []  # -1 where the row is no discharge row
    export_row: list[bool] = []

    def add(row: tuple[float, float, float, float], rank: int = -1, export: bool = False) -> None:
        rows.append(row)
        discharge_rank.append(rank)
        export_row.append(export)

    if pv_switchable:
        add((0.0, 0.0, 0.0, 0.0))
    add((0.0, 0.0, 1.0, 0.0))
    for level in grid_levels:
        add((level, 0.0, 1.0, 0.0))
    for rank, level in enumerate(discharge_levels):
        add((0.0, level, 1.0, 0.0), rank)
    for level in export_levels:
        add((0.0, 1.0, 0.0, level), export=True)

    count = len(rows) + 1  # the last column is "fill the grid limit"
    values = np.zeros((slots, count, N_COLUMNS))
    values[:, : count - 1, :] = np.asarray(rows)
    valid = np.ones((slots, count), dtype=np.uint8)
    extra = np.zeros((slots, count))
    cost_per_level = objective.break_even_cost_per_level(battery)
    for index, row in enumerate(rows):
        extra[:, index] = row[COL_GRID] * cost_per_level

    # For a single battery with constant discharge efficiency, prune ceilings that can
    # always supply the request. The worst inverter efficiency gives a conservative bound.
    # With multiple batteries, a move may change the state of batteries serving load first.
    if (
        discharge_levels
        and len(problem.batteries) == 1
        and levels_count is None
        and unit.discharging_efficiency_curve is None
    ):
        baseline = simulate(problem, neutral_plan(plan, battery=battery))
        # The held battery of the baseline may have covered the load above the import limit.
        need_wh = baseline.grid_import_wh + baseline.battery_discharge_ac_wh[battery]
        efficiency = min(
            (efficiency for _, efficiency in inverter.dc_to_ac_efficiency_curve or ()),
            default=inverter.dc_to_ac_efficiency,
        )
        guaranteed_ac_wh = (
            unit.max_discharge_power_w * slot_h * scale * (unit.discharging_efficiency * efficiency)
        )
        for index, rank in enumerate(discharge_rank):
            if rank >= 0:
                limiting = discharge_levels[rank] * guaranteed_ac_wh <= need_wh
                valid[:, index] = (need_wh > 0.0) & (limiting | (rank == len(discharge_levels) - 1))
    for index, is_export in enumerate(export_row):
        if is_export:
            valid[:, index] = problem.feed_in_tariff_per_wh > 0.0

    fill = count - 1
    valid[:, fill] = 0
    if grid_levels and problem.grid.import_limit_w is not None:
        baseline = simulate(problem, neutral_plan(plan, battery=battery))
        headroom = import_headroom(problem, baseline, unit.peak_shaving)
        per_level = (
            unit.max_charge_power_w * slot_h * scale / max(inverter.ac_to_dc_efficiency, 1e-9)
        )
        limit_w = inverter.max_ac_charge_power_w
        max_energy = np.inf if limit_w is None else limit_w * slot_h * scale
        if unit.charge_power_step_w is None:
            level_fill = _fill_level(all_grid_levels, per_level, headroom, max_energy)
        else:
            # The fine levels leave no reserve: convert the headroom as the simulation does.
            ac_to_dc: np.ndarray | float = inverter.ac_to_dc_efficiency
            if inverter.ac_to_dc_efficiency_curve:
                points, efficiencies = zip(*inverter.ac_to_dc_efficiency_curve)
                rated_wh = inverter.max_power_w * slot_h * scale
                load = np.divide(headroom, rated_wh, out=np.ones(slots), where=rated_wh > 0.0)
                ac_to_dc = np.interp(load, points, efficiencies)
            level_fill = _fill_step(
                planned_levels(problem, unit),
                unit.max_charge_power_w * slot_h * scale,
                headroom * ac_to_dc,
                max_energy * inverter.ac_to_dc_efficiency,
            )
        listed = np.isin(level_fill, np.asarray(grid_levels))
        values[:, fill, COL_GRID] = level_fill
        values[:, fill, COL_PV] = 1.0
        extra[:, fill] = level_fill * cost_per_level
        valid[:, fill] = (level_fill > 0.0) & ~listed
    hold = held_slots(problem, battery)
    if hold:
        # A held full charge leaves only its own action (one of the rows, never the fill).
        wanted = np.asarray(held_action(problem, battery))
        same = np.all(np.abs(values[:hold, : count - 1, :] - wanted) <= 1e-12, axis=2)
        valid[:hold, : count - 1] = np.where(same, MANDATORY, 0)
        valid[:hold, fill] = 0
    return ActionTable(values=values, valid=valid, extra=extra)


def vehicle_actions(
    problem: PlanningProblem, plan: Plan, vehicle: int, levels_count: Optional[int] = None
) -> ActionTable:
    """Build the action table of a vehicle: its charge levels while it is plugged in."""
    slots = problem.slots
    unit = problem.vehicles[vehicle]
    scale = slot_scale(problem)
    slot_h = problem.slot_duration_h
    all_levels = positive_levels(unit.charge_rates)
    levels = all_levels if levels_count is None else thin(all_levels, levels_count)
    count = 1 + len(levels) + 1
    values = np.zeros((slots, count, N_COLUMNS))
    valid = np.zeros((slots, count), dtype=np.uint8)
    valid[:, 0] = 1
    available = (
        np.asarray(problem.kernel_arrays()["storage_available"])[len(problem.batteries) + vehicle]
        > 0.0
    )
    for index, level in enumerate(levels):
        values[:, 1 + index, COL_GRID] = level
        valid[:, 1 + index] = available
    fill = count - 1
    if levels and problem.grid.import_limit_w is not None:
        baseline = simulate(problem, neutral_plan(plan, vehicle=vehicle))
        headroom = import_headroom(problem, baseline)
        per_level = unit.max_charge_power_w * slot_h * scale
        if unit.charge_power_step_w is None:
            level_fill = _fill_level(all_levels, per_level, headroom)
        else:
            level_fill = _fill_step(planned_levels(problem, unit), per_level, headroom)
        values[:, fill, COL_GRID] = level_fill
        valid[:, fill] = (level_fill > 0.0) & available & ~np.isin(level_fill, np.asarray(levels))
    return ActionTable(values=values, valid=valid, extra=np.zeros((slots, count)))
