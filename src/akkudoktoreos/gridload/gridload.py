"""Grid load index: evaluates the measurements and holds the result.

``GridLoad.update`` runs as a periodic job. It brings the archive up to date, one day of
measurements at a time, and then derives the diagnosis of each connection, the range of the
transformer load and its forecast.
"""

import asyncio
import json
import math
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Optional

import numpy as np
import pandas as pd
from loguru import logger

from akkudoktoreos.core.coreabc import (
    ConfigMixin,
    MeasurementMixin,
    PredictionMixin,
    SingletonMixin,
)
from akkudoktoreos.gridload.archive import (
    QUARTER_S,
    TRANSFORMER,
    GridLoadArchive,
    kept_path,
    power_column,
    searched_column,
    slow_column,
    voltage_column,
)
from akkudoktoreos.gridload.connection import (
    PLAUSIBLE_V,
    Impedance,
    LoadSteps,
    find_load_steps,
    find_tap_changes,
    impedance_of,
    resample,
    sign_is_wrong,
    without_own_share,
)
from akkudoktoreos.gridload.gridloadsettings import (
    GridLoadCommonSettings,
    LocalTransformerSettings,
    MeasuredConnectionSettings,
)
from akkudoktoreos.gridload.transformer import (
    MAX_SEASON_GAP_DAYS,
    MIN_CHECK_ROWS,
    MIN_LEARNING_DAYS,
    SUN_INPUT,
    LearnedModel,
    LoadRange,
    TransformerData,
    assumed_range,
    failed_days,
    features,
    learn,
)
from akkudoktoreos.optimization.forecast import bounded_forecast_array
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime, to_duration

NOMINAL_V = 230.0
QUARTERS_PER_DAY = 96
# Days with measurements evaluated in one run; the past is caught up over several runs.
MAX_DAYS_PER_RUN = 14
# Readings before a day and after it that the search for tap changes needs [s].
CONTEXT_S = 2 * QUARTER_S
# Width of a sample [s]: the usual distance of the readings, within these limits.
MIN_SAMPLE_S, MAX_SAMPLE_S = 5.0, 60.0
# Readings with a longer usual distance are too seldom for load steps [s].
SLOW_SAMPLE_S = 75.0
# A measurement with fewer changes does not count for the distance of the readings.
MIN_CHANGES = 10
# A day without measurements counts as this part of one: even ten years of them fit into one run.
EMPTY_DAY_SHARE = 1.0 / 300.0
# Measurements that arrive up to this much later are still evaluated [quarter hours].
LATE_QUARTERS = 24
# A planning waits this long for an evaluation that it needs [s].
PLANNING_WAIT_S = 30.0
# If the clock is this far behind the archive [quarter hours], nothing is evaluated. Most clocks are
# right again after some minutes. After this time [s] the clock counts as right.
MAX_CLOCK_LAG = 4
CLOCK_TRUSTED_S = 86400.0
# Share of the samples a quarter hour needs for a mean value.
MIN_FILL = 0.5
# Load steps the impedance is taken from: the newest, so a new cable shows after some time.
MAX_STEPS = 1000
# A house counts in the learning if it has values in this share of the learned quarter hours.
MIN_HOUSE_COVERAGE = 0.8
# Oldest value that counts as the present [quarter hours].
MAX_AGE_QUARTERS = 4
# Without irradiance the sun at a clear sky counts: part of 1 kW/m2 with the sun overhead.
CLEAR_SKY = 1.1
# Shortest forecast; with a longer planning it reaches up to the end of the planning tail.
FORECAST_HOURS = 48
# Time between two writes of the archive [s]; a stop of EOS writes it too. After a crash the
# readings since then are evaluated again, but their irradiance is lost: EOS can not read it later.
SAVE_INTERVAL_S = 3600.0

ConnectionState = Literal["no_data", "collecting", "too_slow", "check_sign", "uncertain", "ready"]
# "off": only the display. "ending": switched off, but the last plan had surcharges.
# "waiting": no planning since it was switched on. "no_forecast": the last planning had no forecast
# of the load. "calm": no hour had a surcharge. "active": some had one.
PlanningState = Literal["off", "ending", "waiting", "no_forecast", "calm", "active"]
ModelState = Literal[
    "no_measurement", "check_measurement", "learning", "not_reliable", "other_season", "ready"
]


@dataclass(frozen=True)
class ConnectionResult:
    """Diagnosis of one grid connection.

    Attributes:
        name: Name of the connection in the settings.
        state: ``no_data``, ``collecting`` (too few load steps), ``too_slow`` (readings too seldom
            for load steps), ``check_sign`` (the voltage rises with the import, so the sign of the
            power is wrong), ``uncertain`` (the impedance has
            a large error) or ``ready``.
        impedance: Impedance of the connection.
        steps: Load steps found.
        tap_changes_per_day: Mean number of tap changes per day; None without an impedance.
        tap_size_v: Median size of the tap changes [V].
        last_tap_s: Time of the last tap change in seconds since the epoch.
        measured_until_s: End of the last quarter hour with a voltage in seconds since the epoch.
    """

    name: str
    state: ConnectionState
    impedance: Optional[Impedance] = None
    steps: int = 0
    tap_changes_per_day: Optional[float] = None
    tap_size_v: Optional[float] = None
    last_tap_s: Optional[float] = None
    measured_until_s: Optional[float] = None


@dataclass(frozen=True)
class LoadModel:
    """A learned model with the houses it reads; none for the forecast."""

    model: LearnedModel
    houses: tuple[str, ...] = ()


@dataclass(frozen=True)
class GridLoadResult:
    """Everything one evaluation gives.

    Attributes:
        evaluated_s: Time of the evaluation in seconds since the epoch.
        complete: Whether all stored measurements are evaluated.
        rated_power_kva: Rated power the loads refer to; None without one.
        transformer: Settings of the transformer this was evaluated with.
        connections: Diagnosis of each connection.
        model_state: State of the learning.
        learned_days: Days with a measurement at the transformer.
        model: Model with the houses, or without them if they do not help.
        forecast_model: Model that only needs the time and the sun.
        quarter: Number of the quarter hour of each value below.
        basis: Where the range comes from per quarter hour: 1 learned, 0 assumed, -1 none.
        load: Range of the transformer load [part of the rated power].
        measured: Measured load of the transformer, NaN without a measurement.
        forecast_quarter: Number of each quarter hour of the forecast.
        forecast: Expected load with its range; None without a reliable model.
    """

    evaluated_s: float
    complete: bool
    rated_power_kva: Optional[float] = None
    connections: tuple[ConnectionResult, ...] = ()
    model_state: ModelState = "no_measurement"
    learned_days: int = 0
    model: Optional[LoadModel] = None
    forecast_model: Optional[LoadModel] = None
    quarter: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    basis: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    load: Optional[LoadRange] = None
    measured: np.ndarray = field(default_factory=lambda: np.zeros(0))
    forecast_quarter: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    forecast: Optional[LoadRange] = None
    transformer: LocalTransformerSettings = field(default_factory=LocalTransformerSettings)


@dataclass(frozen=True)
class Place:
    """Where and in which time zone the houses are."""

    latitude: float
    longitude: float
    timezone: str

    def elevation_deg(self, quarter: np.ndarray) -> np.ndarray:
        """Return the height of the sun in the middle of quarter hours [degrees]."""
        from pvlib.solarposition import get_solarposition

        times = pd.to_datetime((quarter + 0.5) * QUARTER_S, unit="s", utc=True)
        return get_solarposition(times, self.latitude, self.longitude)["elevation"].to_numpy()

    def local(self, quarter: np.ndarray) -> pd.DatetimeIndex:
        """Return the local start of quarter hours."""
        return pd.to_datetime(quarter * QUARTER_S, unit="s", utc=True).tz_convert(self.timezone)

    def day(self, quarter: np.ndarray) -> np.ndarray:
        """Return the number of the local day of quarter hours.

        Without the time zone: in some of them midnight does not exist or comes twice on the day of
        a clock change.
        """
        naive = self.local(quarter).tz_localize(None).normalize()
        return naive.to_numpy().astype("datetime64[D]").astype(np.int64)


def _sum_of(
    readings: dict[str, tuple[np.ndarray, np.ndarray]],
    keys: list[str],
    grid: tuple[float, float, int],
    hold_s: float,
) -> np.ndarray:
    """Return the sum of several measurements on an even grid; NaN where one is missing."""
    start_s, step_s, count = grid
    total = np.zeros(count)
    for key in keys:
        times, values = readings[key]
        total = total + resample(times, values, start_s, step_s, count, hold_s)
    return total


def _quarter_means(values: np.ndarray, per_quarter: int) -> np.ndarray:
    """Return the mean of each quarter hour, NaN with less than half of the samples."""
    rows = values.reshape(-1, per_quarter)
    valid = np.isfinite(rows)
    count = valid.sum(axis=1)
    enough = count >= MIN_FILL * per_quarter
    means = np.full(len(rows), np.nan)
    means[enough] = np.where(valid, rows, 0.0).sum(axis=1)[enough] / count[enough]
    return means


def _usual_distance(readings: list[tuple[np.ndarray, np.ndarray]], share: float = 0.5) -> float:
    """Return the usual distance of two readings of the slowest of several measurements [s].

    Only the distance to a changed value counts, and a measurement that hardly changes does not:
    the export meter that repeats its 0 now and then is not late. One with few readings, most of
    them changed, is late.

    Args:
        readings: Times and values of each measurement.
        share: Share of the distances that are at most as long as the returned one.
    """
    distances = []
    for times, values in readings:
        changed = np.diff(values) != 0.0
        if changed.sum() >= MIN_CHANGES or changed.sum() > 0.5 * len(changed):
            distances.append(float(np.quantile(np.diff(times)[changed], share)))
    return max(distances, default=MAX_SAMPLE_S)


def _sample_width(readings: list[tuple[np.ndarray, np.ndarray]]) -> float:
    """Return the width of a sample that fits the slowest of several measurements [s]."""
    width = min(max(_usual_distance(readings), MIN_SAMPLE_S), MAX_SAMPLE_S)
    # A whole number of samples per quarter hour.
    return QUARTER_S / math.floor(QUARTER_S / width)


def evaluate_connection(
    settings: MeasuredConnectionSettings,
    readings: dict[str, tuple[np.ndarray, np.ndarray]],
    first: int,
    count: int,
    hold_s: float,
    dark: np.ndarray,
    known_steps: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return quarter-hour voltage and power, load steps and tap changes of a connection.

    The fifth array has a 1 for each quarter hour that was searched for tap changes. Without the
    impedance the own load would count as tap changes, so there is no search. The last array has a 1
    where the readings come too seldom for load steps and a 0 where they do not: a voltage that
    follows the power by minutes makes the impedance too low.

    Args:
        settings: The connection.
        readings: Times and values per measurement key, with the context before and after.
        first: Number of the first quarter hour.
        count: Number of quarter hours.
        hold_s: Longest time a reading holds [s].
        dark: Whether the sun is down, per quarter hour with the context.
        known_steps: Load steps of earlier days, one row each. With too few of them and of these
            quarter hours the impedance is unknown.
    """
    context = CONTEXT_S // QUARTER_S
    divisor = math.sqrt(3.0) if settings.voltage_reference == "phase_phase" else 1.0
    readings = dict(readings)
    for key in settings.voltage_keys:
        # Before the means: a failed reading of 0 V among others would give a plausible voltage.
        # It stays as unknown: the power of this moment is wrong as well, mostly.
        times, volts = readings[key]
        plausible = (volts >= PLAUSIBLE_V[0] * divisor) & (volts <= PLAUSIBLE_V[1] * divisor)
        readings[key] = times, np.where(plausible, volts, np.nan)
    power_keys = [*settings.import_power_keys, *settings.export_power_keys]
    sources = [readings[key] for key in (*settings.voltage_keys, *power_keys)]
    step_s = _sample_width(sources)
    # A source that only sends changes has long distances too.
    # One that is read seldom has no others.
    slow = _usual_distance(sources, 0.25) > SLOW_SAMPLE_S
    per_quarter = int(round(QUARTER_S / step_s))
    start_s = float((first - context) * QUARTER_S)
    grid = (start_s, step_s, (count + 2 * context) * per_quarter)
    phases = np.column_stack(
        [_sum_of(readings, [key], grid, hold_s) / divisor for key in settings.voltage_keys]
    )
    power = _sum_of(readings, settings.import_power_keys, grid, hold_s) - _sum_of(
        readings, settings.export_power_keys, grid, hold_s
    )
    voltage = phases.mean(axis=1)
    inside = slice(context * per_quarter, (context + count) * per_quarter)
    steps = find_load_steps(voltage, power, step_s, start_s, np.repeat(dark, per_quarter))
    if slow:
        steps = LoadSteps.empty()
    step_rows = np.column_stack([steps.time_s, steps.power_kw, steps.voltage_v])
    earlier = known_steps[known_steps[:, 0] < steps.time_s.min(initial=math.inf)]
    impedance = impedance_of(_newest_steps(np.concatenate([earlier, step_rows])))
    tap_rows: np.ndarray = np.zeros((0, 2))
    if impedance is not None:
        taps = find_tap_changes(without_own_share(phases, power, impedance), power, step_s)
        tap_rows = np.column_stack([start_s + taps.index * step_s, taps.size_v])
    low_s, high_s = first * QUARTER_S, (first + count) * QUARTER_S
    mean_voltage = _quarter_means(voltage[inside], per_quarter)
    too_slow = np.where(np.isfinite(mean_voltage), float(slow), np.nan)
    # So few readings that they give no value at all.
    times = readings[settings.voltage_keys[0]][0]
    found = np.bincount(
        (times[(times >= low_s) & (times < high_s)] // QUARTER_S).astype(np.int64) - first,
        minlength=count,
    )
    too_slow[np.isnan(mean_voltage) & (found > 0) & (found * hold_s < MIN_FILL * QUARTER_S)] = 1.0
    return (
        mean_voltage,
        _quarter_means(power[inside], per_quarter),
        step_rows[(step_rows[:, 0] >= low_s) & (step_rows[:, 0] < high_s)],
        tap_rows[(tap_rows[:, 0] >= low_s) & (tap_rows[:, 0] < high_s)],
        np.where(np.isfinite(mean_voltage) & (impedance is not None), 1.0, np.nan),
        too_slow,
    )


def _newest_steps(rows: np.ndarray) -> LoadSteps:
    newest = rows[-MAX_STEPS:]
    return LoadSteps(newest[:, 0], newest[:, 1], newest[:, 2])


def _differ(one: LocalTransformerSettings, other: LocalTransformerSettings) -> bool:
    """Return whether a value differs. ``!=`` also compares an id of each settings object."""
    return one.model_dump() != other.model_dump()


def _mean_of(series: list[np.ndarray]) -> np.ndarray:
    """Return the mean of several series; a missing value does not count."""
    values = np.array(series)
    known = np.isfinite(values)
    with np.errstate(invalid="ignore"):
        return np.where(known, values, 0.0).sum(axis=0) / known.sum(axis=0)


def _steps_of(archive: GridLoadArchive, name: str) -> np.ndarray:
    return archive.events.get(f"steps/{name}", np.zeros((0, 3)))


def diagnose(archive: GridLoadArchive, name: str) -> ConnectionResult:
    """Return the diagnosis of a connection from the archive."""
    slow = archive.column(slow_column(name))
    newest = slow[np.isfinite(slow)][-QUARTERS_PER_DAY:]
    mostly_slow = bool(newest.sum() > 0.5 * len(newest))
    measured = archive.quarter[np.isfinite(archive.column(voltage_column(name)))]
    if not len(measured):
        return ConnectionResult(name, "too_slow" if mostly_slow else "no_data")
    steps = _steps_of(archive, name)
    impedance = impedance_of(_newest_steps(steps))
    state: ConnectionState = "collecting"
    if impedance is not None:
        state = "ready" if impedance.reliable else "uncertain"
    elif sign_is_wrong(_newest_steps(steps)):
        state = "check_sign"
    if state in ("collecting", "uncertain") and mostly_slow:
        state = "too_slow"
    taps = archive.events.get(f"taps/{name}", np.zeros((0, 2)))
    days = float(np.nansum(archive.column(searched_column(name)))) / QUARTERS_PER_DAY
    return ConnectionResult(
        name=name,
        state=state,
        impedance=impedance,
        steps=len(steps),
        tap_changes_per_day=len(taps) / days if days >= 1.0 else None,
        tap_size_v=float(np.median(np.abs(taps[:, 1]))) if len(taps) else None,
        last_tap_s=float(taps[-1, 0]) if len(taps) else None,
        measured_until_s=float(measured[-1] + 1) * QUARTER_S,
    )


def _model_inputs(
    place: Place, quarter: np.ndarray, sun: np.ndarray, houses: Optional[np.ndarray] = None
) -> np.ndarray:
    local = place.local(quarter)
    return features(local.hour.to_numpy(), local.day_of_week.to_numpy() >= 5, sun, houses)


def _house_columns(archive: GridLoadArchive, houses: tuple[str, ...]) -> Optional[np.ndarray]:
    """Return voltage [% of 230 V] and own power [kW] of the houses, one row per quarter hour."""
    if not houses:
        return None
    return np.column_stack(
        [archive.column(voltage_column(name)) / NOMINAL_V * 100.0 for name in houses]
        + [archive.column(power_column(name)) / 1000.0 for name in houses]
    )


def _learn_from(
    archive: GridLoadArchive, place: Place, measured: np.ndarray, houses: tuple[str, ...]
) -> Optional[LoadModel]:
    model = learn(
        _model_inputs(
            place, archive.quarter, archive.column("sun"), _house_columns(archive, houses)
        ),
        measured,
        place.day(archive.quarter),
        place.local(archive.quarter).day_of_year.to_numpy(),
    )
    return None if model is None else LoadModel(model, houses)


def _in_season(model: LearnedModel, place: Place, quarter: np.ndarray) -> np.ndarray:
    days = place.local(quarter).day_of_year.to_numpy()
    known = {int(day): model.season_gap_days(int(day)) for day in np.unique(days)}
    return np.array([known[int(day)] <= MAX_SEASON_GAP_DAYS for day in days], dtype=bool)


def _filled(base: LoadRange, other: LoadRange, rows: np.ndarray) -> LoadRange:
    """Return a range with the values of another one in some rows."""
    base_expected = np.full(len(rows), np.nan) if base.expected is None else base.expected
    other_expected = np.full(len(rows), np.nan) if other.expected is None else other.expected
    return LoadRange(
        np.where(rows, other.low, base.low),
        np.where(rows, other.high, base.high),
        np.where(rows, other_expected, base_expected),
    )


def _transformer_data(
    transformer: LocalTransformerSettings, rated_power_kva: float
) -> TransformerData:
    return TransformerData(
        rated_power_kva=rated_power_kva,
        households=transformer.households,
        pv_kwp=transformer.pv_kwp,
        household_peak_kw=transformer.household_peak_kw,
        other_load_kw=transformer.other_load_kw,
        impedance_voltage_pct=transformer.impedance_voltage_pct,
        copper_loss_pct=transformer.copper_loss_pct,
        supply_voltage_pct=transformer.supply_voltage_pct,
        supply_tolerance_pct=transformer.supply_tolerance_pct,
    )


def _with_more_sun(model: LearnedModel, inputs: np.ndarray, data: TransformerData) -> LoadRange:
    """Return the learned range; with more sun than learned down to the assumed lower end."""
    found = model.predict(inputs)
    possible = assumed_range(data, inputs[:, SUN_INPUT])
    low = np.where(model.sunnier(inputs), np.minimum(found.low, possible.low), found.low)
    return LoadRange(low, found.high, found.expected)


def _forecast_load(
    model: LearnedModel,
    data: TransformerData,
    place: Place,
    quarter: np.ndarray,
    sun: np.ndarray,
) -> LoadRange:
    """Return the expected load, NaN where the model does not know the hour, sun or season."""
    inputs = _model_inputs(place, quarter, sun)
    known = model.covers(inputs) & _in_season(model, place, quarter)
    nothing = np.full(len(sun), np.nan)
    return _filled(LoadRange(nothing, nothing, nothing), _with_more_sun(model, inputs, data), known)


def evaluate(
    settings: GridLoadCommonSettings,
    archive: GridLoadArchive,
    place: Place,
    forecast_first: int,
    forecast_sun: np.ndarray,
    now_s: float,
    complete: bool,
) -> GridLoadResult:
    """Return diagnosis, load range and forecast from the archive.

    Args:
        settings: Settings of the grid load index.
        archive: Values per quarter hour.
        place: Location of the houses.
        forecast_first: Number of the first quarter hour of the forecast.
        forecast_sun: Irradiance forecast [kW/m2].
        now_s: Time of the evaluation in seconds since the epoch.
        complete: Whether all stored measurements are in the archive.
    """
    connections = tuple(diagnose(archive, name) for name in settings.connections)
    rated_kva = settings.transformer.rated_power_kva
    result = GridLoadResult(
        now_s, complete, rated_kva, connections, transformer=settings.transformer
    )
    quarter = archive.quarter
    if rated_kva is None or not len(quarter):
        return result
    measured = archive.column(TRANSFORMER) / 1000.0 / rated_kva
    sun = archive.column("sun")
    clear = CLEAR_SKY * np.sin(np.radians(np.clip(place.elevation_deg(quarter), 0.0, None)))
    data = _transformer_data(settings.transformer, rated_kva)
    basis = np.full(len(quarter), -1, dtype=np.int64)
    load = LoadRange(np.full(len(quarter), np.nan), np.full(len(quarter), np.nan))
    if data.households > 0 or data.other_load_kw > 0:
        ready = [c for c in connections if c.state == "ready" and c.impedance is not None]
        cleaned = [
            without_own_share(
                archive.column(voltage_column(c.name)),
                archive.column(power_column(c.name)),
                c.impedance,
            )
            for c in ready
            if c.impedance is not None
        ]
        voltage = _mean_of(cleaned) / NOMINAL_V * 100.0 if cleaned else None
        load = assumed_range(data, np.where(np.isfinite(sun), sun, clear), voltage)
        basis[:] = 0

    day = place.day(quarter)
    failed = failed_days(measured, day)
    shown, measured = measured, np.where(failed, np.nan, measured)
    usable = np.isfinite(measured) & np.isfinite(sun)
    learned_days = len(np.unique(day[usable]))
    result = replace(result, learned_days=learned_days, measured=shown, quarter=quarter)
    state: ModelState = "no_measurement"
    model: Optional[LoadModel] = None
    forecast_model: Optional[LoadModel] = None
    if np.isfinite(measured).any():
        state = "learning"
        forecast_model = _learn_from(archive, place, measured, ())
        houses = tuple(
            name
            for name in settings.connections
            if (
                np.isfinite(archive.column(voltage_column(name)))
                & np.isfinite(archive.column(power_column(name)))
            )[usable].sum()
            >= MIN_HOUSE_COVERAGE * max(int(usable.sum()), 1)
        )
        model = _learn_from(archive, place, measured, houses) if houses else None
        candidates = [m for m in (forecast_model, model) if m is not None]
        reliable = [m for m in candidates if m.model.reliable]
        if candidates:
            state = "not_reliable"
        if reliable:
            state = "ready"
        # The narrower model comes last and wins where it has values.
        for candidate in sorted(reliable, key=lambda m: -m.model.width):
            inputs = _model_inputs(place, quarter, sun, _house_columns(archive, candidate.houses))
            predicted = _with_more_sun(candidate.model, inputs, data)
            rows = candidate.model.covers(inputs) & _in_season(candidate.model, place, quarter)
            load = _filled(load, predicted, rows)
            basis[rows] = 1
        model = min(reliable or candidates, key=lambda m: m.model.width, default=None)
        if reliable and not _in_season(reliable[0].model, place, np.array([forecast_first]))[0]:
            state = "other_season"
        if forecast_model is not None and not forecast_model.model.reliable:
            forecast_model = None
    # After a wrong clock the archive can hold the irradiance of later quarter hours.
    basis[quarter >= forecast_first] = -1
    if failed[np.isfinite(shown)][-MIN_CHECK_ROWS:].any():
        state = "check_measurement"
    forecast: Optional[LoadRange] = None
    forecast_quarter = forecast_first + np.arange(len(forecast_sun), dtype=np.int64)
    if forecast_model is not None and len(forecast_sun):
        forecast = _forecast_load(forecast_model.model, data, place, forecast_quarter, forecast_sun)
    return replace(
        result,
        model_state=state,
        model=model,
        forecast_model=forecast_model,
        basis=basis,
        load=load,
        forecast_quarter=forecast_quarter,
        forecast=forecast,
    )


class GridLoad(SingletonMixin, ConfigMixin, MeasurementMixin, PredictionMixin):
    """Keeps the archive up to date and holds the last result."""

    def __init__(self) -> None:
        """Start without a result; the archive is read with the first update."""
        if hasattr(self, "_initialized"):
            return
        super().__init__()
        self._initialized = True
        self._archive: Optional[GridLoadArchive] = None
        self._archive_path: Optional[Path] = None
        self._update_lock = asyncio.Lock()
        self._rebuild = False
        self._saved_s = -math.inf
        self._unsaved = False
        self._clock_behind_since: Optional[float] = None
        self._planned: PlanningState = "waiting"
        self._evaluation: Optional[asyncio.Task[None]] = None
        self.result: Optional[GridLoadResult] = None

    def _path(self) -> Path:
        folder = self.config.general.data_output_path
        if folder is None:
            raise ValueError("The grid load index needs a data folder (general.data_folder_path).")
        return folder / "gridload.npz"

    def _signature(self, settings: GridLoadCommonSettings) -> str:
        """Return what the values of the archive depend on, per connection and transformer."""

        def units(keys: list[str]) -> dict[str, str]:
            return {key: str(self.measurement.measurement_channel(key).unit) for key in keys}

        sources: dict[str, Any] = {
            name: [
                connection.model_dump(mode="json"),
                units([*connection.import_power_keys, *connection.export_power_keys]),
            ]
            for name, connection in settings.connections.items()
        }
        transformer = settings.transformer
        load, feedback = transformer.load_power_keys, transformer.feedback_power_keys
        meter = [load, feedback, units([*load, *feedback])]
        general = self.config.general
        # One decimal is about 10 km: the sun sets there at almost the same time.
        place = [
            round(float(general.latitude or 0.0), 1),
            round(float(general.longitude or 0.0), 1),
        ]
        return json.dumps(
            {
                "connections": sources,
                "transformer": meter,
                "hold": settings.max_gap_seconds,
                "place": place,
            },
            sort_keys=True,
        )

    def missing_settings(self) -> list[str]:
        """Return the settings that are needed and not there."""
        settings = self.config.gridload
        missing = []
        if self.config.general.latitude is None or self.config.general.longitude is None:
            missing.append("general.latitude, general.longitude")
        if not settings.connections:
            missing.append("gridload.connections")
        for name, connection in settings.connections.items():
            if not connection.voltage_keys:
                missing.append(f"gridload.connections.{name}.voltage_keys")
            if not (connection.import_power_keys or connection.export_power_keys):
                missing.append(f"gridload.connections.{name}.import_power_keys")
        if settings.transformer.feedback_power_keys and not settings.transformer.load_power_keys:
            missing.append("gridload.transformer.load_power_keys")
        for key, quantity in settings.measurement_quantities.items():
            found = self.measurement.measurement_channel(key).quantity
            if found != quantity:
                missing.append(f"measurement.channels.{key}.quantity = {quantity}")
        return missing

    def request_rebuild(self) -> None:
        """Evaluate all stored measurements again from the next update on."""
        self._rebuild = True

    async def _readings(
        self, keys: list[str], start: DateTime, end: DateTime
    ) -> dict[str, tuple[np.ndarray, np.ndarray]]:
        """Return the readings of a period, powers in W."""
        readings = await self.measurement.valid_readings(keys, start, end)
        return {
            key: (
                times,
                values
                * (1000.0 if self.measurement.measurement_channel(key).unit == "kW" else 1.0),
            )
            for key, (times, values) in readings.items()
        }

    async def _sun(self, first: int, count: int) -> np.ndarray:
        """Return the irradiance of quarter hours [kW/m2], NaN where the prediction has none."""
        values = await bounded_forecast_array(
            self.prediction,
            key="weather_ghi",
            start_datetime=to_datetime(first * QUARTER_S, in_timezone="UTC"),
            end_datetime=to_datetime((first + count) * QUARTER_S, in_timezone="UTC"),
            interval=to_duration(QUARTER_S),
        )
        return np.clip(values, 0.0, None) / 1000.0

    async def _catch_up(
        self,
        settings: GridLoadCommonSettings,
        archive: GridLoadArchive,
        place: Place,
        now_quarter: int,
    ) -> bool:
        """Evaluate new measurements; return whether nothing is left to do."""
        first_record = await self.measurement.min_datetime()
        if first_record is None:
            return True
        oldest = now_quarter - settings.history_days * QUARTERS_PER_DAY
        first_reading = int(first_record.timestamp() // QUARTER_S)
        if archive.done_until is None:
            next_quarter = max(oldest, first_reading)
        else:
            # The last quarter hours are evaluated again: their context was not there yet, and some
            # measurements arrive late. But not those whose readings are deleted meanwhile.
            again = max(archive.done_until - LATE_QUARTERS, first_reading + 1)
            next_quarter = max(oldest, min(again, archive.done_until))
        days = 0.0
        while days < MAX_DAYS_PER_RUN:
            count = min(QUARTERS_PER_DAY, now_quarter - next_quarter)
            if count <= 0:
                return True
            found = await self._add_day(settings, archive, place, next_quarter, count)
            # Other measurements can be much older than those of the index.
            days += 1.0 if found else EMPTY_DAY_SHARE
            next_quarter += count
            await asyncio.sleep(0)  # the server answers in between
        return next_quarter >= now_quarter

    async def _add_day(
        self,
        settings: GridLoadCommonSettings,
        archive: GridLoadArchive,
        place: Place,
        first: int,
        count: int,
    ) -> bool:
        """Evaluate up to a day of measurements; return whether there were any."""
        readings = await self._readings(
            settings.measurement_keys,
            to_datetime(first * QUARTER_S - CONTEXT_S, in_timezone="UTC"),
            to_datetime((first + count) * QUARTER_S + CONTEXT_S, in_timezone="UTC"),
        )
        sun = await self._sun(first, count)
        if not any(len(times) for times, _ in readings.values()):
            return False

        def calculate() -> None:
            context = CONTEXT_S // QUARTER_S
            dark = place.elevation_deg(np.arange(first - context, first + count + context)) < 0.0
            values: dict[str, np.ndarray] = {"sun": sun}
            events: dict[str, np.ndarray] = {}
            for name, connection in settings.connections.items():
                voltage, power, steps, taps, searched, slow = evaluate_connection(
                    connection,
                    readings,
                    first,
                    count,
                    float(settings.max_gap_seconds),
                    dark,
                    _steps_of(archive, name),
                )
                values[voltage_column(name)], values[power_column(name)] = voltage, power
                values[searched_column(name)] = searched
                values[slow_column(name)] = slow
                events[f"steps/{name}"], events[f"taps/{name}"] = steps, taps
            transformer = settings.transformer
            if transformer.load_power_keys:
                keys = [*transformer.load_power_keys, *transformer.feedback_power_keys]
                step_s = _sample_width([readings[key] for key in keys])
                per_quarter = int(round(QUARTER_S / step_s))
                # With the context before, so a reading from before the first quarter hour holds.
                start_s = float((first - context) * QUARTER_S)
                grid = (start_s, step_s, (context + count) * per_quarter)
                hold_s = float(max(settings.max_gap_seconds, QUARTER_S))
                values[TRANSFORMER] = _quarter_means(
                    _sum_of(readings, transformer.load_power_keys, grid, hold_s)
                    - _sum_of(readings, transformer.feedback_power_keys, grid, hold_s),
                    per_quarter,
                )[context:]
            newest = max(times[-1] for times, _ in readings.values() if len(times))
            archive.add(first, values, events, int(newest // QUARTER_S) + 1)

        await asyncio.to_thread(calculate)
        return True

    async def _keep_irradiance(self, archive: GridLoadArchive, now_quarter: int) -> None:
        """Keep the irradiance of the last day where it is not known yet.

        EOS can not get it later, and the evaluation may not have reached this day or find no
        measurements in it.
        """
        first = now_quarter - QUARTERS_PER_DAY
        sun = await self._sun(first, QUARTERS_PER_DAY)
        known = archive.quarter[np.isfinite(archive.column("sun"))]
        sun[np.isin(first + np.arange(QUARTERS_PER_DAY), known)] = np.nan
        archive.add(first, {"sun": sun}, {})

    async def update(self) -> None:
        """Evaluate the measurements since the last run, if the index is enabled."""
        if not self.config.gridload.enabled:
            self.result = None
            return
        async with self._update_lock:
            await self._update()

    async def _update(self) -> None:
        if missing := self.missing_settings():
            logger.debug("The grid load index lacks settings: {}", missing)
            self.result = None
            return
        path = self._path()
        if self._archive is None or self._archive_path != path:
            try:
                self._archive = await asyncio.to_thread(GridLoadArchive.load, path)
            except OSError as error:
                logger.warning(
                    "The archive of the grid load index can not be read now. Nothing is evaluated, "
                    "so that it is not overwritten: {}",
                    error,
                )
                self._archive, self.result = None, None
                return
            self._archive_path = path
        archive = self._archive
        # One copy for the whole run: the settings can change meanwhile.
        settings = self.config.gridload.model_copy(deep=True)
        await self._restart_if_needed(settings, archive)
        place = self._place()
        now_s = to_datetime().timestamp()
        now_quarter = int(now_s // QUARTER_S)
        if self._clock_is_behind(archive, now_quarter):
            return
        if (archive.end() or 0) > now_quarter + MAX_CLOCK_LAG:
            # Was the clock wrong before or is it now? If it is now, these values are right.
            kept = kept_path(path, "ahead")
            if not await self._save(archive, kept):
                return
            logger.warning(
                "The archive of the grid load index has values after the present time. They are "
                "removed, a copy is kept as {}",
                kept,
            )
        archive.drop_from(now_quarter)
        self._unsaved = True
        complete = await self._catch_up(settings, archive, place, now_quarter)
        await self._keep_irradiance(archive, now_quarter)
        forecast_sun = await self._forecast_sun(now_quarter)

        def finish() -> GridLoadResult:
            archive.keep_newest(settings.history_days * QUARTERS_PER_DAY)
            return evaluate(settings, archive, place, now_quarter, forecast_sun, now_s, complete)

        self.result = await asyncio.to_thread(finish)
        if complete and 0.0 <= now_s - self._saved_s < SAVE_INTERVAL_S:
            return
        if await self._save(archive, path):
            self._saved_s = now_s if complete else -math.inf

    async def _save(self, archive: GridLoadArchive, path: Path) -> bool:
        """Write the archive; return whether that worked."""
        try:
            await asyncio.to_thread(archive.save, path)
        except OSError as error:
            logger.warning("The archive of the grid load index can not be written: {}", error)
            return False
        self._unsaved = False
        return True

    async def save(self) -> None:
        """Write the archive when EOS stops, if there is something new."""
        async with self._update_lock:
            if self._unsaved and self._archive is not None and self._archive_path is not None:
                await self._save(self._archive, self._archive_path)

    def _clock_is_behind(self, archive: GridLoadArchive, now_quarter: int) -> bool:
        """Return whether the clock can not be right, because the archive is already further.

        A computer without a clock battery starts in the past until it has the time from the
        network. If the clock stays like this for a day, it was ahead before.
        """
        end = archive.end()
        if end is None or now_quarter >= end - MAX_CLOCK_LAG:
            self._clock_behind_since = None
            return False
        if self._clock_behind_since is None:
            self._clock_behind_since = time.monotonic()
            logger.warning(
                "The clock is behind the last evaluation of the grid load index. Nothing is "
                "evaluated until it is right, for a day at most."
            )
        return time.monotonic() - self._clock_behind_since < CLOCK_TRUSTED_S

    def _place(self) -> Place:
        general = self.config.general
        return Place(
            float(general.latitude or 0.0), float(general.longitude or 0.0), str(general.timezone)
        )

    async def _forecast_sun(self, first: int) -> np.ndarray:
        """Return the predicted irradiance from a quarter hour on up to the end of the planning."""
        optimization = self.config.optimization
        planned_hours = (optimization.horizon_hours or 0) + (optimization.tail_horizon_hours or 0)
        return await self._sun(first, max(FORECAST_HOURS, planned_hours + 1) * 4)

    async def planning_surcharges(
        self, starts_s: np.ndarray, slot_s: float
    ) -> Optional[tuple[np.ndarray, np.ndarray]]:
        """Return the surcharges of a planning that starts now, None if there are none.

        After a start of EOS, and with other settings of the transformer, it waits some time for the
        evaluation. The forecast is made again: the index can run before the weather is there.

        Args:
            starts_s: Start of each slot in seconds since the epoch.
            slot_s: Length of a slot [s].
        """
        settings = self.config.gridload
        if not (settings.enabled and settings.planning.enabled):
            self._planned = "waiting"
            return None
        before, self._planned = self._planned, "no_forecast"
        if missing := self.missing_settings():
            self._log_unchanged_plan(before, f"settings are missing ({', '.join(missing)})")
            return None
        if self.result is None or _differ(self.result.transformer, settings.transformer):
            await self._evaluate_soon()
        await self._update_forecast()
        found = self.surcharges(starts_s, slot_s)
        if found is None:
            self._log_unchanged_plan(before, "there is no learned forecast for this time")
            return None
        self._planned = "active" if found[0].any() or found[1].any() else "calm"
        return found if self._planned == "active" else None

    def _log_unchanged_plan(self, before: PlanningState, reason: str) -> None:
        """Log that the surcharges are replaced by none, once until there are some again."""
        if before != "no_forecast":
            logger.warning("The grid load does not change the plan: {}", reason)

    async def _evaluate_soon(self) -> None:
        """Evaluate now, but go on after some time: the evaluation then ends in the background."""
        if self._evaluation is None or self._evaluation.done():
            self._evaluation = asyncio.create_task(self.update())
        done, _ = await asyncio.wait({self._evaluation}, timeout=PLANNING_WAIT_S)
        for evaluation in done:
            evaluation.result()

    async def _update_forecast(self) -> None:
        """Forecast the load again with the newest weather prediction."""
        settings = self.config.gridload
        first = int(to_datetime().timestamp() // QUARTER_S)
        sun = await self._forecast_sun(first)
        # An evaluation can have ended meanwhile.
        result = self.result
        if result is None or result.forecast_model is None or result.rated_power_kva is None:
            return
        if _differ(result.transformer, settings.transformer):
            # The evaluation with the new settings takes longer.
            self.result = replace(result, forecast=None)
            return
        quarter = first + np.arange(len(sun), dtype=np.int64)
        # The percentages refer to the rated power of the evaluation.
        data = _transformer_data(settings.transformer, result.rated_power_kva)
        forecast = _forecast_load(result.forecast_model.model, data, self._place(), quarter, sun)
        self.result = replace(result, forecast_quarter=quarter, forecast=forecast)

    async def _restart_if_needed(
        self, settings: GridLoadCommonSettings, archive: GridLoadArchive
    ) -> None:
        """Evaluate the stored measurements again if the user wants it or the sources changed."""
        signature = self._signature(settings)
        if not self._rebuild and archive.signature == signature:
            return
        new = json.loads(signature)
        old = json.loads(archive.signature) if archive.signature else {}
        old_connections = old.get("connections", {})
        connections = {
            name
            for name, source in new["connections"].items()
            if old_connections.get(name) == source
        }
        transformer = old.get("transformer") == new["transformer"]
        same_place = old.get("place") == new["place"]
        archive.restart(signature, connections, transformer, place=same_place)
        self._rebuild = False
        self._saved_s = -math.inf

    def surcharges(
        self, starts_s: np.ndarray, slot_s: float
    ) -> Optional[tuple[np.ndarray, np.ndarray]]:
        """Return the surcharges of the planning on import and export per slot [EUR/Wh].

        A slot without a forecast has no surcharge.

        Args:
            starts_s: Start of each slot in seconds since the epoch.
            slot_s: Length of a slot [s].

        Returns:
            Import and export surcharge, None if the planning does not use the load or no slot has
            a forecast.
        """
        planning = self.config.gridload.planning
        result = self.result
        if not (self.config.gridload.enabled and planning.enabled) or result is None:
            return None
        if result.forecast is None or result.forecast.expected is None:
            return None
        expected = dict(
            zip(result.forecast_quarter.tolist(), result.forecast.expected.tolist(), strict=True)
        )
        quarters = max(int(round(slot_s / QUARTER_S)), 1)
        load = np.full(len(starts_s), np.nan)
        for slot, start in enumerate(starts_s):
            first = int(start // QUARTER_S)
            values = [expected.get(first + offset, math.nan) for offset in range(quarters)]
            finite = [value for value in values if math.isfinite(value)]
            if finite:
                load[slot] = sum(finite) / len(finite)
        if not np.isfinite(load).any():
            return None
        load = np.nan_to_num(load)
        return (
            _surcharge(load, planning.load_threshold_pct, planning.import_surcharge_eur_per_kwh),
            _surcharge(
                -load, planning.feedback_threshold_pct, planning.export_surcharge_eur_per_kwh
            ),
        )

    def status(self) -> dict[str, Any]:
        """Return the state of the index for the REST interface."""
        settings = self.config.gridload
        status: dict[str, Any] = {
            "enabled": settings.enabled,
            "missing_settings": self.missing_settings() if settings.enabled else [],
            "timezone": self.config.general.timezone,
            "evaluated_at": None,
            "complete": False,
            "connections": {},
            "transformer": None,
        }
        result = self.result
        if not settings.enabled or result is None:
            return status
        status["evaluated_at"] = _utc(result.evaluated_s)
        status["complete"] = result.complete
        status["connections"] = {c.name: _connection_status(c) for c in result.connections}
        status["transformer"] = self._transformer_status(result)
        return status

    def _planning_state(self) -> PlanningState:
        if self.config.gridload.planning.enabled:
            return self._planned
        return "ending" if self._planned == "active" else "off"

    def _transformer_status(self, result: GridLoadResult) -> dict[str, Any]:
        settings = self.config.gridload
        model = result.model
        status: dict[str, Any] = {
            "rated_power_kva": result.rated_power_kva,
            "model_state": result.model_state,
            "learned_days": result.learned_days,
            "needed_days": MIN_LEARNING_DAYS,
            "houses": list(model.houses) if model else [],
            "range_width_pct": _pct(model.model.width) if model else None,
            "coverage_pct": _pct(model.model.coverage) if model else None,
            "forecast_coverage_pct": (
                _pct(result.forecast_model.model.coverage) if result.forecast_model else None
            ),
            "basis": None,
            "time": None,
            "load_min_pct": None,
            "load_max_pct": None,
            "load_expected_pct": None,
            "load_measured_pct": None,
            "assessment": "unknown",
            "planning": self._planning_state(),
        }
        if result.load is None:
            return status
        now_quarter = int(result.evaluated_s // QUARTER_S)
        rows = np.flatnonzero(
            (result.basis >= 0) & (result.quarter >= now_quarter - MAX_AGE_QUARTERS)
        )
        if not len(rows):
            return status
        row = int(rows[-1])
        low, high = float(result.load.low[row]), float(result.load.high[row])
        learned = result.basis[row] == 1
        status.update(
            basis="learned" if learned else "assumed",
            time=_utc(float(result.quarter[row]) * QUARTER_S),
            load_min_pct=_pct(low),
            load_max_pct=_pct(high),
            load_expected_pct=(
                None if result.load.expected is None else _pct(float(result.load.expected[row]))
            ),
            load_measured_pct=_pct(float(result.measured[row])),
        )
        if learned:
            status["assessment"] = assess(
                low,
                high,
                settings.planning.load_threshold_pct / 100.0,
                settings.planning.feedback_threshold_pct / 100.0,
            )
        return status

    def history(self, hours: int) -> list[dict[str, Any]]:
        """Return the range of the load per quarter hour of the last hours."""
        result = self.result
        if not self.config.gridload.enabled or result is None or result.load is None:
            return []
        first = int(result.evaluated_s // QUARTER_S) - hours * 4
        return [
            {
                "time": _utc(float(result.quarter[row]) * QUARTER_S),
                "basis": "learned" if result.basis[row] == 1 else "assumed",
                **_range_row(result.load, int(row)),
                "load_measured_pct": _pct(float(result.measured[row])),
            }
            for row in np.flatnonzero((result.quarter >= first) & (result.basis >= 0))
        ]

    def forecast(self) -> list[dict[str, Any]]:
        """Return the expected load per quarter hour of the next days."""
        result = self.result
        if not self.config.gridload.enabled or result is None or result.forecast is None:
            return []
        if result.forecast.expected is None:
            return []
        return [
            {
                "time": _utc(float(result.forecast_quarter[row]) * QUARTER_S),
                **_range_row(result.forecast, int(row)),
            }
            for row in np.flatnonzero(np.isfinite(result.forecast.expected))
        ]


def _surcharge(load: np.ndarray, threshold_pct: float, full_eur_per_kwh: float) -> np.ndarray:
    """Return a surcharge that rises from the threshold to its full value at 100 % [EUR/Wh]."""
    threshold = threshold_pct / 100.0
    return np.clip((load - threshold) / (1.0 - threshold), 0.0, 1.0) * full_eur_per_kwh / 1000.0


def assess(low: float, high: float, load_limit: float, feedback_limit: float) -> str:
    """Return what a learned range says.

    One of ``high_load``, ``high_feedback``, ``normal`` or ``possible``.

    ``possible`` means that the range reaches beyond a limit but does not lie beyond it.
    """
    if low > load_limit:
        return "high_load"
    if high < -feedback_limit:
        return "high_feedback"
    if high <= load_limit and low >= -feedback_limit:
        return "normal"
    return "possible"


def _utc(seconds: float) -> str:
    return to_datetime(seconds, in_timezone="UTC", as_string=True)


def _pct(value: float) -> Optional[float]:
    return round(value * 100.0, 1) if math.isfinite(value) else None


def _range_row(load: LoadRange, row: int) -> dict[str, Any]:
    expected = math.nan if load.expected is None else float(load.expected[row])
    return {
        "load_min_pct": _pct(float(load.low[row])),
        "load_max_pct": _pct(float(load.high[row])),
        "load_expected_pct": _pct(expected),
    }


def _connection_status(connection: ConnectionResult) -> dict[str, Any]:
    impedance = connection.impedance

    def rounded(value: Optional[float], digits: int) -> Optional[float]:
        return None if value is None else round(value, digits)

    def at(seconds: Optional[float]) -> Optional[str]:
        return None if seconds is None else _utc(seconds)

    return {
        "state": connection.state,
        "load_steps": connection.steps,
        "volt_per_kw": rounded(impedance.volt_per_kw if impedance else None, 4),
        "volt_per_kw_error": rounded(impedance.error_volt_per_kw if impedance else None, 4),
        "ohm_per_phase": rounded(impedance.ohm_per_phase(NOMINAL_V) if impedance else None, 4),
        "tap_changes_per_day": rounded(connection.tap_changes_per_day, 1),
        "tap_change_size_v": rounded(connection.tap_size_v, 1),
        "last_tap_change_at": at(connection.last_tap_s),
        "measured_until": at(connection.measured_until_s),
    }
