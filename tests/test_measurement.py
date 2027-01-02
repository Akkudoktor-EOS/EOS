import asyncio
import json
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
import pandas as pd
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pendulum import datetime, duration
from pydantic import ValidationError

from akkudoktoreos.core import pydantic as pydantic_models
from akkudoktoreos.core.coreabc import get_database, get_measurement
from akkudoktoreos.core.dataabc import DataSequence
from akkudoktoreos.core.databaseabc import DatabaseTimestamp
from akkudoktoreos.core.pydantic import PydanticDateTimeSeries
from akkudoktoreos.measurement import energy
from akkudoktoreos.measurement.energy import hourly_energy_to_meter_readings
from akkudoktoreos.measurement.measurement import (
    Measurement,
    MeasurementChannelSettings,
    MeasurementCommonSettings,
    MeasurementDataRecord,
)
from akkudoktoreos.measurement.quality import MeasurementSample, SampleQuality
from akkudoktoreos.server.rest.error import register_problem_handlers
from akkudoktoreos.server.rest.measurement import router as measurement_router
from akkudoktoreos.utils.datetimeutil import (
    compare_datetimes,
    to_datetime,
    to_duration,
)


class TestMeasurementDataRecord:
    """Measurement-specific keys, values, and serialization.

    Generic native-field access is covered by TestDataRecord in test_dataabcrecord.py.
    """

    @pytest.fixture
    def sample_config(self, config_eos):
        """Fixture to configure the measurement keys on the global config."""
        config_eos.measurement.load_emr_keys = ["dish_washer_mr", "temp"]
        config_eos.measurement.pv_production_emr_keys = ["solar_power"]
        return config_eos

    @pytest.fixture
    def record(self, sample_config):
        """Fixture to create a sample MeasurementDataRecord with some measurements set."""
        rec = MeasurementDataRecord(date_time=None)
        rec.configured_data = {"dish_washer_mr": 123.0, "solar_power": 456.0}
        return rec

    def test_record_keys_includes_measurement_keys(self, record):
        """Ensure record_keys includes all configured measurement keys."""
        assert set(record.record_keys()) >= set(record.config.measurement.keys)

    def test_record_keys_writable_includes_measurement_keys(self, record):
        """Ensure record_keys_writable includes all configured measurement keys."""
        assert set(record.record_keys_writable()) >= set(record.config.measurement.keys)

    def test_getitem_existing_field(self, record):
        """Test that __getitem__ returns correct value for existing native field."""
        date_time = "2024-01-01T00:00:00+00:00"
        record.date_time = date_time
        assert compare_datetimes(record["date_time"], to_datetime(date_time)).equal

    def test_getitem_existing_measurement(self, record):
        """Test that __getitem__ retrieves existing measurement values."""
        assert record["dish_washer_mr"] == 123.0
        assert record["solar_power"] == 456.0

    def test_getitem_missing_measurement_returns_none(self, record):
        """Test that __getitem__ returns None for missing but known measurement keys."""
        assert record["temp"] is None

    def test_getitem_raises_keyerror(self, record):
        """Test that __getitem__ raises KeyError for completely unknown keys."""
        with pytest.raises(KeyError):
            _ = record["nonexistent"]

    def test_setitem_measurement(self, record):
        """Test setting a known measurement key using __setitem__."""
        record["temp"] = 25.5
        assert record["temp"] == 25.5

    def test_setitem_invalid_key_raises(self, record):
        """Test that __setitem__ raises KeyError for unknown keys."""
        with pytest.raises(KeyError):
            record["unknown_key"] = 123

    def test_delitem_measurement(self, record):
        """Test deleting a known measurement key using __delitem__."""
        del record["solar_power"]
        assert record["solar_power"] is None

    def test_delitem_unknown_raises(self, record):
        """Test that __delitem__ raises KeyError for unknown keys."""
        with pytest.raises(KeyError):
            del record["nonexistent"]

    def test_attribute_get_existing_measurement(self, record):
        """Test accessing an existing measurement via attribute."""
        assert record.dish_washer_mr == 123.0

    def test_attribute_get_missing_measurement(self, record):
        """Test accessing a missing but known measurement returns None."""
        assert record.temp is None

    def test_attribute_get_invalid_raises(self, record):
        """Test accessing an unknown attribute raises AttributeError."""
        with pytest.raises(AttributeError):
            _ = record.nonexistent

    def test_attribute_set_existing_measurement(self, record):
        """Test setting a known measurement key via attribute."""
        record.temp = 99.9
        assert record["temp"] == 99.9

    def test_attribute_set_invalid_raises(self, record):
        """Test setting an unknown attribute raises AttributeError."""
        with pytest.raises(AttributeError):
            record.invalid = 123

    def test_delattr_measurement(self, record):
        """Test deleting a known measurement key via attribute."""
        record.temp = 88.0
        del record.temp
        assert record.temp is None

    def test_delattr_ignored_missing_measurement_key(self, record):
        """Test deleting a known measurement key that was never set is a no-op."""
        del record.temp
        assert record.temp is None

    def test_len_and_iter(self, record):
        """Test that __len__ and __iter__ behave as expected."""
        keys = list(iter(record))
        assert set(record.record_keys_writable()) == set(keys)
        assert len(record) == len(keys)

    def test_hasattr_behavior(self, record):
        """Test that hasattr returns True for fields and known measurements."""
        assert hasattr(record, "date_time")
        assert hasattr(record, "dish_washer_mr")
        assert hasattr(record, "temp")  # allowed, even if not yet set
        assert not hasattr(record, "nonexistent")

    def test_model_validate_roundtrip(self, record):
        """Test that MeasurementDataRecord can be serialized and revalidated."""
        dumped = record.model_dump()
        restored = MeasurementDataRecord.model_validate(dumped)
        assert restored.dish_washer_mr == 123.0
        assert restored.solar_power == 456.0
        assert restored.temp is None  # not set

    def test_copy_preserves_measurements(self, record):
        """Test that copying preserves measurement values."""
        record.temp = 22.2
        copied = record.model_copy()
        assert copied.dish_washer_mr == 123.0
        assert copied.temp == 22.2
        assert copied is not record

    def test_inequality_differs_with_measurements(self, record):
        """Test that records with different measurements are not equal."""
        other = record.model_copy(deep=True)
        # Modify one measurement value in the copy
        other["dish_washer_mr"] = 999.9
        assert record != other

    def test_in_operator_for_measurements_and_fields(self, record):
        """Ensure 'in' works for both fields and configured measurement keys."""
        assert "dish_washer_mr" in record
        assert "solar_power" in record
        assert "date_time" in record  # standard field
        assert "temp" in record  # allowed but not yet set
        assert "unknown" not in record

    def test_dir_includes_measurement_keys(self, record):
        """`dir(record)` should include measurement keys for introspection.
        It shall not include the internal 'measurements' attribute.
        """
        keys = dir(record)
        assert "measurements" not in keys
        for key in record.config.measurement.keys:
            assert key in keys

    def test_configured_data_keys_reads_devices_once_and_does_not_mutate(self, record):
        """`configured_data_keys()` must read `devices.measurement_keys` once without mutating."""
        from unittest.mock import PropertyMock, patch

        shared_keys = ["dish_washer_mr"]
        with (
            patch.object(
                type(record.config.measurement),
                "keys",
                new_callable=PropertyMock,
                return_value=shared_keys,
            ),
            patch.object(
                type(record.config.devices),
                "measurement_keys",
                new_callable=PropertyMock,
                return_value=["device_key_1", "dish_washer_mr"],
            ) as device_keys_mock,
        ):
            result = MeasurementDataRecord.configured_data_keys()

        assert device_keys_mock.call_count == 1
        assert shared_keys == ["dish_washer_mr"]
        assert result == ["dish_washer_mr", "device_key_1"]


@pytest.mark.asyncio
class TestMeasurement:
    """Test suite for the Measuremen class."""

    @pytest_asyncio.fixture
    async def measurement_eos(self, config_eos):
        """Fixture to create a Measurement instance."""
        # Load meter readings are in kWh
        config_eos.measurement.load_emr_keys = ["load0_mr", "load1_mr", "load2_mr", "load3_mr"]
        measurement = get_measurement()
        await measurement.delete_by_datetime(None, None)
        # Warn-once state lives on the shared singleton; start each test fresh.
        measurement._reported_warnings.clear()
        record0 = MeasurementDataRecord(
            date_time=datetime(2023, 1, 1, hour=0),
            load0_mr=100,
            load1_mr=200,
        )
        assert record0.load0_mr == 100
        assert record0.load1_mr == 200
        records = [
            MeasurementDataRecord(
                date_time=to_datetime("2023-01-01T00:00:00"),
                load0_mr=100,
                load1_mr=200,
            ),
            MeasurementDataRecord(
                date_time=to_datetime("2023-01-01T01:00:00"),
                load0_mr=150,
                load1_mr=250,
            ),
            MeasurementDataRecord(
                date_time=to_datetime("2023-01-01T02:00:00"),
                load0_mr=200,
                load1_mr=300,
            ),
            MeasurementDataRecord(
                date_time=to_datetime("2023-01-01T03:00:00"),
                load0_mr=250,
                load1_mr=350,
            ),
            MeasurementDataRecord(
                date_time=to_datetime("2023-01-01T04:00:00"),
                load0_mr=300,
                load1_mr=400,
            ),
            MeasurementDataRecord(
                date_time=to_datetime("2023-01-01T05:00:00"),
                load0_mr=350,
                load1_mr=450,
            ),
        ]
        for record in records:
            await measurement.insert_by_datetime(record)
        return measurement

    async def test_series_import_keeps_health_responsive_during_response_render(
        self, measurement_eos: DataSequence, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The response uses a detached snapshot while other requests can run."""
        from akkudoktoreos.server.eos import app

        loop = asyncio.get_running_loop()
        loop_thread = get_ident()
        rendering = asyncio.Event()
        release_rendering = Event()
        from_series = PydanticDateTimeSeries.from_series

        def held_render(
            _cls: type[PydanticDateTimeSeries], series: pd.Series
        ) -> PydanticDateTimeSeries:
            if get_ident() != loop_thread:
                loop.call_soon_threadsafe(rendering.set)
                if not release_rendering.wait(timeout=6):
                    pytest.fail("Timed out waiting to release the series response renderer")
            return from_series(series)

        monkeypatch.setattr(PydanticDateTimeSeries, "from_series", classmethod(held_render))
        start = to_datetime("2023-01-02T00:00:00Z", in_timezone="UTC")
        values = {start.to_iso8601_string(): 90.0, start.add(hours=1).to_iso8601_string(): 95.0}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            upload = asyncio.create_task(
                client.put(
                    "/v1/measurement/series",
                    params={"key": "load0_mr"},
                    json={"data": values, "dtype": "float64", "tz": "UTC"},
                )
            )
            render_started = asyncio.create_task(rendering.wait())
            try:
                async with asyncio.timeout(5):
                    await asyncio.wait(
                        (upload, render_started), return_when=asyncio.FIRST_COMPLETED
                    )
                    assert rendering.is_set()
                    assert (await client.get("/v1/health")).status_code == 200
                    await measurement_eos.update_value(start, "load0_mr", 999.0)
                    assert not upload.done()
            finally:
                release_rendering.set()
                render_started.cancel()
                response = await asyncio.wait_for(upload, timeout=5)

        assert response.status_code == 200
        returned = response.json()["data"]
        assert {key: returned[key] for key in values} == values
        assert await measurement_eos.key_to_value("load0_mr", start) == 999.0

    async def test_series_answer_is_not_validated_again(
        self, measurement_eos: DataSequence, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The answer is the JSON of the model, with null for a missing value."""
        from akkudoktoreos.server.eos import app

        start = to_datetime("2023-01-02T00:00:00Z", in_timezone="UTC")
        await measurement_eos.update_value(start, "load0_mr", float("nan"))
        render = Mock(wraps=pydantic_models._render_index_in_tz)
        monkeypatch.setattr(pydantic_models, "_render_index_in_tz", render)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/v1/measurement/series",
                params={
                    "key": "load0_mr",
                    "start_datetime": start.to_iso8601_string(),
                    "dropna": False,
                },
            )

        assert response.headers["content-type"] == "application/json"
        assert response.json() == {
            "data": {"2023-01-02T00:00:00Z": None},
            "dtype": "float64",
            "tz": "UTC",
        }
        assert render.call_count == 1

    async def test_series_value_that_is_no_json_is_a_server_error(
        self, measurement_eos: DataSequence
    ) -> None:
        """The request is fine, so the answer is not 400."""
        from akkudoktoreos.server.eos import app

        start = to_datetime("2023-01-02T00:00:00Z", in_timezone="UTC")
        await measurement_eos.update_value(start, "load0_mr", "\ud800")

        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/v1/measurement/series", params={"key": "load0_mr"})

        assert response.status_code == 500

    @pytest.mark.parametrize(
        "args, kwargs, stored",
        [
            (({"load0_mr": 2.0},), {"load0_mr": float("inf")}, None),
            (("load0_mr", 2.0), {"load0_mr": float("-inf")}, None),
            (("load0_mr", np.float32("inf")), {}, None),
            (({"load0_mr": float("inf")},), {"load0_mr": 2.0}, 2.0),
        ],
    )
    async def test_update_value_checks_the_value_it_stores(
        self, measurement_eos, args, kwargs, stored
    ):
        """An infinite value is refused in every form, but only if it would be stored."""
        when = datetime(2030, 1, 1)
        if stored is None:
            with pytest.raises(ValueError, match="not a finite number"):
                await measurement_eos.update_value(when, *args, **kwargs)
        else:
            await measurement_eos.update_value(when, *args, **kwargs)
        record = await measurement_eos.get_by_datetime(when)
        assert (record and record["load0_mr"]) == stored

    async def test_interval_count(self, measurement_eos):
        """Test interval count calculation."""
        start = to_datetime("2023-01-01T00:00:00")
        end = to_datetime("2023-01-01T03:00:00")
        interval = duration(hours=1)

        assert measurement_eos._interval_count(start, end, interval) == 3

    async def test_interval_count_invalid_end_before_start(self, measurement_eos):
        """Test interval count raises ValueError when end_datetime is before start_datetime."""
        start = to_datetime("2023-01-01T03:00:00")
        end = to_datetime("2023-01-01T00:00:00")
        interval = duration(hours=1)

        with pytest.raises(ValueError, match="end_datetime must be after start_datetime"):
            measurement_eos._interval_count(start, end, interval)

    async def test_interval_count_invalid_non_positive_interval(self, measurement_eos):
        """Test interval count raises ValueError when interval is non-positive."""
        start = to_datetime("2023-01-01T00:00:00")
        end = to_datetime("2023-01-01T03:00:00")

        with pytest.raises(ValueError, match="interval must be positive"):
            measurement_eos._interval_count(start, end, duration(hours=0))

    async def test_meter_energy_kwh_valid_input(self, measurement_eos):
        """Energy per interval is the difference of the readings at its boundaries."""
        result = await measurement_eos.meter_energy_kwh(
            ["load0_mr", "load1_mr"],
            to_datetime("2023-01-01T00:00:00"),
            to_datetime("2023-01-01T05:00:00"),
            to_duration("1 hour"),
        )

        np.testing.assert_array_equal(result["load0_mr"], [50, 50, 50, 50, 50])
        np.testing.assert_array_equal(result["load1_mr"], [50, 50, 50, 50, 50])

    async def test_meter_energy_kwh_interpolates_a_missing_reading(self, measurement_eos):
        """A reading missing at an interval boundary is interpolated from its neighbours."""
        start_datetime = to_datetime("2023-01-01T00:00:00")
        record = await measurement_eos.get_by_datetime(to_datetime("2023-01-01T05:00:00"))
        assert record is not None
        await measurement_eos.delete_by_datetime(
            start_datetime=to_datetime("2023-01-01T05:00:00"),
            end_datetime=to_datetime("2023-01-01T06:00:00"),
        )
        record.date_time = to_datetime("2023-01-01T06:00:00")
        record.load1_mr = 500
        await measurement_eos.insert_by_datetime(record)

        result = await measurement_eos.meter_energy_kwh(
            ["load1_mr"], start_datetime, to_datetime("2023-01-01T06:00:00"), to_duration("1 hour")
        )

        np.testing.assert_array_equal(result["load1_mr"], [50.0, 50.0, 50.0, 50.0, 50.0, 50.0])

    async def test_meter_energy_kwh_is_nan_outside_the_readings(self, measurement_eos):
        """Intervals before the first or after the last reading are unknown."""
        result = await measurement_eos.meter_energy_kwh(
            ["load0_mr", "load2_mr"],
            to_datetime("2022-12-31T23:00:00"),
            to_datetime("2023-01-01T07:00:00"),
            to_duration("1 hour"),
        )

        np.testing.assert_array_equal(
            result["load0_mr"], [np.nan, 50, 50, 50, 50, 50, np.nan, np.nan]
        )
        assert np.isnan(result["load2_mr"]).all()

    async def test_meter_energy_kwh_extends_a_partial_last_interval(self, measurement_eos):
        """A period that ends inside an interval still yields that full interval."""
        result = await measurement_eos.meter_energy_kwh(
            ["load0_mr"],
            to_datetime("2023-01-01T00:00:00"),
            to_datetime("2023-01-01T02:20:00"),
            to_duration("1 hour"),
        )

        np.testing.assert_array_equal(result["load0_mr"], [50, 50, 50])

    async def test_meter_energy_kwh_negative_interval(self, measurement_eos):
        """A non-positive interval is rejected."""
        with pytest.raises(ValueError, match="positive whole number of seconds"):
            await measurement_eos.meter_energy_kwh(
                ["load0_mr"],
                to_datetime("2023-01-01T00:00:00"),
                to_datetime("2023-01-01T05:00:00"),
                to_duration(-3600),
            )

    @pytest.mark.parametrize(
        ("day", "zone", "context"),
        [
            ("2025-03-30", "Europe/Berlin", 120),
            ("2025-10-26", "Europe/Berlin", 3600),
            ("2025-01-01", "Asia/Kathmandu", 900),
        ],
    )
    async def test_cumulative_meter_intervals_match_independent_reads(
        self, measurement_eos: Measurement, day: str, zone: str, context: int
    ) -> None:
        """Both edges, missing readings, quality flags and resets match separate reads."""
        meter = measurement_eos
        meter.config.measurement.energy_context_seconds = context
        start = to_datetime(f"{day}T00:00:00Z", in_timezone=zone)
        keys = ["load0_mr", "load1_mr"]
        for key in keys:
            offsets = [0, 3600, 7200] if key == keys[0] else [0, 301, 1750, 3600, 6940, 7200]
            await meter.import_samples(
                [
                    MeasurementSample(
                        key=key,
                        date_time=start.add(seconds=t),
                        value=None if t == 1750 else t / 3600,
                        quality=SampleQuality(
                            status="estimated" if t == 301 else "measured", reset=t == 6940
                        ),
                    )
                    for t in offsets
                ]
            )
        end = start.add(hours=2)
        windows = [
            (start, end, 3600),
            (start.add(minutes=30), end, 900),
            (start, end.subtract(minutes=30), 900),
            (start.add(minutes=15), start.add(minutes=30), 900),
        ]
        with (
            patch.object(type(meter), "db_iterate_records", wraps=meter.db_iterate_records) as scan,
            patch.object(energy, "_energy_segments", wraps=energy._energy_segments) as prepare,
        ):
            results = await meter.cumulative_meter_intervals(keys, windows)
        scan.assert_called_once()
        assert prepare.call_count == len(keys)
        for (left, right, seconds), result in zip(windows, results, strict=True):
            assert not isinstance(result, ValueError)
            for key in keys:
                assert result[key] == await meter.energy_intervals(key, left, right, seconds)
        if context == 120:
            assert not isinstance(results[1], ValueError)
            assert not isinstance(results[2], ValueError)
            assert [slot.energy_wh for slot in results[1][keys[0]][:2]] == [None, None]
            assert [slot.energy_wh for slot in results[2][keys[0]][-2:]] == [None, None]

    async def test_cumulative_meter_intervals_reject_invalid_windows(
        self, measurement_eos: Measurement
    ) -> None:
        """Validate all grids before integrating any segments."""
        start = to_datetime("2025-01-01", in_timezone="UTC")
        end = start.add(hours=1)
        assert await measurement_eos.cumulative_meter_intervals(["load0_mr"], []) == []
        for window, reason in [
            ((start, start, 900), "positive range"),
            ((end, start, 900), "positive range"),
            ((start, end, 0), "Positive integer"),
            ((start.naive(), end, 900), "Explicit timezone"),
        ]:
            with pytest.raises(ValueError, match=reason):
                await measurement_eos.cumulative_meter_intervals(["load0_mr"], [window])

    async def test_keys_first_and_last_datetime(self, measurement_eos):
        """First and last valid reading per key, each key on its own.

        load1_mr reports two days longer than load0_mr, so the backward scan finds the
        two last readings in different windows; a trailing non-finite value of
        load0_mr is no reading.
        """
        for hour in range(6, 54):
            await measurement_eos.update_value(
                to_datetime("2023-01-01T00:00:00").add(hours=hour), "load1_mr", 450 + hour
            )
        await measurement_eos.update_value(
            to_datetime("2023-01-03T12:00:00"), "load0_mr", float("nan")
        )
        keys = ["load0_mr", "load1_mr", "load1_mr", "load2_mr"]

        firsts = await measurement_eos.keys_first_datetime(keys)
        lasts = await measurement_eos.keys_last_datetime(keys)

        assert firsts == {
            "load0_mr": to_datetime("2023-01-01T00:00:00"),
            "load1_mr": to_datetime("2023-01-01T00:00:00"),
        }
        assert lasts == {
            "load0_mr": to_datetime("2023-01-01T05:00:00"),
            "load1_mr": to_datetime("2023-01-03T05:00:00"),
        }
        timezone = measurement_eos.config.general.timezone
        assert all(stamp.timezone_name == timezone for stamp in [*firsts.values(), *lasts.values()])

    @pytest.mark.parametrize(
        ("emr_max_gap_seconds", "channel_max_gap_seconds", "expected_kwh"),
        [
            # Default limit (3 h): a 6 h gap has no energy value.
            ("default", None, [np.nan] * 6),
            # No limit: the gap's energy is spread evenly, as before the limit.
            (None, None, [1.0] * 6),
            # An own channels entry overrides the limit for its meter.
            ("default", 86400, [1.0] * 6),
        ],
    )
    async def test_emr_meter_gap_limit(
        self, measurement_eos, emr_max_gap_seconds, channel_max_gap_seconds, expected_kwh
    ):
        """A *_emr_keys meter gap longer than emr_max_gap_seconds is unknown energy."""
        settings = measurement_eos.config.measurement
        settings.load_emr_keys = ["load_gap_mr"]
        if emr_max_gap_seconds != "default":
            settings.emr_max_gap_seconds = emr_max_gap_seconds
        if channel_max_gap_seconds is not None:
            settings.channels = {
                "load_gap_mr": MeasurementChannelSettings(
                    quantity="cumulative_energy",
                    unit="kWh",
                    max_gap_seconds=channel_max_gap_seconds,
                )
            }
        start = to_datetime("2023-01-02T00:00:00")
        await measurement_eos.update_value(start, "load_gap_mr", 10.0)
        await measurement_eos.update_value(start.add(hours=6), "load_gap_mr", 16.0)

        energy = await measurement_eos.meter_energy_kwh(
            ["load_gap_mr"], start, start.add(hours=6), to_duration("1 hour")
        )

        np.testing.assert_allclose(energy["load_gap_mr"], expected_kwh)

    async def test_conversion_failure_is_logged_once_per_streak(self, measurement_eos, caplog):
        """Error on the first failure, debug while it persists, error again after a success."""

        def levels() -> set[str]:
            levels = {r.levelname for r in caplog.records if "conversion failed" in r.getMessage()}
            caplog.clear()
            return levels

        with caplog.at_level("DEBUG"):
            measurement_eos.report_conversion_failure("consumer", "consumer: conversion failed")
            assert levels() == {"ERROR"}
            measurement_eos.report_conversion_failure("consumer", "consumer: conversion failed")
            assert levels() == {"DEBUG"}
            # Each consumer has its own streak.
            measurement_eos.report_conversion_failure("other", "other: conversion failed")
            assert levels() == {"ERROR"}
            measurement_eos.clear_conversion_failure("consumer")
            measurement_eos.report_conversion_failure("consumer", "consumer: conversion failed")
            assert levels() == {"ERROR"}

    @pytest.mark.parametrize("as_dataframe", [False, True])
    async def test_import_warns_once_about_an_unknown_key(
        self, measurement_eos, caplog, as_dataframe
    ):
        """The values of the valid key are stored, each unknown key is a warning once."""
        measurement_eos.config.merge_settings_from_dict(
            {
                "measurement": {"load_emr_keys": ["load0_mr"]},
                "devices": {"batteries": {"bat": {}}},
            }
        )
        stamp = to_datetime("2023-01-02T00:00:00")

        async def reported(*keys: str, key_prefix: str = "") -> set[str]:
            caplog.clear()
            data = {"load0_mr": [500.0], **{key: [1.0] for key in keys}}
            if as_dataframe:
                await measurement_eos.import_from_dataframe(
                    pd.DataFrame(data, index=[stamp]), key_prefix
                )
            else:
                await measurement_eos.import_from_dict(
                    {"start_datetime": stamp, "interval": "1 hour", **data}, key_prefix
                )
            messages = [r.getMessage() for r in caplog.records]
            # All reported keys, so that a false report of `start_datetime` or `interval` fails.
            # The sensors of the devices are allowed keys, too.
            return {
                m.split("'")[1]
                for m in messages
                if "ignored, the key is not configured" in m and "'bat-soc-factor'" in m
            }

        with caplog.at_level("WARNING"):
            assert await reported("typo") == {"typo"}
            assert await reported("typo", "other") == {"other"}
            # A configured key that the prefix leaves out
            assert await reported("bat-soc-factor", key_prefix="load") == set()
        assert await measurement_eos.key_to_value("load0_mr", stamp) == 500.0

    async def test_keys_valid_datetimes(self, measurement_eos):
        """Stamps of valid readings in [start, end): invalid quality does not count."""
        stamp = to_datetime("2023-01-01T02:00:00")
        record = await measurement_eos.db_get_record(DatabaseTimestamp.from_datetime(stamp))
        record.sample_quality["load0_mr"] = SampleQuality(status="invalid")
        await measurement_eos.db_mark_dirty_record(record)

        stamps = await measurement_eos.keys_valid_datetimes(
            ["load0_mr", "load_silent_mr"],
            to_datetime("2023-01-01T01:00:00"),
            to_datetime("2023-01-01T04:00:00"),
        )

        assert stamps == {
            "load0_mr": [to_datetime("2023-01-01T01:00:00"), to_datetime("2023-01-01T03:00:00")],
            "load_silent_mr": [],
        }

    async def test_valid_readings(self, measurement_eos):
        """Times and values of valid readings in [start, end), ascending, as arrays."""
        stamp = to_datetime("2023-01-01T02:00:00")
        record = await measurement_eos.db_get_record(DatabaseTimestamp.from_datetime(stamp))
        record.sample_quality["load0_mr"] = SampleQuality(status="invalid")
        await measurement_eos.db_mark_dirty_record(record)
        first, last = to_datetime("2023-01-01T01:00:00"), to_datetime("2023-01-01T03:00:00")

        found = await measurement_eos.valid_readings(
            ["load0_mr", "load_silent_mr"], first, to_datetime("2023-01-01T04:00:00")
        )

        times, values = found["load0_mr"]
        assert times.tolist() == [first.timestamp(), last.timestamp()]
        expected = [await measurement_eos.key_to_value("load0_mr", at) for at in (first, last)]
        assert values.tolist() == expected
        assert [len(part) for part in found["load_silent_mr"]] == [0, 0]

    async def test_load_total_kwh_warns_once_about_a_silent_meter(self, measurement_eos, caplog):
        """A configured meter that never reports is a warning once, not on every run."""
        measurement_eos.config.measurement.load_emr_keys = ["load0_mr", "load_silent_mr"]
        period = {
            "start_datetime": to_datetime("2023-01-01T00:00:00"),
            "end_datetime": to_datetime("2023-01-01T03:00:00"),
            "interval": to_duration("1 hour"),
        }

        def silent_meter_warnings() -> int:
            return sum(
                record.levelname == "WARNING"
                and "'load_silent_mr' gives no usable energy" in record.getMessage()
                for record in caplog.records
            )

        with caplog.at_level("WARNING"):
            await measurement_eos.load_total_kwh(**period)
            first_run = silent_meter_warnings()
            await measurement_eos.load_total_kwh(**period)

        assert first_run > 0
        assert silent_meter_warnings() == first_run

    async def test_load_total_kwh_empty_store_without_period(self, measurement_eos):
        """No data and no period yields an empty result, not an error."""
        await measurement_eos.delete_by_datetime(None, None)

        result = await measurement_eos.load_total_kwh()

        assert result.shape == (0,)

    async def test_load_total_kwh(self, measurement_eos):
        """Test total load calculation."""
        # Only these meters report; a silent configured meter makes the total unknown.
        measurement_eos.config.measurement.load_emr_keys = ["load0_mr", "load1_mr"]
        start_datetime = to_datetime("2023-01-01T03:00:00")
        end_datetime = to_datetime("2023-01-01T05:00:00")
        interval = duration(hours=1)

        result = await measurement_eos.load_total_kwh(
            start_datetime=start_datetime, end_datetime=end_datetime, interval=interval
        )

        # Expected total load per interval
        expected = np.array([100, 100])  # Differences between consecutive meter readings
        np.testing.assert_array_equal(result, expected)

    async def test_load_total_kwh_of_hourly_energy_readings(self, measurement_eos):
        """Hour energy converted for `/gesamtlast` comes back for exactly its own hour.

        The energy of the row that starts at 06:00 is the load of [06:00, 07:00).
        """
        measurement_eos.config.measurement.load_emr_keys = ["test_household_emr"]
        await measurement_eos.delete_by_datetime(None, None)
        rows = [
            ("2026-11-26T04:00:00+01:00", 1.0),
            ("2026-11-26T05:00:00+01:00", 2.0),
            ("2026-11-26T06:00:00+01:00", 3.0),
            ("2026-11-26T07:00:00+01:00", 0.5),
            ("2026-11-26T08:00:00+01:00", 4.0),
        ]
        dates, values = hourly_energy_to_meter_readings(
            [(to_datetime(time), kwh) for time, kwh in rows]
        )
        await measurement_eos.key_from_lists("test_household_emr", dates, values)

        result = await measurement_eos.load_total_kwh(
            start_datetime=to_datetime("2026-11-26T06:00:00+01:00"),
            end_datetime=to_datetime("2026-11-26T07:00:00+01:00"),
            interval=to_duration("1 hour"),
        )
        np.testing.assert_allclose(result, [3.0])

        result = await measurement_eos.load_total_kwh(
            start_datetime=to_datetime("2026-11-26T04:00:00+01:00"),
            end_datetime=to_datetime("2026-11-26T09:00:00+01:00"),
            interval=to_duration("1 hour"),
        )
        np.testing.assert_allclose(result, [kwh for _, kwh in rows])

    async def test_load_total_kwh_of_hourly_energy_on_daylight_saving_change(self, measurement_eos):
        """On 25.10.2026 (25 hours in Europe/Berlin) every elapsed hour keeps its own energy."""
        measurement_eos.config.measurement.load_emr_keys = ["test_household_emr"]
        await measurement_eos.delete_by_datetime(None, None)
        first = to_datetime("2026-10-24T22:00:00+00:00")  # 00:00 CEST
        energy = [1.0 + k / 10 for k in range(25)]
        dates, values = hourly_energy_to_meter_readings(
            [(first + to_duration(f"{k} hours"), kwh) for k, kwh in enumerate(energy)]
        )
        await measurement_eos.key_from_lists("test_household_emr", dates, values)

        result = await measurement_eos.load_total_kwh(
            start_datetime=first,
            end_datetime=first + to_duration("25 hours"),
            interval=to_duration("1 hour"),
        )

        np.testing.assert_allclose(result, energy)

    async def test_load_total_kwh_no_data(self, measurement_eos):
        """Test total load calculation with no data."""
        measurement_eos._db_reset_state()
        start_datetime = to_datetime("2023-01-01T00:00:00")
        end_datetime = to_datetime("2023-01-01T03:00:00")
        interval = duration(hours=1)

        result = await measurement_eos.load_total_kwh(start_datetime=start_datetime, end_datetime=end_datetime, interval=interval)
        # No data: the load of every interval is unknown, not zero.
        assert result.shape == (3,)
        assert np.isnan(result).all()

    async def test_load_total_kwh_partial_intervals(self, measurement_eos):
        """Test total load calculation with partial intervals."""
        measurement_eos.config.measurement.load_emr_keys = ["load0_mr", "load1_mr"]
        start_datetime = to_datetime("2023-01-01T00:30:00") # Start in the middle of an interval
        end_datetime = to_datetime("2023-01-01T01:30:00") # End in the middle of another interval
        interval = duration(hours=1)

        result = await measurement_eos.load_total_kwh(
            start_datetime=start_datetime, end_datetime=end_datetime, interval=interval
        )
        expected = np.array([100])  # Only one complete interval covered
        np.testing.assert_array_equal(result, expected)


    async def test_load_total_kwh_follows_a_jittered_meter(self, measurement_eos):
        """Hourly load energy is exact for a meter reporting at arbitrary stamps.

        The meter reports every ~5 minutes off the hour. Load is 1 kW until noon and
        3 kW afterwards; each hour must get exactly its own energy, also around the step.
        """
        measurement_eos.config.measurement.load_emr_keys = ["load_jitter_mr"]
        start = to_datetime("2023-02-01T00:00:00Z")
        jitter = [0, 21, 47, 13, 34]
        stamp = to_datetime("2023-01-31T23:57:10Z")
        energy_kwh = 0.0
        step = 0
        while compare_datetimes(stamp, to_datetime("2023-02-02T00:15:00Z")).lt:
            await measurement_eos.update_value(stamp, "load_jitter_mr", round(energy_kwh, 6))
            following = stamp.add(minutes=5, seconds=jitter[step % len(jitter)])
            noon = to_datetime("2023-02-01T12:00:00Z")
            seconds_before_noon = max(0.0, min(following.timestamp(), noon.timestamp()) - stamp.timestamp())
            seconds_after_noon = (following.timestamp() - stamp.timestamp()) - seconds_before_noon
            energy_kwh += (1.0 * seconds_before_noon + 3.0 * seconds_after_noon) / 3600.0
            stamp = following
            step += 1

        result = await measurement_eos.load_total_kwh(
            start_datetime=start, end_datetime=start.add(days=1), interval=to_duration("1 hour")
        )

        # Away from the step every hour is exact. The step lies inside one ~5-minute
        # reading interval, which a meter cannot resolve: hours 11 and 12 share it, but
        # keep their sum (a bucket-mean conversion moves about half an hour across).
        np.testing.assert_allclose(result[:11], 1.0, atol=1e-5)
        np.testing.assert_allclose(result[13:], 3.0, atol=1e-5)
        assert result[11] == pytest.approx(1.0, abs=0.05)
        assert result[12] == pytest.approx(3.0, abs=0.05)
        assert result[11] + result[12] == pytest.approx(4.0, abs=1e-5)

    async def test_load_total_kwh_is_nan_without_full_coverage(self, measurement_eos):
        """An hour a load meter does not fully cover is unknown, not zero load."""
        result = await measurement_eos.load_total_kwh(
            start_datetime=to_datetime("2023-01-01T03:00:00"),
            end_datetime=to_datetime("2023-01-01T07:00:00"),
            interval=to_duration("1 hour"),
        )

        # load2_mr and load3_mr are configured but never report.
        assert np.isnan(result).all()
        measurement_eos.config.measurement.load_emr_keys = ["load0_mr", "load1_mr"]
        result = await measurement_eos.load_total_kwh(
            start_datetime=to_datetime("2023-01-01T03:00:00"),
            end_datetime=to_datetime("2023-01-01T07:00:00"),
            interval=to_duration("1 hour"),
        )
        np.testing.assert_array_equal(result, [100.0, 100.0, np.nan, np.nan])


class TestMeasurementFileRestore:
    @pytest.fixture
    def file_measurements(self, config_eos, tmp_path, monkeypatch):
        measurement = get_measurement()
        config_eos.measurement.load_emr_keys = ["meter"]
        config_eos.general.data_folder_path = tmp_path
        config_eos.database.provider = None
        measurement._db_reset_state()
        monkeypatch.setattr(DataSequence, "save", AsyncMock(return_value=False))
        monkeypatch.setattr(DataSequence, "load", AsyncMock(return_value=False))
        try:
            yield measurement
        finally:
            measurement._db_reset_state()

    @pytest.mark.asyncio
    async def test_json_roundtrip_restores_records_into_existing_singleton(self, file_measurements):
        measurement = file_measurements
        await measurement.update_value(to_datetime("2026-09-16T08:00:00Z"), "meter", 123.5)
        await measurement.update_value("2026-09-16T09:00:00Z", "meter", 124.0)
        assert await measurement.save()
        measurement._db_reset_state()

        assert await measurement.load()
        assert get_measurement() is measurement
        assert [record["meter"] for record in measurement.records] == [123.5, 124.0]
        restored_hours = []
        for record in measurement.records:
            assert record.date_time is not None
            restored_hours.append(record.date_time.in_timezone("UTC").hour)
        assert restored_hours == [8, 9]
        # Reloading must update matching timestamps, without duplicating them.
        assert await measurement.load()
        assert len(measurement.records) == 2

    @pytest.mark.asyncio
    async def test_json_restore_preserves_other_in_memory_timestamps(self, file_measurements):
        measurement = file_measurements
        await measurement.update_value("2026-09-16T08:00:00Z", "meter", 123.5)
        assert await measurement.save()
        measurement._db_reset_state()
        await measurement.update_value("2026-09-16T09:00:00Z", "meter", 124.0)
        assert await measurement.load()
        assert [record["meter"] for record in measurement.records] == [123.5, 124.0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            "invalid json",
            json.dumps(
                {
                    "records": [
                        {"date_time": "2026-09-16T08:00:00Z", "meter": 123.5},
                        {"date_time": "not a date", "meter": 124.0},
                    ]
                }
            ),
        ],
    )
    async def test_invalid_json_does_not_partially_restore(self, file_measurements, payload):
        measurement = file_measurements
        measurement._measurement_file_path().write_text(payload, encoding="utf-8")
        assert await measurement.load() is False
        assert measurement.records == []

        # The next save writes a new file; the former one stays for a repair.
        assert await measurement.save()
        path = measurement._measurement_file_path()
        (kept,) = path.parent.glob("measurement.json.invalid-*")
        assert kept.read_text(encoding="utf-8") == payload

    @pytest.mark.asyncio
    async def test_database_success_does_not_read_json(self, file_measurements, monkeypatch):
        measurement = file_measurements
        measurement._measurement_file_path().write_text("invalid json", encoding="utf-8")
        monkeypatch.setattr(DataSequence, "load", AsyncMock(return_value=True))
        assert await measurement.load()

    @pytest.mark.asyncio
    async def test_failed_write_reports_failure_and_keeps_the_file(
        self, file_measurements, monkeypatch
    ):
        measurement = file_measurements
        await measurement.update_value("2026-09-16T08:00:00Z", "meter", 123.5)
        assert await measurement.save()
        path = measurement._measurement_file_path()
        before = path.read_text(encoding="utf-8")

        def write_partly(self, data, **kwargs):
            with self.open("w", encoding="utf-8") as file:
                file.write(data[:10])
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as patched:
            patched.setattr(Path, "write_text", write_partly)
            assert await measurement.save() is False

        assert path.read_text(encoding="utf-8") == before
        assert list(path.parent.glob("measurement*")) == [path]

    @pytest.mark.asyncio
    async def test_database_without_changes_writes_no_json(self, file_measurements, monkeypatch):
        """An idle save must not leave a snapshot that restores deleted measurements later."""
        measurement = file_measurements
        monkeypatch.setattr(Measurement, "db_enabled", True)

        assert await measurement.save()

        assert not measurement._measurement_file_path().exists()

    @pytest.mark.asyncio
    async def test_missing_json_reports_not_loaded(self, file_measurements):
        assert await file_measurements.load() is False


CHANNELS = {
    "house_power": dict(quantity="power", unit="W", integration_method="hold", max_gap_seconds=120),
    "house_meter": dict(quantity="cumulative_energy", unit="kWh"),
    "house_interval": dict(
        quantity="interval_energy", unit="Wh", interval_seconds=900, timestamp_reference="start"
    ),
}


class TestMeasurementChannels:
    @pytest.fixture
    def nonenergy_measurement(self, config_eos):
        measurement = get_measurement()
        previous, records = config_eos.measurement, measurement.records
        try:
            config_eos.measurement = MeasurementCommonSettings.model_validate(
                dict(
                    channels={
                        "room": dict(quantity="temperature", unit="degC"),
                        "presence": dict(quantity="presence", unit="1"),
                        "power": CHANNELS["house_power"],
                    }
                )
            )
            measurement._db_reset_state()
            yield measurement
        finally:
            measurement._db_reset_state()
            measurement.records = records
            config_eos.measurement = previous

    @pytest.mark.parametrize(
        "definition",
        [
            dict(quantity="power", unit="kWh", integration_method="hold", max_gap_seconds=60),
            dict(quantity="power", unit="W"),
            dict(quantity="power", unit="W", integration_method="hold", max_gap_seconds=0),
            dict(quantity="cumulative_energy", unit="W"),
            dict(quantity="cumulative_energy", unit="kWh", timestamp_reference="end"),
            dict(quantity="interval_energy", unit="Wh", interval_seconds=900),
            dict(
                quantity="interval_energy",
                unit="Wh",
                interval_seconds=True,
                timestamp_reference="end",
            ),
        ],
    )
    def test_reject_ambiguous_channel(self, definition):
        with pytest.raises(ValidationError):
            MeasurementChannelSettings(**definition)

    @pytest.mark.parametrize(
        "legacy_field",
        ["load_emr_keys", "grid_import_emr_keys", "grid_export_emr_keys", "pv_production_emr_keys"],
    )
    def test_legacy_keys_keep_meter_semantics(self, legacy_field):
        settings = MeasurementCommonSettings.model_validate(
            dict(**{legacy_field: ["legacy"]}, channels=CHANNELS)
        )
        assert settings.keys == sorted(["legacy", *CHANNELS])
        compatible = MeasurementCommonSettings.model_validate(
            dict(**{legacy_field: ["legacy"]}, channels={"legacy": CHANNELS["house_meter"]})
        )
        assert compatible.keys == ["legacy"]
        with pytest.raises(ValidationError, match="must remain"):
            MeasurementCommonSettings.model_validate(
                dict(**{legacy_field: ["legacy"]}, channels={"legacy": CHANNELS["house_power"]})
            )

    def test_emr_max_gap_seconds_default(self):
        """Three hours tolerate hourly meters with jitter; None turns the limit off."""
        assert MeasurementCommonSettings().emr_max_gap_seconds == 10800
        assert MeasurementCommonSettings(emr_max_gap_seconds=None).emr_max_gap_seconds is None
        with pytest.raises(ValidationError):
            MeasurementCommonSettings(emr_max_gap_seconds=0)

    @pytest.mark.parametrize("key", ["", " x", "date_time", "configured_data", "keys", "_private"])
    def test_reject_reserved_key(self, key):
        with pytest.raises(ValidationError):
            MeasurementCommonSettings.model_validate(dict(channels={key: CHANNELS["house_meter"]}))

    @pytest.mark.parametrize(
        "definition",
        [
            dict(quantity="temperature", unit="W"),
            dict(quantity="temperature", unit="kWh"),
            dict(quantity="temperature", unit="degC", integration_method="linear"),
            dict(quantity="temperature", unit="degC", max_gap_seconds=60),
            dict(quantity="presence", unit="degC"),
            dict(quantity="presence", unit="1", interval_seconds=900, timestamp_reference="start"),
            dict(quantity="voltage", unit="W"),
            dict(quantity="voltage", unit="V", max_gap_seconds=60),
        ],
    )
    def test_nonenergy_units_and_time_semantics_are_explicit(self, definition):
        with pytest.raises(ValidationError):
            MeasurementChannelSettings.model_validate(definition)

    @pytest.mark.asyncio
    async def test_raw_history_preserves_unknown_zero_quality_and_original_times(
        self, nonenergy_measurement
    ):
        measurement = nonenergy_measurement
        start = to_datetime("2026-09-10T18:00:00Z")
        await measurement.import_samples(
            [
                MeasurementSample(
                    date_time=start,
                    key="room",
                    value=20.125,
                    quality=SampleQuality(status="estimated"),
                ),
                MeasurementSample(date_time=start, key="presence", value=0),
                MeasurementSample(date_time=start.add(seconds=17), key="power", value=800),
                MeasurementSample(date_time=start.add(seconds=37), key="room", value=0),
                MeasurementSample(
                    date_time=start.add(seconds=129),
                    key="presence",
                    value=None,
                    quality=SampleQuality(status="unavailable"),
                ),
            ]
        )
        presence = await measurement.get_samples("presence", start, start.add(days=56))
        assert [sample.value for sample in presence] == [0, None]
        assert [sample.date_time for sample in presence] == [start, start.add(seconds=129)]
        assert [sample.quality.status for sample in presence] == ["measured", "unavailable"]
        assert [
            sample.value
            for sample in await measurement.get_samples("presence", start, start.add(seconds=129))
        ] == [0]
        room = await measurement.get_samples("room", start, start.add(minutes=3))
        assert [sample.value for sample in room] == [20.125, 0]
        assert room[0].quality.status == "estimated"
        # Consumers must not mutate stored quality through the returned DTO.
        presence[0].quality.status = "invalid"
        assert (await measurement.get_samples("presence", start, start.add(minutes=3)))[
            0
        ].quality.status == "measured"
        with pytest.raises(ValueError, match="shorter range"):
            await measurement.get_samples("presence", start, start.add(minutes=3), max_samples=1)
        with pytest.raises(ValueError, match="90 days"):
            await measurement.get_samples("presence", start, start.add(days=91))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("delete", [True, False])
    async def test_new_value_does_not_inherit_the_old_quality(self, nonenergy_measurement, delete):
        measurement = nonenergy_measurement
        when = to_datetime("2026-09-10T18:00:00Z")
        invalid = SampleQuality(status="invalid")
        await measurement.import_samples(
            [MeasurementSample(date_time=when, key=key, value=20, quality=invalid)
             for key in ("room", "power")]
        )
        if delete:
            await measurement.key_delete_by_datetime("room")

        await measurement.update_value(when, "room", 21.0)

        record = measurement.records[0]
        assert "room" not in record.sample_quality
        assert record.sample_quality["power"].status == "invalid"

    @pytest.mark.asyncio
    async def test_a_sample_sets_its_value_and_quality_together(self, nonenergy_measurement):
        measurement = nonenergy_measurement
        when = to_datetime("2026-09-10T18:00:00Z")
        await measurement.import_samples(
            [MeasurementSample(date_time=when, key="room", value=20,
                               quality=SampleQuality(status="invalid"))]
        )
        record = measurement.records[0]

        record.set_sample("room", 22.0, SampleQuality(status="measured"))

        assert record["room"] == 22.0
        assert record.sample_quality["room"].status == "measured"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", [-1, 0.5, 2])
    async def test_invalid_presence_rejects_entire_batch(self, nonenergy_measurement, value):
        measurement = nonenergy_measurement
        start = to_datetime("2026-09-10T18:00:00Z")
        await measurement.import_samples(
            [MeasurementSample(date_time=start, key="room", value=20.125)]
        )
        with pytest.raises(ValueError, match="Presence samples"):
            await measurement.import_samples(
                [
                    MeasurementSample(date_time=start, key="room", value=25),
                    MeasurementSample(date_time=start, key="presence", value=value),
                ]
            )
        assert (await measurement.get_samples("room", start, start.add(seconds=1)))[
            0
        ].value == 20.125
        assert await measurement.get_samples("presence", start, start.add(seconds=1)) == []

    @pytest.mark.asyncio
    async def test_mutated_nonfinite_temperature_cannot_be_imported(self, nonenergy_measurement):
        sample = MeasurementSample(
            date_time=to_datetime("2026-09-10T18:00:00Z"), key="room", value=20
        )
        sample.value = float("nan")
        with pytest.raises(ValidationError):
            await nonenergy_measurement.import_samples([sample])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key", ["room", "presence"])
    async def test_energy_queries_reject_nonenergy_channels(self, nonenergy_measurement, key):
        start = to_datetime("2026-09-10T18:00:00Z")
        with pytest.raises(ValueError, match="does not represent power or energy"):
            await nonenergy_measurement.energy_intervals(key, start, start.add(minutes=15))

    def test_sample_api_roundtrips_nonenergy_quality_without_energy_conversion(
        self, nonenergy_measurement
    ):
        app = FastAPI()
        register_problem_handlers(app)
        app.include_router(measurement_router)
        payload: list[dict[str, object]] = [
            dict(
                date_time="2026-09-10T18:00:00Z",
                key="room",
                value=-2.5,
                quality={"status": "measured"},
            ),
            dict(
                date_time="2026-09-10T18:00:00Z",
                key="presence",
                value=0,
                quality={"status": "measured"},
            ),
            dict(
                date_time="2026-09-10T18:01:00Z",
                key="presence",
                value=None,
                quality={"status": "unavailable"},
            ),
        ]
        params = dict(start="2026-09-10T18:00:00Z", end="2026-11-05T18:00:00Z")
        with TestClient(app) as client:
            response = client.put("/v1/measurement/samples", json=payload)
            assert response.status_code == 200, response.text
            samples = client.get("/v1/measurement/samples", params=params | {"key": "presence"})
            assert samples.status_code == 200, samples.text
            assert [s["value"] for s in samples.json()] == [0, None]
            assert samples.json()[1]["quality"]["status"] == "unavailable"
            assert (
                client.get("/v1/measurement/samples", params=params | {"key": "room"}).json()[0][
                    "value"
                ]
                == -2.5
            )
            assert (
                client.put(
                    "/v1/measurement/samples", json=[payload[1] | {"value": 0.3}]
                ).status_code
                == 422
            )
            assert (
                client.put(
                    "/v1/measurement/samples", json=[payload[1] | {"value": True}]
                ).status_code
                == 422
            )
            energy_params = params | {"end": "2026-09-10T18:15:00Z"}
            for key in ("room", "presence"):
                assert (
                    client.get(
                        "/v1/measurement/energy", params=energy_params | {"key": key}
                    ).status_code
                    == 422
                )

    @pytest.mark.asyncio
    async def test_existing_import_and_file_reload(self, config_eos, tmp_path, monkeypatch):
        """All three quantities retain their raw values through the existing file path."""
        measurement = get_measurement()
        previous_settings = config_eos.measurement
        previous_records = measurement.records
        previous_folder = config_eos.general.data_folder_path
        try:
            config_eos.measurement = MeasurementCommonSettings.model_validate(
                dict(channels=CHANNELS)
            )
            config_eos.general.data_folder_path = tmp_path
            measurement._db_reset_state()
            values = dict(house_power=800.0, house_meter=12345.6, house_interval=200.0)
            for key, value in values.items():
                (await measurement.update_value(to_datetime("2026-09-10T18:00:00Z"), key, value))
            assert set(values).issubset(measurement.record_keys)
            monkeypatch.setattr(DataSequence, "save", AsyncMock(return_value=False))
            monkeypatch.setattr(DataSequence, "load", AsyncMock(return_value=False))
            assert await measurement.save()
            measurement._db_reset_state()
            assert await measurement.load()
            assert len(measurement.records) == 1
            for key, value in values.items():
                assert measurement.records[0][key] == value
            restored = MeasurementDataRecord.model_validate_json(
                measurement.records[0].model_dump_json()
            )
            assert restored.configured_data == values
            settings = MeasurementCommonSettings.model_validate_json(
                config_eos.measurement.model_dump_json()
            )
            assert settings.model_dump() == config_eos.measurement.model_dump()
        finally:
            measurement._db_reset_state()
            measurement.records = previous_records
            config_eos.measurement = previous_settings
            config_eos.general.data_folder_path = previous_folder


class TestMeasurementSensorChannels:
    """Sensors of heat sources and thermal zones need no `measurement.channels` entry."""

    SENSORS = [
        ("living-room-temperature-degc", "temperature", "degC"),
        ("living-presence", "presence", "1"),
        ("outdoor-temperature-degc", "temperature", "degC"),
        ("living-target-degc", "temperature", "degC"),
        ("living-air-degc", "temperature", "degC"),
        ("heatpump_power_w", "power", "W"),
        ("heatpump_heat_w", "power", "W"),
        ("heatpump_delivery_temperature_c", "temperature", "degC"),
        ("heatpump_source_temperature_c", "temperature", "degC"),
    ]

    @pytest.fixture
    def thermal_measurement(self, config_eos):
        """Measurement of an EOS with a heat pump heating a zone, like in issue #1745."""
        config_eos.merge_settings_from_dict(
            {
                "devices": {
                    "heat_sources": {
                        "my_heat_pump": {
                            "kind": "heat_pump",
                            "enabled": True,
                            "max_electric_power_w": 3000,
                            "zone_ids": ["living_area"],
                            "electric_power_measurement_key": "heatpump_power_w",
                            "thermal_power_measurement_key": "heatpump_heat_w",
                            "heat_pump": {
                                "preset": "wolf_cha07",
                                "delivery_temperature_measurement_key": (
                                    "heatpump_delivery_temperature_c"
                                ),
                                "source_temperature_measurement_key": (
                                    "heatpump_source_temperature_c"
                                ),
                            },
                        }
                    }
                },
                "thermal": {
                    "zones": {
                        "living_area": {
                            "enabled": True,
                            "room_temperature_measurement_key": "living-room-temperature-degc",
                            "presence_measurement_key": "living-presence",
                            "outdoor_temperature_measurement_key": "outdoor-temperature-degc",
                            "target_measurement_key": "living-target-degc",
                            "model_reference": "living_area",
                            "comfort": {
                                "min_temperature_c": 20,
                                "target_temperature_c": 21,
                                "max_temperature_c": 23,
                            },
                            "distribution": {
                                "kind": "air",
                                "air_capacity_j_per_k": 100000.0,
                                "air_temperature_bounds": {
                                    "min_temperature_c": 5.0,
                                    "max_temperature_c": 60.0,
                                },
                                "fan_levels": [{"level_id": "low", "conductance_w_per_k": 100.0}],
                                "default_fan_level_id": "low",
                            },
                            "distribution_measurements": {
                                "air_temperature_measurement_key": "living-air-degc"
                            },
                        }
                    }
                },
            }
        )
        measurement = get_measurement()
        records = measurement.records
        measurement._db_reset_state()
        try:
            yield measurement
        finally:
            measurement._db_reset_state()
            measurement.records = records

    @pytest.mark.parametrize(("key", "quantity", "unit"), SENSORS)
    def test_channel_follows_the_setting(self, thermal_measurement, key, quantity, unit):
        channel = thermal_measurement.measurement_channel(key)

        assert (channel.quantity, channel.unit) == (quantity, unit)

    def test_power_sensor_holds_its_value_over_short_gaps(self, thermal_measurement):
        channel = thermal_measurement.measurement_channel("heatpump_power_w")

        assert channel.integration_method == "hold"
        assert channel.max_gap_seconds == 600

    @pytest.mark.asyncio
    async def test_history_of_a_room_sensor_is_read(self, thermal_measurement):
        """The thermal planning reads the room temperature put by the REST API (#1745)."""
        when = to_datetime("2026-12-18T14:50:00Z")
        await thermal_measurement.update_value(when, "living-room-temperature-degc", 21.6)

        samples = await thermal_measurement.get_samples(
            "living-room-temperature-degc", when.subtract(hours=1), when.add(seconds=1)
        )

        assert [sample.value for sample in samples] == [21.6]

    @pytest.mark.asyncio
    async def test_presence_sensor_accepts_only_presence_values(self, thermal_measurement):
        when = to_datetime("2026-12-18T14:50:00Z")
        with pytest.raises(ValueError, match="Presence samples"):
            await thermal_measurement.import_samples(
                [MeasurementSample(date_time=when, key="living-presence", value=0.5)]
            )

    def test_own_channel_wins_and_is_listed_once(self, config_eos, thermal_measurement):
        own = {
            "quantity": "power",
            "unit": "kW",
            "integration_method": "linear",
            "max_gap_seconds": 120,
        }
        room = {"quantity": "temperature", "unit": "degC"}
        config_eos.merge_settings_from_dict(
            {
                "measurement": {
                    "channels": {"heatpump_power_w": own, "living-room-temperature-degc": room}
                }
            }
        )

        channel = thermal_measurement.measurement_channel("heatpump_power_w")
        keys = MeasurementDataRecord.record_keys()

        assert channel.model_dump(exclude_none=True) == own
        assert keys.count("heatpump_power_w") == 1
        assert keys.count("living-room-temperature-degc") == 1

    def test_other_keys_still_need_a_channel(self, thermal_measurement):
        with pytest.raises(ValueError, match="No measurement channel definition for 'other'"):
            thermal_measurement.measurement_channel("other")


@pytest.mark.asyncio
class TestMeasurementCommonPeriod:
    """Common period of a meter group and its warnings."""

    @pytest_asyncio.fixture
    async def measurement(self, config_eos):
        # Configured meter keys are writable record keys of the store.
        config_eos.measurement.load_emr_keys = ["meter_a_mr", "meter_b_mr"]
        measurement = get_measurement()
        await measurement.delete_by_datetime(None, None)
        measurement._reported_warnings.clear()
        yield measurement
        await measurement.delete_by_datetime(None, None)
        measurement._reported_warnings.clear()

    @staticmethod
    def warnings(caplog, text: str) -> int:
        return sum(
            record.levelname == "WARNING" and text in record.getMessage()
            for record in caplog.records
        )

    async def test_silent_group_is_warned_again_after_it_reported(self, measurement, caplog):
        keys = ["meter_a_mr", "meter_b_mr"]
        start = to_datetime("2024-01-01T00:00:00Z")
        with caplog.at_level("WARNING"):
            assert await measurement.keys_common_period(keys, "test") is None
            first = self.warnings(caplog, "have no valid readings")
            for hour in range(3):
                for key in keys:
                    await measurement.update_value(start.add(hours=hour), key, 10.0 + hour)
            assert await measurement.keys_common_period(keys, "test") is not None
            await measurement.delete_by_datetime(None, None)
            assert await measurement.keys_common_period(keys, "test") is None

        assert first > 0
        assert self.warnings(caplog, "have no valid readings") > first

    async def test_single_reading_is_no_replaced_meter(self, measurement, caplog):
        await measurement.update_value(to_datetime("2024-01-01T00:00:00Z"), "meter_a_mr", 10.0)

        with caplog.at_level("WARNING"):
            assert await measurement.keys_common_period(["meter_a_mr"], "test") is None

        assert self.warnings(caplog, "share no period") == 0

    async def test_touching_replacement_is_a_replaced_meter(self, measurement, caplog):
        """A swap where the new meter starts at the old meter's last stamp is named."""
        start = to_datetime("2024-01-01T00:00:00Z")
        for hour in range(4):
            await measurement.update_value(start.add(hours=hour), "meter_a_mr", 10.0 + hour)
            await measurement.update_value(start.add(hours=3 + hour), "meter_b_mr", 50.0 + hour)

        with caplog.at_level("WARNING"):
            assert await measurement.keys_common_period(["meter_a_mr", "meter_b_mr"], "test") is None

        assert self.warnings(caplog, "meter 'meter_a_mr' last reported at") > 0


@pytest.mark.asyncio
class TestMeasurementCompaction:
    """Database compaction keeps the raw measurements."""

    @pytest_asyncio.fixture
    async def stored_meter(self, config_eos, tmp_path):
        """Grid import meter in a SQLite store, read every 5 minutes, with a 6 h outage.

        The meter counts 0.05 kWh per 5 minutes (600 W) from 00:00 to 12:00 and does not
        report between 02:00 and 08:00 (longer than the default gap limit of 3 h).
        """
        config_eos.measurement.grid_import_emr_keys = ["grid_import_mr"]
        config_eos.general.data_folder_path = tmp_path
        # The database keeps its backend, and so its storage path, while the provider
        # stays the same: switch to no database first, so that SQLite opens in tmp_path.
        config_eos.database.provider = None
        await get_database().open()
        config_eos.database.provider = "SQLite"
        await get_database().open()
        measurement = get_measurement()
        measurement._db_reset_state()
        start = to_datetime("2024-01-01T00:00:00Z")
        try:
            for step in range(12 * 12 + 1):
                if 24 < step < 96:
                    continue
                await measurement.update_value(
                    start.add(minutes=5 * step), "grid_import_mr", 100.0 + 0.05 * step
                )
            await measurement.save()
            yield measurement, start
        finally:
            config_eos.database.provider = None
            await get_database().open()
            measurement._db_reset_state()

    async def test_meter_outage_stays_unknown(self, stored_meter) -> None:
        """A meter outage longer than the gap limit stays unknown after compaction."""
        measurement, start = stored_meter
        outage = (start.add(hours=3), start.add(hours=7))
        before = await measurement.energy_intervals("grid_import_mr", *outage, 3600)
        assert [interval.coverage_status for interval in before] == ["invalid"] * 4

        await measurement.db_compact()

        after = await measurement.energy_intervals("grid_import_mr", *outage, 3600)
        assert [(interval.energy_wh, interval.coverage_status) for interval in after] == [
            (None, "invalid")
        ] * 4

    async def test_meter_readings_stay_unchanged(self, stored_meter) -> None:
        """Compaction keeps the readings, so the energy at the compaction cutoff stays right."""
        measurement, start = stored_meter
        readings = await measurement.key_to_lists("grid_import_mr")

        await measurement.db_compact()

        # Newest reading 12:00: the 2 h tier would compact everything before 10:00.
        energy = await measurement.energy_intervals(
            "grid_import_mr", start.add(hours=9), start.add(hours=10), 900
        )
        assert [interval.energy_wh for interval in energy] == pytest.approx([150.0] * 4)
        assert await measurement.key_to_lists("grid_import_mr") == readings

    async def test_old_meter_outage_stays_unknown(self, stored_meter) -> None:
        """An outage more than 14 days before the newest reading also stays unknown."""
        measurement, start = stored_meter
        await measurement.update_value(start.add(days=20), "grid_import_mr", 200.0)
        await measurement.save()
        outage = (start.add(hours=3), start.add(hours=7))

        assert await measurement.db_compact() == 0

        after = await measurement.energy_intervals("grid_import_mr", *outage, 3600)
        assert [(interval.energy_wh, interval.coverage_status) for interval in after] == [
            (None, "invalid")
        ] * 4
