"""Solution of the device by device optimizer in the types EOS, endpoints and adapters use.

From a ``PlanningTask``, the best ``Plan`` and its simulation this module builds the
``OptimizationSolution`` (time series per slot), the ``EnergyManagementPlan`` (instructions) and
one ``ThermalPlan`` per heat source. A plan can be read back from the series and from the
instructions without loss (``plan_from_frames``, ``plan_from_instructions``). The exception is a
battery with a reserve whose executor applies the import threshold: its instructions hold it where
the reserve limits its discharge (``battery_instruction_modes``), while the series keep the plan.

Controls and operation modes
----------------------------
The plan decides per battery and slot a grid charge level ``g``, a discharge ceiling ``d``, PV
charging ``p`` (0 or 1) and an export level ``e``; the existing operation modes carry them as:

====================  ======================  ======================  ==========
mode                  grid, discharge, PV     export                  factor
====================  ======================  ======================  ==========
IDLE                  ``g=0, d=0, p=0``       ``e=0``                 1.0
NON_EXPORT            ``g=0, d=0, p=1``       ``e=0``                 1.0
SELF_CONSUMPTION      ``g=0, d>0, p=1``       ``e=0``                 ``d``
FORCED_CHARGE         ``g>0, d=0, p=1``       ``e=0``                 ``g``
GRID_SUPPORT_EXPORT   ``g=0, d=1, p=0``       ``e>0``                 ``e``
====================  ======================  ======================  ==========

SELF_CONSUMPTION is the discharge ceiling as factor of the rated discharge power (the battery
covers at most this share of the maximum load power, never more than the load). A vehicle
charges with GRID_SUPPORT_IMPORT and the charge level as factor (level 0: IDLE); an appliance
is RUN while a cycle or a run in progress occupies the slot, else OFF.

GRID_SUPPORT_EXPORT means PV charging off: the PV surplus and the battery feed in side by side
(the former implementation refuses export together with charging as well). Not expressible:
discharging without export with PV charging switched off (``p=0`` with ``d>0``, ``e=0``; the
former implementation maps it to SELF_CONSUMPTION, so the output could not tell it apart) and
export with a discharge ceiling below 1. The search never chooses them (its action
sets and its check, ``optimization.search``); if such a plan reaches this module anyway, a
``ValueError`` names the slot as a safeguard; no mode is guessed.

A battery whose adapter applies a PV charge limit (``adapter_supports_pv_charge_limit``) carries
``p`` as a power next to the mode: ``pv_charge_limit_w`` of its instructions and the column
``<id>_pv_charge_limit_w``. SELF_CONSUMPTION then carries every ``p``, NON_EXPORT every ``p`` above 0.
"""

from dataclasses import dataclass, replace
from typing import Any, Optional

import numpy as np
import pandas as pd

from akkudoktoreos.core.emplan import (
    DDBCInstruction,
    EnergyManagementPlan,
    FRBCInstruction,
    PlanningRejection,
)
from akkudoktoreos.core.pydantic import PydanticDateTimeDataFrame
from akkudoktoreos.devices.appliancescheduling import START_GRACE_SECONDS
from akkudoktoreos.devices.devicesabc import (
    ApplianceOperationMode,
    BatteryOperationMode,
)
from akkudoktoreos.optimization.kernel.problem import (
    BatteryControls,
    Plan,
    PlanningProblem,
)
from akkudoktoreos.optimization.kernel.simulate import SimulationResult, simulate
from akkudoktoreos.optimization.objective import ObjectiveBreakdown
from akkudoktoreos.optimization.optimization import OptimizationSolution
from akkudoktoreos.optimization.request.task import PlanningTask
from akkudoktoreos.optimization.reserve import (
    reserve_import_threshold_w,
)
from akkudoktoreos.optimization.search.actions import slot_scale
from akkudoktoreos.optimization.solutionmodel import (
    Ohmrakel42Solution,
    PlanningWarning,
    StorageControlLimits,
    TailDiagnostics,
    TailPlanSlot,
    TerminalValueCurveReport,
    TerminalValueReport,
)
from akkudoktoreos.optimization.tailvalue import TailTrace, tail_diagnostics, tail_plan
from akkudoktoreos.optimization.terminalvalue import ValueCurve
from akkudoktoreos.thermal.thermalmodels import TemperatureInterval, ThermalPlan
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime, to_duration

LEVEL_TOLERANCE = 1e-9

# Columns of the solution and the prediction frame that belong to no device.
HOUSE_COLUMNS = (
    "load_energy_wh",
    "grid_feedin_energy_wh",
    "grid_consumption_energy_wh",
    "costs_amt",
    "revenue_amt",
    "losses_energy_wh",
    "genetic_ac_charge_factor",
    "genetic_dc_charge_factor",
    "genetic_discharge_allowed_factor",
    "genetic_battery_grid_export_allowed_factor",
    "genetic_ev_charge_factor",
)
FORECAST_COLUMNS = (
    "pvforecast_ac_energy_wh",
    "loadforecast_energy_wh",
    "elec_price_amt_kwh",
    "feed_in_tariff_amt_kwh",
    "weather_air_temp_celcius",
)
# Columns of the prediction frame per heat source.
HEAT_SOURCE_COLUMNS = (
    "planned_heat_w",
    "presence_probability",
    "presence_comfort_weight",
    "planned_electric_w",
    "room_temperature_c",
)

# Code of the warning for a vehicle whose charge target the plan does not reach.
VEHICLE_TARGET_UNREACHABLE = "vehicle_target_unreachable"
# Shortfall of a vehicle target below which it counts as reached [percentage points].
VEHICLE_TARGET_TOLERANCE_PCT = 0.1
PLAN_SOURCE = "EOS OHMRAKEL42 optimizer"


# ---------------------------------------------------------------------------------------
# The mapping of controls to operation modes


def battery_operation(
    grid_charge: float,
    discharge_limit: float,
    pv_charge: float,
    export: float,
    *,
    carries_pv_limit: bool = False,
) -> tuple[BatteryOperationMode, float]:
    """Return the operation mode and factor of the controls of one battery and slot.

    Args:
        grid_charge: Grid charge level.
        discharge_limit: Discharge ceiling.
        pv_charge: PV charge ceiling.
        export: Grid export level.
        carries_pv_limit: The instructions of the battery carry the PV charge ceiling as a power.

    Raises:
        ValueError: For a combination the operation modes cannot carry (see the module
            documentation) or an illegal one (grid charging with discharging or export).
    """
    g, d, p, e = grid_charge, discharge_limit, pv_charge, export
    pv_on = p > LEVEL_TOLERANCE
    pv_full = p > 1.0 - LEVEL_TOLERANCE
    if g > 0.0:
        if d > 0.0 or e > 0.0 or not pv_full:
            raise ValueError(
                f"Grid charging together with discharging, export or limited PV charging is illegal "
                f"(g={g}, d={d}, p={p}, e={e})."
            )
        return BatteryOperationMode.FORCED_CHARGE, g
    if e > 0.0:
        if pv_on or abs(d - 1.0) > LEVEL_TOLERANCE:
            raise ValueError(
                "No operation mode carries export with PV charging on or with a "
                f"discharge ceiling below 1 (d={d}, p={p}, e={e})."
            )
        return BatteryOperationMode.GRID_SUPPORT_EXPORT, e
    if pv_on and not pv_full and not carries_pv_limit:
        raise ValueError(
            f"No operation mode carries a PV charge limit (p={p}); set "
            "adapter_supports_pv_charge_limit of the battery."
        )
    if d > 0.0:
        if not pv_on and not carries_pv_limit:
            raise ValueError(
                "No operation mode carries discharging with PV charging switched off "
                f"(d={d}); disable pv_charge_switchable of the battery."
            )
        return BatteryOperationMode.SELF_CONSUMPTION, d
    if pv_on:
        return BatteryOperationMode.NON_EXPORT, 1.0
    return BatteryOperationMode.IDLE, 1.0


def battery_controls(mode: str, factor: float) -> BatteryControls:
    """Return the control values (grid charge, discharge ceiling, PV charge, export) of a mode.

    The inverse of ``battery_operation``.

    Raises:
        ValueError: For a mode the optimizer does not use.
    """
    if mode == BatteryOperationMode.IDLE:
        return BatteryControls(0.0, 0.0, 0.0, 0.0)
    if mode == BatteryOperationMode.NON_EXPORT:
        return BatteryControls(0.0, 0.0, 1.0, 0.0)
    if mode == BatteryOperationMode.SELF_CONSUMPTION:
        return BatteryControls(0.0, float(factor), 1.0, 0.0)
    if mode == BatteryOperationMode.FORCED_CHARGE:
        return BatteryControls(float(factor), 0.0, 1.0, 0.0)
    if mode == BatteryOperationMode.GRID_SUPPORT_EXPORT:
        return BatteryControls(0.0, 1.0, 0.0, float(factor))
    raise ValueError(f"The operation mode {mode!r} is not used for batteries of this optimizer.")


def vehicle_operation(level: float) -> tuple[BatteryOperationMode, float]:
    """Return the operation mode and factor of the charge level of a vehicle."""
    if level > 0.0:
        return BatteryOperationMode.GRID_SUPPORT_IMPORT, level
    return BatteryOperationMode.IDLE, 1.0


def vehicle_level(mode: str, factor: float) -> float:
    """Return the charge level of a vehicle's operation mode (the inverse)."""
    if mode == BatteryOperationMode.GRID_SUPPORT_IMPORT:
        return float(factor)
    if mode == BatteryOperationMode.IDLE:
        return 0.0
    raise ValueError(f"The operation mode {mode!r} is not used for vehicles of this optimizer.")


def appliance_running(task: PlanningTask, plan: Plan, index: int) -> np.ndarray:
    """Return per slot whether an appliance runs: a cycle of the plan or a run in progress."""
    slots = task.problem.slots
    length = len(task.problem.appliances[index].run_energy_wh)
    running = np.zeros(slots, dtype=bool)
    running[: task.appliance_pinned_end_slots[index]] = True
    for start in plan.appliance_starts[index]:
        if start >= 0:
            running[int(start) : int(start) + length] = True
    return running


def _period_in_progress(task: PlanningTask, index: int) -> Optional[tuple[DateTime, DateTime]]:
    """Return the rest of the run in progress of an appliance, from the start of slot 0 on.

    It lasts to its expected end; past it, through slot 0, as the device still reports it.
    """
    model = task.appliance_inputs[index].model
    end = model.pinned_end_datetime
    if end is None:
        return None
    if end.timestamp() <= task.grid.observation.timestamp():
        end = task.grid.slot_start(model.pinned_end_slot)
    return task.grid.start, end


def appliance_periods(
    task: PlanningTask, plan: Plan, index: int
) -> list[tuple[DateTime, DateTime]]:
    """Return the actual start and end of the times an appliance runs, in order.

    A cycle in slot 0 starts at the time of the planning and not with the slot, so its end lies
    within a slot. Cycles that touch or overlap are one period.
    """
    in_progress = _period_in_progress(task, index)
    runs = [] if in_progress is None else [in_progress]
    for slot in (int(s) for s in plan.appliance_starts[index] if s >= 0):
        now = slot == 0 and task.grid.first_slot_fraction < 1.0
        begin = task.grid.observation if now else task.grid.slot_start(slot)
        end = task.appliance_inputs[index].model.run_end_datetime(slot, task.grid.start)
        runs.append((begin, end))
    periods: list[tuple[DateTime, DateTime]] = []
    for begin, end in runs:
        if periods and begin.timestamp() <= periods[-1][1].timestamp():
            if end.timestamp() > periods[-1][1].timestamp():
                periods[-1] = (periods[-1][0], end)
        else:
            periods.append((begin, end))
    return periods


def appliance_starts_from_periods(
    task: PlanningTask, index: int, periods: list[tuple[float, float]]
) -> list[int]:
    """Return the cycle starts that give periods (the inverse of ``appliance_periods``).

    Args:
        task: The planning task, with its appliance inputs.
        index: Index of the appliance.
        periods: Time stamps of the start and end of each period.

    Raises:
        ValueError: If a period is no whole number of runs. At the end of the horizon, a run may
            be cut by the grace for a start shortly after the start of slot 0.
    """
    grid = task.grid
    zone = grid.start.timezone_name or "UTC"
    horizon_end = grid.slot_start(task.problem.slots).timestamp()
    model = task.appliance_inputs[index].model
    in_progress = _period_in_progress(task, index)
    starts: list[int] = []
    for begin, end in periods:
        moment = begin
        if in_progress is not None and begin <= grid.start.timestamp():
            moment = in_progress[1].timestamp()  # cycles of the plan may follow without a break
        while moment < end - 1e-3:
            slot = int((moment - grid.start.timestamp() + 1e-3) // grid.interval_seconds)
            starts.append(slot)
            run_end = model.run_end_datetime(slot, grid.start).timestamp()
            # A start in slot 0 within the grace counts as one at the start of the slot.
            nominal_end = grid.start.timestamp() + model.run_duration_seconds
            cut_by_horizon = (
                slot == 0
                and nominal_end <= horizon_end + 1e-3 <= end + 2e-3
                and run_end - nominal_end <= START_GRACE_SECONDS
            )
            # A run shorter than a slot cannot be followed by another one in the same slot.
            if run_end <= moment + 1e-3 or (run_end > end + 1.0 and not cut_by_horizon):
                raise ValueError(
                    f"The time {to_datetime(begin, in_timezone=zone)} to "
                    f"{to_datetime(end, in_timezone=zone)} of appliance "
                    f"{task.appliance_ids[index]} is no whole number of runs of "
                    f"{model.run_duration_seconds:g} s."
                )
            moment = run_end
    return starts


def appliance_starts_from_running(task: PlanningTask, index: int, running: np.ndarray) -> list[int]:
    """Return the cycle starts that give a running mask (the inverse of ``appliance_running``).

    The slots of a run in progress are not cycles. A stretch of running slots is split into
    runs of the length of the profile; since runs cannot overlap, the split is unique.

    Raises:
        ValueError: If a stretch is no whole number of runs.
    """
    length = len(task.problem.appliances[index].run_energy_wh)
    mask = np.array(running, dtype=bool)
    mask[: task.appliance_pinned_end_slots[index]] = False
    starts: list[int] = []
    slot = 0
    while slot < len(mask):
        if not mask[slot]:
            slot += 1
            continue
        end = slot
        while end < len(mask) and mask[end]:
            end += 1
        count, rest = divmod(end - slot, length)
        if rest:
            raise ValueError(
                f"The running slots {slot}..{end - 1} of appliance {task.appliance_ids[index]} "
                f"are no whole number of runs of {length} slots."
            )
        starts.extend(slot + length * k for k in range(count))
        slot = end
    return starts


# ---------------------------------------------------------------------------------------
# The serializable solution


def controls_of(task: PlanningTask, plan: Plan) -> dict[str, list[float]]:
    """Return the plan as the serializable table of ``Ohmrakel42Solution.controls``."""
    controls: dict[str, list[float]] = {}
    for index, device in enumerate(task.battery_ids):
        controls[f"{device}_grid_charge"] = plan.battery_grid_charge[index].tolist()
        controls[f"{device}_discharge_limit"] = plan.battery_discharge_limit[index].tolist()
        controls[f"{device}_pv_charge"] = plan.battery_pv_charge[index].tolist()
        controls[f"{device}_export"] = plan.battery_export[index].tolist()
    for index, device in enumerate(task.vehicle_ids):
        controls[f"{device}_charge"] = plan.vehicle_charge[index].tolist()
    for index, device in enumerate(task.appliance_ids):
        controls[f"{device}_starts"] = [float(s) for s in plan.appliance_starts[index]]
    for index, info in enumerate(task.thermal):
        controls[f"{info.source_id}_heat_w"] = plan.thermal_heat_w[index].tolist()
    return controls


def output_names(task: PlanningTask) -> dict[str, list[tuple[str, str]]]:
    """Return the names the results are published under, each with the device it belongs to.

    Returns:
        Per table (``controls``, ``solution``, ``prediction``) the pairs ``(device id, name)``,
        with an empty id for the figures of the house.
    """

    def modes(device: str, all_modes: Any) -> list[tuple[str, str]]:
        return [
            (device, f"{device}_{mode.lower()}_{part}")
            for mode in all_modes
            for part in ("op_mode", "op_factor")
        ]

    controls: list[tuple[str, str]] = []
    solution = [("", name) for name in ("date_time", *HOUSE_COLUMNS)]
    prediction = [("", name) for name in ("date_time", *FORECAST_COLUMNS)]
    for device in task.battery_ids:
        parts = ("grid_charge", "discharge_limit", "pv_charge", "export")
        controls += [(device, f"{device}_{part}") for part in parts]
        solution += [(device, f"{device}_soc_factor"), *modes(device, BatteryOperationMode)]
    for device in task.vehicle_ids:
        controls.append((device, f"{device}_charge"))
        solution += [(device, f"{device}_{part}") for part in ("soc_factor", "energy_wh")]
        solution += modes(device, BatteryOperationMode)
    for device in task.appliance_ids:
        controls.append((device, f"{device}_starts"))
        solution += [(device, f"{device}_energy_wh"), *modes(device, ApplianceOperationMode)]
    for device in (info.source_id for info in task.thermal):
        controls.append((device, f"{device}_heat_w"))
        prediction += [(device, f"{device}_{part}") for part in HEAT_SOURCE_COLUMNS]
    return {"controls": controls, "solution": solution, "prediction": prediction}


def check_output_names(task: PlanningTask) -> None:
    """Check that no device overwrites the results of another one or of the house.

    Raises:
        ValueError: If two names are equal, e.g. the grid charging of battery ``bat`` and the
            charging of vehicle ``bat_grid``.
    """
    for names in output_names(task).values():
        owners: dict[str, str] = {}
        for device, name in names:
            if name in owners:
                ids = " and ".join(repr(d) for d in (owners[name], device) if d)
                raise PlanningRejection(
                    f"The results of the device {ids} would overwrite others: the name {name!r} "
                    "is not unique. Change a device id."
                )
            owners[name] = device


@dataclass(frozen=True, eq=False)
class PlanningOutcome:
    """Everything one planning produces, ready to publish.

    Attributes:
        task: The planning task.
        plan: The best plan.
        result: Its simulation.
        breakdown: Its objective.
        solution: The native solution.
        optimization_solution: The series per slot.
        energy_management_plan: The instructions.
        thermal_plans: One plan per heat source.
    """

    task: PlanningTask
    plan: Plan
    result: SimulationResult
    breakdown: ObjectiveBreakdown
    solution: Ohmrakel42Solution
    optimization_solution: OptimizationSolution
    energy_management_plan: EnergyManagementPlan
    thermal_plans: tuple[ThermalPlan, ...]


# ---------------------------------------------------------------------------------------
# Series per slot


def _mode_columns(
    frame: dict[str, list[float]], device: str, modes: list[tuple[str, float]], all_modes: Any
) -> None:
    """Add the ``<device>_<mode>_op_mode`` and ``_op_factor`` columns of every mode."""
    for mode in all_modes:
        frame[f"{device}_{mode.lower()}_op_mode"] = [1.0 if m == mode else 0.0 for m, _ in modes]
        frame[f"{device}_{mode.lower()}_op_factor"] = [f if m == mode else 0.0 for m, f in modes]


def battery_modes(task: PlanningTask, plan: Plan, index: int) -> list[tuple[str, float]]:
    """Return the operation mode and factor per slot of a battery."""
    modes: list[tuple[str, float]] = []
    carries_pv_limit = task.search.pv_limitable_of(index)
    for slot in range(task.problem.slots):
        try:
            modes.append(
                battery_operation(
                    float(plan.battery_grid_charge[index, slot]),
                    float(plan.battery_discharge_limit[index, slot]),
                    float(plan.battery_pv_charge[index, slot]),
                    float(plan.battery_export[index, slot]),
                    carries_pv_limit=carries_pv_limit,
                )
            )
        except ValueError as exc:
            raise ValueError(f"Battery {task.battery_ids[index]}, slot {slot}: {exc}") from exc
    return modes


def pv_charge_limits_w(task: PlanningTask, plan: Plan, index: int) -> Optional[np.ndarray]:
    """Return the PV charge limit of a battery per slot [W], None if its adapter applies none.

    The rated charge power stands for "no limit", so every slot has a power to apply.
    """
    if not task.search.pv_limitable_of(index):
        return None
    return plan.battery_pv_charge[index] * task.problem.batteries[index].max_charge_power_w


def vehicle_modes(plan: Plan, index: int) -> list[tuple[str, float]]:
    """Return the operation mode and factor per slot of a vehicle."""
    return [vehicle_operation(float(level)) for level in plan.vehicle_charge[index]]


def appliance_energy(task: PlanningTask, plan: Plan, index: int) -> np.ndarray:
    """Return the energy of one appliance per slot [Wh]: cycles of the plan and a run in progress."""
    params = task.problem.appliances[index]
    slots = task.problem.slots
    energy = np.zeros(slots)
    if params.pinned_load_wh is not None:
        length = min(slots, len(params.pinned_load_wh))
        energy[:length] += np.asarray(params.pinned_load_wh[:length])
    profile = np.asarray(params.run_energy_wh)
    for start in plan.appliance_starts[index]:
        if start >= 0:
            end = min(int(start) + len(profile), slots)
            energy[int(start) : end] += profile[: end - int(start)]
    return energy


def solution_frames(
    task: PlanningTask, plan: Plan, result: SimulationResult
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return the solution frame and the prediction frame of a plan, one row per slot.

    The solution frame holds the figures of the house, per device the state of charge, the
    operation modes (``<id>_<mode>_op_mode`` and ``_op_factor`` like the former optimizer) and
    the appliance energy. The prediction frame holds the forecasts and, per heat source, the
    planned heat, electric power, room temperature and the presence weight where applicable.
    """
    grid = task.grid
    slots = task.problem.slots
    index = pd.date_range(start=grid.start, periods=slots, freq=f"{grid.interval_seconds}s")
    frame: dict[str, Any] = {
        "load_energy_wh": result.load_wh.tolist(),
        "grid_feedin_energy_wh": result.grid_export_wh.tolist(),
        "grid_consumption_energy_wh": result.grid_import_wh.tolist(),
        "costs_amt": result.cost_eur.tolist(),
        "revenue_amt": result.revenue_eur.tolist(),
        "losses_energy_wh": result.losses_wh.tolist(),
    }
    for number, device in enumerate(task.battery_ids):
        frame[f"{device}_soc_factor"] = (result.soc_pct[number] / 100.0).tolist()
        _mode_columns(frame, device, battery_modes(task, plan, number), BatteryOperationMode)
        limits = pv_charge_limits_w(task, plan, number)
        if limits is not None:
            frame[f"{device}_pv_charge_limit_w"] = limits.tolist()
    for number, device in enumerate(task.vehicle_ids):
        frame[f"{device}_soc_factor"] = (result.vehicle_soc_pct[number] / 100.0).tolist()
        frame[f"{device}_energy_wh"] = result.charge_raw_wh[len(task.battery_ids) + number].tolist()
        _mode_columns(frame, device, vehicle_modes(plan, number), BatteryOperationMode)
    for number, device in enumerate(task.appliance_ids):
        frame[f"{device}_energy_wh"] = appliance_energy(task, plan, number).tolist()
        running = appliance_running(task, plan, number)
        modes = [
            (ApplianceOperationMode.RUN if run else ApplianceOperationMode.OFF, 1.0)
            for run in running
        ]
        for mode in (ApplianceOperationMode.RUN, ApplianceOperationMode.OFF):
            frame[f"{device}_{mode.lower()}_op_mode"] = [
                1.0 if m == mode else 0.0 for m, _ in modes
            ]
            frame[f"{device}_{mode.lower()}_op_factor"] = [
                1.0 if m == mode else 0.0 for m, _ in modes
            ]
    # Old solution entities remain usable when their unqualified device is unique.
    if len(task.battery_ids) <= 1:

        def battery_column(values: np.ndarray) -> list[float]:
            return values[0].tolist() if task.battery_ids else [0.0] * slots

        frame["genetic_ac_charge_factor"] = battery_column(plan.battery_grid_charge)
        frame["genetic_dc_charge_factor"] = battery_column(plan.battery_pv_charge)
        frame["genetic_discharge_allowed_factor"] = battery_column(
            (plan.battery_discharge_limit > 0).astype(float)
        )
        frame["genetic_battery_grid_export_allowed_factor"] = battery_column(plan.battery_export)
    if len(task.vehicle_ids) <= 1:
        frame["genetic_ev_charge_factor"] = (
            plan.vehicle_charge[0].tolist() if task.vehicle_ids else [0.0] * slots
        )
    solution = pd.DataFrame(frame, index=index)
    solution.insert(0, "date_time", index)

    forecasts = task.forecasts
    control = forecasts.control_slots
    prediction: dict[str, Any] = {
        "pvforecast_ac_energy_wh": forecasts.pv_wh[:control].tolist(),
        "loadforecast_energy_wh": forecasts.load_wh[:control].tolist(),
        "elec_price_amt_kwh": (forecasts.price_per_wh[:control] * 1000).tolist(),
        "feed_in_tariff_amt_kwh": (forecasts.tariff_per_wh[:control] * 1000).tolist(),
    }
    if task.thermal:
        prediction["weather_air_temp_celcius"] = task.thermal[0].params.outdoor_c.tolist()
    thermal = result.thermal
    for number, info in enumerate(task.thermal):
        hours = info.params.slot_hours
        prediction[f"{info.source_id}_planned_heat_w"] = plan.thermal_heat_w[number].tolist()
        if info.presence_probability is not None:
            prediction[f"{info.source_id}_presence_probability"] = pd.Series(
                info.presence_probability, index=index, dtype=object
            )
        if info.presence_comfort_weight is not None:
            prediction[f"{info.source_id}_presence_comfort_weight"] = (
                info.presence_comfort_weight.tolist()
            )
        if thermal is not None:
            prediction[f"{info.source_id}_planned_electric_w"] = (
                thermal.electric_wh[number] / hours
            ).tolist()
            prediction[f"{info.source_id}_room_temperature_c"] = thermal.temperature_c[number][
                :slots, 0
            ].tolist()
    predictions = pd.DataFrame(prediction, index=index)
    predictions.insert(0, "date_time", index)
    return solution, predictions


def optimization_solution_of(
    task: PlanningTask, plan: Plan, result: SimulationResult, breakdown: ObjectiveBreakdown
) -> OptimizationSolution:
    """Return the plan as the general optimization solution."""
    solution, prediction = solution_frames(task, plan, result)
    end = task.grid.slot_start(task.problem.slots)
    return OptimizationSolution(
        id=f"optimization-ohmrakel42@{to_datetime(as_string=True)}",
        generated_at=to_datetime(),
        comment="OHMRAKEL42 optimization solution.",
        valid_from=task.grid.start,
        valid_until=end,
        total_losses_energy_wh=float(result.total_losses_wh),
        total_revenues_amt=float(result.total_revenue_eur),
        total_costs_amt=float(result.total_cost_eur),
        fitness_score={float(breakdown.total_eur)},
        prediction=PydanticDateTimeDataFrame.from_dataframe(prediction),
        solution=PydanticDateTimeDataFrame.from_dataframe(solution),
    )


# ---------------------------------------------------------------------------------------
# Instructions


def reserve_slots(problem: PlanningProblem) -> np.ndarray:
    """Return per battery and slot whether a reserve applies there.

    These are the slots of the reserve windows: the battery has a discharge floor above its
    minimum SoC (``StorageParams.discharge_floor_pct``).

    Returns:
        ``(batteries, slots)`` flags.
    """
    floors = np.asarray(problem.kernel_arrays()["storage_floor"])
    reserved = np.zeros((len(problem.batteries), problem.slots), dtype=bool)
    for number, unit in enumerate(problem.batteries):
        reserved[number] = floors[number] > unit.min_soc_pct / 100.0 * unit.capacity_wh
    return reserved


def reserve_limited_slots(
    problem: PlanningProblem, plan: Plan, simulation: SimulationResult
) -> np.ndarray:
    """Return per battery and slot whether its reserve limits what the battery gives the house.

    Inside a reserve window the simulation stops planned discharge at the reserve
    (``StorageParams.discharge_floor_pct``). The real battery knows only its minimum SoC: told
    to discharge for the house, it would go on and spend the reserve on the planned load. Such
    a slot is one in which the plan lets the battery discharge for the house and the battery

    - starts at or below the reserve, or
    - started from the planned state of charge, discharges more without its floor. Each battery
      is compared with only its own floor removed, so that no other battery takes its load.

    Only for batteries whose executor applies the import threshold
    (``StorageParams.peak_shaving``); the others cannot be held without losing the reserve.
    Slots in which the battery exports to the grid keep their instruction.

    Args:
        problem: The planning problem.
        plan: The plan.
        simulation: The simulation of the plan.

    Returns:
        ``(batteries, slots)`` flags.
    """
    limited = np.zeros((len(problem.batteries), problem.slots), dtype=bool)
    floors = np.asarray(problem.kernel_arrays()["storage_floor"])
    reserved = reserve_slots(problem)
    for number, unit in enumerate(problem.batteries):
        if not unit.peak_shaving:
            continue
        serves = (
            reserved[number]
            & (plan.battery_discharge_limit[number] > 0.0)
            & (plan.battery_export[number] == 0.0)
        )
        if not serves.any():
            continue
        unfloored = replace(
            problem,
            batteries=tuple(
                replace(other, discharge_floor_pct=None) if index == number else other
                for index, other in enumerate(problem.batteries)
            ),
        )
        without = simulate(unfloored, plan, slot_soc_wh=simulation.soc_wh)
        more = without.discharge_raw_wh[number] > simulation.discharge_raw_wh[number] + 1e-6
        at_reserve = simulation.soc_wh[number] <= floors[number] + 1e-6
        limited[number] = serves & (more | at_reserve)
    return limited


def planned_import_w(
    problem: PlanningProblem, plan: Plan, simulation: SimulationResult
) -> np.ndarray:
    """Return the grid import power the plan expects while its devices run, per slot [W].

    The mean import of the slot, with two corrections for loads that draw more than their mean
    of the slot while they run:

    - A vehicle that is full after a part of the slot is counted with its rated charge power
      at the planned level for the whole slot.
    - A cycle of an appliance that the plan starts right away in a first slot already running
      keeps the full energy of its first slot; it is counted over a whole slot, not over the
      part still ahead.

    A corrected slot is taken from the net exchange with the grid: the PV surplus of the slot,
    whether fed in or stored by the batteries, counts against the load. Both corrections err
    towards a threshold that is too high for that slot (a charge power limited by the state of
    charge, curtailed PV surplus): the reserve is then kept from the planned load, and covers
    less of what is unplanned in that slot.

    A reserve planned as a margin on the load (``PlanningProblem.load_margin_wh``) is not
    consumption to expect and is left out.

    Args:
        problem: The planning problem.
        plan: The plan.
        simulation: The simulation of the plan.
    """
    if problem.load_margin_wh.size:
        problem = replace(
            problem, load_wh=problem.load_wh - problem.load_margin_wh, load_margin_wh=np.zeros(0)
        )
        simulation = simulate(problem, plan, slot_soc_wh=simulation.soc_wh)
    hours = problem.slot_duration_h * slot_scale(problem)
    mean_w = np.asarray(simulation.grid_import_wh, dtype=float) / hours
    extra_w = np.zeros(problem.slots)
    batteries = len(problem.batteries)
    for index, vehicle in enumerate(problem.vehicles):
        storage = batteries + index
        after_wh = np.append(simulation.soc_wh[storage, 1:], simulation.final_soc_wh[storage])
        full = after_wh >= vehicle.max_soc_pct / 100.0 * vehicle.capacity_wh - 1e-6
        charging_w = plan.vehicle_charge[index] * vehicle.max_charge_power_w
        above_mean_w = np.maximum(charging_w - simulation.charge_raw_wh[storage] / hours, 0.0)
        extra_w += np.where(full, above_mean_w, 0.0)
    if problem.slots and problem.first_slot_fraction < 1.0:
        for index, appliance in enumerate(problem.appliances):
            starts_now = int(np.count_nonzero(np.asarray(plan.appliance_starts[index]) == 0))
            energy_wh = starts_now * float(appliance.run_energy_wh[0])
            extra_w[0] += energy_wh / problem.slot_duration_h - energy_wh / hours[0]
    surplus_wh = np.asarray(simulation.grid_export_wh, dtype=float) + np.sum(
        np.asarray(simulation.battery_pv_charge_wh, dtype=float), axis=0
    )
    net_w = mean_w - surplus_wh / hours
    return np.where(extra_w != 0.0, np.maximum(net_w + extra_w, 0.0), mean_w)


def battery_import_thresholds(
    problem: PlanningProblem, plan: Plan, simulation: SimulationResult
) -> list[list[Optional[float]]]:
    """Return per battery and slot the grid import above which the battery covers the house [W].

    Only for a battery whose executor applies the threshold (``StorageParams.peak_shaving``):
    the connection limit, and in the slots of a reserve window (``reserve_slots``) the import
    the plan expects (``planned_import_w``, ``reserve_import_threshold_w``). What the house draws
    beyond the plan is unplanned consumption, and the reserve is there for it.
    The lower of both applies; None where neither does.

    Two kinds of slots differ:

    - Where the plan charges the battery from the grid, the reserve sets no threshold: what the
      house draws there may come from the grid, and an executor must not cut the charge of the
      reserve for it.
    - While a full charge is held (``StorageParams.full_charge_hold_slots``), the reserve sets
      no threshold either: the battery must not discharge until the full charge is complete.

    Args:
        problem: The planning problem.
        plan: The plan.
        simulation: The simulation of the plan.
    """
    expected_w = planned_import_w(problem, plan, simulation)
    reserved = reserve_slots(problem)
    thresholds: list[list[Optional[float]]] = []
    for number, unit in enumerate(problem.batteries):
        limit = problem.grid.import_limit_w if unit.peak_shaving else None
        row: list[Optional[float]] = []
        for slot in range(problem.slots):
            value = limit
            if (
                unit.peak_shaving
                and reserved[number, slot]
                and plan.battery_grid_charge[number, slot] == 0.0
                and slot >= unit.full_charge_hold_slots
            ):
                reserve_w = reserve_import_threshold_w(float(expected_w[slot]))
                value = reserve_w if value is None else min(value, reserve_w)
            row.append(value)
        thresholds.append(row)
    return thresholds


def battery_instruction_modes(
    task: PlanningTask, plan: Plan, index: int, limited: np.ndarray
) -> list[tuple[str, float]]:
    """Return the operation mode and factor per slot of a battery as its instructions carry them.

    The modes of the plan (``battery_modes``), with a hold instead of "discharge for the house"
    where the reserve limits what the battery gives the house (``reserve_limited_slots``): the
    import threshold of the instruction then delivers the planned discharge.

    Args:
        task: The planning task.
        plan: The plan.
        index: Index of the battery.
        limited: ``reserve_limited_slots`` of the plan.

    Raises:
        PlanningRejection: For a mode the battery does not support.
    """
    modes: list[tuple[str, float]] = list(battery_modes(task, plan, index))
    carries_pv_limit = task.search.pv_limitable_of(index)
    for slot in np.flatnonzero(limited[index]):
        modes[int(slot)] = battery_operation(
            0.0,
            0.0,
            float(plan.battery_pv_charge[index, slot]),
            0.0,
            carries_pv_limit=carries_pv_limit,
        )
    for number, (mode, _) in enumerate(modes):
        if not task.search.supports(index, BatteryOperationMode(mode)):
            cause = "holding the battery at its reserve" if limited[index, number] else "the plan"
            raise PlanningRejection(
                f"Battery {task.battery_ids[index]}, slot {number} "
                f"({task.grid.slot_start(number).isoformat()}): {cause} needs the operation mode "
                f"{mode}, which is not in its supported_operation_modes."
            )
    return modes


def energy_management_plan_of(
    task: PlanningTask, plan: Plan, simulation: Optional[SimulationResult] = None
) -> EnergyManagementPlan:
    """Return the plan as instructions: a new one only where one of its values changes.

    A battery with a reserve whose executor applies the import threshold
    (``adapter_supports_peak_shaving``) gets, inside its reserve windows, the grid import the
    plan expects as that threshold (``battery_import_thresholds``; no threshold of
    the reserve where the plan charges the battery from the grid or holds a full charge), and a
    hold instead of "discharge for the house" where the reserve limits what the battery gives
    the house (``battery_instruction_modes``). An executor that keeps the import at the
    threshold then discharges what the plan discharges, stops at the reserve by itself and takes
    from the reserve only what the house draws beyond the plan. The control values of the plan
    and the series of the solution stay as simulated.

    Args:
        task: The planning task.
        plan: The plan.
        simulation: The simulation of the plan; None simulates it.
    """
    start = task.grid.start
    interval = task.grid.interval_seconds
    result = EnergyManagementPlan(
        id=f"plan-ohmrakel42@{to_datetime(as_string=True)}",
        generated_at=to_datetime(),
        instructions=[],
        comment="OHMRAKEL42 energy management plan.",
    )

    def emit(
        resource: str,
        kind: type,
        moment: DateTime,
        mode: str,
        factor: float,
        **fields: Optional[float],
    ) -> None:
        result.add_instruction(
            kind(
                resource_id=resource,
                execution_time=moment,
                actuator_id=resource,
                operation_mode_id=mode,
                operation_mode_factor=factor,
                **fields,
            )
        )

    def add(
        resource: str,
        modes: list[tuple[str, float]],
        kind: type,
        pv_limits: Optional[np.ndarray] = None,
        thresholds: Optional[list[Optional[float]]] = None,
    ) -> None:
        last: Optional[tuple[str, float, Optional[float], Optional[float]]] = None
        for slot, (mode, factor) in enumerate(modes):
            limit = None if pv_limits is None else float(pv_limits[slot])
            threshold = None if thresholds is None else thresholds[slot]
            if (mode, factor, limit, threshold) != last:
                last = (mode, factor, limit, threshold)
                fields: dict[str, Optional[float]] = {}
                if limit is not None:
                    fields["pv_charge_limit_w"] = limit
                if thresholds is not None:
                    fields["peak_shaving_threshold_w"] = threshold
                emit(resource, kind, start.add(seconds=interval * slot), mode, factor, **fields)

    if simulation is None:
        simulation = simulate(task.problem, plan)
    limited = reserve_limited_slots(task.problem, plan, simulation)
    import_thresholds = battery_import_thresholds(task.problem, plan, simulation)
    for number, device in enumerate(task.battery_ids):
        add(
            device,
            battery_instruction_modes(task, plan, number, limited),
            FRBCInstruction,
            pv_limits=pv_charge_limits_w(task, plan, number),
            thresholds=import_thresholds[number],
        )
    for number, device in enumerate(task.vehicle_ids):
        add(device, vehicle_modes(plan, number), FRBCInstruction)
    for number, device in enumerate(task.appliance_ids):
        if not task.appliance_inputs:
            running = appliance_running(task, plan, number)
            modes: list[tuple[str, float]] = [
                (ApplianceOperationMode.RUN if run else ApplianceOperationMode.OFF, 1.0)
                for run in running
            ]
            add(device, modes, DDBCInstruction)
            continue
        periods = appliance_periods(task, plan, number)
        if not periods or periods[0][0].timestamp() > task.grid.observation.timestamp():
            emit(device, DDBCInstruction, start, ApplianceOperationMode.OFF, 1.0)
        for begin, end in periods:
            emit(device, DDBCInstruction, begin, ApplianceOperationMode.RUN, 1.0)
            if end.timestamp() < task.grid.slot_start(task.problem.slots).timestamp():
                emit(device, DDBCInstruction, end, ApplianceOperationMode.OFF, 1.0)
    if not result.instructions:
        result.valid_from = start
    # Mode instructions last until superseded, within the horizon of this plan.
    result.valid_until = task.grid.slot_start(task.problem.slots)
    return result


# ---------------------------------------------------------------------------------------
# Thermal plans


# Margin below the planned room temperature of a slot from which an executor heats [K].
PLAN_MARGIN_K = 0.2


def thermal_plans_of(
    task: PlanningTask, plan: Plan, result: SimulationResult, ttl_seconds: int
) -> tuple[ThermalPlan, ...]:
    """Return one ``ThermalPlan`` per heat source: temperature targets and limits per slot.

    The target of a slot is the planned room temperature at its END, held within the comfort
    operating band of the FOLLOWING slot (the plan preheats for it, and lets the room fall
    towards a lower one). When heating is available the target also respects the protection
    minimum of the current slot. The limits are the band of the slot, widened where the target
    lies outside of it. In a barred slot the heat pump cannot raise the end temperature. Its target
    and lower limit may then fall below protection and ``heating_allowed`` is False.
    The device regulates towards the target during the slot, so the planned temperature at the
    start (which the room has already) would never ask it to heat or to lower the temperature. The
    heat and electric power are forecast columns of the solution, not set points.

    The current operating band's minimum caps the executor's lower limit. With tiered shortfall
    prices, the planned room temperature may fall below this band. The lower limit then allows
    ``PLAN_MARGIN_K`` below the lowest planned temperature, down to the current protection
    minimum when heating is available. The occupied comfort minimum prices the shortfall in
    the optimization. With a presence forecast the operating band uses the protection minimum.
    """
    thermal = result.thermal
    plans: list[ThermalPlan] = []
    if thermal is None:
        return ()
    now = task.grid.observation  # the run moment: the plan is issued for it
    slots = task.problem.slots
    for number, info in enumerate(task.thermal):
        room = thermal.temperature_c[number][: slots + 1, 0]  # at slot boundaries
        tiered = info.params.tiered
        protection = info.params.protection_min_c
        if protection is None:
            protection = np.full(slots, -np.inf)
        intervals = []
        # Defrost columns only with frost_physics (expected defrosts at the planned heat).
        frost = getattr(info.params, "defrost_rate_per_hour", None) is not None
        heat_plan = plan.thermal_heat_w[number] if frost else None
        for slot in range(slots):
            defrost = (
                None if heat_plan is None else info.params.defrost_at(slot, float(heat_plan[slot]))
            )
            band = info.bands[slot]
            next_slot = min(slot + 1, slots - 1)
            following = info.bands[next_slot]
            barred = info.params.heat_range_w(slot) is None  # the heat pump must not run
            current_protection = float(protection[slot])
            target_min = following.min_temperature_c
            floor = band.min_temperature_c
            if tiered:
                target_min = float(protection[next_slot])
                planned_low = min(room[slot], room[slot + 1])
                floor = max(current_protection, min(floor, planned_low - PLAN_MARGIN_K))
            target = float(min(room[slot + 1], following.max_temperature_c))
            if not barred:
                target = max(target, target_min, current_protection)
            intervals.append(
                TemperatureInterval(
                    min_temperature_c=min(floor, target),
                    target_temperature_c=target,
                    max_temperature_c=max(band.max_temperature_c, target),
                    start_datetime=task.grid.slot_start(slot),
                    end_datetime=task.grid.slot_start(slot + 1),
                    heating_allowed=not barred,
                    defrost_rate_per_run_hour=None if defrost is None else defrost[0],
                    defrost_extra_electric_w=None if defrost is None else defrost[1],
                    defrost_probability=None if defrost is None else defrost[2],
                )
            )
        last_end = intervals[-1].end_datetime
        valid_until = min(now + to_duration(ttl_seconds), last_end)
        plans.append(
            ThermalPlan(
                zone_id=info.zone_id,
                plan_id=f"{info.source_id}@{now.to_iso8601_string()}",
                source=PLAN_SOURCE,
                revision=0,
                basis_control_revision=0,
                issued_at=now,
                valid_until=valid_until,
                intervals=tuple(intervals),
                defrost_flags=tuple(getattr(info.params, "defrost_flags", ())),
            )
        )
    return tuple(plans)


# ---------------------------------------------------------------------------------------
# Reading a plan back


def _plan_from_modes(
    task: PlanningTask,
    battery_modes_by_id: dict[str, list[tuple[str, float]]],
    vehicle_modes_by_id: dict[str, list[tuple[str, float]]],
    starts_by_id: dict[str, list[int]],
    heat_by_id: dict[str, np.ndarray],
    pv_limits_by_id: dict[str, np.ndarray],
) -> Plan:
    plan = Plan.idle(task.problem)
    for number, device in enumerate(task.battery_ids):
        for slot, (mode, factor) in enumerate(battery_modes_by_id[device]):
            g, d, p, e = battery_controls(mode, factor)
            plan.battery_grid_charge[number, slot] = g
            plan.battery_discharge_limit[number, slot] = d
            plan.battery_pv_charge[number, slot] = p
            plan.battery_export[number, slot] = e
        rated_w = task.problem.batteries[number].max_charge_power_w
        if device in pv_limits_by_id and rated_w > 0.0:
            ceiling = pv_limits_by_id[device] / rated_w
            given = ~np.isnan(ceiling)  # without a limit the operation mode alone counts
            plan.battery_pv_charge[number, given] = ceiling[given]
    for number, device in enumerate(task.vehicle_ids):
        for slot, (mode, factor) in enumerate(vehicle_modes_by_id[device]):
            plan.vehicle_charge[number, slot] = vehicle_level(mode, factor)
    for number, device in enumerate(task.appliance_ids):
        starts = starts_by_id[device]
        plan.appliance_starts[number, :] = -1
        if len(starts) > plan.appliance_starts.shape[1]:
            raise ValueError(f"Appliance {device} has more runs than planned cycles.")
        plan.appliance_starts[number, : len(starts)] = starts
    for number, info in enumerate(task.thermal):
        plan.thermal_heat_w[number] = heat_by_id[info.source_id]
    return plan


def plan_from_frames(
    task: PlanningTask, solution: pd.DataFrame, prediction: Optional[pd.DataFrame] = None
) -> Plan:
    """Read the plan back from the solution frame (and the planned heat of the prediction frame)."""
    slots = task.problem.slots

    def modes_of(device: str, all_modes: Any) -> list[tuple[str, float]]:
        modes: list[tuple[str, float]] = []
        for slot in range(slots):
            active = [
                (mode, float(solution[f"{device}_{mode.lower()}_op_factor"].iloc[slot]))
                for mode in all_modes
                if solution[f"{device}_{mode.lower()}_op_mode"].iloc[slot] == 1.0
            ]
            if len(active) != 1:
                raise ValueError(
                    f"{device}, slot {slot}: exactly one operation mode must be active."
                )
            modes.append(active[0])
        return modes

    starts_by_id = {
        device: appliance_starts_from_running(
            task, number, solution[f"{device}_run_op_mode"].to_numpy() == 1.0
        )
        for number, device in enumerate(task.appliance_ids)
    }
    heat: dict[str, np.ndarray] = {}
    for info in task.thermal:
        if prediction is None:
            raise ValueError("The prediction frame carries the planned heat of the heat sources.")
        heat[info.source_id] = prediction[f"{info.source_id}_planned_heat_w"].to_numpy(dtype=float)
    return _plan_from_modes(
        task,
        {d: modes_of(d, BatteryOperationMode) for d in task.battery_ids},
        {d: modes_of(d, BatteryOperationMode) for d in task.vehicle_ids},
        starts_by_id,
        heat,
        {
            d: solution[f"{d}_pv_charge_limit_w"].to_numpy(dtype=float)
            for d in task.battery_ids
            if f"{d}_pv_charge_limit_w" in solution
        },
    )


def plan_from_instructions(
    task: PlanningTask,
    instructions: EnergyManagementPlan,
    heat: Optional[dict[str, np.ndarray]] = None,
) -> Plan:
    """Read the plan back from the instructions: the last one at or before a slot holds."""
    slots = task.problem.slots
    starts = [task.grid.slot_start(slot).timestamp() for slot in range(slots)]
    if starts and task.grid.first_slot_fraction < 1.0:
        starts[0] = task.grid.observation.timestamp()

    def own_instructions(device: str) -> list[Any]:
        return sorted(
            (i for i in instructions.instructions if i.resource_id == device),
            key=lambda i: i.execution_time.timestamp(),
        )

    def active_per_slot(device: str) -> list[FRBCInstruction | DDBCInstruction]:
        own = own_instructions(device)
        if not own:
            raise ValueError(f"The plan has no instruction for {device}.")
        active: list[FRBCInstruction | DDBCInstruction] = []
        for moment in starts:
            held = [i for i in own if i.execution_time.timestamp() <= moment + 1e-6]
            if not held:
                raise ValueError(f"No instruction for {device} at the start of the plan.")
            chosen = held[-1]
            if not isinstance(chosen, (FRBCInstruction, DDBCInstruction)):
                raise ValueError(f"Unexpected instruction type for {device}.")
            active.append(chosen)
        return active

    def per_slot(device: str) -> list[tuple[str, float]]:
        return [
            (str(one.operation_mode_id), float(one.operation_mode_factor))
            for one in active_per_slot(device)
        ]

    pv_limits: dict[str, np.ndarray] = {}
    for device in task.battery_ids:
        limits = [getattr(one, "pv_charge_limit_w", None) for one in active_per_slot(device)]
        pv_limits[device] = np.array([np.nan if one is None else one for one in limits], float)

    def cycle_starts(number: int, device: str) -> list[int]:
        if not task.appliance_inputs:
            running = [mode == ApplianceOperationMode.RUN for mode, _ in per_slot(device)]
            return appliance_starts_from_running(task, number, np.array(running))
        own = own_instructions(device)
        ends = [i.execution_time.timestamp() for i in own[1:]]
        ends.append(task.grid.slot_start(slots).timestamp())
        periods = [
            (i.execution_time.timestamp(), end)
            for i, end in zip(own, ends, strict=True)
            if i.operation_mode_id == ApplianceOperationMode.RUN
        ]
        return appliance_starts_from_periods(task, number, periods)

    heat_by_id = {
        info.source_id: np.asarray((heat or {}).get(info.source_id, np.zeros(slots)), dtype=float)
        for info in task.thermal
    }
    return _plan_from_modes(
        task,
        {d: per_slot(d) for d in task.battery_ids},
        {d: per_slot(d) for d in task.vehicle_ids},
        {device: cycle_starts(n, device) for n, device in enumerate(task.appliance_ids)},
        heat_by_id,
        pv_limits,
    )


# ---------------------------------------------------------------------------------------
# All representations


def vehicle_target_warnings(task: PlanningTask, result: SimulationResult) -> list[PlanningWarning]:
    """Return a warning for each vehicle whose charge target the plan does not reach.

    The plan charges as much as it can (the shortfall is priced in the objective); a target that
    is out of reach (deadline too close, passed, not plugged in long enough, more energy than
    the charger delivers) is reported with the state of charge the plan reaches at the deadline
    and the shortfall. The state is that at the start of the deadline slot, or after the last
    slot without a deadline, as the objective judges it.
    """
    warnings: list[PlanningWarning] = []
    targets = task.objective.vehicle_targets
    for index, vehicle_id in enumerate(task.vehicle_ids):
        target = targets[index] if index < len(targets) else None
        unit = task.problem.vehicles[index]
        if target is None or target.target_soc_pct <= unit.initial_soc_pct:
            continue
        series = result.vehicle_soc_pct[index]
        deadline = target.deadline_slot
        if deadline is not None and 0 <= deadline - result.start_slot < len(series):
            reached = float(series[deadline - result.start_slot])
            when = f"by {task.grid.slot_start(deadline)}"
        else:
            reached = (
                float(result.final_soc_wh[len(task.battery_ids) + index])
                / (unit.capacity_wh)
                * 100.0
            )
            when = "by the end of the horizon"
        shortfall = target.target_soc_pct - reached
        if shortfall > VEHICLE_TARGET_TOLERANCE_PCT:
            warnings.append(
                PlanningWarning(
                    code=VEHICLE_TARGET_UNREACHABLE,
                    message=(
                        f"The target of {vehicle_id} ({target.target_soc_pct:.1f} %) is not "
                        f"reached {when}: the plan charges as much as possible and reaches "
                        f"{reached:.1f} % (short by {shortfall:.1f} percentage points)."
                    ),
                    devices=[vehicle_id],
                )
            )
    return warnings


def terminal_value_of(
    task: PlanningTask,
    breakdown: ObjectiveBreakdown,
    terminal_energy_wh: float,
    curve: Optional[ValueCurve],
    *,
    final_stored_wh: float | None = None,
) -> Optional[TerminalValueReport]:
    """Report the valuation of the battery energy at the control end and the tail after it.

    The tail plan is derived forwards from the value curve the search already used; the report
    changes neither the plan nor the objective. Where the tail can distinguish states below
    the discharge floor, ``final_stored_wh`` gives its opening pooled stored energy.
    """
    if not task.battery_ids:
        return None
    mode = task.objective.terminal_value.mode
    slot_h = task.grid.slot_duration_h
    control_hours = task.problem.slots * slot_h
    requested = task.grid.configured_tail_slots * slot_h
    effective = task.forecasts.tail_slots * slot_h
    value_curve: Optional[TerminalValueCurveReport] = None
    operating: Optional[float] = None
    continuation: Optional[float] = None
    plan: list[TailPlanSlot] = []
    diagnostics: Optional[TailDiagnostics] = None
    if curve is not None and not curve.empty:
        widths = np.diff(curve.energy_wh)
        steps = 1000 * np.diff(curve.value_eur)
        # A segment without width (minimum and maximum SoC equal) adds no energy to value.
        marginal = np.divide(steps, widths, out=np.zeros_like(steps), where=widths > 0)
        value_curve = TerminalValueCurveReport(
            energy_wh=curve.energy_wh.tolist(),
            value_euro=curve.value_eur.tolist(),
            operating_value_euro=curve.operating_eur.tolist(),
            continuation_value_euro=curve.continuation_eur.tolist(),
            marginal_euro_per_kwh=marginal.tolist(),
            residual_energy_wh=curve.residual_energy_wh,
            window_slots=task.objective.terminal_value.window_slots,
        )
        trace: TailTrace | None = curve.trace
        replay_stored_wh = None
        energy_wh = terminal_energy_wh
        axis = curve.energy_wh
        operating_values = curve.operating_eur
        continuation_values = curve.continuation_eur
        if trace is not None and trace.extends_below_floor and final_stored_wh is not None:
            replay_stored_wh = final_stored_wh
            energy_wh = final_stored_wh
            axis = trace.states
            operating_values = trace.operating_eur
            continuation_values = trace.continuation_eur
        if operating_values.size:
            operating = float(np.interp(energy_wh, axis, operating_values))
        if continuation_values.size:
            continuation = float(np.interp(energy_wh, axis, continuation_values))
        plan = tail_plan(curve, terminal_energy_wh, control_hours, stored_wh=replay_stored_wh)
        diagnostics = tail_diagnostics(curve)
    reasons: list[str] = []
    cause = ", ".join(task.forecasts.tail_limited_by) or "prediction.hours"
    if requested <= 0:
        reasons.append("No tail requested (tail_horizon_hours is 0).")
    elif effective <= 0:
        reasons.append(
            f"No tail: the forecasts end with the control horizon (requested {requested:g} h, "
            f"limited by {cause}); the continuation value starts there."
        )
    elif effective < requested:
        reasons.append(
            f"Tail shortened: requested {requested:g} h, effective {effective:g} h "
            f"(limited by {cause}); the continuation value starts at the tail end."
        )
    return TerminalValueReport(
        control_horizon_hours=control_hours,
        requested_tail_hours=requested,
        effective_tail_hours=effective,
        tail_end_hour=control_hours + effective,
        continuation_mode=mode,
        mode="TAIL" if operating is not None else mode,
        curve=value_curve,
        continuation_curve=value_curve if mode == "AUTO" and operating is None else None,
        tail_operating_euro=operating if operating is not None else 0.0,
        continuation_value_euro=continuation if continuation is not None else 0.0,
        battery_energy_wh=terminal_energy_wh,
        credited_euro=breakdown.terminal_value_eur,
        tail_diagnostics=diagnostics,
        tail_plan=plan,
        reason=" ".join(reasons),
    )


def build_outcome(
    task: PlanningTask,
    plan: Plan,
    result: SimulationResult,
    breakdown: ObjectiveBreakdown,
    start_breakdown: ObjectiveBreakdown,
    statistics: dict[str, Any],
    *,
    warm_started: bool,
    terminal_value: Optional[TerminalValueReport] = None,
    plan_ttl_seconds: int = 1800,
) -> PlanningOutcome:
    """Build the solution, the series, the instructions and the thermal plans of a plan.

    All representations exist before any is published; an error (for example a control no
    operation mode carries) raises here.
    """
    parts = {
        "balance_eur": breakdown.balance_eur,
        "terminal_value_eur": breakdown.terminal_value_eur,
        "vehicle_target_penalty_eur": breakdown.vehicle_target_penalty_eur,
        "vehicle_value_eur": breakdown.vehicle_value_eur,
        "full_charge_penalty_eur": breakdown.full_charge_penalty_eur,
        "ac_break_even_penalty_eur": breakdown.ac_break_even_penalty_eur,
        "import_limit_penalty_eur": breakdown.import_limit_penalty_eur,
        "comfort_penalty_eur": breakdown.comfort_penalty_eur,
        "protection_penalty_eur": breakdown.protection_penalty_eur,
        "heat_terminal_eur": breakdown.heat_terminal_eur,
        "total_eur": breakdown.total_eur,
    }
    if any(target is not None for target in task.objective.reserve_targets):
        # Only with a reserve, so the objective of other plans stays as it was.
        parts["reserve_penalty_eur"] = breakdown.reserve_penalty_eur
    optimization_solution = optimization_solution_of(task, plan, result, breakdown)
    instructions = energy_management_plan_of(task, plan, result)
    thermal = thermal_plans_of(task, plan, result, plan_ttl_seconds)
    grid_charge_limit = {
        task.battery_ids[inverter.battery_index]: (
            inverter.max_ac_charge_power_w * inverter.ac_to_dc_efficiency
        )
        for inverter in task.problem.inverters
        if inverter.battery_index is not None and inverter.max_ac_charge_power_w is not None
    }
    solution = Ohmrakel42Solution(
        id=f"ohmrakel42@{to_datetime(as_string=True)}",
        generated_at=to_datetime(),
        start_datetime=task.grid.start,
        observation_datetime=task.grid.observation,
        interval_seconds=task.grid.interval_seconds,
        first_slot_fraction=task.grid.first_slot_fraction,
        battery_ids=list(task.battery_ids),
        vehicle_ids=list(task.vehicle_ids),
        appliance_ids=list(task.appliance_ids),
        thermal_ids=[info.source_id for info in task.thermal],
        energy_management_plan_id=instructions.id,
        optimization_solution_id=optimization_solution.id,
        storage_limits={
            device_id: StorageControlLimits(
                capacity_wh=storage.capacity_wh,
                initial_soc_percentage=storage.initial_soc_pct,
                min_soc_percentage=storage.min_soc_pct,
                max_charge_power_w=storage.max_charge_power_w,
                max_discharge_power_w=0.0 if storage.is_vehicle else storage.max_discharge_power_w,
                max_grid_charge_power_dc_w=grid_charge_limit.get(device_id),
                discharging_efficiency=storage.discharging_efficiency,
            )
            for device_id, storage in zip(
                task.battery_ids + task.vehicle_ids, task.problem.batteries + task.problem.vehicles
            )
        },
        controls=controls_of(task, plan),
        objective={k: float(v) for k, v in parts.items()},
        start_objective_eur=float(start_breakdown.total_eur),
        statistics=statistics,
        warm_started=warm_started,
        terminal_value=terminal_value,
        warnings=[*task.warnings, *vehicle_target_warnings(task, result)],
    )
    return PlanningOutcome(
        task=task,
        plan=plan,
        result=result,
        breakdown=breakdown,
        solution=solution,
        optimization_solution=optimization_solution,
        energy_management_plan=instructions,
        thermal_plans=thermal,
    )
