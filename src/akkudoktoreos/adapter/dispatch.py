"""Values the adapters hand over at control dispatch: the active solution row and instructions."""

from typing import Any

import pandas as pd

from akkudoktoreos.core.emplan import DDBCInstruction, FRBCInstruction
from akkudoktoreos.core.ems import EnergyManagement


def active_solution_values(ems: EnergyManagement) -> dict[str, Any]:
    """Return the values of the optimization solution for the current interval.

    Args:
        ems: Energy management.

    Returns:
        Solution key to value, or an empty dict if there is no solution or it is outdated.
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
    return {str(key): value for key, value in rows.iloc[-1].items()}


def active_instruction_states(ems: EnergyManagement) -> dict[str, tuple[str, dict[str, Any]]]:
    """Return the operation mode and its parameters of each active device instruction.

    Args:
        ems: Energy management.

    Returns:
        Resource (device) ID to the lower-case operation mode and the attributes
        ``operation_mode_factor`` and, if set, ``peak_shaving_threshold_w``.
    """
    plan = ems.plan()
    if not plan:
        return {}
    states: dict[str, tuple[str, dict[str, Any]]] = {}
    for instruction in plan.get_active_instructions():
        if not isinstance(instruction, (DDBCInstruction, FRBCInstruction)):
            continue
        attributes: dict[str, Any] = {"operation_mode_factor": instruction.operation_mode_factor}
        if (
            isinstance(instruction, FRBCInstruction)
            and instruction.peak_shaving_threshold_w is not None
        ):
            attributes["peak_shaving_threshold_w"] = instruction.peak_shaving_threshold_w
        states[instruction.resource_id] = (instruction.operation_mode_id.lower(), attributes)
    return states
