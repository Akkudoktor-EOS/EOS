"""Values the adapters hand over when they send: the active solution row and instructions."""

import math
from datetime import datetime
from typing import Any

import pandas as pd

from akkudoktoreos.adapter.adapterabc import instruction_payload
from akkudoktoreos.core.emplan import DDBCInstruction, EnergyManagementInstruction
from akkudoktoreos.core.ems import EnergyManagement, EnergyManagementStage

DISPATCH_STAGES = (
    EnergyManagementStage.CONTROL_DISPATCH,
    EnergyManagementStage.INSTRUCTION_DISPATCH,
)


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
        interval), or an empty dict if there is no solution, it is outdated, or only
        instructions are sent (between two runs).
    """
    if ems.stage() == EnergyManagementStage.INSTRUCTION_DISPATCH:
        return {}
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


def active_instructions(ems: EnergyManagement) -> list[EnergyManagementInstruction]:
    """Return the active instructions the adapters send at the current stage.

    Between two runs without those of home appliances (DDBC instructions). The plan ends the run
    of an appliance after its configured duration, but the appliance may take longer, and the
    person may have started it. Only the next run knows that.

    Args:
        ems: Energy management.
    """
    plan = ems.plan()
    if not plan:
        return []
    instructions = plan.get_active_instructions()
    if ems.stage() != EnergyManagementStage.INSTRUCTION_DISPATCH:
        return instructions
    return [i for i in instructions if not isinstance(i, DDBCInstruction)]


def active_instruction_states(ems: EnergyManagement) -> dict[str, tuple[str, dict[str, Any]]]:
    """Return the operation mode and its parameters of each active device instruction.

    Args:
        ems: Energy management.

    Returns:
        Resource (device) ID to the lower-case operation mode and the attributes
        ``operation_mode_factor`` and, if set, ``peak_shaving_threshold_w``.
    """
    states: dict[str, tuple[str, dict[str, Any]]] = {}
    for instruction in active_instructions(ems):
        payload = instruction_payload(instruction)
        if payload is None:
            continue
        mode, attributes = payload
        # Home Assistant states are lower case by convention.
        states[instruction.resource_id] = (mode.lower(), dict(attributes))
    return states
