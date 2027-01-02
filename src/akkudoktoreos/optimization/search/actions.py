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
    With a feed-in limit and a battery whose PV charge power can be limited also "fill the export
    limit": PV charging takes only the surplus the limit would curtail, the rest is fed in; and up
    to the last slot with such a surplus "feed all PV in", which keeps the room for it.
    While a full charge is being held (``StorageParams.full_charge_hold_slots``), the held
    slots allow only the held action: grid charging at the highest level (PV charging only
    where the inverter cannot charge from the grid), no discharging, no export.
    A battery that does not support every operation mode (``SearchSettings.battery_modes``) has only
    the actions of its modes.
Vehicle
    Every charge level while it is plugged in, and "fill the grid limit".

The action table can omit discharge ceilings that cover the same forecast load as the largest
level. Finished plans also use the largest equivalent level, leaving room to cover higher
actual demand while preserving deliberate limits on forecast discharge.
"""

import time
from dataclasses import dataclass
from typing import Optional

import numpy as np

from akkudoktoreos.devices.devicesabc import BatteryOperationMode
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

# Two plans that cost the same can differ by the rounding of their sums [EUR].
ROUNDING_EUR = 1e-9


@dataclass(frozen=True, eq=False)
class ActionTable:
    """The actions of one device for every slot.

    Attributes:
        values: ``(slots, actions, 4)`` control values.
        valid: ``(slots, actions)`` 1 where the action is worth trying in the slot, ``MANDATORY``
            for an action that is tried even where it changes nothing: the held action of a full
            charge (the only one of its slot), and discharging of a battery that supports no hold.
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


def usable_discharge_levels(
    problem: PlanningProblem, settings: SearchSettings, battery: int
) -> tuple[float, ...]:
    """Return the discharge ceilings a battery can have now, ascending; empty without discharge.

    The battery can be unable to although its mode allows it, e.g. because it is too cold.
    """
    unit = problem.batteries[battery]
    if unit.max_discharge_power_w <= 0.0 or unit.capacity_wh <= 0.0:
        return ()
    return settings.discharge_levels_of(battery)


def has_to_idle(problem: PlanningProblem, settings: SearchSettings, battery: int) -> bool:
    """Return whether a battery that does not charge from the grid or export can only be off.

    Without the mode ``NON_EXPORT`` it can not hold its energy while it charges from PV.
    """
    return not (
        settings.supports(battery, BatteryOperationMode.NON_EXPORT)
        or usable_discharge_levels(problem, settings, battery)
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


def pv_limit_possible(problem: PlanningProblem, settings: SearchSettings, battery: int) -> bool:
    """Return whether a plan may limit the PV charge power of a battery to fill the export limit."""
    unit = problem.batteries[battery]
    return (
        settings.pv_limitable_of(battery)
        and problem.grid.export_limit_w is not None
        and unit.max_charge_power_w > 0.0
        and unit.capacity_wh > 0.0
    )


def _export_limit_ceiling(
    problem: PlanningProblem,
    plan: Plan,
    battery: int,
    discharge_limit: float | np.ndarray,
    soc_wh: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Return per slot the PV charge ceiling that takes just the surplus that is curtailed.

    The surplus is the one left while the battery takes no PV: what the feed-in limit and the
    inverters cut off, after the other devices as planned. A battery that covers load beside the
    surplus uses inverter capacity, so more is cut off. 0 where nothing is curtailed, 1 where the
    battery cannot take more than the whole of it.

    Args:
        problem: The planning task.
        plan: The current plan of the other devices.
        battery: Index of the battery.
        discharge_limit: Discharge ceiling of the battery beside the PV charge ceiling.
        soc_wh: State of charge of the storages at the start of each slot; None for a battery
            that has energy in every slot (an empty one where it may not discharge), beside the
            others as planned.
    """
    idle = neutral_plan(plan, battery=battery)
    idle.battery_pv_charge[battery] = 0.0
    if soc_wh is None:
        # Left out of the whole plan, the battery would change the energy in the other ones.
        unit = problem.batteries[battery]
        soc_wh = simulate(problem, plan).soc_wh.copy()
        # Above its minimum a battery that shaves peaks would discharge even at a limit of zero.
        level_pct = unit.max_soc_pct if np.any(discharge_limit) else unit.min_soc_pct
        soc_wh[battery] = level_pct / 100.0 * unit.capacity_wh
    idle.battery_discharge_limit[battery] = discharge_limit
    result = simulate(problem, idle, slot_soc_wh=soc_wh)
    # The AC balance of the house, without the battery. What has no other use is curtailed.
    curtailed_wh = (
        problem.pv_wh
        + result.grid_import_wh
        + result.battery_discharge_ac_wh.sum(axis=0)
        - result.load_wh
        - result.battery_pv_charge_wh.sum(axis=0)
        - result.grid_export_wh
    )
    unit = problem.batteries[battery]
    rated_wh = unit.max_charge_power_w * problem.slot_duration_h * slot_scale(problem)
    # Less than a millionth of the rated power is rounding, not a surplus.
    return np.where(curtailed_wh > 1e-6 * rated_wh, np.minimum(curtailed_wh / rated_wh, 1.0), 0.0)


def replace_unsupported_hold(
    problem: PlanningProblem, plan: Plan, settings: SearchSettings, battery: int
) -> None:
    """Replace holds with PV charging in ``plan`` if the battery does not support NON_EXPORT.

    The battery idles without PV charging if it can, which keeps its energy; otherwise it may
    discharge for the house.
    """
    if settings.supports(battery, BatteryOperationMode.NON_EXPORT):
        return
    held = (
        (plan.battery_grid_charge[battery] <= 0.0)
        & (plan.battery_discharge_limit[battery] <= 0.0)
        & (plan.battery_export[battery] <= 0.0)
        & (plan.battery_pv_charge[battery] > 0.0)
    )
    if settings.pv_switchable_of(battery):
        plan.battery_pv_charge[battery, held] = 0.0
    elif levels := settings.discharge_levels_of(battery):
        plan.battery_discharge_limit[battery, held] = levels[-1]


def drop_cut_charge(
    problem: PlanningProblem, plan: Plan, settings: Optional[SearchSettings] = None
) -> Plan:
    """Return ``plan`` without grid charging that the import limit cuts to nothing.

    Such a slot is held (a battery that does not support NON_EXPORT keeps the grid charging). It
    is only changed if its simulation stays the same.
    """
    settings = settings or SearchSettings()
    cut = [
        index
        for index, unit in enumerate(problem.batteries)
        if unit.peak_shaving and settings.supports(index, BatteryOperationMode.NON_EXPORT)
    ]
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


def _same_slots(
    result: SimulationResult, reference: SimulationResult, tolerance_wh: float = 0.0
) -> np.ndarray:
    """Return the slots in which two simulations move the same energy in every device and the grid."""
    same = np.ones(len(result.grid_import_wh), dtype=bool)
    for name in (
        "grid_import_wh",
        "grid_export_wh",
        "charge_raw_wh",
        "charge_stored_wh",
        "discharge_raw_wh",
        "discharge_dc_wh",
        "battery_discharge_ac_wh",
        "battery_grid_charge_ac_wh",
    ):
        apart = np.abs(getattr(result, name) - getattr(reference, name)) > tolerance_wh
        same &= ~np.any(np.atleast_2d(apart), axis=0)
    return same


def _slots_to_last_curtailed(problem: PlanningProblem, plan: Plan, batteries: list[int]) -> int:
    """Return how many slots there are up to the last one in which PV is cut off, 0 without one.

    ``plan`` has the batteries waiting. Without later curtailment there is nothing to wait for.
    """
    curtailed = np.zeros(problem.slots, dtype=bool)
    for battery in batteries:
        discharge = 1.0 if problem.batteries[battery].max_discharge_power_w > 0.0 else 0.0
        for limit in {0.0, discharge}:
            curtailed |= _export_limit_ceiling(problem, plan, battery, limit) > 0.0
    return int(np.flatnonzero(curtailed)[-1]) + 1 if curtailed.any() else 0


def end_waiting(problem: PlanningProblem, plan: Plan, settings: SearchSettings) -> Plan:
    """Return ``plan`` without the PV charge ceilings after the last slot in which PV is cut off.

    The plan of the last run may wait for a peak that the new forecast does not have any more.
    """
    batteries = [
        battery
        for battery in range(len(problem.batteries))
        if pv_limit_possible(problem, settings, battery)
    ]
    if not batteries or not (plan.battery_pv_charge[batteries] < 1.0).any():
        return plan
    waiting = plan.copy()
    waiting.battery_pv_charge[batteries] = 0.0
    later = np.arange(problem.slots) >= _slots_to_last_curtailed(problem, waiting, batteries)
    ended = plan.copy()
    for battery in batteries:
        # No PV charging without discharging is the idle mode, and part of the export mode.
        limited = (plan.battery_pv_charge[battery] > 0.0) | (
            plan.battery_discharge_limit[battery] > 0.0
        )
        lifted = later & limited & (plan.battery_export[battery] == 0.0)
        lifted[: held_slots(problem, battery)] = False  # a held full charge keeps its own action
        ended.battery_pv_charge[battery, lifted] = 1.0
    return ended


def feed_in_first(problem: PlanningProblem, plan: Plan, settings: SearchSettings) -> Optional[Plan]:
    """Return ``plan`` with every battery waiting for the PV that is cut off, as a start plan.

    Several batteries can take the surplus of each other: one that waits alone gains nothing, and
    the search takes no move that gains nothing. From this plan each battery finds what it stores
    of the curtailed PV. None with fewer than two such batteries or where nothing is cut off.
    """
    waiting = plan.copy()
    batteries = [
        battery
        for battery in range(len(problem.batteries))
        if pv_limit_possible(problem, settings, battery)
    ]
    if len(batteries) < 2:
        return None
    for battery in batteries:
        # Without discharging, no PV charging is the idle mode, which needs a switchable battery.
        waits = (plan.battery_discharge_limit[battery] > 0.0) | settings.pv_switchable_of(battery)
        waits = waits & (problem.pv_wh > 0.0) & (plan.battery_grid_charge[battery] == 0.0)
        waits[: held_slots(problem, battery)] = False  # a held full charge keeps its own action
        waiting.battery_pv_charge[battery, waits] = 0.0
    later = _slots_to_last_curtailed(problem, waiting, batteries)
    if later == 0:
        return None
    waiting.battery_pv_charge[:, later:] = plan.battery_pv_charge[:, later:]
    return waiting


def resting_plan(problem: PlanningProblem, plan: Plan, settings: SearchSettings) -> Optional[Plan]:
    """Return ``plan`` with every battery off that can switch off its PV charging, as a start plan.

    In the empty plan every battery takes the PV surplus. The batteries are planned one at a time,
    so each of them sees the surplus the others take and none moves its charging to the slots with
    the lowest feed-in tariff. Next to batteries that are off, the first one plans freely. A
    battery that ``plan`` charges from the grid keeps its actions: that secures its full charge.
    A battery that holds its full charge is off after the hold.
    None with fewer than two such batteries: a single one sees the whole surplus anyway.
    """
    batteries = [
        battery
        for battery in range(len(problem.batteries))
        if settings.pv_switchable_of(battery) and held_slots(problem, battery) < problem.slots
    ]
    if len(batteries) < 2:
        return None
    resting = plan.copy()
    for battery in batteries:
        free = slice(held_slots(problem, battery), None)
        if not plan.battery_grid_charge[battery, free].any():
            resting.battery_discharge_limit[battery, free] = 0.0
            resting.battery_pv_charge[battery, free] = 0.0
    return resting


def _held_stretches(problem: PlanningProblem, plan: Plan, battery: int) -> list[tuple[int, int]]:
    """Return the stretches (first, last + 1) in which a battery is held, without a full charge."""
    held = (
        (plan.battery_discharge_limit[battery] == 0.0)
        & (plan.battery_grid_charge[battery] == 0.0)
        & (plan.battery_export[battery] == 0.0)
    )
    held[: held_slots(problem, battery)] = False
    edges = np.flatnonzero(np.diff(np.concatenate(([False], held, [False])).astype(int)))
    return [(int(first), int(last)) for first, last in edges.reshape(-1, 2)]


def release_free_holds(
    problem: PlanningProblem,
    objective: Objective,
    plan: Plan,
    settings: SearchSettings,
    deadline: Optional[float] = None,
) -> Plan:
    """Let the batteries charge from PV and cover the house where being held gains nothing.

    A battery that is held does not cover unplanned consumption and does not store unplanned PV.
    Each stretch of held slots is released as a whole if the objective does not rise, otherwise it
    only charges from its PV, otherwise its halves are tried. A release can make others free, so
    this goes on until nothing changes. What is held then may cover the house with its PV charge
    ceilings as they are, if the battery has such ceilings: a ceiling that feeds PV in stays. The
    mandatory hold of a full charge stays.

    After ``deadline`` (``time.perf_counter()``) the plan is returned as far as it is released.
    """
    best = plan
    highest = objective.evaluate(plan, simulate(problem, plan)).total_eur + ROUNDING_EUR
    lift = True  # with the PV charge ceilings lifted first, then with the ceilings as they are
    while True:
        released = False
        for battery in range(len(problem.batteries)):
            levels = usable_discharge_levels(problem, settings, battery)
            ceilings = [levels[-1]] if levels else []
            if lift and settings.supports(battery, BatteryOperationMode.NON_EXPORT):
                ceilings.append(0.0)
            if not lift and not pv_limit_possible(problem, settings, battery):
                continue
            stretches = _held_stretches(problem, best, battery)
            while stretches:
                first, last = stretches.pop()
                charging = best.battery_pv_charge[battery, first:last] == 1.0
                if not lift and charging.all():
                    continue  # there is no ceiling to keep
                for ceiling in ceilings:
                    if deadline is not None and time.perf_counter() > deadline:
                        return best
                    if ceiling == 0.0 and (charging | (problem.pv_wh[first:last] <= 0.0)).all():
                        continue  # it takes all PV already
                    trial = best.copy()
                    trial.battery_discharge_limit[battery, first:last] = ceiling
                    if lift:
                        trial.battery_pv_charge[battery, first:last] = 1.0
                    total = objective.evaluate(trial, simulate(problem, trial)).total_eur
                    if total <= highest:
                        best, released = trial, True
                        highest = min(highest, total + ROUNDING_EUR)
                        break
                else:
                    if last - first > 1:
                        middle = (first + last) // 2
                        stretches += [(first, middle), (middle, last)]
        if not released and not lift:
            break
        lift = released
    return best


def release_pv_limit(
    problem: PlanningProblem,
    objective: Objective,
    plan: Plan,
    settings: SearchSettings,
    deadline: Optional[float] = None,
) -> Plan:
    """Raise the PV charge ceilings that the plan does not need, so the battery fills early.

    Where more PV is cut off than the battery can store, it costs the same to store the first or
    the last of it. The forecast does not know which of it arrives, so the first counts: every
    ceiling takes at least what is curtailed, if the objective of the plan does not rise. A
    ceiling that does not bind then (a full battery, less surplus than the ceiling) is lifted if
    the simulation stays the same: a real battery that holds less, or sees more PV than the
    forecast, charges without it. A ceiling that feeds PV in stays.

    After ``deadline`` (``time.perf_counter()``) no further ceiling is tried on its own.
    """
    candidate = plan
    for battery in range(len(problem.batteries)):
        ceilings = plan.battery_pv_charge[battery]
        # With export PV charging off is part of the mode, without PV an idle battery may idle.
        limited = (
            (ceilings < 1.0)
            & (plan.battery_export[battery] == 0.0)
            & (
                (ceilings > 0.0)
                | (plan.battery_discharge_limit[battery] > 0.0)
                | (problem.pv_wh > 0.0)
            )
        )
        if not settings.supports(battery, BatteryOperationMode.NON_EXPORT):
            limited &= plan.battery_discharge_limit[battery] > 0.0  # an idle battery stays idle
        if not pv_limit_possible(problem, settings, battery) or not limited.any():
            continue
        reference = simulate(problem, candidate)
        trial = candidate.copy()
        needed = _export_limit_ceiling(
            problem, candidate, battery, plan.battery_discharge_limit[battery], reference.soc_wh
        )
        raised = limited & (needed > ceilings)
        trial.battery_pv_charge[battery, raised] = needed[raised]
        now_eur = objective.evaluate(candidate, reference).total_eur
        result = simulate(problem, trial)
        if objective.evaluate(trial, result).total_eur <= now_eur + ROUNDING_EUR:
            candidate, reference = trial, result
        else:
            # One ceiling has to stay: raise the others, the earliest first.
            for slot in np.flatnonzero(raised):
                if deadline is not None and time.perf_counter() >= deadline:
                    break
                trial = candidate.copy()
                trial.battery_pv_charge[battery, slot] = needed[slot]
                result = simulate(problem, trial)
                trial_eur = objective.evaluate(trial, result).total_eur
                if trial_eur <= now_eur + ROUNDING_EUR:
                    candidate, reference, now_eur = trial, result, trial_eur
        trial = candidate.copy()
        trial.battery_pv_charge[battery, limited] = 1.0
        result = simulate(problem, trial, slot_soc_wh=reference.soc_wh)
        # A battery at its upper limit has room for a rounding error.
        free = limited & _same_slots(result, reference, tolerance_wh=1e-6)
        if not free.any():
            continue
        released = candidate.copy()
        released.battery_pv_charge[battery, free] = 1.0
        # The slots were compared one by one: the rounding errors of one slot reach the next.
        now_eur = objective.evaluate(candidate, reference).total_eur
        result = simulate(problem, released)
        if objective.evaluate(released, result).total_eur <= now_eur + ROUNDING_EUR:
            candidate = released
            continue
        for slot in np.flatnonzero(free):
            if deadline is not None and time.perf_counter() >= deadline:
                break
            released = candidate.copy()
            released.battery_pv_charge[battery, slot] = 1.0
            result = simulate(problem, released)
            if objective.evaluate(released, result).total_eur <= now_eur + ROUNDING_EUR:
                candidate = released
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
    full charge keeps its action as well. A battery whose PV charge power can be limited keeps its
    PV ceiling (``release_pv_limit`` decides on it).
    """
    floors = np.asarray(problem.kernel_arrays()["storage_floor"])
    candidate = plan
    for battery, unit in enumerate(problem.batteries):
        levels = usable_discharge_levels(problem, settings, battery)
        if not levels:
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
        if not pv_limit_possible(problem, settings, battery):
            trial.battery_pv_charge[battery, held] = 1.0  # else a PV ceiling goes with discharging
        result = simulate(problem, trial, slot_soc_wh=reference.soc_wh)
        same = held & _same_slots(result, reference)
        if same.any():
            released = candidate.copy()
            released.battery_discharge_limit[battery] = np.where(
                same, levels[-1], candidate.battery_discharge_limit[battery]
            )
            released.battery_pv_charge[battery] = np.where(
                same, trial.battery_pv_charge[battery], candidate.battery_pv_charge[battery]
            )
            candidate = released
    return candidate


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
    discharge_levels = usable_discharge_levels(problem, settings, battery)
    export_levels = settings.export_levels_of(battery) if export_possible(problem, battery) else ()
    all_grid_levels = grid_levels
    if levels_count is not None:
        grid_levels = thin(grid_levels, levels_count)
        discharge_levels = thin(discharge_levels, levels_count)
        export_levels = thin(export_levels, levels_count)
    pv_switchable = settings.pv_switchable_of(battery)
    can_hold = settings.supports(battery, BatteryOperationMode.NON_EXPORT)

    # (grid, discharge, pv, export), plus the index of the discharge level for the mask.
    rows: list[tuple[float, float, float, float]] = []
    discharge_rank: list[int] = []  # -1 where the row is no discharge row
    export_row: list[bool] = []

    def add(row: tuple[float, float, float, float], rank: int = -1, export: bool = False) -> None:
        rows.append(row)
        discharge_rank.append(rank)
        export_row.append(export)

    top_discharge = discharge_levels[-1] if discharge_levels else 0.0
    # What is curtailed beside an empty battery and, where that is more, beside a discharging one.
    # Each comes with the discharge limit of its column.
    ceilings: list[tuple[float, np.ndarray]] = []
    if pv_limit_possible(problem, settings, battery):
        resting = _export_limit_ceiling(problem, plan, battery, 0.0)
        ceilings = [(0.0, resting)] if can_hold else []
        if top_discharge > 0.0:
            ceilings.append((top_discharge, resting))
            discharging = _export_limit_ceiling(problem, plan, battery, top_discharge)
            more = discharging > resting + 1e-9
            if more.any():
                ceilings.append((top_discharge, np.where(more, discharging, 0.0)))
    curtailed = (
        np.any([ceiling for _, ceiling in ceilings], axis=0)
        if ceilings
        else np.zeros(slots, dtype=bool)
    )
    limits_pv = bool(curtailed.any())  # without curtailment there is nothing to make room for
    # Without discharging, no PV charging at all is the idle mode: only for a switchable battery.
    feeds_all = limits_pv and (top_discharge > 0.0 or pv_switchable)
    if feeds_all:
        # First, so that it wins a tie: a battery that takes no PV anyway then does not stand in
        # the way of the plans of the others. ``release_pv_limit`` lifts such a ceiling at the end.
        add((0.0, top_discharge, 0.0, 0.0))
    if pv_switchable:
        add((0.0, 0.0, 0.0, 0.0))
    if can_hold:
        add((0.0, 0.0, 1.0, 0.0))
    for level in grid_levels:
        add((level, 0.0, 1.0, 0.0))
    for rank, level in enumerate(discharge_levels):
        add((0.0, level, 1.0, 0.0), rank)
    for level in export_levels:
        add((0.0, 1.0, 0.0, level), export=True)

    # One column follows for "fill the grid limit" and, if possible, those for "fill the export
    # limit".
    fill = len(rows)
    count = fill + 1 + len(ceilings) if limits_pv else fill + 1
    values = np.zeros((slots, count, N_COLUMNS))
    values[:, :fill, :] = np.asarray(rows)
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
    if discharge_levels and not can_hold:
        # The only action that stores PV surplus without grid charging: it has to stay a choice
        # where the battery is empty or the house needs nothing.
        valid[:, discharge_rank.index(len(discharge_levels) - 1)] = MANDATORY
    for index, is_export in enumerate(export_row):
        if is_export:
            valid[:, index] = problem.feed_in_tariff_per_wh > 0.0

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
    if limits_pv:
        for column, (discharge, ceiling) in enumerate(ceilings, start=fill + 1):
            values[:, column, COL_DISCHARGE] = discharge
            values[:, column, COL_PV] = ceiling
            valid[:, column] = (ceiling > 0.0) & (ceiling < 1.0)  # 1 is plain PV charging
    if feeds_all:
        # Feeding all PV in makes room for what is curtailed later. Without PV it changes nothing.
        last = int(np.flatnonzero(curtailed)[-1])
        valid[:, 0] = (problem.pv_wh > 0.0) & (np.arange(slots) <= last)
    hold = held_slots(problem, battery)
    if hold:
        # A held full charge leaves only its own action: one of the rows before the fill, never
        # the fill or a PV ceiling after it.
        wanted = np.asarray(held_action(problem, battery))
        same = np.all(np.abs(values[:hold, :fill, :] - wanted) <= 1e-12, axis=2)
        valid[:hold, :fill] = np.where(same, MANDATORY, 0)
        valid[:hold, fill:] = 0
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
