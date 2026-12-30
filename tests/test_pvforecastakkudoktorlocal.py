"""Tests for the native (pvlib) PV forecast provider."""

import json
from typing import Any, Optional
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
import pandas as pd
import pendulum
import pvlib
import pytest
import pytest_asyncio
import requests

from akkudoktoreos.core.cache import CacheFileStore
from akkudoktoreos.core.coreabc import get_ems, get_measurement, get_prediction
from akkudoktoreos.measurement import energy
from akkudoktoreos.measurement.quality import MeasurementSample, SampleQuality
from akkudoktoreos.optimization.forecast import bounded_forecast_array
from akkudoktoreos.optimization.request.grid import (
    build_time_grid,
    read_series,
    slice_forecasts,
)
from akkudoktoreos.prediction.pvforecastakkudoktor import PVForecastAkkudoktor
from akkudoktoreos.prediction.pvforecastakkudoktorlocal import (
    OPENMETEO_VARIABLES,
    PVForecastAkkudoktorLocal,
    PVForecastAkkudoktorLocalCommonSettings,
    SlotWindow,
    _slot_window,
    _utc_timestamp,
)
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    compare_datetimes,
    to_datetime,
    to_duration,
)

LATITUDE = 52.52
LONGITUDE = 13.405

# A window that starts well before `START` so the calibration fit has past data.
WINDOW_START = pendulum.datetime(2025, 6, 1, 0, 0, tz="UTC")
WINDOW_END = pendulum.datetime(2025, 6, 20, 0, 0, tz="UTC")
START = pendulum.datetime(2025, 6, 15, 0, 0, tz="UTC")


def synthetic_openmeteo(resolution_minutes: int = 15, models: list[str] | None = None) -> dict:
    """Build an Open-Meteo-shaped response from a pvlib clear-sky series.

    Open-Meteo stamps an interval mean with the interval END, and that is what the
    provider expects, so the values are generated at those stamps directly.
    """
    freq = f"{resolution_minutes}min"
    index = pd.date_range(
        start=WINDOW_START.format("YYYY-MM-DD HH:mm"),
        end=WINDOW_END.format("YYYY-MM-DD HH:mm"),
        freq=freq,
        tz="UTC",
    )
    location = pvlib.location.Location(LATITUDE, LONGITUDE, tz="UTC", altitude=37.0)
    clearsky = location.get_clearsky(index, model="ineichen")

    block = "minutely_15" if resolution_minutes == 15 else "hourly"
    values = {
        "shortwave_radiation": clearsky["ghi"].round(1).tolist(),
        "diffuse_radiation": clearsky["dhi"].round(1).tolist(),
        "direct_normal_irradiance": clearsky["dni"].round(1).tolist(),
        "temperature_2m": [20.0] * len(index),
        "relative_humidity_2m": [50.0] * len(index),
        "wind_speed_10m": [2.0] * len(index),
    }

    data: dict = {"elevation": 37.0}
    payload = {"time": [t.strftime("%Y-%m-%dT%H:%M") for t in index]}
    if models:
        # Multi-model requests come back with one suffixed series per member.
        for name in models:
            for key, series in values.items():
                payload[f"{key}_{name}"] = series
    else:
        payload.update(values)
    data[block] = payload
    return data



async def _fit(
    instance: PVForecastAkkudoktorLocal, frame: pd.DataFrame
) -> Optional[tuple[float, np.ndarray]]:
    """Fit the calibration as a forecast run does: read the PV meter window, then fit."""
    return await instance._fit_calibration(frame, await instance._pv_measurement_window())


@pytest_asyncio.fixture
async def pvforecast_instance(config_eos):
    config_eos.merge_settings_from_dict(
        {
            "general": {"latitude": LATITUDE, "longitude": LONGITUDE, "timezone": "UTC"},
            "prediction": {"hours": 96, "historic_hours": 48},
            "pvforecast": {
                "provider": "PVForecastAkkudoktor",
                "planes": [
                    {
                        "surface_tilt": 30.0,
                        "surface_azimuth": 180.0,
                        "peakpower": 10.0,
                        "inverter_paco": 10000,
                        "loss": 14.0,
                    }
                ],
                "akkudoktor": {"backend": "local", "resolution_minutes": 15},
            },
        }
    )
    provider = PVForecastAkkudoktor()
    get_ems().set_start_datetime(START)
    await provider.delete_by_datetime()
    await get_measurement().delete_by_datetime()
    # Warn-once state lives on the shared singletons; start each test fresh.
    get_measurement()._reported_warnings.clear()
    provider._irradiance_gap_reported = None
    yield provider
    await provider.delete_by_datetime()
    await get_measurement().delete_by_datetime()


def test_provider_id(pvforecast_instance):
    assert PVForecastAkkudoktorLocal.provider_id() == "PVForecastAkkudoktor"
    assert pvforecast_instance.enabled() is True


@pytest.mark.parametrize("value", [0, 5, 30, 61])
def test_resolution_must_be_15_or_60(value):
    with pytest.raises(ValueError, match="resolution_minutes must be 15 or 60"):
        PVForecastAkkudoktorLocalCommonSettings(resolution_minutes=value)


def test_invalid_transposition_model():
    with pytest.raises(ValueError, match="Invalid transposition_model"):
        PVForecastAkkudoktorLocalCommonSettings(transposition_model="nonsense")


@pytest.mark.asyncio
async def test_forecast_frame_is_quarter_hourly_and_plausible(pvforecast_instance):
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo())

    assert not frame.empty
    deltas = frame.index.to_series().diff().dropna().unique()
    assert list(deltas) == [pd.Timedelta(minutes=15)]

    # A 10 kWp south-facing roof under clear June skies: below the inverter cap,
    # but a substantial fraction of it.
    peak = frame["ac_power"].max()
    assert 5000.0 < peak <= 10000.0
    assert (frame["ac_power"] >= 0.0).all()
    assert (frame["ac_power"] <= frame["dc_power"] + 1e-6).all()

    # Nights are dark.
    midnight = frame.between_time("00:00", "01:00")["ac_power"]
    assert midnight.max() == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_records_are_shifted_to_interval_start(pvforecast_instance):
    """Open-Meteo labels an interval by its end; EOS labels it by its start."""
    shifted = await pvforecast_instance._forecast_frame(synthetic_openmeteo())

    pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
        resolution_minutes=15, shift_to_interval_start=False
    )
    raw = await pvforecast_instance._forecast_frame(synthetic_openmeteo())

    assert raw.index[0] - shifted.index[0] == pd.Timedelta(minutes=15)
    assert raw["ac_power"].to_numpy() == pytest.approx(shifted["ac_power"].to_numpy())


@pytest.mark.asyncio
async def test_ensemble_members_are_averaged(pvforecast_instance):
    """Several models in one request must be averaged, not dropped or duplicated."""
    single = await pvforecast_instance._forecast_frame(synthetic_openmeteo())
    ensemble = await pvforecast_instance._forecast_frame(
        synthetic_openmeteo(models=["icon_seamless", "gfs_seamless", "ecmwf_ifs025"])
    )

    # The synthetic members are identical, so the mean must reproduce the single run.
    assert ensemble["ac_power"].to_numpy() == pytest.approx(single["ac_power"].to_numpy())


def test_horizon_elevation_wraps_around_north():
    horizon = PVForecastAkkudoktorLocal._horizon_elevation(
        [0.0, 10.0, 20.0, 30.0], np.array([0.0, 90.0, 180.0, 270.0, 359.999])
    )
    assert horizon[:4] == pytest.approx([0.0, 10.0, 20.0, 30.0])
    # Wrapping back to due north interpolates from 30 deg towards 0 deg.
    assert horizon[4] == pytest.approx(0.0, abs=0.01)


@pytest.mark.asyncio
async def test_horizon_shading_reduces_yield(pvforecast_instance):
    baseline = await pvforecast_instance._forecast_frame(synthetic_openmeteo())

    # A 40 deg wall all around blocks the beam for most of the day.
    pvforecast_instance.config.pvforecast.planes[0].userhorizon = [40.0] * 12
    shaded = await pvforecast_instance._forecast_frame(synthetic_openmeteo())

    assert shaded["ac_power"].sum() < baseline["ac_power"].sum() * 0.9
    assert shaded["ac_power"].min() >= 0.0

    # The low morning sun (below 40 deg elevation until ~07:00 UTC in June) is behind
    # the wall, so its beam is gone entirely and only diffuse is left.
    assert (
        shaded["ac_power"].between_time("05:00", "07:00").sum()
        < baseline["ac_power"].between_time("05:00", "07:00").sum() * 0.5
    )


@pytest.mark.asyncio
async def test_update_data_writes_records(pvforecast_instance):
    with patch.object(
        PVForecastAkkudoktorLocal, "_request_local_forecast", return_value=synthetic_openmeteo()
    ):
        await pvforecast_instance._update_data(force_update=True)

    dates, values = await pvforecast_instance.key_to_lists("pvforecast_ac_power")
    assert len(dates) > 0
    assert all(value is not None for value in values)
    _, dc_values = await pvforecast_instance.key_to_lists("pvforecast_dc_power")
    assert all(value is not None for value in dc_values)


class TestReplacedForecast:
    """What a new forecast keeps and removes of the stored records."""

    @pytest.mark.asyncio
    async def test_hourly_forecast_replaces_a_quarter_hour_forecast(self, pvforecast_instance):
        """No timestamp of the finer forecast may remain, the planning infers the slot length."""
        # The finer forecast also covers the retained history before the new one.
        for hour in range(-24, 0):
            for minute in (0, 15, 30, 45):
                await pvforecast_instance.update_value(
                    START.add(hours=hour, minutes=minute), "pvforecast_ac_power", 1.0
                )
        for minutes in (15, 60):
            pvforecast_instance.config.pvforecast.akkudoktor.resolution_minutes = minutes
            with patch.object(
                PVForecastAkkudoktorLocal,
                "_request_local_forecast",
                return_value=synthetic_openmeteo(minutes),
            ):
                await pvforecast_instance._update_data(force_update=True)

        power = await pvforecast_instance.key_to_raw_series("pvforecast_ac_power", dropna=False)
        spacing = power.index.to_series().diff().dropna().unique()
        assert spacing.tolist() == [pd.Timedelta("1h")]
        planned = await bounded_forecast_array(
            pvforecast_instance,
            key="pvforecast_ac_power",
            start_datetime=START,
            end_datetime=START.add(days=2),
            interval=to_duration("1 hour"),
        )
        assert np.isfinite(planned).all()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("former_minutes", [15, 60], ids=["former finer", "same resolution"])
    async def test_measured_values_survive_and_are_no_forecast_slots(
        self,
        pvforecast_instance, former_minutes
    ):
        """Measurements between the slots stay, the planning still sees an hourly forecast."""
        key = "pvforecastakkudoktor_ac_power_measured"
        measured = {
            START.subtract(hours=5).add(minutes=15): 700.0,  # retained history
            START.add(hours=1, minutes=7): 800.0,  # never a forecast slot
            START.add(hours=2, minutes=15): 900.0,  # slot of a quarter-hour forecast
        }
        for minutes in (former_minutes, 60):
            pvforecast_instance.config.pvforecast.akkudoktor.resolution_minutes = minutes
            with patch.object(
                PVForecastAkkudoktorLocal,
                "_request_local_forecast",
                return_value=synthetic_openmeteo(minutes),
            ):
                await pvforecast_instance._update_data(force_update=True)
            if minutes == former_minutes:
                for date_time, value in measured.items():
                    await pvforecast_instance.update_value(date_time, key, value)

        stored = await pvforecast_instance.key_to_raw_series(key)
        assert stored.tolist() == list(measured.values())
        planned = await bounded_forecast_array(
            pvforecast_instance,
            key="pvforecast_ac_power",
            start_datetime=START,
            end_datetime=START.add(days=2),
            interval=to_duration("1 hour"),
        )
        assert np.isfinite(planned).all()

    @pytest.mark.asyncio
    async def test_refresh_with_the_same_resolution_keeps_the_history(self, pvforecast_instance):
        """Only another time grid removes earlier records."""
        await pvforecast_instance.update_value(
            START.subtract(minutes=15), "pvforecast_ac_power", 1.0
        )
        with patch.object(
            PVForecastAkkudoktorLocal, "_request_local_forecast", return_value=synthetic_openmeteo(15)
        ):
            await pvforecast_instance._update_data(force_update=True)

        history = await pvforecast_instance.key_to_raw_series(
            "pvforecast_ac_power", start_datetime=START.subtract(minutes=15), end_datetime=START
        )
        assert len(history) == 1


@pytest.mark.asyncio
async def test_forced_update_of_the_disabled_provider(pvforecast_instance, config_eos):
    """The legacy endpoint updates the provider while another one is configured."""
    config_eos.pvforecast.provider = "PVForecastForecastSolar"
    with patch.object(
        PVForecastAkkudoktorLocal, "_request_local_forecast", return_value=synthetic_openmeteo(15)
    ) as request:
        await pvforecast_instance.update_data()
        assert not request.called
        await pvforecast_instance.update_data(force_enable=True)

    assert request.called
    power = await pvforecast_instance.key_to_raw_series("pvforecast_ac_power", start_datetime=START)
    assert not power.empty


async def _feed_measurements(
    instance: PVForecastAkkudoktorLocal, frame: pd.DataFrame, bias: float, key: str
) -> None:
    """Write cumulative PV meter readings that are `bias` times the modelled power.

    Each test passes its own `key`. `Measurement` is database-backed, so clearing the
    in-memory record list would not remove readings another test already stored.
    """
    instance.config.measurement.pv_production_emr_keys = [key]
    measurement = get_measurement()

    hourly = frame["ac_power"].resample("1h").mean()
    hourly = hourly.loc[hourly.index < START]

    cumulative = 0.0
    for timestamp, power_w in hourly.items():
        timestamp = pd.Timestamp(str(timestamp))
        await measurement.update_value(
            pendulum.instance(timestamp.to_pydatetime()), key, round(cumulative, 6)
        )
        cumulative += float(power_w) * bias / 1000.0
    # Closing reading so the last interval has a difference to work with.
    await measurement.update_value(
        pendulum.instance(hourly.index[-1].to_pydatetime()).add(hours=1),
        key,
        round(cumulative, 6),
    )


async def _feed_measurements_with_recent_outage(
    instance: PVForecastAkkudoktorLocal,
    frame: pd.DataFrame,
    healthy_bias: float,
    outage_bias: float,
    outage_days: int,
    key: str,
) -> None:
    """Write a healthy meter history followed by demand-limited PV production."""
    instance.config.measurement.pv_production_emr_keys = [key]
    measurement = get_measurement()

    hourly = frame["ac_power"].resample("1h").mean()
    hourly = hourly.loc[hourly.index < START]
    outage_start = START.subtract(days=outage_days)
    healthy_looking_gap = outage_start.add(days=2).date()

    cumulative = 0.0
    for timestamp, power_w in hourly.items():
        timestamp = pd.Timestamp(str(timestamp))
        await measurement.update_value(
            pendulum.instance(timestamp.to_pydatetime()), key, round(cumulative, 6)
        )
        in_outage = timestamp >= outage_start and timestamp.date() != healthy_looking_gap
        bias = outage_bias if in_outage else healthy_bias
        cumulative += float(power_w) * bias / 1000.0
    await measurement.update_value(
        pendulum.instance(hourly.index[-1].to_pydatetime()).add(hours=1),
        key,
        round(cumulative, 6),
    )


async def _feed_native_quarter_hour_measurements(
    instance: PVForecastAkkudoktorLocal, frame: pd.DataFrame, bias: float, key: str
) -> None:
    """Write cumulative PV readings at the provider's native 15-minute cadence."""
    instance.config.measurement.pv_production_emr_keys = [key]
    measurement = get_measurement()
    slots = frame.loc[frame.index < START, "ac_power"]

    cumulative = 0.0
    for timestamp, power_w in slots.items():
        timestamp = pd.Timestamp(str(timestamp))
        await measurement.update_value(
            pendulum.instance(timestamp.to_pydatetime()), key, round(cumulative, 6)
        )
        cumulative += float(power_w) * 0.25 * bias / 1000.0
    await measurement.update_value(
        pendulum.instance(slots.index[-1].to_pydatetime()).add(minutes=15),
        key,
        round(cumulative, 6),
    )


@pytest.mark.asyncio
async def test_calibration_is_off_by_default(pvforecast_instance):
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    assert await _fit(pvforecast_instance, frame) is None


@pytest.mark.asyncio
async def test_calibration_skips_without_measurement_keys(pvforecast_instance):
    pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
        calibration_enabled=True
    )
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    assert await _fit(pvforecast_instance, frame) is None


@pytest.mark.asyncio
async def test_calibration_recovers_a_systematic_bias(pvforecast_instance):
    """A plant that consistently delivers 80% of the model must be corrected to 0.8."""
    pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
        calibration_enabled=True,
        calibration_days=14,
        calibration_azimuth_bin_degrees=0,
    )

    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    await _feed_measurements(pvforecast_instance, frame, bias=0.8, key="pv_bias_emr")

    calibration = await _fit(pvforecast_instance, frame)
    assert calibration is not None
    global_factor, factors = calibration
    assert global_factor == pytest.approx(0.8, abs=0.03)
    assert factors == pytest.approx([global_factor])

    corrected = pvforecast_instance._apply_calibration(frame, factors, 10000.0)
    assert corrected["ac_power"].sum() == pytest.approx(frame["ac_power"].sum() * global_factor)


@pytest.mark.asyncio
async def test_calibration_excludes_recent_demand_limited_outage(pvforecast_instance, caplog):
    """A battery outage must not teach demand-limited PV as available generation."""
    pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
        calibration_enabled=True,
        calibration_days=5,
        calibration_reference_days=14,
        calibration_azimuth_bin_degrees=0,
        calibration_min_factor=0.2,
    )

    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    await _feed_measurements_with_recent_outage(
        pvforecast_instance,
        frame,
        healthy_bias=0.8,
        outage_bias=0.2,
        outage_days=5,
        key="pv_demand_limited_emr",
    )

    with caplog.at_level("INFO"):
        calibration = await _fit(pvforecast_instance, frame)

    assert calibration is not None
    global_factor, factors = calibration
    assert global_factor == pytest.approx(0.8, abs=0.03)
    assert factors == pytest.approx([global_factor])
    assert "excluded probable outage/curtailment days" in caplog.text
    # A single statistically healthy-looking day inside the outage is bridged.
    assert "2025-06-12" in caplog.text

    # Filtering only selects training data. Applying a global factor preserves the
    # native quarter-hour shape instead of replacing it with hourly bucket values.
    corrected = pvforecast_instance._apply_calibration(frame, factors, 10000.0)
    producing = frame["ac_power"] > 0.0
    assert corrected.index.to_series().diff().dropna().unique().tolist() == [
        pd.Timedelta(minutes=15)
    ]
    assert (
        corrected.loc[producing, "ac_power"] / frame.loc[producing, "ac_power"]
    ).to_numpy() == pytest.approx(np.full(producing.sum(), global_factor))


@pytest.mark.asyncio
async def test_calibration_uses_real_quarter_hour_measurements(pvforecast_instance, caplog):
    """Native meter slots permit shape calibration without inventing intrahour data."""
    pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
        calibration_enabled=True,
        calibration_days=14,
        calibration_reference_days=14,
        calibration_azimuth_bin_degrees=0,
    )
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    await _feed_native_quarter_hour_measurements(
        pvforecast_instance, frame, bias=0.8, key="pv_quarter_hour_emr"
    )

    assert (
        await pvforecast_instance._calibration_interval_minutes(START.subtract(days=14), START)
        == 15
    )
    with caplog.at_level("INFO"):
        calibration = await _fit(pvforecast_instance, frame)

    assert calibration is not None
    global_factor, _ = calibration
    assert global_factor == pytest.approx(0.8, abs=0.03)
    assert "15-minute measurement resolution" in caplog.text or "15-minute intervals" in caplog.text


@pytest.mark.asyncio
async def test_meter_resolution_counts_valid_readings_only(pvforecast_instance):
    """Invalid intrahour readings must not make an hourly meter look quarter-hourly.

    Fitting native slots on such a meter would interpolate within each hour and
    invent a flat intrahour profile.
    """
    key = "pv_hourly_valid_emr"
    pvforecast_instance.config.measurement.pv_production_emr_keys = [key]
    start = START.subtract(days=3)
    samples = []
    for slot in range(3 * 24 * 4):
        stamp = start.add(minutes=15 * slot)
        quality = (
            SampleQuality(status="measured") if slot % 4 == 0 else SampleQuality(status="invalid")
        )
        samples.append(
            MeasurementSample(date_time=stamp, key=key, value=float(slot), quality=quality)
        )
    await get_measurement().import_samples(samples)

    assert await pvforecast_instance._calibration_interval_minutes(start, START) == 60


@pytest.mark.asyncio
async def test_calibration_factor_is_clamped(pvforecast_instance):
    """A wildly wrong meter must not be allowed to swing the forecast."""
    pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
        calibration_enabled=True,
        calibration_days=14,
        calibration_azimuth_bin_degrees=0,
        calibration_min_factor=0.9,
        calibration_max_factor=1.1,
    )

    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    await _feed_measurements(pvforecast_instance, frame, bias=0.2, key="pv_clamp_emr")

    calibration = await _fit(pvforecast_instance, frame)
    assert calibration is not None
    global_factor, _ = calibration
    assert global_factor == pytest.approx(0.9)


@pytest.mark.asyncio
async def test_calibration_respects_the_inverter_cap(pvforecast_instance):
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    corrected = PVForecastAkkudoktorLocal._apply_calibration(frame, np.array([1.5]), 10000.0)
    assert corrected["ac_power"].max() <= 10000.0 + 1e-6


def test_azimuth_calibration_is_interpolated_smoothly():
    """Azimuth correction must not introduce steps into the quarter-hour plan."""
    frame = pd.DataFrame(
        {
            "solar_azimuth": [44.9, 45.0, 45.1, 134.9, 135.0, 135.1],
            "dc_power": [1000.0] * 6,
            "ac_power": [1000.0] * 6,
        }
    )
    corrected = PVForecastAkkudoktorLocal._apply_calibration(
        frame, np.array([0.5, 1.0, 1.5, 1.0]), ac_cap_w=2000.0
    )

    assert corrected.loc[1, "ac_power"] == pytest.approx(500.0)
    assert corrected.loc[4, "ac_power"] == pytest.approx(1000.0)
    values = corrected["ac_power"].to_numpy(dtype=float)
    assert abs(values[2] - values[0]) < 2.0
    assert abs(values[5] - values[3]) < 2.0


def test_azimuth_shape_preserves_each_days_global_energy():
    """The EMS gets a changed shape without a changed daily energy budget."""
    index = pd.date_range("2025-06-01", periods=8, freq="12h", tz="UTC")
    frame = pd.DataFrame(
        {
            "solar_azimuth": [45.0, 225.0, 45.0, 225.0, 45.0, 225.0, 45.0, 225.0],
            "dc_power": [100.0, 300.0, 200.0, 200.0, 300.0, 100.0, 150.0, 250.0],
            "ac_power": [100.0, 300.0, 200.0, 200.0, 300.0, 100.0, 150.0, 250.0],
        },
        index=index,
    )
    global_factor = 0.8
    corrected = PVForecastAkkudoktorLocal._apply_calibration(
        frame,
        np.array([0.5, 1.0, 1.5, 1.0]),
        ac_cap_w=10_000.0,
        global_factor=global_factor,
        timezone="UTC",
    )

    raw_daily = frame["ac_power"].resample("1D").sum()
    corrected_daily = corrected["ac_power"].resample("1D").sum()
    assert corrected_daily.to_numpy() == pytest.approx(raw_daily.to_numpy() * global_factor)
    assert np.std(corrected["ac_power"] / frame["ac_power"]) > 0.01


def test_azimuth_shape_fit_preserves_global_energy(pvforecast_instance):
    """Intraday correction must not undo the independently fitted daily kWh."""
    centers = np.arange(22.5, 360.0, 45.0)
    azimuth = np.repeat(centers, 20)
    modelled_kwh = np.ones(len(azimuth))
    expected_shape = np.repeat([0.8, 0.9, 1.0, 1.1, 1.2, 1.1, 1.0, 0.9], 20)
    global_factor = 0.8
    measured_kwh = modelled_kwh * global_factor * expected_shape

    factors = pvforecast_instance._fit_azimuth_factors(
        modelled_kwh, measured_kwh, azimuth, global_factor
    )
    fitted_scale = pvforecast_instance._interpolate_azimuth_factors(azimuth, factors)

    assert np.std(factors) > 0.01
    assert np.dot(modelled_kwh, fitted_scale) == pytest.approx(
        global_factor * modelled_kwh.sum(), rel=1e-6
    )


@pytest.mark.asyncio
async def test_forecast_frame_applies_the_calibration(pvforecast_instance):
    """The correction must reach every caller of the chain, not just `_update_data`."""
    pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
        calibration_enabled=True,
        calibration_days=14,
        calibration_azimuth_bin_degrees=0,
    )

    raw = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    await _feed_measurements(pvforecast_instance, raw, bias=0.8, key="pv_chain_emr")

    calibrated = await pvforecast_instance._forecast_frame(synthetic_openmeteo())
    ratio = calibrated["ac_power"].sum() / raw["ac_power"].sum()
    assert ratio == pytest.approx(0.8, abs=0.03)


def test_transient_weather_outage_is_retried(pvforecast_instance):
    """Open-Meteo answers 503 while rotating model runs; that clears in seconds."""
    error = requests.exceptions.HTTPError("503 Server Error")
    error.response = Mock(status_code=503)
    good = Mock()
    good.url = "https://api.open-meteo.com/v1/forecast"
    good.raise_for_status.return_value = None
    good.json.return_value = synthetic_openmeteo()

    failing = Mock()
    failing.url = good.url
    failing.raise_for_status.side_effect = error

    with (
        patch(
            "akkudoktoreos.prediction.pvforecastakkudoktorlocal.requests.get",
            side_effect=[failing, good],
        ) as request,
        patch("akkudoktoreos.prediction.pvforecastakkudoktorlocal.time.sleep"),
    ):
        data = pvforecast_instance._request_local_forecast(force_update=True)

    assert request.call_count == 2
    assert "minutely_15" in data


def test_weather_request_cache_follows_the_configuration(pvforecast_instance, monkeypatch):
    """A configuration change must not get the cached response of the old one (#1559).

    Only the settings the request reads count, and settings changes cause at most one
    extra request per hour.
    """
    sent: list[tuple[int, float]] = []
    now = [to_datetime("2026-11-15T12:00:00+00:00")]
    monkeypatch.setattr("akkudoktoreos.core.cache._hold_now", lambda: now[0])
    monkeypatch.setattr("akkudoktoreos.core.cache._key_context_states", {})

    def respond(url, params, timeout):
        sent.append((params["past_days"], params["latitude"]))
        response = Mock()
        response.url = url
        response.raise_for_status.return_value = None
        response.json.return_value = synthetic_openmeteo()
        return response

    config = pvforecast_instance.config
    with patch(
        "akkudoktoreos.prediction.pvforecastakkudoktorlocal.requests.get", side_effect=respond
    ):
        pvforecast_instance._request_local_forecast(force_update=True)
        pvforecast_instance._request_local_forecast()  # unchanged: from the cache
        # A setting the request does not read, e.g. pushed by an adapter on every run.
        config.set_nested_value("elecprice/elecpriceimport/import_json", '{"a": [1.0]}')
        pvforecast_instance._request_local_forecast()
        # Calibration needs the weather of its lookback: more past days.
        config.merge_settings_from_dict(
            {"pvforecast": {"akkudoktor": {"calibration_enabled": True}}}
        )
        pvforecast_instance._request_local_forecast()
        # A second change within the hour keeps the response until an hour after the first.
        now[0] = now[0].add(minutes=10)
        config.merge_settings_from_dict({"general": {"latitude": 48.14, "longitude": 11.58}})
        pvforecast_instance._request_local_forecast()
        now[0] = now[0].add(minutes=51)
        pvforecast_instance._request_local_forecast()

    assert sent == [(2, LATITUDE), (30, LATITUDE), (30, 48.14)]


def _openmeteo_whole_utc_days(url: str, params: dict[str, Any], timeout: float) -> Mock:
    """Answer like Open-Meteo: whole UTC days from the day of the request, end stamps."""
    block = "minutely_15" if "minutely_15" in params else "hourly"
    step = 15 if block == "minutely_15" else 60
    first = to_datetime(in_timezone="UTC").start_of("day").subtract(days=params["past_days"])
    count = (params["past_days"] + params["forecast_days"]) * 24 * 60 // step
    times = [first.add(minutes=i * step).format("YYYY-MM-DDTHH:mm") for i in range(count)]
    response = Mock()
    response.url = url
    response.raise_for_status.return_value = None
    response.json.return_value = {
        "elevation": 37.0,
        block: {"time": times, **{name: [100.0] * count for name in OPENMETEO_VARIABLES}},
    }
    return response


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hours", "resolution_minutes", "interval_seconds", "day"),
    [
        (72, 15, 900, "2026-12-18"),
        (72, 15, 3600, "2026-12-18"),
        (24, 15, 900, "2026-12-18"),
        (48, 60, 3600, "2026-12-18"),
        (47, 60, 900, "2026-12-18"),  # only the one-interval reserve adds the day
        (22, 60, 900, "2026-12-18"),  # the reserve adds no day
        (72, 15, 900, "2026-03-28"),  # spring DST change inside the horizon
        (72, 15, 900, "2026-10-24"),  # autumn DST change inside the horizon
    ],
)
async def test_forecast_cached_before_utc_midnight_covers_the_horizon(
    pvforecast_instance, hours, resolution_minutes, interval_seconds, day
):
    """A run in the hour after UTC midnight still gets PV for its whole horizon (#1763)."""
    pvforecast_instance.config.merge_settings_from_dict(
        {
            "general": {"timezone": "Europe/Berlin"},
            "prediction": {"hours": hours},
            "pvforecast": {"akkudoktor": {"resolution_minutes": resolution_minutes}},
        }
    )
    CacheFileStore().clear(clear_all=True)
    sent = Mock(side_effect=_openmeteo_whole_utc_days)

    async def run_at(moment: DateTime) -> None:
        with patch("pendulum.now", lambda tz=None: moment.in_timezone(tz or "Europe/Berlin")):
            start = get_ems().set_start_datetime(
                to_datetime(in_timezone="Europe/Berlin"), interval_seconds
            )
            await pvforecast_instance._update_local_data()
            grid = build_time_grid(
                interval_seconds=interval_seconds,
                horizon_hours=hours,
                tail_horizon_hours=0,
                prediction_hours=hours,
                start=start,
                observation=get_ems().observation_datetime,
            )
            pv = await read_series(pvforecast_instance, grid, "pvforecast_ac_power", energy=True)
            ones = np.ones(len(pv))
            slice_forecasts(grid, pv, ones, ones, ones)

    fetched = to_datetime(f"{day}T23:59:50+00:00", in_timezone="UTC")
    with patch("akkudoktoreos.prediction.pvforecastakkudoktorlocal.requests.get", sent):
        await run_at(fetched)
        await run_at(fetched.add(minutes=59, seconds=59))

    assert sent.call_count == 1  # the second run used the cached response


@pytest.mark.asyncio
async def test_weather_outage_keeps_the_previous_forecast(pvforecast_instance):
    """One dead weather API must not take the whole prediction update down.

    `PredictionContainer.update_data` re-raises whatever an enabled provider
    raises, so every provider after this one would be skipped and the endpoint
    would answer 400. This fixture retains future samples from the previous run.
    """
    # The stored forecast has to reach past the run start for the fallback to be
    # worth anything, so put the run inside the synthetic window.
    get_ems().set_start_datetime(WINDOW_START.add(days=1))
    with patch.object(
        pvforecast_instance,
        "_request_local_forecast",
        return_value=synthetic_openmeteo(),
    ):
        await pvforecast_instance._update_data(force_update=True)
    stored = await pvforecast_instance.max_datetime()
    assert stored is not None
    records_before = len(pvforecast_instance)

    with patch.object(
        pvforecast_instance,
        "_request_local_forecast",
        side_effect=RuntimeError("Failed to fetch weather from Open-Meteo API"),
    ):
        await pvforecast_instance._update_data(force_update=True)

    assert await pvforecast_instance.max_datetime() == stored
    assert len(pvforecast_instance) == records_before


@pytest.mark.asyncio
async def test_weather_outage_without_any_forecast_still_fails(pvforecast_instance):
    """A cold start has nothing to fall back to, so the caller must hear about it.

    The stored forecast lives in the backing store, not in `records`, so an empty
    store is what a cold start actually looks like.
    """
    await pvforecast_instance.delete_by_datetime()
    with patch.object(
        pvforecast_instance,
        "_request_local_forecast",
        side_effect=RuntimeError("Failed to fetch weather from Open-Meteo API"),
    ):
        with pytest.raises(RuntimeError, match="Failed to fetch weather"):
            await pvforecast_instance._update_data(force_update=True)


def test_local_backend_is_the_default():
    """The online forecast service is overloaded: remote is an explicit opt-in only."""
    from akkudoktoreos.prediction.pvforecast import PVForecastCommonSettings

    assert PVForecastAkkudoktorLocalCommonSettings().backend == "local"
    assert PVForecastCommonSettings().akkudoktor.backend == "local"


def test_backend_default_follows_the_config_file_without_a_stored_value(config_eos):
    """EOS saves no default value, so existing installations follow the changed default.

    A configuration file written by EOS never names a backend that equals the default.
    Only an explicit opt-in to the remote service is stored, and it survives a migration.
    """
    from akkudoktoreos.config.configmigrate import migrate_config_data

    config_eos.merge_settings_from_dict(
        {
            "pvforecast": {
                "provider": "PVForecastAkkudoktor",
                "akkudoktor": {"backend": "local", "calibration_days": 7},
            }
        }
    )
    saved = json.loads(config_eos.to_config_json())["pvforecast"]["akkudoktor"]
    assert saved == {"calibration_days": 7}

    config_eos.merge_settings_from_dict({"pvforecast": {"akkudoktor": {"backend": "remote"}}})
    saved = json.loads(config_eos.to_config_json())["pvforecast"]["akkudoktor"]
    assert saved == {"backend": "remote", "calibration_days": 7}

    # A file saved before the default changed holds no backend: it gets the local one.
    migrated = migrate_config_data(
        {"pvforecast": {"provider": "PVForecastAkkudoktor", "akkudoktor": {"calibration_days": 7}}}
    ).pvforecast
    assert migrated.akkudoktor.backend == "local"
    # An explicit opt-in in a file is kept.
    migrated = migrate_config_data(
        {"pvforecast": {"provider": "PVForecastAkkudoktor", "akkudoktor": {"backend": "remote"}}}
    ).pvforecast
    assert migrated.akkudoktor.backend == "remote"


def test_calibration_rejects_inverted_bounds():
    with pytest.raises(ValueError, match="must not exceed"):
        PVForecastAkkudoktorLocalCommonSettings(
            calibration_min_factor=1.5, calibration_max_factor=0.5
        )


def test_existing_provider_id_is_registered_once(pvforecast_instance):
    providers = get_prediction().providers
    selected = [p for p in providers if p.provider_id() == "PVForecastAkkudoktor"]
    assert selected == [pvforecast_instance]
    assert all(p.provider_id() != "PVForecastAkkudoktorLocal" for p in providers)


@pytest.mark.asyncio
async def test_local_power_contract_for_hourly_and_quarter_hour_consumers(pvforecast_instance):
    """Both optimizer cadences receive W, ready for their W-to-Wh conversion."""
    start = START.add(hours=12)
    frame = pd.DataFrame(
        {
            "ac_power": [1000.0, 2000.0, 3000.0, 4000.0],
            "dc_power": [1100.0, 2200.0, 3300.0, 4400.0],
        },
        index=pd.date_range(start=start, periods=4, freq="15min"),
    )
    with (
        patch.object(pvforecast_instance, "_request_local_forecast", return_value={}),
        patch.object(pvforecast_instance, "_forecast_frame", new=AsyncMock(return_value=frame)),
        patch.object(pvforecast_instance, "_request_forecast") as remote,
    ):
        await pvforecast_instance._update_data(force_update=True)
    remote.assert_not_called()
    quarter_power = await get_prediction().key_to_array(
        "pvforecast_ac_power",
        start_datetime=start,
        end_datetime=start.add(hours=1),
        interval=pendulum.duration(minutes=15),
    )
    hourly_power = await get_prediction().key_to_array(
        "pvforecast_ac_power",
        start_datetime=start,
        end_datetime=start.add(hours=1),
        interval=pendulum.duration(hours=1),
    )
    assert quarter_power == pytest.approx([1000.0, 2000.0, 3000.0, 4000.0])
    assert hourly_power == pytest.approx([2500.0])
    assert float(sum(quarter_power * 0.25)) == pytest.approx(float(sum(hourly_power)))


@pytest.mark.asyncio
@pytest.mark.parametrize("record", ["expired_power", "future_measurement_only"])
async def test_outage_does_not_accept_unusable_stored_data(pvforecast_instance, record):
    if record == "expired_power":
        await pvforecast_instance.update_value(
            START.subtract(hours=1), "pvforecast_ac_power", 1000.0
        )
    else:
        await pvforecast_instance.update_value(
            START.add(hours=1), "pvforecastakkudoktor_ac_power_measured", 1000.0
        )
    with patch.object(
        pvforecast_instance, "_request_local_forecast", side_effect=RuntimeError("outage")
    ):
        with pytest.raises(RuntimeError, match="outage"):
            await pvforecast_instance._update_data(force_update=True)


@pytest.mark.parametrize("through_file_migration", [False, True])
def test_feature_settings_migrate_without_loss_or_input_mutation(
    config_eos, through_file_migration
):
    import copy

    from akkudoktoreos.config.configmigrate import migrate_config_data
    from akkudoktoreos.prediction.pvforecast import PVForecastCommonSettings

    source = {
        "provider": "PVForecastAkkudoktorLocal",
        "provider_settings": {
            "PVForecastAkkudoktorLocal": {
                "calibration_enabled": True,
                "calibration_days": 21,
                "calibration_min_factor": 1.7,
                "calibration_max_factor": 2.1,
            }
        },
    }
    before = copy.deepcopy(source)
    if through_file_migration:
        migrated = migrate_config_data({"pvforecast": source}).pvforecast
    else:
        migrated = PVForecastCommonSettings.model_validate(source)
    assert source == before
    assert migrated.provider == "PVForecastAkkudoktor"
    assert migrated.akkudoktor.backend == "local"
    assert migrated.akkudoktor.calibration_enabled
    assert migrated.akkudoktor.calibration_days == 21
    assert migrated.akkudoktor.calibration_min_factor == 1.7
    assert migrated.akkudoktor.calibration_max_factor == 2.1


def test_current_pv_settings_take_precedence_during_migration(config_eos):
    from akkudoktoreos.config.configmigrate import migrate_config_data

    migrated = migrate_config_data(
        {
            "pvforecast": {
                "provider": "PVForecastAkkudoktorLocal",
                "provider_settings": {
                    "PVForecastAkkudoktorLocal": {
                        "calibration_enabled": True,
                        "calibration_days": 21,
                    }
                },
                "akkudoktor": {"backend": "remote", "calibration_days": 7},
            }
        }
    ).pvforecast
    assert migrated.provider == "PVForecastAkkudoktor"
    assert migrated.akkudoktor.backend == "remote"
    assert migrated.akkudoktor.calibration_days == 7
    assert migrated.akkudoktor.calibration_enabled


@pytest.mark.parametrize(
    "invalid",
    [
        {"resolution_minutes": 5},
        {"calibration_min_factor": 2.0, "calibration_max_factor": 1.0},
        "invalid",
    ],
)
def test_file_migration_rejects_invalid_local_settings(config_eos, invalid):
    from akkudoktoreos.config.configmigrate import migrate_config_data

    with pytest.raises(ValueError):
        migrate_config_data(
            {
                "pvforecast": {
                    "provider": "PVForecastAkkudoktorLocal",
                    "provider_settings": {"PVForecastAkkudoktorLocal": invalid},
                }
            }
        )


@pytest.mark.parametrize(
    ("interval_minutes", "lookback_start", "last", "earliest", "expected"),
    [
        pytest.param(
            15,
            "2025-06-01T00:00:00Z",
            "2025-06-02T00:07:00Z",
            ["2025-06-01T00:04:50Z"],
            ("2025-06-01T00:15:00Z", "2025-06-02T00:00:00Z"),
            id="unaligned-earliest-rounds-up-to-first-covered-slot",
        ),
        pytest.param(
            15,
            "2025-06-01T00:00:00Z",
            "2025-06-02T00:00:00Z",
            ["2025-06-01T00:15:00Z"],
            ("2025-06-01T00:15:00Z", "2025-06-02T00:00:00Z"),
            id="on-grid-earliest-is-kept",
        ),
        pytest.param(
            15,
            "2025-06-01T00:07:00Z",
            "2025-06-02T00:00:00Z",
            ["2025-05-01T00:04:50Z", pd.Timestamp("2025-05-31T23:45:00Z")],
            ("2025-06-01T00:15:00Z", "2025-06-02T00:00:00Z"),
            id="lookback-limited-rounds-up-into-the-lookback",
        ),
        pytest.param(
            60,
            "2025-06-01T06:00:00+05:45",
            "2025-06-02T06:00:00+05:45",
            [pd.Timestamp("2025-05-31T23:45:00")],
            ("2025-06-01T01:00:00Z", "2025-06-02T00:00:00Z"),
            id="quarter-hour-offset-zone-on-utc-grid-naive-model-stamp-is-utc",
        ),
    ],
)
def test_slot_window_bounds_share_the_utc_slot_grid(
    interval_minutes: int,
    lookback_start: str,
    last: str,
    earliest: list[str | pd.Timestamp],
    expected: tuple[str, str],
) -> None:
    window = _slot_window(
        interval_minutes,
        to_datetime(lookback_start),
        to_datetime(last),
        [value if isinstance(value, pd.Timestamp) else to_datetime(value) for value in earliest],
    )

    assert window == SlotWindow(start=pd.Timestamp(expected[0]), end=pd.Timestamp(expected[1]))
    assert window.start_datetime.timezone_name == "UTC"
    assert compare_datetimes(window.start_datetime, to_datetime(expected[0])).equal


def test_slot_window_without_a_whole_slot_is_none() -> None:
    window = _slot_window(
        60,
        to_datetime("2025-06-01T00:00:00Z"),
        to_datetime("2025-06-01T01:30:00Z"),
        [to_datetime("2025-06-01T00:10:00Z")],
    )

    assert window is None


def _unaligned_meter_series(
    frame: pd.DataFrame,
    bias: float,
    first: DateTime,
    until: DateTime,
    cadence_minutes: int,
    timezone: str = "UTC",
    interval_start_labels: bool = True,
) -> pd.Series:
    """Cumulative readings of a real-world-like meter: jittered cadence, unaligned stamps.

    Home Assistant style meters report whenever they change, so neither the first
    reading nor any later reading falls on a slot boundary. The meter measures
    ``bias`` times the modelled power; the stamps carry ``timezone``.
    """
    row_start = pd.DatetimeIndex(frame.index)
    row_length = row_start[1] - row_start[0]
    if not interval_start_labels:
        row_start = row_start - row_length
    epoch = pd.Timestamp(0, tz="UTC")
    energy_kwh = frame["ac_power"].to_numpy(dtype=float) * row_length.total_seconds() / 3600.0
    # Cumulative energy at every row boundary, interpolated to the meter stamps.
    boundaries = pd.DatetimeIndex([*row_start, row_start[-1] + row_length]) - epoch
    cumulative = np.concatenate([[0.0], np.cumsum(energy_kwh * bias / 1000.0)])
    jitter = [0, 21, 47, 13, 34]
    stamps = []
    stamp = _utc_timestamp(first)
    end = _utc_timestamp(until)
    while stamp < end:
        stamps.append(stamp)
        stamp += pd.Timedelta(minutes=cadence_minutes, seconds=jitter[len(stamps) % len(jitter)])
    index = pd.DatetimeIndex(stamps)
    values = np.interp(
        (index - epoch).total_seconds(), boundaries.total_seconds(), cumulative
    ).round(3)
    return pd.Series(values, index=index.tz_convert(timezone))


async def _feed_meters(instance: PVForecastAkkudoktorLocal, meters: dict[str, pd.Series]) -> None:
    """Configure ``meters`` as the PV production meters and store their readings."""
    instance.config.measurement.pv_production_emr_keys = list(meters)
    measurement = get_measurement()
    for key, series in meters.items():
        await measurement.key_from_series(key, series)


@pytest.fixture
def recorded_windows(monkeypatch) -> list[tuple[DateTime, DateTime]]:
    """Record the (start, end) of every PV production energy query."""
    windows: list[tuple[DateTime, DateTime]] = []
    production_total_kwh = PVForecastAkkudoktorLocal._pv_production_total_kwh

    async def recording_production_total_kwh(self, start_datetime, end_datetime, interval):
        windows.append((start_datetime, end_datetime))
        return await production_total_kwh(self, start_datetime, end_datetime, interval)

    monkeypatch.setattr(
        PVForecastAkkudoktorLocal, "_pv_production_total_kwh", recording_production_total_kwh
    )
    return windows


def _calibration_settings(**overrides: Any) -> PVForecastAkkudoktorLocalCommonSettings:
    """Calibration over 30 days with 45-degree azimuth bins.

    The bins expose a slot shift between measured and modelled energy: on a clear-sky
    day a shift lowers the morning bins and raises the evening ones (or the reverse),
    while the global factor barely moves.
    """
    settings: dict[str, Any] = {
        "calibration_enabled": True,
        "calibration_days": 30,
        "calibration_reference_days": 30,
        "calibration_azimuth_bin_degrees": 45,
        **overrides,
    }
    return PVForecastAkkudoktorLocalCommonSettings(**settings)


def _assert_fitted_bias(
    calibration: Optional[tuple[float, np.ndarray]], bias: float, cadence_minutes: int = 5
) -> None:
    """The global factor and every azimuth-bin factor recover the meter bias.

    An hourly meter is interpolated linearly across the curved dawn and dusk
    production, which moves those bins by a few percent in the same direction;
    a slot shift would move east and west bins in opposite directions.
    """
    assert calibration is not None
    global_factor, factors = calibration
    assert global_factor == pytest.approx(bias, abs=0.01)
    np.testing.assert_allclose(factors, bias, atol=0.02 if cadence_minutes <= 15 else 0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("timezone", "first", "cadence_minutes", "interval_minutes", "expected_start"),
    [
        pytest.param(
            "UTC", "2025-06-09T00:04:50Z", 5, 15, "2025-06-09T00:15:00Z", id="meter-start-15min"
        ),
        pytest.param(
            "Asia/Kathmandu",
            "2025-06-09T00:04:50Z",
            5,
            15,
            "2025-06-09T00:15:00Z",
            id="meter-start-15min-offset-zone",
        ),
        pytest.param(
            "Asia/Kathmandu",
            "2025-06-09T00:04:50Z",
            60,
            60,
            "2025-06-09T01:00:00Z",
            id="meter-start-hourly-offset-zone",
        ),
        pytest.param(
            "UTC", "2025-05-31T20:04:50Z", 5, 15, "2025-05-31T23:45:00Z", id="model-start-15min"
        ),
    ],
)
async def test_calibration_with_short_unaligned_meter_history(
    pvforecast_instance,
    recorded_windows,
    timezone: str,
    first: str,
    cadence_minutes: int,
    interval_minutes: int,
    expected_start: str,
):
    """A PV meter younger than the lookback window must still be fitted.

    Regression: the window start was taken from the first PV reading (e.g. 00:04:50)
    without snapping it to the slot grid, so the model grid (00:19:50, 00:34:50, ...)
    never hit a resampled model row and every interval was discarded as NaN. The
    window must start at the first slot the readings fully cover and hold whole
    slots on the UTC grid, also in zones with a quarter-hour offset, and measured
    and modelled energy must line up slot by slot.
    """
    pvforecast_instance.config.merge_settings_from_dict(
        {"general": {"timezone_override": timezone}}
    )
    assert pvforecast_instance.config.general.timezone == timezone
    pvforecast_instance.config.pvforecast.akkudoktor = _calibration_settings()
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    meter = _unaligned_meter_series(
        frame, 0.8, to_datetime(first), START, cadence_minutes, timezone=timezone
    )
    await _feed_meters(pvforecast_instance, {f"pv_unaligned_emr_{cadence_minutes}": meter})

    calibration = await _fit(pvforecast_instance, frame)

    _assert_fitted_bias(calibration, 0.8, cadence_minutes)
    start, end = recorded_windows[0]
    assert compare_datetimes(start, to_datetime(expected_start)).equal
    slot_seconds = interval_minutes * 60
    assert start.timestamp() % slot_seconds == 0
    assert end.timestamp() % slot_seconds == 0


@pytest.mark.asyncio
async def test_calibration_bins_interval_end_labels_by_interval_start(pvforecast_instance):
    """With ``shift_to_interval_start=False`` the rows keep Open-Meteo's end stamps.

    Each row still covers the interval before its label, so the fit must bin it into
    the meter slot of that interval, not into the next one.
    """
    pvforecast_instance.config.pvforecast.akkudoktor = _calibration_settings(
        shift_to_interval_start=False
    )
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    meter = _unaligned_meter_series(
        frame, 0.8, to_datetime("2025-06-09T00:04:50Z"), START, 5, interval_start_labels=False
    )
    await _feed_meters(pvforecast_instance, {"pv_end_labels_emr": meter})

    calibration = await _fit(pvforecast_instance, frame)

    _assert_fitted_bias(calibration, 0.8)


@pytest.mark.asyncio
async def test_calibration_window_is_common_to_all_pv_meters(
    pvforecast_instance, recorded_windows
):
    """Every PV meter must cover the window; one meter alone does not count.

    Meter A runs the whole period, meter B starts later and stops earlier. The fit
    may only use the period both report, which is also where their sum is the plant.
    """
    pvforecast_instance.config.pvforecast.akkudoktor = _calibration_settings()
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    meter_a = _unaligned_meter_series(frame, 0.4, to_datetime("2025-06-09T00:04:50Z"), START, 5)
    meter_b = _unaligned_meter_series(
        frame, 0.4, to_datetime("2025-06-11T03:02:10Z"), to_datetime("2025-06-13T20:00:00Z"), 5
    )
    await _feed_meters(pvforecast_instance, {"pv_common_a_emr": meter_a, "pv_common_b_emr": meter_b})

    calibration = await _fit(pvforecast_instance, frame)

    _assert_fitted_bias(calibration, 0.8)
    start, end = recorded_windows[0]
    assert compare_datetimes(start, to_datetime("2025-06-11T03:15:00Z")).equal
    assert compare_datetimes(end, to_datetime("2025-06-13T19:45:00Z")).equal


@pytest.mark.asyncio
async def test_forecast_reads_the_pv_meter_window_once(pvforecast_instance, monkeypatch):
    """Calibration and snow feedback share one scan of the PV meter readings."""
    pvforecast_instance.config.pvforecast.akkudoktor = _calibration_settings(snow_enabled=True)
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    meter = _unaligned_meter_series(frame, 0.8, to_datetime("2025-06-09T00:04:50Z"), START, 5)
    await _feed_meters(pvforecast_instance, {"pv_read_once_emr": meter})
    reads = 0
    measurement_window = PVForecastAkkudoktorLocal._pv_measurement_window

    async def counting_measurement_window(self):
        nonlocal reads
        reads += 1
        return await measurement_window(self)

    monkeypatch.setattr(
        PVForecastAkkudoktorLocal, "_pv_measurement_window", counting_measurement_window
    )

    await pvforecast_instance._forecast_frame(synthetic_openmeteo())

    assert reads == 1


@pytest.mark.asyncio
async def test_snow_feedback_window_is_on_the_slot_grid(pvforecast_instance, recorded_windows):
    """Snow feedback compares the same whole UTC slots as the calibration fit."""
    pvforecast_instance.config.pvforecast.akkudoktor = _calibration_settings(
        calibration_enabled=False, snow_lookback_days=7
    )
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    meter = _unaligned_meter_series(frame, 0.8, to_datetime("2025-06-09T00:04:50Z"), START, 5)
    await _feed_meters(pvforecast_instance, {"pv_snow_window_emr": meter})
    pv_window = await pvforecast_instance._pv_measurement_window()
    assert pv_window is not None

    observations, interval_hours = await pvforecast_instance._snow_observations(frame, pv_window)

    assert interval_hours == 0.25
    assert observations
    start, end = recorded_windows[0]
    assert compare_datetimes(start, to_datetime("2025-06-09T00:15:00Z")).equal
    # The end is the last slot boundary before the last reading.
    assert end.timestamp() % 900 == 0
    assert compare_datetimes(end, pv_window.last).le
    assert compare_datetimes(end.add(minutes=15), pv_window.last).gt


@pytest.mark.asyncio
async def test_calibration_falls_back_when_the_meter_conversion_fails(
    pvforecast_instance, monkeypatch, caplog
):
    """A broken PV meter history disables calibration instead of the forecast."""
    pvforecast_instance.config.pvforecast.akkudoktor = _calibration_settings(snow_enabled=True)
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    meter = _unaligned_meter_series(frame, 0.8, to_datetime("2025-06-09T00:04:50Z"), START, 5)
    await _feed_meters(pvforecast_instance, {"pv_broken_emr": meter})

    async def failing_production_total_kwh(self, start_datetime, end_datetime, interval):
        raise ValueError("Overlapping source energy intervals.")

    monkeypatch.setattr(
        PVForecastAkkudoktorLocal, "_pv_production_total_kwh", failing_production_total_kwh
    )

    with caplog.at_level("ERROR"):
        forecast = await pvforecast_instance._forecast_frame(synthetic_openmeteo())
        calibration = await _fit(pvforecast_instance, frame)

    assert calibration is None
    np.testing.assert_allclose(forecast["ac_power"], frame["ac_power"])
    assert "calibration: PV meter energy conversion failed" in caplog.text


@pytest.mark.asyncio
async def test_calibration_warns_about_a_stale_common_meter_period(pvforecast_instance, caplog):
    """A PV meter that stopped reporting holds the fit on old data - say so."""
    pvforecast_instance.config.pvforecast.akkudoktor = _calibration_settings()
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    meter = _unaligned_meter_series(frame, 0.8, to_datetime("2025-06-09T00:04:50Z"), START, 5)
    await _feed_meters(pvforecast_instance, {"pv_stale_emr": meter})

    def stale_warnings() -> int:
        return sum(
            record.levelname == "WARNING"
            and "meter 'pv_stale_emr' last reported at" in record.getMessage()
            for record in caplog.records
        )

    with caplog.at_level("WARNING"):
        get_ems().set_start_datetime(START.add(hours=12))
        await _fit(pvforecast_instance, frame)
        fresh = stale_warnings()
        get_ems().set_start_datetime(START.add(days=3))
        calibration = await _fit(pvforecast_instance, frame)
        first_stale_run = stale_warnings()
        await _fit(pvforecast_instance, frame)

    _assert_fitted_bias(calibration, 0.8)
    assert fresh == 0
    assert first_stale_run > 0
    # Once per stale period, not on every run.
    assert stale_warnings() == first_stale_run


@pytest.mark.asyncio
async def test_pv_meter_window_skips_readings_that_vanish_between_scans(
    pvforecast_instance, monkeypatch
):
    """Readings removed between the first and last scan give no window, not an error."""
    pvforecast_instance.config.pvforecast.akkudoktor = _calibration_settings()
    frame = await pvforecast_instance._forecast_frame(synthetic_openmeteo(), calibrate=False)
    meter = _unaligned_meter_series(frame, 0.8, to_datetime("2025-06-09T00:04:50Z"), START, 5)
    await _feed_meters(pvforecast_instance, {"pv_vanishing_emr": meter})
    monkeypatch.setattr(
        type(get_measurement()), "keys_last_datetime", AsyncMock(return_value={})
    )

    assert await pvforecast_instance._pv_measurement_window() is None


@pytest.mark.asyncio
class TestSharedMeterGrids:
    """Compare production meter sharing with independent calibration and snow reads."""

    async def test_snow_ceiling_preserves_hourly_rounding(
        self, pvforecast_instance: PVForecastAkkudoktorLocal
    ) -> None:
        """Identical quarters can lead to opposite decisions at the 10 kW plant ceiling."""
        pv = pvforecast_instance
        pv.config.pvforecast.akkudoktor = _calibration_settings(
            snow_enabled=True, snow_lookback_days=1
        )
        frame = await pv._forecast_frame(synthetic_openmeteo(), calibrate=False)
        start = START.subtract(hours=1)
        key = "pv_threshold_emr"
        common = [(0, 0.0), (1800, 4.549880527425557), (2700, 9.23009504401125), (3600, 11.0)]
        quarters = []
        hourly = []
        accepted = []
        for point in [(2691, 8.72167120987103), (2151, 8.850415197661192)]:
            await get_measurement().delete_by_datetime()
            # Earlier dense readings select quarters for calibration. Recent
            # hourly readings select hours for snow, including the final hour.
            history = [(t, 0.0) for t in range(-172800, -86400, 900)]
            history.extend((t, 0.0) for t in range(-86400, 0, 3600))
            history.extend(sorted([*common, point]))
            series = pd.Series(
                [value for _, value in history],
                index=pd.DatetimeIndex([start.add(seconds=t) for t, _ in history]),
            )
            await _feed_meters(pv, {key: series})
            period = await pv._pv_measurement_window()
            assert period is not None
            calibration, snow = await pv._shared_meter_grids(frame, period)
            assert (calibration.interval_minutes, snow.interval_minutes) == (15, 60)
            assert isinstance(calibration.meters_kwh, dict)
            assert isinstance(snow.meters_kwh, dict)
            quarters.append(calibration.meters_kwh[key][-4:])
            hourly.append(snow.meters_kwh[key][-1])
            observations, hours = await pv._snow_observations(frame, period, snow)
            assert (observations, hours) == await pv._snow_observations(frame, period)
            accepted.append([value for _, _, value in observations if value > 0])

        np.testing.assert_array_equal(quarters[0], quarters[1])
        assert hourly == [11.0, 11.000000000000002]
        assert accepted == [[11.0], []]

    @pytest.mark.parametrize(
        ("older", "recent", "resolution", "start_labels", "expected"),
        [
            (15, 60, 15, True, (900, 3600)),
            (60, 15, 15, False, (3600, 900)),
            (15, 15, 15, True, (900, 900)),
            (60, 60, 60, True, (3600, 3600)),
        ],
    )
    async def test_forecast_matches_separate_reads(
        self,
        pvforecast_instance: PVForecastAkkudoktorLocal,
        older: int,
        recent: int,
        resolution: int,
        start_labels: bool,
        expected: tuple[int, int],
    ) -> None:
        """Infer each grid from its own history even with two unaligned meters."""
        pv = pvforecast_instance
        pv.config.pvforecast.akkudoktor = _calibration_settings(
            calibration_days=3,
            calibration_reference_days=9,
            snow_enabled=True,
            snow_lookback_days=1,
            resolution_minutes=resolution,
            shift_to_interval_start=start_labels,
        )
        data = synthetic_openmeteo(resolution)
        frame = await pv._forecast_frame(data, calibrate=False)
        cutoff = START.subtract(days=1, hours=2)
        meters = {}
        for key, bias in (("pv_east", 0.32), ("pv_west", 0.47)):
            meters[key] = pd.concat(
                [
                    _unaligned_meter_series(
                        frame, bias, first, last, cadence, interval_start_labels=start_labels
                    )
                    for first, last, cadence in [
                        (START.subtract(days=10), cutoff, older),
                        (cutoff, START, recent),
                    ]
                ]
            )
        await _feed_meters(pv, meters)
        meter = get_measurement()
        with patch.object(
            PVForecastAkkudoktorLocal, "_shared_meter_grids", return_value=(None, None)
        ):
            separate = await pv._forecast_frame(data)
        with patch.object(
            type(meter), "cumulative_meter_intervals", wraps=meter.cumulative_meter_intervals
        ) as read:
            shared = await pv._forecast_frame(data)
        read.assert_awaited_once()
        windows = read.await_args_list[0].args[1]
        assert tuple(seconds for _, _, seconds in windows) == expected
        assert not separate["ac_power"].equals(frame["ac_power"])
        pd.testing.assert_frame_equal(shared, separate, check_exact=True)

    @pytest.mark.parametrize(
        ("calibration", "snow", "feedback", "single", "shared"),
        [
            (False, False, False, 0, 0),
            (False, False, True, 0, 0),
            (False, True, False, 0, 0),
            (False, True, True, 1, 0),
            (True, False, False, 1, 0),
            (True, False, True, 1, 0),
            (True, True, False, 1, 0),
            (True, True, True, 0, 1),
        ],
    )
    async def test_enabled_consumers(
        self,
        pvforecast_instance: PVForecastAkkudoktorLocal,
        calibration: bool,
        snow: bool,
        feedback: bool,
        single: int,
        shared: int,
    ) -> None:
        """Convert only for active consumers and skip all reads for the raw model."""
        pv = pvforecast_instance
        pv.config.pvforecast.akkudoktor = _calibration_settings(
            calibration_enabled=calibration, snow_enabled=snow, snow_feedback_enabled=feedback
        )
        await _feed_meters(
            pv,
            {
                "pv_meter": pd.Series(
                    [0.0, 1.0], index=pd.DatetimeIndex([START.subtract(hours=1), START])
                )
            },
        )
        meter = get_measurement()
        data = synthetic_openmeteo()
        with (
            patch.object(type(meter), "meter_energy_kwh", wraps=meter.meter_energy_kwh) as one,
            patch.object(
                type(meter), "cumulative_meter_intervals", wraps=meter.cumulative_meter_intervals
            ) as both,
        ):
            await pv._forecast_frame(data, calibrate=False)
            one.assert_not_awaited()
            both.assert_not_awaited()
            await pv._forecast_frame(data)
        assert (one.await_count, both.await_count) == (single, shared)

    @pytest.mark.parametrize("failed_step", [900, 3600], ids=["calibration", "snow"])
    async def test_integration_failure_is_local_to_one_grid(
        self, pvforecast_instance: PVForecastAkkudoktorLocal, failed_step: int
    ) -> None:
        """A failed integration must leave the other consumer's result intact."""
        pv = pvforecast_instance
        pv.config.pvforecast.akkudoktor = _calibration_settings(
            snow_enabled=True, snow_lookback_days=1
        )
        frame = await pv._forecast_frame(synthetic_openmeteo(), calibrate=False)
        cutoff = START.subtract(days=1, hours=2)
        readings = pd.concat(
            [
                _unaligned_meter_series(frame, 0.8, START.subtract(days=6), cutoff, 15),
                _unaligned_meter_series(frame, 0.8, cutoff, START, 60),
            ]
        )
        await _feed_meters(pv, {"pv_meter": readings})
        period = await pv._pv_measurement_window()
        assert period is not None
        expected_fit = await pv._fit_calibration(frame, period)
        expected_snow = await pv._snow_observations(frame, period)
        assert expected_fit is not None and expected_snow[0]

        integrate = energy._integrate_energy_segments

        def fail_one_grid(*args: Any) -> list[energy.EnergyInterval]:
            if args[4] == failed_step:
                raise ValueError("Integration failed for one grid")
            return integrate(*args)

        with patch.object(energy, "_integrate_energy_segments", fail_one_grid):
            calibration, snow = await pv._shared_meter_grids(frame, period)
            fit = await pv._fit_calibration(frame, period, calibration)
            observations = await pv._snow_observations(frame, period, snow)

        if failed_step == 900:
            assert fit is None
            assert observations == expected_snow
        else:
            assert observations == ([], None)
            assert fit is not None
            assert fit[0] == expected_fit[0]
            np.testing.assert_array_equal(fit[1], expected_fit[1])

    async def test_shared_conversion_failure(
        self, pvforecast_instance: PVForecastAkkudoktorLocal, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A failed shared read keeps both existing fallbacks without retrying."""
        pv = pvforecast_instance
        pv.config.pvforecast.akkudoktor = _calibration_settings(snow_enabled=True)
        await _feed_meters(
            pv,
            {
                "pv_meter": pd.Series(
                    [0.0, 1.0], index=pd.DatetimeIndex([START.subtract(hours=1), START])
                )
            },
        )
        data = synthetic_openmeteo()
        with (
            patch.object(
                type(get_measurement()),
                "cumulative_meter_intervals",
                side_effect=ValueError("broken meter"),
            ) as read,
            caplog.at_level("ERROR"),
        ):
            result = await pv._forecast_frame(data)
        read.assert_awaited_once()
        assert "calibration: PV meter energy conversion failed" in caplog.text
        assert "snow feedback: PV meter energy conversion failed" in caplog.text
        raw = await pv._forecast_frame(data, calibrate=False)
        np.testing.assert_array_equal(result["ac_power"], raw["ac_power"])

    @pytest.mark.parametrize(
        ("older", "recent", "reads"), [(15, 60, 1), (60, 15, 1), (60, 60, 0)]
    )
    async def test_model_only_covers_quarters(
        self, pvforecast_instance: PVForecastAkkudoktorLocal, older: int, recent: int, reads: int
    ) -> None:
        """Only grids with whole slots after the first model row trigger a read."""
        pv = pvforecast_instance
        pv.config.pvforecast.akkudoktor = _calibration_settings(
            snow_enabled=True, snow_lookback_days=1
        )
        end = WINDOW_START.add(minutes=45)
        cutoff = end.subtract(days=1)
        early = pd.date_range(end.subtract(days=7), cutoff, freq=f"{older}min", inclusive="left")
        stamps = early.append(pd.date_range(cutoff, end, freq=f"{recent}min"))
        await _feed_meters(pv, {"pv_meter": pd.Series(np.arange(len(stamps)), index=stamps)})
        meter = get_measurement()
        with (
            patch.object(type(meter), "meter_energy_kwh", wraps=meter.meter_energy_kwh) as one,
            patch.object(type(meter), "cumulative_meter_intervals") as both,
        ):
            await pv._forecast_frame(synthetic_openmeteo())
        both.assert_not_awaited()
        assert one.await_count == reads


class TestMissingIrradiance:
    """Open-Meteo answers null where the weather model has no irradiance."""

    IRRADIANCE = ("shortwave_radiation", "diffuse_radiation", "direct_normal_irradiance")

    @classmethod
    def _response(cls, missing_from: str = "", missing_until: str = "") -> dict:
        """Return three days from the run start on, with null in the period, for interval ends."""
        data = synthetic_openmeteo()
        first = data["minutely_15"]["time"].index("2025-06-15T00:00")
        days = slice(first, first + 3 * 96)
        block = {key: values[days] for key, values in data["minutely_15"].items()}
        data["minutely_15"] = block
        for variable in cls.IRRADIANCE:
            block[variable] = [
                None if missing_from < stamp <= missing_until else value
                for stamp, value in zip(block["time"], block[variable])
            ]
        return data

    @staticmethod
    async def _update(provider: PVForecastAkkudoktorLocal, data: dict) -> pd.Series:
        with patch.object(PVForecastAkkudoktorLocal, "_request_local_forecast", return_value=data):
            await provider._update_data()
        return await provider.key_to_raw_series("pvforecast_ac_power")

    @pytest.mark.asyncio
    async def test_keeps_the_former_forecast(self, pvforecast_instance, caplog):
        def reported_levels() -> set[str]:
            message = "keep the value of the previous forecast, 0 stay without a value"
            return {record.levelname for record in caplog.records if message in record.getMessage()}

        gap = self._response("2025-06-16T00:00", "2025-06-30T00:00")
        before = await self._update(pvforecast_instance, self._response())
        after = await self._update(pvforecast_instance, gap)
        assert before.max() > 5000
        pd.testing.assert_series_equal(before, after)
        assert reported_levels() == {"WARNING"}

        # The next runs do not repeat the warning, also when the time has moved into the gap.
        caplog.clear()
        get_ems().set_start_datetime(START.add(hours=36))
        await self._update(pvforecast_instance, gap)
        assert reported_levels() == {"DEBUG"}

    @pytest.mark.asyncio
    async def test_is_missing_without_a_former_forecast(self, pvforecast_instance, caplog):
        pvforecast_instance.config.prediction.hours = 48
        series = await self._update(
            pvforecast_instance, self._response("2025-06-16T00:00", "2025-06-30T00:00")
        )
        day = series[(series.index >= "2025-06-16T06:00Z") & (series.index < "2025-06-16T18:00Z")]
        assert day.empty
        # The night is 0 W, the day before is known.
        assert series[pd.Timestamp("2025-06-16T23:00Z")] == 0.0
        assert series[pd.Timestamp("2025-06-15T11:00Z")] > 5000
        # Nobody plans with the third day of the response.
        missing = 48 * 4 - len(series.loc["2025-06-15":"2025-06-16"])
        assert f"0 keep the value of the previous forecast, {missing} stay without" in caplog.text

    @pytest.mark.parametrize(
        "start, hours_until_gap, reported",
        [
            ("2026-03-28T10:45:00+01:00", 23, True),  # last hour of the horizon, in spring
            ("2026-10-24T10:45:00+02:00", 24, False),  # first hour behind it, in autumn
        ],
    )
    def test_the_reported_horizon_has_full_hours_over_a_clock_change(
        self, pvforecast_instance, caplog, start, hours_until_gap, reported
    ):
        pvforecast_instance.config.prediction.hours = 24
        begin = to_datetime(start, in_timezone="Europe/Berlin")
        get_ems().set_start_datetime(begin, 900)
        rows = pd.date_range(_utc_timestamp(begin), periods=26 * 4, freq="15min")
        gap = rows[hours_until_gap * 4 : (hours_until_gap + 1) * 4]
        unknown = pd.Series(rows.isin(gap), index=rows)
        pvforecast_instance._report_irradiance_gap(unknown, missing=unknown)
        assert ("4 stay without a value" in caplog.text) is reported

    @pytest.mark.asyncio
    async def test_a_short_gap_is_interpolated(self, pvforecast_instance):
        full = await self._update(pvforecast_instance, self._response())
        await pvforecast_instance.delete_by_datetime()
        series = await self._update(
            pvforecast_instance, self._response("2025-06-16T11:00", "2025-06-16T12:00")
        )
        assert len(series) == len(full)
        assert series.to_numpy() == pytest.approx(full.to_numpy(), rel=0.02, abs=1)

    @pytest.mark.asyncio
    async def test_calibration_skips_unknown_irradiance(self, pvforecast_instance):
        """One missing variable makes the model too low, which is not an error of the plant."""
        pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
            calibration_enabled=True, calibration_azimuth_bin_degrees=0
        )
        data = synthetic_openmeteo()
        raw = await pvforecast_instance._forecast_frame(data, calibrate=False)
        await _feed_measurements(pvforecast_instance, raw, bias=1.0, key="pv_unknown_dni_emr")

        # The gap covers the first and the last hour of the hourly meter only in part.
        block = data["minutely_15"]
        block["direct_normal_irradiance"] = [
            None if stamp < "2025-06-15" and "09:30" < stamp[11:] <= "14:30" else value
            for stamp, value in zip(block["time"], block["direct_normal_irradiance"])
        ]
        calibrated = await pvforecast_instance._forecast_frame(data)

        future = slice("2025-06-16", "2025-06-17")
        assert calibrated["ac_power"][future].sum() == pytest.approx(
            raw["ac_power"][future].sum(), rel=0.005
        )

        # The snow feedback skips the same hours.
        pv_window = await pvforecast_instance._pv_measurement_window()
        observations, _ = await pvforecast_instance._snow_observations(calibrated, pv_window)
        hours = {calibrated.index[first].hour for first, _, _ in observations}
        assert hours == set(range(24)) - set(range(9, 15))

    @pytest.mark.asyncio
    async def test_outage_of_partly_known_days_is_excluded(self, pvforecast_instance):
        """The little energy of the known hours does not make an outage a low-yield day."""
        pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
            calibration_enabled=True,
            calibration_days=7,
            calibration_reference_days=14,
            calibration_azimuth_bin_degrees=0,
        )
        data = synthetic_openmeteo()
        block = data["minutely_15"]
        # Half the sunshine of the other days is far from a low-yield day.
        for variable in self.IRRADIANCE:
            block[variable] = [
                value / 2 if stamp > "2025-06-10" else value
                for stamp, value in zip(block["time"], block[variable])
            ]
        await _feed_measurements_with_recent_outage(
            pvforecast_instance,
            await pvforecast_instance._forecast_frame(data, calibrate=False),
            healthy_bias=0.8,
            outage_bias=0.2,
            outage_days=5,
            key="pv_undetectable_outage_emr",
        )
        for variable in self.IRRADIANCE:
            block[variable] = [
                None if stamp > "2025-06-10" and "04:30" < stamp[11:] <= "16:00" else value
                for stamp, value in zip(block["time"], block[variable])
            ]
        frame = await pvforecast_instance._forecast_frame(data, calibrate=False)

        calibration = await _fit(pvforecast_instance, frame)
        assert calibration is not None
        assert calibration[0] == pytest.approx(0.8, abs=0.01)

    @pytest.mark.parametrize(
        "gap_days",
        [("08", "10", "12", "14"), ("10", "11", "12", "13", "14")],
        ids=["every_other_day", "consecutive_days"],
    )
    @pytest.mark.asyncio
    async def test_shaded_known_hours_are_no_outage(self, pvforecast_instance, caplog, gap_days):
        """Known hours are compared with the same hours of other days, not with whole days."""
        pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
            calibration_enabled=True, calibration_days=7
        )
        data = synthetic_openmeteo()
        plant = await pvforecast_instance._forecast_frame(data, calibrate=False)
        # Shaded from 15:00 on, and a lower level of the whole plant since June 8.
        plant["ac_power"] *= np.where(plant.index.hour < 15, 1.0, 0.3)
        plant["ac_power"] *= np.where(plant.index < pd.Timestamp("2025-06-08", tz="UTC"), 1.0, 0.8)
        await _feed_measurements(
            pvforecast_instance, plant, bias=1.0, key=f"pv_shaded_known_{len(gap_days)}_emr"
        )
        block = data["minutely_15"]
        for variable in self.IRRADIANCE:
            block[variable] = [
                None if stamp[8:10] in gap_days and "00:00" < stamp[11:] <= "16:00" else value
                for stamp, value in zip(block["time"], block[variable])
            ]
        with caplog.at_level("INFO"):
            forecast = await pvforecast_instance._forecast_frame(data)

        assert "PVForecastAkkudoktorLocal calibration over" in caplog.text
        assert "excluded probable outage" not in caplog.text
        day = "2025-06-17"
        assert forecast["ac_power"][day].sum() == pytest.approx(
            plant["ac_power"][day].sum(), rel=0.07
        )

    @classmethod
    def _with_gap(cls, data: dict, days: tuple[str, ...], start: str, end: str) -> dict:
        """Return the response with null in the period of the June days, for interval ends."""
        block = dict(data["minutely_15"])
        for variable in cls.IRRADIANCE:
            block[variable] = [
                None if stamp[8:10] in days and start < stamp[11:] <= end else value
                for stamp, value in zip(block["time"], block[variable])
            ]
        return {**data, "minutely_15": block}

    @pytest.mark.asyncio
    async def test_unshaded_known_hours_hide_no_healthy_day(self, pvforecast_instance, caplog):
        """The high ratio of unshaded known hours is no reference for the complete days."""
        pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
            calibration_enabled=True
        )
        data = synthetic_openmeteo()
        plant = await pvforecast_instance._forecast_frame(data, calibrate=False)
        plant["ac_power"] *= np.where(plant.index.hour < 10, 1.0, 0.2)
        await _feed_measurements(pvforecast_instance, plant, bias=1.0, key="pv_unshaded_known_emr")
        data = self._with_gap(data, ("10", "11", "12", "13", "14"), "10:00", "23:45")
        with caplog.at_level("INFO"):
            await pvforecast_instance._forecast_frame(data)

        assert "PVForecastAkkudoktorLocal calibration over" in caplog.text
        assert "excluded probable outage" not in caplog.text

    @pytest.mark.parametrize("gap", [False, True], ids=["complete", "gap"])
    @pytest.mark.asyncio
    async def test_gap_does_not_admit_a_partial_outage(self, pvforecast_instance, caplog, gap):
        """A weather gap does not change which days are an outage."""
        pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
            calibration_enabled=True, calibration_days=7
        )
        data = synthetic_openmeteo()
        plant = await pvforecast_instance._forecast_frame(data, calibrate=False)
        # The plant's level fell on June 6, the outage is from June 11 to June 14.
        day = plant.index.day
        plant["ac_power"] *= np.select([day < 6, (day >= 11) & (day < 15)], [1.0, 0.5], 0.7)
        await _feed_measurements(
            pvforecast_instance, plant, bias=1.0, key=f"pv_partial_outage_{gap}_emr"
        )
        if gap:
            data = self._with_gap(data, ("11", "12", "13", "14"), "10:00", "12:00")
        with caplog.at_level("INFO"):
            forecast = await pvforecast_instance._forecast_frame(data)

        assert "days [2025-06-11, 2025-06-12, 2025-06-13, 2025-06-14]" in caplog.text
        assert forecast["ac_power"]["2025-06-17"].sum() == pytest.approx(
            plant["ac_power"]["2025-06-17"].sum(), rel=0.01
        )

    @pytest.mark.asyncio
    async def test_low_yield_days_with_a_gap_are_no_outage(self, pvforecast_instance, caplog):
        """Overcast days carry too little evidence, and must not remove the days between them."""
        pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
            calibration_enabled=True, calibration_days=7
        )
        overcast_days = ("10", "12", "14")
        data = synthetic_openmeteo()
        block = data["minutely_15"]
        overcast = [stamp[8:10] in overcast_days for stamp in block["time"]]
        diffuse = [0.08 * value for value in block["shortwave_radiation"]]
        for variable, dim in (
            ("diffuse_radiation", diffuse),
            ("direct_normal_irradiance", [0.0] * len(diffuse)),
            ("shortwave_radiation", diffuse),
        ):
            block[variable] = np.where(overcast, dim, block[variable]).tolist()
        plant = await pvforecast_instance._forecast_frame(data, calibrate=False)
        # A lower level since June 8, and the weather model is too bright on overcast days.
        day = plant.index.day
        plant["ac_power"] *= np.select([np.isin(day, [10, 12, 14]), day < 8], [0.4, 1.0], 0.75)
        await _feed_measurements(pvforecast_instance, plant, bias=1.0, key="pv_overcast_gap_emr")
        with caplog.at_level("INFO"):
            forecast = await pvforecast_instance._forecast_frame(
                self._with_gap(data, overcast_days, "04:30", "06:30")
            )

        assert "excluded probable outage" not in caplog.text
        assert forecast["ac_power"]["2025-06-17"].sum() == pytest.approx(
            plant["ac_power"]["2025-06-17"].sum(), rel=0.05
        )

    @pytest.mark.asyncio
    async def test_calibration_of_a_partly_known_day(self, pvforecast_instance):
        """The known hours get the factors of their azimuth, not the one of the whole day."""
        pvforecast_instance.config.pvforecast.akkudoktor = PVForecastAkkudoktorLocalCommonSettings(
            calibration_enabled=True
        )
        data = synthetic_openmeteo()
        plant = await pvforecast_instance._forecast_frame(data, calibrate=False)
        plant["ac_power"] *= np.where(plant["solar_azimuth"] < 180.0, 1.1, 0.6)
        await _feed_measurements(pvforecast_instance, plant, bias=1.0, key="pv_partly_known_emr")
        complete = await pvforecast_instance._forecast_frame(data)

        block = data["minutely_15"]
        for variable in self.IRRADIANCE:
            block[variable] = [
                None if "2025-06-17T00:00" < stamp <= "2025-06-17T11:00" else value
                for stamp, value in zip(block["time"], block[variable])
            ]
        partly_known = await pvforecast_instance._forecast_frame(data)

        afternoon = slice("2025-06-17T11:00", "2025-06-17T23:45")
        assert partly_known["ac_power"][afternoon].sum() == pytest.approx(
            complete["ac_power"][afternoon].sum(), rel=0.05
        )
        # The other days keep their calibrated total.
        assert partly_known["ac_power"]["2025-06-18"].sum() == pytest.approx(
            complete["ac_power"]["2025-06-18"].sum()
        )
