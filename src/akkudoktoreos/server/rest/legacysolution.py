"""Read completed OHMRAKEL42 runs through the historical algorithm-specific GET contracts."""

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional
from weakref import ReferenceType, ref

from pydantic import Field, computed_field

from akkudoktoreos.core.emplan import PlanningRejection
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.server.rest.optimizecompatmodels import (
    ConfigOptimizationResponse,
    HourlyAppliance,
    HourlyForecast,
    HourlyInverter,
    HourlyOptimizationRequest,
    HourlyOptimizationResponse,
    LegacyStorage,
    PeakShavingThreshold,
)
from akkudoktoreos.utils.datetimeutil import DateTime

if TYPE_CHECKING:
    from akkudoktoreos.optimization.request.grid import TimeGrid
    from akkudoktoreos.optimization.solution import PlanningOutcome

_FORECAST_SERIES = (
    "pv_forecast_wh",
    "total_load",
    "electricity_price_per_wh",
    "feed_in_tariff_per_wh",
)


class Genetic0Parameters(PydanticBaseModel):
    """Equipment and forecasts accepted by hourly clients of 0.4.0rc3 and main."""

    ems: HourlyForecast
    pv_battery: Optional[LegacyStorage]
    ev: Optional[LegacyStorage]
    inverter: Optional[HourlyInverter]
    dishwasher: Optional[HourlyAppliance] = None
    temperature_forecast: Optional[list[Optional[float]]] = None
    start_solution: Optional[list[float]] = None

    @computed_field(json_schema_extra={"deprecated": True})
    def pv_akku(self) -> Optional[LegacyStorage]:
        """Historical name of the stationary battery."""
        return self.pv_battery

    @computed_field(json_schema_extra={"deprecated": True})
    def eauto(self) -> Optional[LegacyStorage]:
        """Historical name of the electric vehicle."""
        return self.ev


class LegacyRepresentationError(PlanningRejection):
    """A valid plan cannot be expressed truthfully by an older client."""


class Genetic0Solution(HourlyOptimizationResponse):
    """Hourly controls indexed from midnight and simulated values indexed from the start hour."""

    parameters: Genetic0Parameters
    peak_shaving_threshold_w: PeakShavingThreshold = None
    start_hour: int
    missing_forecast_slots: dict[str, list[int]] = Field(
        default_factory=dict, exclude_if=lambda missing: not missing
    )
    extra_data: None = None
    fitness_history: None = None
    fixed_seed: None = None


@dataclass(frozen=True)
class HourlySnapshot:
    """The arguments, result and associated report of the latest successful POST /optimize."""

    parameters: HourlyOptimizationRequest
    response: HourlyOptimizationResponse
    outcome: "PlanningOutcome"
    configured: Optional[ReferenceType["PlanningOutcome"]]

    @classmethod
    def published(
        cls,
        parameters: HourlyOptimizationRequest,
        response: HourlyOptimizationResponse,
        outcome: "PlanningOutcome",
        configured: Optional["PlanningOutcome"],
    ) -> "HourlySnapshot":
        """Capture the hourly run and the configured run current at its publication."""
        return cls(
            parameters, response, outcome, ref(configured) if configured is not None else None
        )

    def is_latest(self, configured: Optional["PlanningOutcome"]) -> bool:
        """Check whether a newer configured run has superseded this hourly run."""
        if self.configured is None:
            return configured is None
        return configured is not None and self.configured() is configured

    def solution(self) -> Genetic0Solution:
        """Build the historical GET response for this hourly run."""
        payload = self.response.model_dump(exclude_computed_fields=True)
        parameters = self.parameters.model_dump(exclude_computed_fields=True)
        # Neither of these display-only inputs participated in the run. Older clients reject a
        # temperature series of the wrong length and a genome with less than two elements.
        if self.parameters.temperature_forecast is not None and len(
            self.parameters.temperature_forecast
        ) != len(self.parameters.ems.pv_forecast_wh):
            parameters["temperature_forecast"] = None
        if self.parameters.start_solution is not None and len(self.parameters.start_solution) < 2:
            parameters["start_solution"] = None
        solution = Genetic0Solution.model_validate(
            {**payload, "parameters": parameters, "start_hour": self.outcome.task.grid.start.hour},
            extra="ignore",
        )
        solution.missing_forecast_slots = _numeric_forecasts(
            solution.parameters.ems,
            solution.start_hour,
            len(solution.ac_charge),
            solution.parameters.temperature_forecast,
        )
        return solution


def _numeric_forecasts(
    ems: HourlyForecast,
    first: int,
    last: int,
    temperatures: Optional[list[Optional[float]]],
) -> dict[str, list[int]]:
    """Keep midnight indices, documenting gaps in the unused prefix of historical float arrays."""
    gaps = {}
    series = []
    for name in _FORECAST_SERIES:
        values = getattr(ems, name)
        if isinstance(values, list):
            missing = [i for i, value in enumerate(values[:first]) if not math.isfinite(value)]
            if missing:
                gaps[name] = missing
                for i in missing:
                    values[i] = 0.0
            series.append(values)
    stop = next((i for i, row in enumerate(zip(*series)) if not all(map(math.isfinite, row))), None)
    if stop is not None:
        if stop < last:
            raise ValueError(
                "The historical forecast arrays require numeric values during planning."
            )
        for values in series:
            del values[stop:]
        if temperatures is not None:
            del temperatures[stop:]
    return gaps


def genetic_solution(outcome: "PlanningOutcome") -> ConfigOptimizationResponse:
    """Build a GENETIC response from the exact snapshot, also before publication by POST."""
    from akkudoktoreos.server.rest.optimizecompat import configured_response

    task = outcome.task
    if max(len(task.battery_ids), len(task.inverter_ids), len(task.vehicle_ids)) > 1:
        raise LegacyRepresentationError(
            "The historical format supports a single battery, inverter and vehicle."
        )
    if any(inverter.max_power_w == 0 for inverter in task.problem.inverters):
        raise LegacyRepresentationError(
            "The historical format requires positive inverter power; the available power is zero."
        )
    if any(
        storage.max_charge_power_w == 0
        for storage in (*task.problem.batteries, *task.problem.vehicles)
    ):
        raise LegacyRepresentationError(
            "The historical format requires positive storage charging power; the available power is zero."
        )
    if (
        (outcome.plan.battery_discharge_limit > 0) & (outcome.plan.battery_discharge_limit < 1)
    ).any():
        raise LegacyRepresentationError(
            "The historical binary discharge permission cannot express this power ceiling."
        )
    response = configured_response(outcome)
    response.missing_forecast_slots = _numeric_forecasts(
        response.parameters.ems,
        task.grid.first,
        task.grid.first + task.grid.control_slots,
        response.parameters.temperature_forecast,
    )
    return response


def _hour_groups(first: int, count: int, per_hour: int) -> list[slice]:
    starts = [0, *range(per_hour - first % per_hour, count, per_hour), count]
    return [slice(left, right) for left, right in zip(starts, starts[1:])]


def _hourly_control(values: list[Any], groups: list[slice], prefix: int) -> list[Any]:
    hours = []
    for group in groups:
        slots = values[group]
        if any(value != slots[0] for value in slots):
            raise ValueError("GENETIC0 cannot express a control change within an hour.")
        hours.append(slots[0])
    return [0] * prefix + hours


def _hourly_appliance_start(start: DateTime, grid: "TimeGrid") -> int:
    """Map a future appliance start to the historical elapsed hour index."""
    slot = grid.slot_of(start)
    if start.minute or start.second or slot < 0:
        raise ValueError("GENETIC0 requires an appliance start on a future hourly boundary.")
    per_hour = grid.slots_per_hour
    return grid.start.hour + (grid.first % per_hour + slot) // per_hour


def genetic0_solution(outcome: "PlanningOutcome") -> Genetic0Solution:
    """Convert a configured planning result to the historical hourly GET format."""
    source = genetic_solution(outcome)
    task, grid = outcome.task, outcome.task.grid
    if len(task.appliance_ids) > 1 or any(outcome.plan.battery_export.flat):
        raise ValueError(
            "GENETIC0 supports one appliance and has no battery grid-export instruction."
        )
    payload = source.model_dump(exclude_computed_fields=True)
    parameters = payload["parameters"]
    if task.appliance_ids:
        name = task.appliance_ids[0]
        appliance = source.parameters.home_appliances[0]
        if (
            len(source.appliance_starts[name]) > 1
            or appliance.consumption_wh is None
            or appliance.duration_h is None
            or appliance.time_windows
            or appliance.load_profile_power_w
        ):
            raise ValueError(
                "GENETIC0 requires an appliance with one fixed-duration, flat-power run."
            )
        parameters["dishwasher"] = appliance.model_dump(
            include={"device_id", "consumption_wh", "duration_h"}
        )
        parameters["dishwasher"]["time_windows"] = appliance.shared_time_windows

    prefix = grid.start.hour
    per_hour = grid.slots_per_hour
    groups = _hour_groups(grid.first, grid.control_slots, per_hour)
    for key in ("ac_charge", "dc_charge", "discharge_allowed", "ev_charge_hours_float"):
        if payload[key] is not None:
            payload[key] = _hourly_control(payload[key], groups, prefix)
    if payload["ev_obj"] is not None:
        ev = payload["ev_obj"]
        ev["charge_array"] = payload["ev_charge_hours_float"]
        ev["discharge_array"] = [0] * len(ev["charge_array"])
        ev["hours"] = len(ev["charge_array"])
    if task.appliance_ids and source.appliance_starts[task.appliance_ids[0]]:
        start = source.appliance_starts[task.appliance_ids[0]][0]
        payload["washingstart"] = _hourly_appliance_start(start, grid)

    _aggregate_result(payload["result"], groups, grid)
    _aggregate_forecasts(parameters, grid, payload.get("missing_forecast_slots", {}))
    return Genetic0Solution.model_validate(payload, extra="ignore")


def _aggregate_result(result: dict[str, Any], groups: list[slice], grid: "TimeGrid") -> None:
    prices = result["electricity_price"]
    imports = result["grid_consumption_wh_per_hour"]
    for key in (
        "load_wh_per_hour",
        "revenue_per_hour",
        "home_appliance_wh_per_hour",
        "costs_per_hour",
        "grid_consumption_wh_per_hour",
        "grid_feed_in_wh_per_hour",
        "losses_per_hour",
    ):
        result[key] = [sum(result[key][g]) for g in groups]
    for key in ("battery_soc_per_hour", "ev_soc_per_hour"):
        result[key] = [result[key][g.start] for g in groups]
    # Reproduce the hourly import bill even when the quarters have different prices. With
    # no import the time-weighted mean is a display price only.
    durations = [grid.first_slot_fraction, *([1.0] * (grid.control_slots - 1))]
    hourly_prices = []
    for group in groups:
        weights = imports[group] if sum(imports[group]) > 0 else durations[group]
        hourly_prices.append(sum(p * w for p, w in zip(prices[group], weights)) / sum(weights))
    result["electricity_price"] = hourly_prices


def _mean_temperature(values: list[Optional[float]]) -> Optional[float]:
    valid = [value for value in values if value is not None and math.isfinite(value)]
    return sum(valid) / len(valid) if valid else None


def _aggregate_forecasts(
    parameters: dict[str, Any], grid: "TimeGrid", missing_slots: dict[str, list[int]]
) -> None:
    ems = parameters["ems"]
    per_hour = grid.slots_per_hour
    prefix = grid.start.hour
    full_groups = _hour_groups(0, len(ems["pv_forecast_wh"]), per_hour)
    elapsed = grid.first // per_hour
    # GENETIC0 starts reading at the civil start hour, then advances by one per elapsed hour.
    # Collapse the two elapsed fall-back hours in the unused prefix. A skipped spring hour
    # has zero energy, and its zero-price placeholder is never used for a planned interval.
    past_hours: list[list[int]] = [[] for _ in range(prefix)]
    for i in range(elapsed):
        hour = grid.origin.add(hours=i).hour
        if hour < prefix:
            past_hours[hour].append(i)
    indexed_hours = {hour for repeated in past_hours for hour in repeated} | {elapsed}
    for name, missing in list(missing_slots.items()):
        civil_hours = {
            grid.origin.add(seconds=i * grid.interval_seconds).hour
            for i in missing
            if i // per_hour in indexed_hours
        }
        if civil_hours:
            missing_slots[name] = sorted(civil_hours)
        else:
            del missing_slots[name]
    temperatures = parameters["temperature_forecast"]
    if temperatures is not None:
        hourly_temperatures = [_mean_temperature(temperatures[g]) for g in full_groups]
        parameters["temperature_forecast"] = [
            _mean_temperature([hourly_temperatures[i] for i in indices]) for indices in past_hours
        ] + hourly_temperatures[elapsed:]
    for key in _FORECAST_SERIES:
        values = ems[key]
        if isinstance(values, list):
            energy = key in ("pv_forecast_wh", "total_load")
            hours = [
                sum(values[g]) if energy else sum(values[g]) / len(values[g]) for g in full_groups
            ]
            before = [
                sum(hours[i] for i in indices) / (1 if energy else max(1, len(indices)))
                for indices in past_hours
            ]
            ems[key] = before + hours[elapsed:]
