"""Forecasts, measurements and plans, prepared for an overview of the coming days.

``GET /v1/prediction/overview`` answers with everything a forecast page needs in one read-only
call: the forecasts of PV, load, price and weather, the measured values next to them, how far
the forecasts were off on the past days, and the plan of the latest optimization (battery and
heat). The data is read from the prediction and measurement containers of this process, never
through HTTP.

Nothing is configured here. Every name comes from the EOS configuration: the meters from
``measurement.*_emr_keys``, the batteries and heat sources from ``devices``, the thermal zones
from ``thermal`` and the PV strings from ``pvforecast``. A section whose data is missing is left
out (``null``), so a system without heat pump or without measurements gets a smaller answer, never
an invented one. ``notes`` say why a section is missing or incomplete: not set up, no data yet, no
plan yet, no meters or no readings, and for the heat plan what the last run reported. The heat
section also carries the running and the next stored absence while the presence forecast is in use.

Series are lists of ``[unix time in milliseconds, value]``. A time is the start of the interval
the value is valid for.
"""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
from loguru import logger
from pydantic import Field

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.coreabc import (
    get_config,
    get_ems,
    get_measurement,
    get_prediction,
)
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.devices.devicesabc import BatteryOperationMode
from akkudoktoreos.prediction.presence import PresenceHistory
from akkudoktoreos.prediction.pvakkuadapt import PVForecastAdaptiveAkkudoktor
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    start_of_day,
    to_datetime,
    to_duration,
)

Point = tuple[int, float]
"""``[unix time in milliseconds, value]``."""

HOUR = pd.Timedelta(hours=1)
EPOCH = pd.Timestamp(0, tz="UTC")
# An hour without sun in the forecast counts as night when the plant also measures about nothing
# (inverter standby), so the night does not water down the accuracy of a PV forecast.
NIGHT_POWER_W = 5.0
# The residual-load price model writes its quantiles next to its data; older ones are not shown.
PRICE_BAND_MAX_AGE = pd.Timedelta(hours=3)
PRICE_BAND_PROVIDER = "ElecPriceResidualLoad"
PRICE_BAND_LEVELS = ("0.1", "0.25", "0.5", "0.75", "0.9")
PRICE_BAND_FILE = Path("elecprice_residualload") / "uncertainty.json"
ADAPTIVE_PV_PROVIDER = "PVForecastAdaptiveAkkudoktor"
# Battery modes that are named first when a slot shows more than one.
MODE_PRIORITY = ("FORCED_CHARGE", "FORCED_DISCHARGE", "NON_EXPORT")
DEFAULT_MODE = "self_consumption"
# The measured series of the plan pages are drawn per quarter hour.
SAMPLE_INTERVAL = "15min"


class PredictionAccuracy(PydanticBaseModel):
    """How far a forecast was off from the measurement, hour by hour."""

    mean_abs_error: float = Field(
        description="Mean absolute error per hour, in the unit of the series."
    )
    bias: float = Field(
        description="Mean error per hour: forecast minus measurement; positive means too high."
    )
    samples: int = Field(description="Number of hours compared.")
    mean_measured: float = Field(description="Mean of the measured values of these hours.")


class PredictionDayEnergy(PydanticBaseModel):
    """Forecast energy of one local day."""

    day: int = Field(description="Start of the local day [unix ms].")
    forecast_kwh: float = Field(description="Forecast energy of the day [kWh].")
    without_learning_kwh: Optional[float] = Field(
        default=None, description="Forecast energy without adaptive learning [kWh]."
    )
    complete: bool = Field(description="True if the forecast covers every hour of the day.")


class PredictionPVFactor(PydanticBaseModel):
    """What the adaptive PV forecast has learned for one PV string."""

    name: str = Field(description="Name of the plane, else its measurement key.")
    gain: float = Field(description="Learned factor; 1.0 means the weather forecast fits.")
    days: Optional[float] = Field(default=None, description="Days of training.")
    curtailed: bool = Field(description="Curtailment is possible for this string.")


class PredictionPVLead(PydanticBaseModel):
    """Mean absolute error of the whole plant for one forecast lead time."""

    lead_minutes: int = Field(description="Lead time of the forecast [minutes].")
    without_learning_w: Optional[float] = Field(
        default=None, description="Error without learning [W]."
    )
    with_learning_w: Optional[float] = Field(default=None, description="Error with learning [W].")


class PredictionPVLearning(PydanticBaseModel):
    """State of the adaptive PV forecast; only present while that provider is in use."""

    state: str = Field(description="State code of the provider, e.g. learning or active.")
    message: Optional[str] = Field(default=None, description="Status message of the provider.")
    training_days: Optional[float] = Field(default=None, description="Days the model has learned.")
    minimum_training_days: Optional[int] = Field(
        default=None, description="Days needed before the model is used."
    )
    metrics_window_days: Optional[int] = Field(
        default=None, description="Days the lead time errors are averaged over."
    )
    factors: list[PredictionPVFactor] = Field(
        default_factory=list, description="Factor per PV string."
    )
    leads: list[PredictionPVLead] = Field(default_factory=list, description="Error per lead time.")


class PredictionPV(PydanticBaseModel):
    """PV power forecast and measurement."""

    forecast: list[Point] = Field(description="Forecast AC power [W].")
    forecast_without_learning: Optional[list[Point]] = Field(
        default=None, description="Forecast AC power without adaptive learning [W]."
    )
    measured: Optional[list[Point]] = Field(
        default=None, description="Measured mean power per hour [W], from the PV meters."
    )
    daily: list[PredictionDayEnergy] = Field(description="Forecast energy per day from today on.")
    measured_today_kwh: Optional[float] = Field(
        default=None, description="Measured energy of today so far [kWh]."
    )
    accuracy: Optional[PredictionAccuracy] = Field(
        default=None, description="Forecast against measurement on the past days [W]."
    )
    accuracy_without_learning: Optional[PredictionAccuracy] = Field(
        default=None, description="The same for the forecast without learning [W]."
    )
    learning: Optional[PredictionPVLearning] = Field(
        default=None, description="Adaptive learning, only with that provider."
    )


class PredictionLoad(PydanticBaseModel):
    """Load power forecast and measurement."""

    forecast: list[Point] = Field(description="Forecast load power [W].")
    band: Optional[list[tuple[int, int, int]]] = Field(
        default=None,
        description="Usual spread of the load: [unix ms, low, high] [W], from the standard deviation.",
    )
    measured: Optional[list[Point]] = Field(
        default=None, description="Measured mean power per hour [W], from the load meters."
    )
    daily: list[PredictionDayEnergy] = Field(description="Forecast energy per day from today on.")
    measured_today_kwh: Optional[float] = Field(
        default=None, description="Measured energy of today so far [kWh]."
    )
    accuracy: Optional[PredictionAccuracy] = Field(
        default=None, description="Forecast against measurement on the past days [W]."
    )


class PredictionPriceDay(PydanticBaseModel):
    """Lowest, highest and mean price of one local day [ct/kWh]."""

    day: int = Field(description="Start of the local day [unix ms].")
    lowest: float = Field(description="Lowest hourly price.")
    lowest_at: int = Field(description="Start of the cheapest hour [unix ms].")
    highest: float = Field(description="Highest hourly price.")
    highest_at: int = Field(description="Start of the most expensive hour [unix ms].")
    mean: float = Field(description="Mean of the hourly prices.")


class PredictionPriceBand(PydanticBaseModel):
    """Spread of the price forecast per hour, as gross price in ct/kWh."""

    time: int = Field(description="Start of the hour [unix ms].")
    p10: float = Field(description="10 % quantile.")
    p25: float = Field(description="25 % quantile.")
    p50: float = Field(description="Median.")
    p75: float = Field(description="75 % quantile.")
    p90: float = Field(description="90 % quantile.")
    point: float = Field(description="Point forecast.")


class PredictionPrice(PydanticBaseModel):
    """Electricity price forecast, including fees as EOS plans with it."""

    unit: str = Field(default="ct/kWh", description="Unit of all prices.")
    price: list[Point] = Field(description="Purchase price from the grid.")
    now: Optional[float] = Field(default=None, description="Price valid now.")
    feed_in: Optional[list[Point]] = Field(default=None, description="Feed-in tariff.")
    grid_fee: Optional[list[Point]] = Field(default=None, description="Consumption fee per kWh.")
    band: Optional[list[PredictionPriceBand]] = Field(
        default=None, description="Uncertainty of the estimated prices; only with a price model."
    )
    estimated_from: Optional[int] = Field(
        default=None, description="First hour that is estimated, not published [unix ms]."
    )
    estimate_beyond_horizon: Optional[list[Point]] = Field(
        default=None, description="Point estimate after the end of the price series."
    )
    daily: list[PredictionPriceDay] = Field(description="Cheapest and most expensive hour per day.")


class PredictionBattery(PydanticBaseModel):
    """Charge level of one battery, measured and planned."""

    battery_id: str = Field(description="Device id in the EOS configuration.")
    measured: Optional[list[Point]] = Field(default=None, description="Measured charge level [%].")
    planned: Optional[list[Point]] = Field(default=None, description="Planned charge level [%].")
    modes: Optional[list[tuple[int, str]]] = Field(
        default=None,
        description="Planned operation mode per slot: [unix ms, mode], e.g. forced_charge.",
    )
    current: Optional[float] = Field(default=None, description="Latest measured charge level [%].")
    min_soc: Optional[float] = Field(
        default=None, description="Configured minimum charge level [%]."
    )
    max_soc: Optional[float] = Field(
        default=None, description="Configured maximum charge level [%]."
    )
    grid_charge_from: Optional[int] = Field(
        default=None, description="First planned slot of charging from the grid [unix ms]."
    )
    grid_charge_until: Optional[int] = Field(
        default=None,
        description="End of the last planned slot of charging from the grid [unix ms].",
    )


class PredictionPlan(PydanticBaseModel):
    """Figures of the latest optimization."""

    generated_at: int = Field(description="Time of the optimization [unix ms].")
    slot_seconds: int = Field(description="Length of a plan slot [s].")
    horizon_hours: float = Field(description="Hours the plan covers.")
    grid_import_kwh: Optional[float] = Field(
        default=None, description="Energy bought from the grid over the horizon [kWh]."
    )
    total_costs_amt: float = Field(description="Total costs over the horizon [currency].")


class PredictionBatteryPlan(PydanticBaseModel):
    """Batteries and the plan they follow."""

    batteries: list[PredictionBattery] = Field(description="One entry per configured battery.")
    plan: Optional[PredictionPlan] = Field(
        default=None, description="Latest optimization; missing before the first run."
    )


class PredictionWeather(PydanticBaseModel):
    """Weather forecast the planning is based on."""

    temperature_forecast: Optional[list[Point]] = Field(
        default=None, description="Air temperature [°C]."
    )
    temperature_measured: Optional[list[Point]] = Field(
        default=None, description="Measured outdoor temperature [°C], per hour."
    )
    clouds: Optional[list[Point]] = Field(default=None, description="Cloud cover [%].")
    irradiation: Optional[list[Point]] = Field(
        default=None, description="Global horizontal irradiation [W/m²]."
    )
    accuracy: Optional[PredictionAccuracy] = Field(
        default=None, description="Temperature forecast against measurement [K]."
    )


class PredictionHeatZone(PydanticBaseModel):
    """One thermal zone with the heat source that heats it."""

    zone_id: str = Field(description="Thermal zone id.")
    source_id: Optional[str] = Field(default=None, description="Heat source id, if known.")
    room_measured: Optional[list[Point]] = Field(
        default=None, description="Measured room temperature [°C]."
    )
    room_target: list[Point] = Field(description="Planned room temperature per slot [°C].")
    power_planned: Optional[list[Point]] = Field(
        default=None, description="Planned electric power of the heat source [W]."
    )
    power_measured: Optional[list[Point]] = Field(
        default=None, description="Measured electric power of the heat source [W]."
    )
    presence: Optional[list[Point]] = Field(
        default=None, description="Probability that someone is there [%]."
    )
    defrost: Optional[list[tuple[int, float, float]]] = Field(
        default=None,
        description="Defrost per slot: [unix ms, probability [%], extra electric power [W]].",
    )


class PredictionAbsence(PydanticBaseModel):
    """One stored absence of the residents."""

    id: str = Field(description="Id of the absence.")
    label: Optional[str] = Field(default=None, description="Name given to the absence.")
    start: int = Field(description="Start of the absence [unix ms].")
    end: Optional[int] = Field(
        default=None, description="End of the absence [unix ms]; missing until back home."
    )
    zone_ids: list[str] = Field(
        default_factory=list, description="Thermal zones concerned; empty means all."
    )


class PredictionAbsences(PydanticBaseModel):
    """The stored absences that matter now: the running one and the next one."""

    active: Optional[PredictionAbsence] = Field(
        default=None, description="Absence that is running now."
    )
    next: Optional[PredictionAbsence] = Field(
        default=None, description="The next absence that has not started."
    )


class PredictionHeat(PydanticBaseModel):
    """Heat of the heat sources in ``devices``; ``zones`` is empty when the last run planned none."""

    zones: list[PredictionHeatZone] = Field(
        description="One entry per planned zone; empty when the last run planned no heat."
    )
    absences: Optional[PredictionAbsences] = Field(
        default=None,
        description="Stored absences; missing unless the presence forecast is in use.",
    )


class PredictionNote(PydanticBaseModel):
    """Why a part of the overview is missing or incomplete.

    ``code`` is stable: ``not_configured`` (EOS has nothing set up for the section),
    ``no_data`` (set up, but no data yet), ``no_plan`` (no optimization run with a plan yet),
    ``measurement_not_configured`` (no meter in the configuration), ``no_measurements`` (meters
    configured, but no readings), and the heat plan codes of the last run ``thermal_not_planned``,
    ``thermal_heat_plan_failed`` and ``thermal_protection_violated``.
    """

    section: str = Field(
        description="Part the note is about: pv, load, price, battery, weather, heat or days."
    )
    code: str = Field(description="Stable identifier of the reason.")
    message: Optional[str] = Field(default=None, description="Cause in plain words, from EOS.")


class PredictionDayEnergyComparison(PydanticBaseModel):
    """Forecast against measurement for the hours of one day with both values."""

    forecast_kwh: float = Field(description="Forecast energy of the compared hours [kWh].")
    measured_kwh: float = Field(description="Measured energy of the compared hours [kWh].")
    mean_abs_error_w: float = Field(description="Mean absolute error per hour [W].")
    bias_w: float = Field(description="Mean error per hour: forecast minus measurement [W].")
    samples: int = Field(description="Hours compared.")


class PredictionDayTemperatureComparison(PydanticBaseModel):
    """Temperature forecast against measurement for one day."""

    mean_abs_error_k: float = Field(description="Mean absolute error per hour [K].")
    bias_k: float = Field(description="Mean error per hour: forecast minus measurement [K].")
    samples: int = Field(description="Hours compared.")


class PredictionDayComparison(PydanticBaseModel):
    """How well the forecasts matched on one past day (today only up to now)."""

    day: int = Field(description="Start of the local day [unix ms].")
    pv: Optional[PredictionDayEnergyComparison] = None
    pv_without_learning: Optional[PredictionDayEnergyComparison] = None
    load: Optional[PredictionDayEnergyComparison] = None
    temperature: Optional[PredictionDayTemperatureComparison] = None


class PredictionOverview(PydanticBaseModel):
    """Forecasts, measurements and plans of the past and coming days."""

    generated_at: int = Field(description="Time of this answer [unix ms].")
    timezone: str = Field(description="Time zone of the location; days start at its midnight.")
    start: int = Field(description="Start of the window [unix ms].")
    end: int = Field(description="End of the window [unix ms].")
    today: int = Field(description="Start of today [unix ms].")
    pv: Optional[PredictionPV] = None
    load: Optional[PredictionLoad] = None
    price: Optional[PredictionPrice] = None
    battery: Optional[PredictionBatteryPlan] = None
    weather: Optional[PredictionWeather] = None
    heat: Optional[PredictionHeat] = None
    days: list[PredictionDayComparison] = Field(
        default_factory=list, description="Accuracy per past day, oldest first."
    )
    notes: list[PredictionNote] = Field(
        default_factory=list,
        description="Why a section is missing or incomplete, so a page can say it in one line.",
    )


def _clean(series: pd.Series) -> pd.Series:
    """Finite numbers on a sorted, unique UTC index."""
    index = pd.DatetimeIndex(series.index)
    index = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
    values = pd.to_numeric(pd.Series(series.to_numpy(), index=index), errors="coerce")
    values = values[np.isfinite(values.to_numpy(dtype=float))]
    return values[~values.index.duplicated(keep="last")].sort_index().astype(float)


def _millis(index: pd.DatetimeIndex) -> list[int]:
    """Unix milliseconds of a UTC index."""
    return [int(value) for value in (index - EPOCH) // pd.Timedelta(milliseconds=1)]


def _points(
    series: Optional[pd.Series], digits: int = 1, scale: float = 1.0
) -> Optional[list[Point]]:
    """``[ms, value]`` pairs, or None for no data."""
    if series is None or series.empty:
        return None
    values = (series * scale).round(digits)
    return list(zip(_millis(pd.DatetimeIndex(values.index)), (float(v) for v in values)))


def _mean(
    series: Optional[pd.Series], rule: str, origin: Optional[pd.Timestamp] = None
) -> Optional[pd.Series]:
    """Mean per ``rule`` interval, counted from ``origin``; empty intervals are dropped."""
    if series is None:
        return None
    result = series.resample(rule, origin="start_day" if origin is None else origin).mean().dropna()
    return result if not result.empty else None


def _hourly(series: pd.Series, origin: pd.Timestamp) -> pd.Series:
    """Mean per hour of a series that has data; an empty result is an empty series.

    The hours are counted from ``origin``, the start of a local day, so they are the hours the
    meters report (a zone like India is half an hour off UTC).
    """
    return series.resample("1h", origin=origin).mean().dropna()


def _compare(
    forecast: pd.Series,
    measured: pd.Series,
    first: pd.Timestamp,
    last: pd.Timestamp,
    now: pd.Timestamp,
    daylight: bool,
) -> Optional[pd.DataFrame]:
    """Hours of ``[first, last)`` that are over and have a forecast and a measurement."""
    both = pd.concat([forecast.rename("forecast"), measured.rename("measured")], axis=1).dropna()
    both = both[(both.index >= first) & (both.index < last) & (both.index <= now - HOUR)]
    if daylight:
        both = both[~((both["forecast"] <= 0) & (both["measured"] <= NIGHT_POWER_W))]
    return both if not both.empty else None


def _accuracy(pairs: Optional[pd.DataFrame]) -> Optional[PredictionAccuracy]:
    if pairs is None:
        return None
    error = pairs["forecast"] - pairs["measured"]
    return PredictionAccuracy(
        mean_abs_error=round(float(error.abs().mean()), 1),
        bias=round(float(error.mean()), 1),
        samples=len(pairs),
        mean_measured=round(float(pairs["measured"].mean()), 1),
    )


def _day_energy(pairs: Optional[pd.DataFrame]) -> Optional[PredictionDayEnergyComparison]:
    if pairs is None:
        return None
    error = pairs["forecast"] - pairs["measured"]
    return PredictionDayEnergyComparison(
        forecast_kwh=round(float(pairs["forecast"].sum()) / 1000, 2),
        measured_kwh=round(float(pairs["measured"].sum()) / 1000, 2),
        mean_abs_error_w=round(float(error.abs().mean()), 1),
        bias_w=round(float(error.mean()), 1),
        samples=len(pairs),
    )


@dataclass
class _Window:
    """The period of one answer and the data sources it reads."""

    now_local: DateTime
    first_day: int
    last_day: int
    prediction_keys: set[str]
    measurement_keys: set[str]
    measured_cache: dict[str, Optional[pd.Series]] = field(default_factory=dict, repr=False)

    def day(self, offset: int) -> pd.Timestamp:
        """Start of the local day ``offset`` days from today."""
        noon = start_of_day(self.now_local).add(hours=12)
        return _stamp(start_of_day(noon.add(days=offset)))

    @property
    def now(self) -> pd.Timestamp:
        return _stamp(self.now_local)

    @property
    def start(self) -> pd.Timestamp:
        return self.day(-self.first_day)

    @property
    def end(self) -> pd.Timestamp:
        return self.day(self.last_day)

    async def prediction(self, key: str) -> Optional[pd.Series]:
        """Stored forecast of ``key`` in the window; None if no provider has it or it is empty."""
        if key not in self.prediction_keys:
            return None
        try:
            series = await get_prediction().key_to_raw_series(
                key=key,
                start_datetime=_moment(self.start),
                end_datetime=_moment(self.end),
                dropna=True,
            )
        except KeyError:
            return None
        series = _clean(series)
        return series if not series.empty else None

    async def measurement(self, key: Optional[str]) -> Optional[pd.Series]:
        """Measurement of ``key`` in the window; None if it is not stored or empty.

        Values of a channel in kW are converted to W, all others are returned as stored.
        """
        if not key or key not in self.measurement_keys:
            return None
        if key not in self.measured_cache:
            try:
                series = await get_measurement().key_to_raw_series(
                    key=key,
                    start_datetime=_moment(self.start),
                    end_datetime=_moment(self.end),
                    dropna=True,
                )
            except KeyError:
                self.measured_cache[key] = None
            else:
                series = _clean(series)
                channel = get_config().measurement.channels.get(key)
                if channel is not None and channel.unit == "kW":
                    series = series * 1000.0
                self.measured_cache[key] = series if not series.empty else None
        return self.measured_cache[key]

    async def meter_power(self, keys: Optional[list[str]]) -> Optional[pd.Series]:
        """Mean power per hour [W] of energy meters; their sum, only for hours all of them cover."""
        keys = list(dict.fromkeys(keys or []))
        if not keys:
            return None
        try:
            energy = await get_measurement().meter_energy_kwh(
                keys, _moment(self.start), _moment(self.end), to_duration("1 hour")
            )
        except ValueError as exc:
            logger.warning("Prediction overview: meters {} give no energy ({})", keys, exc)
            return None
        total = np.sum([energy[key] for key in keys], axis=0)
        hours = pd.date_range(self.start, periods=len(total), freq="1h")
        series = pd.Series(total * 1000.0, index=hours)
        series = series[np.isfinite(series.to_numpy(dtype=float))]
        return series if not series.empty else None


def _stamp(moment: datetime) -> pd.Timestamp:
    return pd.Timestamp(moment.timestamp(), unit="s", tz="UTC")


def _moment(stamp: pd.Timestamp) -> DateTime:
    return to_datetime(stamp.timestamp(), in_timezone="UTC")


def _daily_energy(
    window: _Window, hourly: pd.Series, without_learning: Optional[pd.Series]
) -> list[PredictionDayEnergy]:
    """Forecast energy of every day from today on, from hourly mean power."""
    rows = []
    for offset in range(window.last_day):
        first, last = window.day(offset), window.day(offset + 1)
        part = hourly[(hourly.index >= first) & (hourly.index < last)]
        if part.empty:
            continue
        other = None
        if without_learning is not None:
            raw = without_learning[
                (without_learning.index >= first) & (without_learning.index < last)
            ]
            other = round(float(raw.sum()) / 1000, 2) if not raw.empty else None
        rows.append(
            PredictionDayEnergy(
                day=_millis(pd.DatetimeIndex([first]))[0],
                forecast_kwh=round(float(part.sum()) / 1000, 2),
                without_learning_kwh=other,
                complete=len(part) >= round((last - first) / HOUR),
            )
        )
    return rows


def _measured_today(window: _Window, measured: Optional[pd.Series]) -> Optional[float]:
    if measured is None:
        return None
    today = measured[(measured.index >= window.day(0)) & (measured.index < window.now)]
    return round(float(today.sum()) / 1000, 2) if not today.empty else None


async def _pv_learning(config: ConfigEOS) -> Optional[PredictionPVLearning]:
    """Status of the adaptive PV forecast, if that provider is the one in use."""
    if config.pvforecast.provider != ADAPTIVE_PV_PROVIDER:
        return None
    try:
        provider = get_prediction().provider_by_id(ADAPTIVE_PV_PROVIDER)
        if not isinstance(provider, PVForecastAdaptiveAkkudoktor):
            return None
        store = await asyncio.to_thread(provider.store)
        status = await asyncio.to_thread(store.metadata, "status")
    except (ValueError, OSError) as exc:
        logger.warning("Prediction overview: adaptive PV status is not readable ({})", exc)
        return None
    if not isinstance(status, dict):
        return None
    names = {
        plane.measurement_key: plane.name
        for plane in config.pvforecast.planes or []
        if plane.measurement_key and plane.name
    }
    factors = [
        PredictionPVFactor(
            name=names.get(key, key),
            gain=round(float(gain["gain"]), 2),
            days=gain.get("days"),
            curtailed=bool(gain.get("curtailed")),
        )
        for key, gain in (status.get("gains") or {}).items()
        if isinstance(gain, dict) and isinstance(gain.get("gain"), (int, float))
    ]
    errors: dict[int, dict[str, float]] = {}
    for metric in status.get("metrics") or []:
        if metric.get("scope") == "plant" and metric.get("mae_w") is not None:
            errors.setdefault(int(metric["horizon_minutes"]), {})[str(metric["method"])] = float(
                metric["mae_w"]
            )
    leads = [
        PredictionPVLead(
            lead_minutes=lead,
            without_learning_w=None if "raw" not in row else round(row["raw"]),
            with_learning_w=None if "adaptive" not in row else round(row["adaptive"]),
        )
        for lead, row in sorted(errors.items())
    ]
    return PredictionPVLearning(
        state=str(status.get("state", "learning")),
        message=status.get("message"),
        training_days=status.get("training_days"),
        minimum_training_days=status.get("minimum_training_days"),
        metrics_window_days=status.get("metrics_window_days"),
        factors=factors,
        leads=leads,
    )


async def _pv(
    config: ConfigEOS,
    window: _Window,
    forecast: pd.Series,
    raw: Optional[pd.Series],
    measured: Optional[pd.Series],
) -> PredictionPV:
    hourly = _hourly(forecast, window.start)
    raw_hourly = _hourly(raw, window.start) if raw is not None else None
    pairs = (
        None
        if measured is None
        else _compare(hourly, measured, window.start, window.end, window.now, True)
    )
    raw_pairs = (
        None
        if measured is None or raw_hourly is None
        else _compare(raw_hourly, measured, window.start, window.end, window.now, True)
    )
    return PredictionPV(
        forecast=_points(forecast) or [],
        forecast_without_learning=_points(raw),
        measured=_points(measured),
        daily=_daily_energy(window, hourly, raw_hourly),
        measured_today_kwh=_measured_today(window, measured),
        accuracy=_accuracy(pairs),
        accuracy_without_learning=_accuracy(raw_pairs),
        learning=await _pv_learning(config),
    )


async def _load(
    window: _Window, forecast: pd.Series, measured: Optional[pd.Series]
) -> PredictionLoad:
    deviation = await window.prediction("loadakkudoktor_std_power_w")
    band = None
    if deviation is not None:
        spread = deviation.reindex(forecast.index).dropna()
        low = (forecast.loc[spread.index] - spread).clip(lower=0).round()
        high = (forecast.loc[spread.index] + spread).round()
        band = list(
            zip(
                _millis(pd.DatetimeIndex(spread.index)),
                (int(v) for v in low),
                (int(v) for v in high),
            )
        )
    hourly = _hourly(forecast, window.start)
    pairs = (
        None
        if measured is None
        else _compare(hourly, measured, window.start, window.end, window.now, False)
    )
    return PredictionLoad(
        forecast=_points(forecast) or [],
        band=band or None,
        measured=_points(measured),
        daily=_daily_energy(window, hourly, None),
        measured_today_kwh=_measured_today(window, measured),
        accuracy=_accuracy(pairs),
    )


def _read_price_band(config: ConfigEOS, now: pd.Timestamp) -> Optional[dict[str, Any]]:
    """Quantiles the residual-load price model wrote, if they are current and complete."""
    if config.elecprice.provider != PRICE_BAND_PROVIDER:
        return None
    path = Path(config.general.data_folder_path) / PRICE_BAND_FILE
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError("not a JSON object")
        # No band to show: the model gives a reason and writes no quantiles then.
        if document.get("reason") is not None or document.get("provider") != PRICE_BAND_PROVIDER:
            return None
        issued = _stamp(to_datetime(document["issued_at"], in_timezone="UTC"))
        hours = [_stamp(to_datetime(value, in_timezone="UTC")) for value in document["hours_utc"]]
        quantiles = {level: document["quantiles"][level] for level in PRICE_BAND_LEVELS}
        point = document["point"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Prediction overview: price quantiles are not readable ({})", exc)
        return None
    if now - issued > PRICE_BAND_MAX_AGE:
        return None
    if any(len(values) != len(hours) for values in (*quantiles.values(), point)):
        return None
    return {"hours": hours, "quantiles": quantiles, "point": point}


async def _gross_factor(window: _Window, hours: pd.DatetimeIndex) -> tuple[pd.Series, pd.Series]:
    """Fee per kWh [amount] and percent surcharge in force at each hour; zero without a fee provider."""
    result = []
    for key in ("elecfee_consumption_amt_kwh", "elecfee_consumption_percent_amt"):
        series = await window.prediction(key)
        if series is None:
            result.append(pd.Series(0.0, index=hours))
        else:
            # A fee holds until the next one.
            result.append(
                series.reindex(series.index.union(hours)).ffill().reindex(hours).fillna(0.0)
            )
    return result[0], result[1]


@dataclass
class _PriceBand:
    """Quantiles of the estimated prices, as gross prices."""

    band: list[PredictionPriceBand]
    point: pd.Series
    estimated_from: int


async def _price_band(config: ConfigEOS, window: _Window) -> Optional[_PriceBand]:
    """Gross quantiles per hour and the gross point forecast as a series."""
    document = await asyncio.to_thread(_read_price_band, config, window.now)
    if document is None:
        return None
    hours = pd.DatetimeIndex([hour.tz_convert("UTC") for hour in document["hours"]])
    fee, percent = await _gross_factor(window, hours)

    def gross(values: list[Optional[float]]) -> pd.Series:
        net = pd.Series([np.nan if v is None else v for v in values], index=hours, dtype=float)
        return ((net / 100 + fee) * (1 + percent / 100) * 100).round(2)

    quantiles = {level: gross(values) for level, values in document["quantiles"].items()}
    point = gross(document["point"])
    frame = pd.DataFrame({**quantiles, "point": point}).dropna()
    frame = frame[(frame.index >= window.start) & (frame.index < window.end)]
    if frame.empty:
        return None
    band = [
        PredictionPriceBand(
            time=time,
            p10=row["0.1"],
            p25=row["0.25"],
            p50=row["0.5"],
            p75=row["0.75"],
            p90=row["0.9"],
            point=row["point"],
        )
        for time, (_, row) in zip(_millis(pd.DatetimeIndex(frame.index)), frame.iterrows())
    ]
    return _PriceBand(
        band=band,
        point=frame["point"],
        estimated_from=_millis(pd.DatetimeIndex([min(hours)]))[0],
    )


def _price_days(window: _Window, hourly: pd.Series) -> list[PredictionPriceDay]:
    rows = []
    offset = 0
    last = hourly.index.max()
    while window.day(offset) <= last:
        first, end = window.day(offset), window.day(offset + 1)
        part = hourly[(hourly.index >= first) & (hourly.index < end)]
        offset += 1
        if part.empty:
            continue
        low, high = part.idxmin(), part.idxmax()
        rows.append(
            PredictionPriceDay(
                day=_millis(pd.DatetimeIndex([first]))[0],
                lowest=round(float(part.min()), 2),
                lowest_at=_millis(pd.DatetimeIndex([low]))[0],
                highest=round(float(part.max()), 2),
                highest_at=_millis(pd.DatetimeIndex([high]))[0],
                mean=round(float(part.mean()), 2),
            )
        )
    return rows


async def _price(config: ConfigEOS, window: _Window) -> Optional[PredictionPrice]:
    price = await window.prediction("elecprice_marketprice_kwh")
    if price is None:
        return None
    price = price * 100
    estimate = await _price_band(config, window)
    beyond = None
    if estimate is not None:
        beyond = estimate.point[estimate.point.index > price.index.max()]
    hourly = _hourly(price, window.start)
    combined = pd.concat([hourly, beyond]) if beyond is not None and not beyond.empty else hourly
    past = price[price.index <= window.now]
    step = price.index.to_series().diff().median() if len(price) > 1 else HOUR
    current = past if not past.empty and window.now - past.index[-1] < step else None
    feed_in = await window.prediction("feed_in_tariff_kwh")
    fee = await window.prediction("elecfee_consumption_amt_kwh")
    return PredictionPrice(
        price=_points(price, 2) or [],
        now=round(float(current.iloc[-1]), 2) if current is not None else None,
        feed_in=_points(feed_in, 2, 100.0),
        grid_fee=_points(fee, 2, 100.0),
        band=estimate.band if estimate else None,
        estimated_from=estimate.estimated_from if estimate else None,
        estimate_beyond_horizon=_points(beyond, 2) if beyond is not None else None,
        daily=_price_days(window, combined),
    )


def _plan_frame(frame: Any) -> pd.DataFrame:
    """A plan frame of the solution on a UTC index."""
    data = frame.to_dataframe()
    data.index = pd.DatetimeIndex([_stamp(moment) for moment in data.index], tz="UTC")
    return data.sort_index()


def _slot(index: pd.DatetimeIndex) -> pd.Timedelta:
    if len(index) < 2:
        return pd.Timedelta(minutes=15)
    return pd.Timedelta(np.median(np.diff(index.to_numpy())))


def _mode_of(frame: pd.DataFrame, battery_id: str) -> pd.Series:
    """Operation mode per slot, lower case; the self-consumption mode if none is marked."""
    order = [*MODE_PRIORITY, *(mode for mode in BatteryOperationMode if mode not in MODE_PRIORITY)]
    modes = pd.Series(DEFAULT_MODE, index=frame.index, dtype=object)
    for mode in reversed(order):
        column = f"{battery_id}_{str(mode).lower()}_op_mode"
        if column in frame:
            modes[frame[column].fillna(0).astype(float) == 1.0] = str(mode).lower()
    return modes


async def _battery(config: ConfigEOS, window: _Window) -> Optional[PredictionBatteryPlan]:
    solution = get_ems().optimization_solution()
    plan_frame = _plan_frame(solution.solution) if solution is not None else None
    shown = plan_frame[plan_frame.index < window.end] if plan_frame is not None else None
    batteries = []
    for battery_id, settings in (config.devices.batteries or {}).items():
        measured = _mean(
            await window.measurement(settings.measurement_key_soc_factor), SAMPLE_INTERVAL
        )
        planned = modes = None
        charge_from = charge_until = None
        if shown is not None and plan_frame is not None and f"{battery_id}_soc_factor" in shown:
            planned = shown[f"{battery_id}_soc_factor"].astype(float).dropna() * 100
            slot = _slot(pd.DatetimeIndex(plan_frame.index))
            mode_series = _mode_of(shown, battery_id)
            modes = list(
                zip(_millis(pd.DatetimeIndex(mode_series.index)), (str(m) for m in mode_series))
            )
            charging = mode_series[mode_series == "forced_charge"]
            if not charging.empty:
                charge_from = _millis(pd.DatetimeIndex([charging.index[0]]))[0]
                charge_until = _millis(pd.DatetimeIndex([charging.index[-1] + slot]))[0]
        if measured is None and planned is None:
            continue
        batteries.append(
            PredictionBattery(
                battery_id=battery_id,
                measured=_points(None if measured is None else measured * 100),
                planned=_points(planned),
                modes=modes,
                current=None if measured is None else round(float(measured.iloc[-1]) * 100, 1),
                min_soc=settings.min_soc_percentage,
                max_soc=settings.max_soc_percentage,
                grid_charge_from=charge_from,
                grid_charge_until=charge_until,
            )
        )
    if not batteries:
        return None
    plan = None
    if solution is not None and plan_frame is not None and not plan_frame.empty:
        slot = _slot(pd.DatetimeIndex(plan_frame.index))
        imported = None
        if "grid_consumption_energy_wh" in plan_frame:
            imported = round(
                float(plan_frame["grid_consumption_energy_wh"].fillna(0).sum()) / 1000, 2
            )
        plan = PredictionPlan(
            generated_at=_millis(pd.DatetimeIndex([_stamp(solution.generated_at)]))[0],
            slot_seconds=int(slot.total_seconds()),
            horizon_hours=round(len(plan_frame) * slot / HOUR, 2),
            grid_import_kwh=imported,
            total_costs_amt=round(float(solution.total_costs_amt), 2),
        )
    return PredictionBatteryPlan(batteries=batteries, plan=plan)


def _outdoor_key(config: ConfigEOS) -> Optional[str]:
    """Measurement key of the outdoor temperature of the first thermal zone that has one."""
    if config.thermal is None:
        return None
    return next(
        (
            zone.outdoor_temperature_measurement_key
            for zone in config.thermal.zones.values()
            if zone.outdoor_temperature_measurement_key
        ),
        None,
    )


def _weather(
    window: _Window,
    forecast: Optional[pd.Series],
    measured: Optional[pd.Series],
    clouds: Optional[pd.Series],
    irradiation: Optional[pd.Series],
) -> Optional[PredictionWeather]:
    if forecast is None and clouds is None and irradiation is None:
        return None
    pairs = None
    if forecast is not None and measured is not None:
        pairs = _compare(
            _hourly(forecast, window.start), measured, window.start, window.end, window.now, False
        )
    return PredictionWeather(
        temperature_forecast=_points(forecast),
        temperature_measured=_points(measured),
        clouds=_points(clouds),
        irradiation=_points(irradiation),
        accuracy=_accuracy(pairs),
    )


def _instant_ms(moment: datetime) -> int:
    """Unix time of a moment in milliseconds."""
    return _millis(pd.DatetimeIndex([_stamp(moment)]))[0]


def _absence(data: Optional[dict[str, Any]]) -> Optional[PredictionAbsence]:
    """One entry of the absence summary of the presence store."""
    if data is None:
        return None
    return PredictionAbsence(
        id=str(data["id"]),
        label=data.get("label"),
        start=_instant_ms(to_datetime(data["start"])),
        end=_instant_ms(to_datetime(data["end"])) if data.get("end") else None,
        zone_ids=list(data.get("zone_ids") or []),
    )


async def _absences(config: ConfigEOS, window: _Window) -> Optional[PredictionAbsences]:
    """The running and the next stored absence; None unless the presence forecast is in use."""
    if config.presence.provider != PresenceHistory.provider_id():
        return None  # the planner ignores stored absences then, so they are not shown either
    try:
        provider = get_prediction().provider_by_id(PresenceHistory.provider_id())
        if not isinstance(provider, PresenceHistory):
            return None
        summary = await asyncio.to_thread(provider.absence_store().summary, window.now_local)
        return PredictionAbsences(
            active=_absence(summary.get("active")), next=_absence(summary.get("next"))
        )
    except (ValueError, OSError, KeyError) as exc:
        logger.warning("Prediction overview: stored absences are not readable ({})", exc)
        return None


async def _heat(config: ConfigEOS, window: _Window) -> Optional[PredictionHeat]:
    if not config.devices.heat_sources:
        return None
    zone_settings = config.thermal.zones if config.thermal is not None else {}
    solution = get_ems().optimization_solution()
    prediction = _plan_frame(solution.prediction) if solution is not None else None
    if prediction is not None:
        prediction = prediction[prediction.index < window.end]
    zones = []
    for plan in get_ems().thermal_plans():
        zone = zone_settings.get(plan.zone_id)
        source_id = plan.plan_id.split("@", 1)[0]
        source = config.devices.heat_sources.get(source_id)
        area = (zone.presence_area_id if zone is not None else None) or plan.zone_id
        presence = await window.prediction(f"presence_probability_{area}")
        planned = None
        if prediction is not None and f"{source_id}_planned_electric_w" in prediction:
            planned = prediction[f"{source_id}_planned_electric_w"].astype(float).dropna()
        defrost = [
            (
                _millis(pd.DatetimeIndex([_stamp(interval.start_datetime)]))[0],
                round(float(interval.defrost_probability or 0) * 100, 1),
                float(round(interval.defrost_extra_electric_w or 0)),
            )
            for interval in plan.intervals
            if interval.defrost_probability is not None
            and _stamp(interval.start_datetime) < window.end
        ]
        zones.append(
            PredictionHeatZone(
                zone_id=plan.zone_id,
                source_id=source_id,
                room_measured=_points(
                    _mean(
                        await window.measurement(
                            zone.room_temperature_measurement_key if zone else None
                        ),
                        SAMPLE_INTERVAL,
                    ),
                    2,
                ),
                room_target=[
                    (
                        _millis(pd.DatetimeIndex([_stamp(interval.start_datetime)]))[0],
                        round(float(interval.target_temperature_c), 2),
                    )
                    for interval in plan.intervals
                    if _stamp(interval.start_datetime) < window.end
                ],
                power_planned=_points(planned, 0),
                power_measured=_points(
                    _mean(
                        await window.measurement(
                            source.electric_power_measurement_key if source else None
                        ),
                        SAMPLE_INTERVAL,
                    ),
                    0,
                ),
                presence=_points(presence, 0, 100.0),
                defrost=defrost or None,
            )
        )
    return PredictionHeat(zones=zones, absences=await _absences(config, window))


def _heat_notes(heat: PredictionHeat) -> list[PredictionNote]:
    """What the last run says about the heat plan: why none was made, or what is off in it."""
    solution = get_ems().ohmrakel42_solution()
    notes = [
        PredictionNote(section="heat", code=warning.code, message=warning.message or None)
        for warning in (solution.warnings if solution is not None else [])
        if warning.code.startswith("thermal_")
    ]
    if not heat.zones and not notes:
        notes.append(PredictionNote(section="heat", code="no_plan"))
    return notes


def _notes(
    config: ConfigEOS,
    overview: PredictionOverview,
) -> list[PredictionNote]:
    """The reasons for what the answer lacks, so that a page can say them in one line."""
    notes: list[PredictionNote] = []

    def missing(section: str, configured: bool) -> None:
        notes.append(
            PredictionNote(section=section, code="no_data" if configured else "not_configured")
        )

    if overview.pv is None:
        missing("pv", bool(config.pvforecast.provider))
    if overview.load is None:
        missing("load", bool(config.load.provider))
    if overview.price is None:
        missing("price", bool(config.elecprice.provider))
    if overview.battery is None:
        if config.devices.batteries:
            notes.append(PredictionNote(section="battery", code="no_plan"))
        else:
            notes.append(PredictionNote(section="battery", code="not_configured"))
    elif overview.battery.plan is None:
        notes.append(PredictionNote(section="battery", code="no_plan"))
    if overview.weather is None:
        missing("weather", bool(config.weather.provider))
    if overview.heat is None:
        notes.append(PredictionNote(section="heat", code="not_configured"))
    else:
        notes.extend(_heat_notes(overview.heat))
    for section, keys, part in (
        ("pv", config.measurement.pv_production_emr_keys, overview.pv),
        ("load", config.measurement.load_emr_keys, overview.load),
    ):
        if part is not None and part.measured is None:
            code = "no_measurements" if keys else "measurement_not_configured"
            notes.append(PredictionNote(section=section, code=code))
    if not overview.days:
        meters = config.measurement.pv_production_emr_keys or config.measurement.load_emr_keys
        code = "no_measurements" if meters else "measurement_not_configured"
        notes.append(PredictionNote(section="days", code=code))
    return notes


@dataclass
class _Compared:
    """A forecast and the measurement it is compared with, both per hour."""

    forecast: Optional[pd.Series]
    measured: Optional[pd.Series]
    daylight: bool = False


def _day_comparison(window: _Window, offset: int, series: _Compared) -> Optional[pd.DataFrame]:
    if series.forecast is None or series.measured is None:
        return None
    return _compare(
        series.forecast,
        series.measured,
        window.day(offset),
        window.day(offset + 1),
        window.now,
        series.daylight,
    )


def _days(
    window: _Window,
    pv: _Compared,
    pv_without_learning: _Compared,
    load: _Compared,
    temperature: _Compared,
) -> list[PredictionDayComparison]:
    """Per past day (and today so far) how far the forecasts were off."""
    rows = []
    for offset in range(-window.first_day, 1):
        row = PredictionDayComparison(
            day=_millis(pd.DatetimeIndex([window.day(offset)]))[0],
            pv=_day_energy(_day_comparison(window, offset, pv)),
            pv_without_learning=_day_energy(_day_comparison(window, offset, pv_without_learning)),
            load=_day_energy(_day_comparison(window, offset, load)),
        )
        pairs = _day_comparison(window, offset, temperature)
        if pairs is not None:
            error = pairs["forecast"] - pairs["measured"]
            row.temperature = PredictionDayTemperatureComparison(
                mean_abs_error_k=round(float(error.abs().mean()), 2),
                bias_k=round(float(error.mean()), 2),
                samples=len(pairs),
            )
        if row.pv or row.pv_without_learning or row.load or row.temperature:
            rows.append(row)
    return rows


async def build_prediction_overview(past_days: int = 7, future_days: int = 3) -> PredictionOverview:
    """Read the forecasts, measurements and the plan and prepare them for an overview.

    Args:
        past_days: Local days before today that are shown and compared with the measurements.
        future_days: Local days after today that are shown (today is always included).

    Returns:
        The overview; a section without data is None.
    """
    config = get_config()
    zone = config.general.timezone or "UTC"
    window = _Window(
        now_local=to_datetime(in_timezone=zone),
        first_day=past_days,
        last_day=future_days + 1,
        prediction_keys=set(get_prediction().record_keys),
        measurement_keys=set(get_measurement().record_keys),
    )

    def hourly_of(series: Optional[pd.Series]) -> Optional[pd.Series]:
        return _hourly(series, window.start) if series is not None else None

    pv_forecast = await window.prediction("pvforecast_ac_power")
    pv_raw = await window.prediction("pvforecast_adaptive_raw_ac_power")
    pv_measured = await window.meter_power(config.measurement.pv_production_emr_keys)
    load_forecast = await window.prediction("loadforecast_power_w")
    load_measured = await window.meter_power(config.measurement.load_emr_keys)
    temperature = await window.prediction("weather_temp_air")
    outdoor = _mean(await window.measurement(_outdoor_key(config)), "1h", window.start)
    weather = _weather(
        window,
        temperature,
        outdoor,
        await window.prediction("weather_total_clouds"),
        await window.prediction("weather_ghi"),
    )
    overview = PredictionOverview(
        generated_at=_millis(pd.DatetimeIndex([window.now]))[0],
        timezone=zone,
        start=_millis(pd.DatetimeIndex([window.start]))[0],
        end=_millis(pd.DatetimeIndex([window.end]))[0],
        today=_millis(pd.DatetimeIndex([window.day(0)]))[0],
        pv=await _pv(config, window, pv_forecast, pv_raw, pv_measured)
        if pv_forecast is not None
        else None,
        load=await _load(window, load_forecast, load_measured)
        if load_forecast is not None
        else None,
        price=await _price(config, window),
        battery=await _battery(config, window),
        weather=weather,
        heat=await _heat(config, window),
        days=_days(
            window,
            _Compared(hourly_of(pv_forecast), pv_measured, True),
            _Compared(hourly_of(pv_raw), pv_measured, True),
            _Compared(hourly_of(load_forecast), load_measured),
            _Compared(hourly_of(temperature), outdoor),
        ),
    )
    overview.notes = _notes(config, overview)
    return overview
