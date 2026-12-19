"""One planning run: search from the last plan or from scratch, then all representations.

``run_planning`` is the CPU bound part of an energy management run. It is synchronous and
meant for an executor. A previous plan (``WarmStart``) is moved by the elapsed slots and
improved; devices an event concerns (``changed_devices``) are planned first. The last run also
carries the soft reserve a battery has used (``carry_planning_floors``). A plan that
violates the allowed control values, or a control no operation mode carries, is an error with
the cause, never replaced by another plan; the exception is the heat plan of a thermal device,
which never cancels a run (see ``_hold_valid_heat``).
"""

import math
from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Optional, Sequence

import numpy as np
from loguru import logger

from akkudoktoreos.devices.models.thermal import clip_heat_plan
from akkudoktoreos.optimization.kernel.problem import Plan
from akkudoktoreos.optimization.kernel.simulate import SimulationResult, simulate
from akkudoktoreos.optimization.objective import Objective
from akkudoktoreos.optimization.request.devices import (
    APPLIANCE_COUNT_INVALID,
    APPLIANCE_NOT_PLANNED,
)
from akkudoktoreos.optimization.request.task import PlanningTask
from akkudoktoreos.optimization.request.thermal import (
    THERMAL_HEAT_PLAN_FAILED,
    THERMAL_NOT_PLANNED,
    THERMAL_PROTECTION_VIOLATED,
)
from akkudoktoreos.optimization.reserve import (
    OccurrenceKey,
    ReserveMemory,
    boundary_at,
    carry_running_floor,
)
from akkudoktoreos.optimization.search import (
    DeviceRef,
    DeviceSearch,
    SearchResult,
    check_plan,
    shift_plan,
)
from akkudoktoreos.optimization.search.actions import reserve_discharge_allowed
from akkudoktoreos.optimization.solution import (
    PlanningOutcome,
    build_outcome,
    check_output_names,
    terminal_value_of,
)
from akkudoktoreos.optimization.solutionmodel import PlanningWarning
from akkudoktoreos.utils.datetimeutil import DateTime


@dataclass(frozen=True, eq=False)
class WarmStart:
    """The plan of the last run, kept to start the next one from.

    Attributes:
        plan: The plan.
        start: Start of its slot 0.
        interval_seconds: Slot duration [s].
        signature: Devices and number of slots the plan belongs to.
        reserve: What the plan expected for the soft reserve, per battery id with one.
    """

    plan: Plan
    start: DateTime
    interval_seconds: int
    signature: tuple[Any, ...]
    reserve: Mapping[str, ReserveMemory] = field(default_factory=dict)


def signature_of(task: PlanningTask) -> tuple[Any, ...]:
    """Return what a plan must match to be reused: devices, slots and slot duration."""
    return (
        task.battery_ids,
        task.vehicle_ids,
        task.appliance_ids,
        tuple(info.source_id for info in task.thermal),
        task.problem.slots,
        task.grid.interval_seconds,
    )


def warm_start_of(
    task: PlanningTask, plan: Plan, discharge_allowed: Optional[dict[int, np.ndarray]] = None
) -> WarmStart:
    """Return the warm start the next run can use, with the soft reserve it expects."""
    return WarmStart(
        plan,
        task.grid.start,
        task.grid.interval_seconds,
        signature_of(task),
        reserve_memory_of(task, plan, discharge_allowed),
    )


def reserve_memory_of(
    task: PlanningTask, plan: Plan, discharge_allowed: Optional[dict[int, np.ndarray]] = None
) -> dict[str, ReserveMemory]:
    """Return the planned state of charge and the running floor of every soft reserve."""
    floors = task.objective.planning_floors
    if not any(floor is not None for floor in floors):
        return {}
    problem = task.problem
    result = simulate(problem, plan)
    if discharge_allowed is None:
        discharge_allowed = reserve_discharge_allowed(
            problem, Objective(problem, task.objective), plan, task.search
        )
    # A permission applies to the whole forecast load. Simulate all released
    # slots together so later observations include earlier discharges too.
    released = None
    for index, flags in discharge_allowed.items():
        if floors[index] is None:
            continue
        held = flags & (plan.battery_discharge_limit[index] == 0.0)
        if not held.any():
            continue
        if released is None:
            released = plan.copy()
        released.battery_discharge_limit[index, held] = task.search.discharge_levels_of(index)[-1]
        released.battery_pv_charge[index, held] = 1.0
    allowed = simulate(problem, released) if released is not None else None
    times = _boundary_times(task)
    memory: dict[str, ReserveMemory] = {}
    for index, floor in enumerate(floors):
        if floor is None or index >= len(task.battery_ids):
            continue
        capacity = problem.batteries[index].capacity_wh
        if capacity <= 0.0:
            continue
        # A higher-priority window can temporarily interrupt a longer one.
        kept = dict(floor.interrupted)
        running = floor.running_period
        if running >= 0:
            kept[floor.keys[running]] = floor.period_floor(running)
        memory[task.battery_ids[index]] = ReserveMemory(
            times,
            _soc_boundaries(result, index, capacity),
            kept,
            _soc_boundaries(allowed, index, capacity) if allowed is not None else (),
            interrupted=frozenset(floor.interrupted),
            pending_percent=floor.pending_percent if running >= 0 else 0.0,
            unclipped_percent=floor.unclipped_percent if running >= 0 else None,
            lowered_until={key: until for key, until in floor.lowered_until.items() if key in kept},
        )
    return memory


def _boundary_times(task: PlanningTask) -> tuple[float, ...]:
    """Return the moment of every slot boundary of a task [s since the epoch].

    The first one is the observation the run starts from, the others the end of every slot.
    """
    grid = task.grid
    return (
        grid.observation.timestamp(),
        *(
            grid.start.timestamp() + slot * grid.interval_seconds
            for slot in range(1, task.problem.slots + 1)
        ),
    )


def _soc_boundaries(result: SimulationResult, index: int, capacity_wh: float) -> tuple[float, ...]:
    return (
        *result.soc_pct[index].tolist(),
        float(result.final_soc_wh[index]) / capacity_wh * 100.0,
    )


def carry_planning_floors(task: PlanningTask, previous: Optional[WarmStart]) -> PlanningTask:
    """Lower the soft reserve of the running window occurrence by the reserve already used.

    The reserve is used by the consumption the last plan did not expect: the floor of the
    running occurrence drops by the difference between the state of charge the last plan
    expected for now and the measured one (``carry_floor``). The deviations of the occurrence
    add up from run to run (``PlanningFloor.pending_percent``) and count once their sum exceeds
    the tolerance. Refills the last plan placed inside the window keep the floor. A new
    occurrence starts at the configured floor.

    The floor is lowered only until the end of the next refill period that can refill what is
    missing; from there on the configured floor applies again (``carry_running_floor``). An
    occurrence interrupted by a higher-priority window keeps the end of its lowering.
    """
    floors = task.objective.planning_floors
    if not any(
        floor is not None and (floor.running_period >= 0 or floor.interrupted) for floor in floors
    ):
        return task
    memories = {} if previous is None else previous.reserve
    times = _boundary_times(task)
    moment = times[0]
    carried_floors = []
    changed = False
    for index, floor in enumerate(floors):
        if floor is None or index >= len(task.battery_ids):
            carried_floors.append(floor)
            continue
        running = floor.running_period
        unit = task.problem.batteries[index]
        memory = memories.get(task.battery_ids[index])
        if memory is not None and floor.interrupted:
            interrupted: dict[OccurrenceKey, float] = {}
            lowered_until = dict(floor.lowered_until)
            for key, target in floor.interrupted.items():
                interrupted[key] = target
                if memory.lowering_over(key, moment):
                    continue
                interrupted[key] = min(
                    target, max(unit.min_soc_pct, memory.floors.get(key, target))
                )
                if interrupted[key] < target and key in memory.lowered_until:
                    lowered_until[key] = memory.lowered_until[key]
            if interrupted != floor.interrupted:
                floor = replace(floor, interrupted=interrupted, lowered_until=lowered_until)
                for period, key in enumerate(floor.keys):
                    if key in interrupted:
                        end = (
                            boundary_at(times, lowered_until[key]) if key in lowered_until else None
                        )
                        floor = floor.with_period_floor(period, interrupted[key], end)
                changed = True
        # A previous horizon ending before the first window slot has no
        # reserve memory. Its start still tells us this occurrence is new.
        if running < 0 or (
            previous is not None and previous.start.timestamp() < floor.keys[running][1].timestamp()
        ):
            carried_floors.append(floor)
            continue
        full = floor.period_floor(running)
        carried = carry_running_floor(floor, memory, times, unit.initial_soc_pct, unit.min_soc_pct)
        if carried is not floor:
            changed = True
            left = carried.period_floor(running)
            if left < full - 1e-9:
                lowered = sum(
                    percent < full - 1e-9
                    for period, percent in zip(carried.periods, carried.percents)
                    if period == running
                )
                logger.info(
                    "Soft reserve of {}: {:.1f}% of {:.1f}% left in the running window, at {} of "
                    "its {} slot boundaries.",
                    task.battery_ids[index],
                    left,
                    full,
                    lowered,
                    len(carried.boundaries_of(running)),
                )
        carried_floors.append(carried)
    if not changed:
        return task
    return replace(task, objective=replace(task.objective, planning_floors=tuple(carried_floors)))


def devices_of(task: PlanningTask, ids: Sequence[str]) -> list[DeviceRef]:
    """Return the search references of device ids.

    The id of a heat source or an appliance this task left out (warnings
    ``thermal_not_planned``, ``appliance_not_planned`` and ``appliance_count_invalid``) is
    dropped.

    Raises:
        ValueError: For an id that is no planned device.
    """
    known: dict[str, DeviceRef] = {}
    for kind, names in (
        ("battery", task.battery_ids),
        ("vehicle", task.vehicle_ids),
        ("appliance", task.appliance_ids),
        ("thermal", tuple(info.source_id for info in task.thermal)),
    ):
        for index, name in enumerate(names):
            known[name] = DeviceRef(kind, index)
    left_out = {
        name
        for warning in task.warnings
        if warning.code in (THERMAL_NOT_PLANNED, APPLIANCE_NOT_PLANNED, APPLIANCE_COUNT_INVALID)
        for name in warning.devices
    }
    ids = [name for name in ids if name in known or name not in left_out]
    unknown = [name for name in ids if name not in known]
    if unknown:
        raise ValueError(
            f"Unknown devices in changed_devices: {sorted(unknown)}; planned devices are "
            f"{sorted(known)}."
        )
    return [known[name] for name in dict.fromkeys(ids)]


def shifted_start(task: PlanningTask, previous: Optional[WarmStart]) -> Optional[Plan]:
    """Return the previous plan moved to the slot grid of the task, None when it cannot be used."""
    if previous is None:
        return None
    if previous.signature != signature_of(task):
        logger.info("Warm start ignored: the devices, horizon or slot duration changed.")
        return None
    elapsed = (task.grid.start - previous.start).total_seconds()
    if elapsed < 0:
        logger.warning("Warm start ignored: it starts after this run ({}).", previous.start)
        return None
    shift = int(elapsed // task.grid.interval_seconds)
    if shift >= task.problem.slots:
        logger.info("Warm start ignored: all {} slots have elapsed.", task.problem.slots)
        return None
    return shift_plan(task.problem, previous.plan, shift, task.space, task.search)


def run_planning(
    task: PlanningTask,
    previous: Optional[WarmStart] = None,
    changed_devices: Sequence[str] = (),
    plan_ttl_seconds: int = 1800,
) -> PlanningOutcome:
    """Plan a task.

    A heat plan the solver could not compute leaves the heat plan as it was (the plan held) and
    the solution carries a ``thermal_heat_plan_failed`` warning; the other devices are planned.

    Args:
        task: The planning task.
        previous: The plan of the last run, moved by the elapsed slots as start plan.
        changed_devices: Ids of devices an event concerns; they are planned first.
        plan_ttl_seconds: Lease of the thermal plans [s].

    Raises:
        ValueError: For an unknown device id, device ids whose results would overwrite each
            other, an electrical plan that violates the allowed control values, an objective
            that is not finite, or a control no operation mode carries.
    """
    check_output_names(task)
    affected = devices_of(task, changed_devices)
    return _plan(task, previous, affected, plan_ttl_seconds)


def _hold_valid_heat(
    task: PlanningTask,
    objective: Objective,
    search: DeviceSearch,
    found: SearchResult,
    start: Optional[Plan],
) -> tuple[SearchResult, dict[str, int]]:
    """Replace the heat plan of every thermal device that violates the allowed values.

    The preparation of a heat plan never cancels a run. For a device with a violation the heat
    plan is replaced by the first valid one of: the heat plan held from the last run (``start``,
    already moved and repaired), the repaired heat plan of the search (``clip_heat_plan``), no
    heat. The result carries the objective of the replaced plan.

    Returns:
        The result with the replaced plan (violations of other devices stay) and the number
        of violations for each replaced heat source, keyed by source ID.
    """
    problem = task.problem
    plan = found.plan.copy()
    held: dict[str, int] = {}
    violations: dict[int, list[str]] = {}
    for violation in found.violations:
        if violation.device == "thermal":
            violations.setdefault(violation.index, []).append(violation.reason)
    for device, reasons in sorted(violations.items()):
        unit = problem.thermal[device]
        candidates = [] if start is None else [start.thermal_heat_w[device]]
        candidates.append(clip_heat_plan(unit, found.plan.thermal_heat_w[device]))
        candidates.append(np.zeros(problem.slots))
        for heat in candidates:
            plan.thermal_heat_w[device] = heat
            if not any(
                v.device == "thermal" and v.index == device
                for v in check_plan(problem, plan, search.space, search.settings)
            ):
                break
        held[task.thermal[device].source_id] = len(reasons)
        logger.warning(
            "The heat plan of {} violates the allowed values ({}); it is replaced by a valid one.",
            unit.name,
            reasons[0],
        )
    result = simulate(problem, plan)
    return (
        replace(
            found,
            plan=plan,
            objective=objective.evaluate(plan, result),
            violations=check_plan(problem, plan, search.space, search.settings),
        ),
        held,
    )


def _protection_warnings(task: PlanningTask, result: SimulationResult) -> list[PlanningWarning]:
    """Return a warning for every zone whose planned room falls below its protection minimum.

    A heating block is hard and the protection minimum only a price, so a long block at frost
    can leave the room below it. The plan keeps the block and names the first slot at whose
    start the room is below the minimum (``thermal.comfort_hours`` measures the same way).
    """
    warnings: list[PlanningWarning] = []
    for device, info in enumerate(task.thermal if result.thermal else ()):
        rooms = np.asarray(result.thermal.temperature_c[device])[1:, 0]  # type: ignore[union-attr]
        band = np.minimum(np.arange(1, rooms.size + 1), task.problem.slots - 1)
        limit = info.params.protection_min_c[band]  # type: ignore[index]
        below = np.flatnonzero(rooms < limit)
        if below.size:
            first = int(below[0]) + 1
            warnings.append(
                PlanningWarning(
                    code=THERMAL_PROTECTION_VIOLATED,
                    message=(
                        f"The room of zone {info.zone_id} falls below its protection minimum "
                        f"{limit[below[0]]:.1f} C from slot {first} "
                        f"({task.grid.slot_start(first).isoformat()}) on, lowest "
                        f"{rooms.min():.1f} C; heating blocks stay in force."
                    ),
                    devices=[info.source_id],
                )
            )
    return warnings


def _plan(
    task: PlanningTask,
    previous: Optional[WarmStart],
    affected: Sequence[DeviceRef],
    plan_ttl_seconds: int,
) -> PlanningOutcome:
    """Search one task and build its representations (see ``run_planning``)."""
    task = carry_planning_floors(task, previous)
    problem = task.problem
    objective = Objective(problem, task.objective)
    search = DeviceSearch(problem, objective, task.space, task.search)
    start = shifted_start(task, previous)
    found = search.solve(start, affected=affected)
    held: dict[str, int] = {}
    if any(violation.device == "thermal" for violation in found.violations):
        found, held = _hold_valid_heat(task, objective, search, found, start)
    if found.violations:
        first = found.violations[0]
        raise ValueError(
            f"The plan violates the allowed values ({len(found.violations)} times), first: "
            f"{first.device} {first.index}, slot {first.slot}: {first.reason}."
        )
    if not math.isfinite(found.objective.total_eur):
        raise ValueError(
            "The objective of the plan is not finite. Check for very large prices, penalties and "
            "values of vehicle energy (soc_value_steps)."
        )
    result = simulate(problem, found.plan)
    stats = found.stats
    statistics: dict[str, Any] = {
        "passes": stats.passes,
        "starts": stats.starts,
        "winner": stats.winner,
        "stop": stats.stop,
        "accepted": dict(stats.accepted),
        "rejected": dict(stats.rejected),
        "unchanged": dict(stats.unchanged),
        "pruned": dict(stats.pruned),
        "excess_eur": {kind: round(value, 6) for kind, value in stats.excess_eur.items()},
        "excess_max_eur": {kind: round(value, 6) for kind, value in stats.excess_max_eur.items()},
        "full_simulations": stats.full_simulations,
        "partial_simulations": stats.partial_simulations,
        "clipped_slots": stats.clipped_slots,
        "seconds": round(stats.seconds.get("total", 0.0), 3),
    }
    failed = stats.unchanged.get("thermal_failed", 0)
    task = replace(task, warnings=task.warnings + tuple(_protection_warnings(task, result)))
    if held:
        task = replace(
            task,
            warnings=task.warnings
            + (
                PlanningWarning(
                    code=THERMAL_HEAT_PLAN_FAILED,
                    message=(
                        "The heat plan violated the allowed values and was replaced by the last "
                        "valid heat plan (or no heat): "
                        + ", ".join(
                            f"{source}: {count} violations" for source, count in held.items()
                        )
                        + "."
                    ),
                    devices=list(held),
                ),
            ),
        )
    if failed:
        task = replace(
            task,
            warnings=task.warnings
            + (
                PlanningWarning(
                    code=THERMAL_HEAT_PLAN_FAILED,
                    message=(
                        f"The heat plan could not be computed {failed} times during the search "
                        "(solver failure, see the log); the heat plan of the other results was kept."
                    ),
                    devices=[
                        task.thermal[index].source_id for index in sorted(stats.failed_heat_sources)
                    ],
                ),
            ),
        )
    return build_outcome(
        task,
        found.plan,
        result,
        found.objective,
        found.start_objective,
        statistics,
        warm_started=start is not None,
        plan_ttl_seconds=plan_ttl_seconds,
        discharge_allowed=reserve_discharge_allowed(problem, objective, found.plan, task.search),
        terminal_value=terminal_value_of(
            task,
            found.objective,
            objective.terminal_energy_wh(result.final_soc_wh),
            objective.curve,
        ),
    )
