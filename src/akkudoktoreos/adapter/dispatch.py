"""Values the adapters hand over at control dispatch: the active solution row and instructions."""

import math
from datetime import datetime
from typing import Any

import pandas as pd

from akkudoktoreos.adapter.adapterabc import instruction_payload
from akkudoktoreos.core.emplan import EnergyManagementPlan
from akkudoktoreos.core.ems import EnergyManagement
from akkudoktoreos.utils.datetimeutil import DateTime, compare_datetimes, to_datetime


def _before(first: DateTime, second: DateTime) -> bool:
    """Compare instants, retaining subsecond precision at a dispatch boundary."""
    comparison = compare_datetimes(first, second)
    if comparison.time_diff == 0:
        return first.microsecond < second.microsecond
    return comparison.lt


def plan_status(
    plan: EnergyManagementPlan | None, now: DateTime, resources: set[str]
) -> tuple[str, dict[str, Any]]:
    """Return a bounded plan and its selected active instructions as one snapshot.

    Args:
        plan: Plan to publish, if available.
        now: Time at which the snapshot was taken.
        resources: Resource IDs explicitly selected for publication.

    Returns:
        Plan status and attributes. Consumers must enforce a maximum snapshot age and
        the plan and instruction validity bounds, including when updates stop.
    """
    attributes: dict[str, Any] = {
        "last_dispatch_at": to_datetime(now, as_string=True, in_timezone="UTC"),
        "instructions": {},
        "selected_resources": sorted(resources),
        "next_instruction_at": None,
    }
    if plan is None:
        return "no_plan", attributes
    attributes.update(
        plan_id=plan.id,
        generated_at=to_datetime(plan.generated_at, as_string=True, in_timezone="UTC"),
        valid_from=(
            to_datetime(plan.valid_from, as_string=True, in_timezone="UTC")
            if plan.valid_from is not None
            else None
        ),
        valid_until=(
            to_datetime(plan.valid_until, as_string=True, in_timezone="UTC")
            if plan.valid_until is not None
            else None
        ),
    )
    if _before(now, plan.generated_at):
        return "invalid", attributes
    if not plan.instructions:
        return "empty", attributes
    if plan.valid_until is None:
        return "unbounded", attributes
    if not _before(now, plan.valid_until):
        return "expired", attributes
    upcoming = [
        item.execution_time
        for item in plan.instructions
        if item.resource_id in resources
        and _before(now, item.execution_time)
        and _before(item.execution_time, plan.valid_until)
        and instruction_payload(item) is not None
    ]
    if upcoming:
        attributes["next_instruction_at"] = to_datetime(
            min(upcoming, key=lambda date: date.timestamp()), as_string=True, in_timezone="UTC"
        )
    if plan.valid_from is not None and _before(now, plan.valid_from):
        return "pending", attributes
    for instruction in plan.get_active_instructions(now):
        if instruction.resource_id not in resources:
            continue
        payload = instruction_payload(instruction)
        if payload is None:
            continue
        mode, values = payload
        ends = [plan.valid_until]
        duration = instruction.duration()
        if duration is not None:
            ends.append(instruction.execution_time + duration)
        ends.extend(
            item.execution_time
            for item in plan.instructions
            if item.resource_id == instruction.resource_id and _before(now, item.execution_time)
        )
        end = ends[0]
        for candidate in ends[1:]:
            if _before(candidate, end):
                end = candidate
        attributes["instructions"][instruction.resource_id] = {
            "mode": mode.lower(),
            **values,
            "valid_from": to_datetime(
                instruction.execution_time, as_string=True, in_timezone="UTC"
            ),
            "valid_until": to_datetime(end, as_string=True, in_timezone="UTC"),
        }
    return "active", attributes


def clean_value(value: Any) -> Any:
    """Return a value of the solution as one that JSON can carry.

    Args:
        value: E.g. a numpy scalar, a time stamp or a string.

    Returns:
        The Python value of a numpy scalar, None for NaN, NaT and infinite values, the ISO 8601
        text of a time stamp, and any other value unchanged.
    """
    if hasattr(value, "item"):
        value = value.item()
    if value is pd.NaT or (isinstance(value, float) and not math.isfinite(value)):
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def active_solution_values(ems: EnergyManagement) -> dict[str, Any]:
    """Return the values of the optimization solution for the current interval.

    Args:
        ems: Energy management.

    Returns:
        Solution key to value (see ``clean_value``; None if the solution has no value for the
        interval), or an empty dict if there is no solution or it is outdated.
    """
    optimization_solution = ems.optimization_solution()
    if not optimization_solution:
        return {}
    df = optimization_solution.solution.to_dataframe()
    if not isinstance(df.index, pd.DatetimeIndex):
        return {}
    now = pd.Timestamp.now(tz=df.index.tz)
    rows = df.loc[:now]
    end = optimization_solution.valid_until
    if rows.empty or (end is not None and now.timestamp() >= end.timestamp()):
        return {}
    return {str(key): clean_value(value) for key, value in rows.iloc[-1].items()}


def active_instruction_states(
    ems: EnergyManagement, now: DateTime | None = None
) -> dict[str, tuple[str, dict[str, Any]]]:
    """Return the operation mode and its parameters of each active device instruction.

    Args:
        ems: Energy management.
        now: Dispatch time, or the current time if omitted.

    Returns:
        Resource (device) ID to the lower-case operation mode and the attributes
        ``operation_mode_factor`` and, if set, ``peak_shaving_threshold_w``.
    """
    plan = ems.plan()
    if not plan:
        return {}
    states: dict[str, tuple[str, dict[str, Any]]] = {}
    for instruction in plan.get_active_instructions(now):
        payload = instruction_payload(instruction)
        if payload is None:
            continue
        mode, attributes = payload
        # Home Assistant states are lower case by convention.
        states[instruction.resource_id] = (mode.lower(), dict(attributes))
    return states
