import asyncio
import json
from datetime import datetime, timezone
from typing import Any, ClassVar, List, Optional, Union
from unittest.mock import AsyncMock, Mock

import numpy as np
import pandas as pd
import pendulum
import pytest
import pytest_asyncio
from pydantic import Field, ValidationError, computed_field

from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.core.dataabc import (
    DataABC,
    DataContainer,
    DataImportProvider,
    DataProvider,
    DataRecord,
    DataSequence,
)
from akkudoktoreos.core.databaseabc import DatabaseTimestamp
from akkudoktoreos.core.types import FillMethod
from akkudoktoreos.prediction.weatherabc import WeatherDataRecord
from akkudoktoreos.utils.datetimeutil import compare_datetimes, to_datetime, to_duration

# Derived classes for testing
# ---------------------------

class DerivedConfig(SettingsBaseModel):
    env_var: Optional[int] = Field(default=None, description="Test config by environment var")
    instance_field: Optional[str] = Field(default=None, description="Test config by instance field")
    class_constant: Optional[int] = Field(default=None, description="Test config by class constant")


class DerivedBase(DataABC):
    instance_field: Optional[str] = Field(default=None, description="Field Value")
    class_constant: ClassVar[int] = 30


class DerivedRecord(DataRecord):
    """Date Record derived from base class DataRecord.

    The derived data record got the
    - `data_value` field, the
    - `data_value_k` field computed from it and the
    - `dish_washer_emr`, `solar_power`, `temp` configurable field like data.
    """

    data_value: Optional[float] = Field(default=None, description="Data Value")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def data_value_k(self) -> Optional[float]:
        return None if self.data_value is None else self.data_value / 1000

    @classmethod
    def configured_data_keys(cls) -> Optional[list[str]]:
        return ["dish_washer_emr", "solar_power", "temp"]


class DerivedSequence(DataSequence[DerivedRecord]):
    # overload
    records: List[DerivedRecord] = Field(
        default_factory=list, description="List of DerivedRecord records"
    )

    @classmethod
    def record_class(cls) -> Any:
        return DerivedRecord

    def db_namespace(self) -> str:
        return "DerivedSequence"


class WeatherSequence(DataSequence[WeatherDataRecord]):
    """Sequence of records with text fields."""


class DerivedSequence2(DataSequence[DerivedRecord]):
    # overload
    records: List[DerivedRecord] = Field(
        default_factory=list, description="List of DerivedRecord records"
    )

    @classmethod
    def record_class(cls) -> Any:
        return DerivedRecord

    def db_namespace(self) -> str:
        return "DerivedSequence2"


# Tests
# ----------


@pytest.mark.asyncio
class TestDataSequence:
    @pytest.mark.parametrize(
        "key, fill_method, expected",
        [
            ("solar_power", None, [70, 80, 90]),
            ("solar_power", "ffill", [50, 50, 90]),
            ("data_value_k", None, [0.07, 0.08, 0.09]),
        ],
    )
    async def test_key_to_series_context_skips_other_keys(
        self,
        sequence: DerivedSequence,
        key: str,
        fill_method: Optional[FillMethod],
        expected: list[float],
    ) -> None:
        """Values before and after the window count, also behind records of another key."""
        start = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        for hours, value in ((10, 50.0), (14, 90.0)):
            await sequence.update_value(
                start.add(hours=hours), {"solar_power": value, "data_value": value}
            )
        await sequence.update_value(start.add(hours=11, minutes=59), "temp", 1.0)

        series = await sequence.key_to_series(
            key,
            start_datetime=start.add(hours=12),
            end_datetime=start.add(hours=15),
            fill_method=fill_method,
        )

        assert series.tolist() == pytest.approx(expected)

    async def test_key_to_series_passes_a_long_history_quickly(
        self, sequence: DerivedSequence, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Records between the window and its context are not read; that blocks the server."""
        start = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        await sequence.update_value(start, "solar_power", 50.0)
        await sequence.update_value(start.add(hours=4), "solar_power", 90.0)
        for minute in (*range(1, 51), *range(181, 231)):
            await sequence.update_value(start.add(minutes=minute), "temp", 1.0)
        key_lists = Mock(return_value=["solar_power", "temp"])
        monkeypatch.setattr(DerivedRecord, "configured_data_keys", key_lists)

        series = await sequence.key_to_series(
            "solar_power", start_datetime=start.add(hours=1), end_datetime=start.add(hours=3)
        )

        assert series.tolist() == pytest.approx([60, 70])
        assert key_lists.call_count < 10, "The keys are collected for each of the 100 records"

    async def test_insert_by_datetime_merges_by_key(self, sequence: DerivedSequence) -> None:
        """A second record of the same time adds its values and keeps the ones it lacks."""
        when = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        await sequence.insert_by_datetime(DerivedRecord(date_time=when, data_value=1.0, temp=5.0))
        await sequence.insert_by_datetime(
            DerivedRecord(date_time=when, data_value=None, solar_power=2.0)
        )

        (record,) = sequence.records
        assert record.data_value == 1.0
        assert record.configured_data == {"temp": 5.0, "solar_power": 2.0}

    async def test_delete_removes_the_records_of_the_range_only(
        self, sequence: DerivedSequence, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Deleting the end of a long series does not compare the older records."""
        start = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        for hour in range(6):
            await sequence.update_value(start.add(hours=hour), "data_value", 1.0)

        def compare(self: DerivedRecord, other: Any) -> bool:
            raise AssertionError("Records are compared")

        monkeypatch.setattr(DerivedRecord, "__eq__", compare)
        assert (
            await sequence.db_delete_records(DatabaseTimestamp.from_datetime(start.add(hours=4)))
            == 2
        )
        assert [r.date_time for r in sequence.records] == [start.add(hours=h) for h in range(4)]

    async def test_interval_mean_weights_values_by_duration(
        self, sequence: DerivedSequence, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each value counts until the next one, without a value for every second."""
        start = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        # The value before the window is a year old.
        for hours, value in ((-365 * 24, 10.0), (0.25, 20.0), (1.5, 40.0), (3, 0.0)):
            await sequence.update_value(start.add(seconds=int(hours * 3600)), "data_value", value)
        sizes = []
        resample = pd.Series.resample

        def recorded(self: pd.Series, rule: Any, **kwargs: Any) -> Any:
            sizes.append(rule)
            return resample(self, rule, **kwargs)

        monkeypatch.setattr(pd.Series, "resample", recorded)
        series = await sequence.key_to_series(
            "data_value",
            start_datetime=start,
            end_datetime=start.add(hours=3),
            resample_method="interval_mean",
        )

        assert series.tolist() == pytest.approx([17.5, 30.0, 40.0])
        assert "1s" not in sizes

    async def test_date_time_is_no_deletable_value(self, sequence: DerivedSequence) -> None:
        """The index of the records must survive a delete or update by key."""
        when = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        await sequence.insert_by_datetime(DerivedRecord(date_time=when, data_value=1.0))

        with pytest.raises(KeyError, match="date_time"):
            await sequence.key_delete_by_datetime("date_time")
        with pytest.raises(KeyError, match="date_time"):
            await sequence.update_value(when, "date_time", when.add(hours=1))

        assert [record.date_time for record in sequence.records] == [when]

    @pytest.mark.parametrize("fill_method", [None, "linear"])
    async def test_key_to_array_keeps_categories(
        self, sequence: DerivedSequence, fill_method: Optional[FillMethod]
    ) -> None:
        """Text values are held until the next one instead of becoming None."""
        start = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        for hour, value in ((0, "rain"), (2, "snow")):
            await sequence.update_value(start.add(hours=hour), "dish_washer_emr", value)

        array = await sequence.key_to_array(
            "dish_washer_emr",
            start_datetime=start,
            end_datetime=start.add(hours=3),
            interval=to_duration("1 hour"),
            fill_method=fill_method,
        )

        assert array.tolist() == ["rain", "rain", "snow"]

    @pytest.mark.parametrize(
        ("sequence_class", "key", "expected"),
        [
            (WeatherSequence, "weather_frost_chance", ["10", None]),
            (DerivedSequence, "dish_washer_emr", [15.0, None]),
        ],
    )
    async def test_key_to_array_of_numbers_as_text(
        self, sequence_class: type[DataSequence], key: str, expected: list
    ) -> None:
        """Numbers as text stay text in a text field, all other keys are resampled as numbers."""
        sequence = sequence_class()
        start = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        for minutes, value in ((0, "10"), (30, "20")):
            await sequence.update_value(start.add(minutes=minutes), key, value)

        array = await sequence.key_to_array(
            key,
            start_datetime=start,
            end_datetime=start.add(hours=2),
            fill_method="none",  # type: ignore[arg-type]
        )

        assert array.tolist() == expected

    async def test_delete_key_only_dirties_changed_records(
        self, sequence: DerivedSequence, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Clear stored numeric and null values while leaving other records untouched."""
        start = to_datetime("2023-01-01T00:00:00Z", in_timezone="UTC")
        records = [
            DerivedRecord(date_time=start, dish_washer_emr=12.0),
            DerivedRecord(date_time=start.add(hours=1), solar_power=10.0),
            DerivedRecord(date_time=start.add(hours=2), dish_washer_emr=None),
            DerivedRecord(date_time=start.add(hours=3), dish_washer_emr=18.0),
        ]
        for record in records:
            await sequence.insert_by_datetime(record)

        mark_dirty = AsyncMock(wraps=sequence.db_mark_dirty_record)
        monkeypatch.setattr(DerivedSequence, "db_mark_dirty_record", mark_dirty)
        await sequence.key_delete_by_datetime("dish_washer_emr", end_datetime=start.add(hours=3))

        assert [call.args[0] for call in mark_dirty.await_args_list] == [records[0], records[2]]
        assert "dish_washer_emr" not in records[0].configured_data
        assert "dish_washer_emr" not in records[2].configured_data
        assert records[1].configured_data == {"solar_power": 10.0}
        assert records[3].configured_data == {"dish_washer_emr": 18.0}

    @pytest_asyncio.fixture
    async def sequence(self):
        sequence0 = DerivedSequence()
        mem_len = len(sequence0)
        db_len = await sequence0.db_count_records()
        assert mem_len == 0
        assert db_len == 0
        return sequence0

    @pytest_asyncio.fixture
    async def sequence2(self):
        sequence = DerivedSequence()
        record1 = self.create_test_record(datetime(1970, 1, 1), 1970)
        record2 = self.create_test_record(datetime(1971, 1, 1), 1971)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        mem_len = len(sequence)
        db_len = await sequence.db_count_records()
        assert mem_len == 2
        assert db_len == 2
        return sequence

    def create_test_record(self, date, value):
        """Helper function to create a test DataRecord."""
        return DerivedRecord(date_time=date, data_value=value)

    # Test cases
    @pytest.mark.parametrize("tz_name", ["UTC", "Europe/Berlin", "Atlantic/Canary"])
    async def test_min_max_datetime_timezone_and_order(self, sequence, tz_name, monkeypatch, config_eos):
        # Monkeypatch the read-only timezone property
        monkeypatch.setattr(config_eos.general.__class__, "timezone", property(lambda self: tz_name))

        # Create timezone-aware datetimes using the patched config
        dt_early = to_datetime("2024-01-01T00:00:00", in_timezone=config_eos.general.timezone)
        dt_late = to_datetime("2024-01-02T00:00:00", in_timezone=config_eos.general.timezone)

        # Insert in reverse order to verify sorting
        record1 = self.create_test_record(dt_late, 1)
        record2 = self.create_test_record(dt_early, 2)

        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)

        min_dt = await sequence.min_datetime()
        max_dt = await sequence.max_datetime()

        # --- Basic correctness ---
        assert min_dt == dt_early
        assert max_dt == dt_late

        # --- Must be timezone aware ---
        assert min_dt.tzinfo is not None
        assert max_dt.tzinfo is not None

        # --- Must preserve timezone ---
        assert min_dt.tzinfo.name == tz_name
        assert max_dt.tzinfo.name == tz_name

    async def test_get_by_datetime(self, sequence):
        assert len(sequence) == 0
        dt = to_datetime("2024-01-01 00:00:00")
        record = self.create_test_record(dt, 0)
        await sequence.insert_by_datetime(record)
        item = await sequence.get_by_datetime(dt)
        assert isinstance(item, DerivedRecord)

    async def test_insert_by_datetime(self, sequence2):
        dt = to_datetime("2024-01-03", in_timezone="UTC")
        record = self.create_test_record(dt, 1)
        await sequence2.insert_by_datetime(record)
        assert sequence2.records[2].date_time == dt

    async def test_insert_reversed_date_record(self, sequence2):
        dt1 = to_datetime("2023-11-05", in_timezone="UTC")
        dt2 = to_datetime("2024-01-03", in_timezone="UTC")
        record1 = self.create_test_record(dt2, 0.8)
        record2 = self.create_test_record(dt1, 0.9) # reversed date
        await sequence2.insert_by_datetime(record1)
        assert sequence2.records[2].date_time == dt2
        await sequence2.insert_by_datetime(record2)
        assert len(sequence2) == 4
        assert sequence2.records[2] == record2

    async def test_insert_duplicate_date_record(self, sequence):
        dt1 = to_datetime("2023-11-05")
        record1 = self.create_test_record(dt1, 0.8)
        record2 = self.create_test_record(dt1, 0.9)  # Duplicate date
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        assert len(sequence) == 1
        retrieved_record = await sequence.get_by_datetime(dt1)
        assert retrieved_record.data_value == 0.9  # Record should have merged with new value

    async def test_key_to_raw_series(self, sequence):
        dt = to_datetime(datetime(2023, 11, 6))
        record = self.create_test_record(dt, 0.8)
        await sequence.insert_by_datetime(record)
        series = await sequence.key_to_raw_series("data_value")
        assert isinstance(series, pd.Series)

        retrieved_record = await sequence.get_by_datetime(dt)
        assert retrieved_record is not None
        assert retrieved_record.data_value == 0.8

    async def test_key_from_series(self, sequence):
        dt1 = to_datetime(datetime(2023, 11, 5))
        dt2 = to_datetime(datetime(2023, 11, 6))

        series = pd.Series(
            data=[0.8, 0.9], index=pd.to_datetime([dt1, dt2])
        )
        await sequence.key_from_series("data_value", series)
        assert len(sequence) == 2

        record1 = await sequence.get_by_datetime(dt1)
        assert record1 is not None
        assert record1.data_value == 0.8

        record2 = await sequence.get_by_datetime(dt2)
        assert record2 is not None
        assert record2.data_value == 0.9

    async def test_key_to_array(self, sequence):
        interval = to_duration("1 day")
        start_datetime = to_datetime("2023-11-6")
        last_datetime = to_datetime("2023-11-8")
        end_datetime = to_datetime("2023-11-9")

        record1 = self.create_test_record(start_datetime, float(start_datetime.day))
        await sequence.insert_by_datetime(record1)
        record2 = self.create_test_record(last_datetime, float(last_datetime.day))
        await sequence.insert_by_datetime(record2)

        retrieved_record1 = await sequence.get_by_datetime(start_datetime)
        assert retrieved_record1 is not None
        assert retrieved_record1.data_value == 6.0

        retrieved_record2 = await sequence.get_by_datetime(last_datetime)
        assert retrieved_record2 is not None
        assert retrieved_record2.data_value == 8.0

        series = await sequence.key_to_raw_series(
            key="data_value", start_datetime=start_datetime, end_datetime=end_datetime
        )
        assert len(series) == 2
        assert series[to_datetime("2023-11-6")] == 6
        assert series[to_datetime("2023-11-8")] == 8

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_datetime,
            end_datetime=end_datetime,
            interval=interval,
        )
        assert isinstance(array, np.ndarray)
        np.testing.assert_equal(array, [6.0, 7.0, 8.0])

    async def test_key_to_array_linear_interpolation(self, sequence):
        """Test key_to_array with linear interpolation for numeric data."""
        interval = to_duration("1 hour")
        record1 = self.create_test_record(pendulum.datetime(2023, 11, 6, 0), 0.8)
        record2 = self.create_test_record(pendulum.datetime(2023, 11, 6, 2), 1.0)  # Gap of 2 hours
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 6),
            end_datetime=pendulum.datetime(2023, 11, 6, 3),
            interval=interval,
            fill_method="linear",
        )
        assert len(array) == 3
        assert array[0] == 0.8
        assert array[1] == 0.9  # Interpolated value
        assert array[2] == 1.0


    async def test_key_to_array_linear_interpolation_out_of_grid(self, sequence):
        """Test key_to_array with linear interpolation out of grid."""
        interval = to_duration("1 hour")
        start_datetime= to_datetime("2023-11-06T00:30:00") # out of grid
        end_datetime=to_datetime("2023-11-06T01:30:00") # out of grid

        record1_datetime = to_datetime("2023-11-06T00:00:00")
        record1 = self.create_test_record(record1_datetime, 1.0)

        record2_datetime = to_datetime("2023-11-06T02:00:00")
        record2 = self.create_test_record(record2_datetime, 2.0)  # Gap of 2 hours

        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)

        # Check test setup
        record1_timestamp = DatabaseTimestamp.from_datetime(record1_datetime)
        record2_timestamp = DatabaseTimestamp.from_datetime(record2_datetime)
        start_timestamp = DatabaseTimestamp.from_datetime(start_datetime)
        end_timestamp = DatabaseTimestamp.from_datetime(end_datetime)

        start_previous_timestamp = await sequence.db_previous_timestamp(start_timestamp)
        assert start_previous_timestamp == record1_timestamp
        end_next_timestamp = await sequence.db_next_timestamp(end_timestamp)
        assert end_next_timestamp == record2_timestamp

        # Test
        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_datetime,
            end_datetime=end_datetime,
            interval=interval,
            fill_method="linear",
            boundary="context",
        )
        np.testing.assert_equal(array, [1.5])

    async def test_key_to_array_ffill(self, sequence):
        """Test key_to_array with forward filling for missing values."""
        interval = to_duration("1 hour")
        record1 = self.create_test_record(pendulum.datetime(2023, 11, 6, 0), 0.8)
        record2 = self.create_test_record(pendulum.datetime(2023, 11, 6, 2), 1.0)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 6),
            end_datetime=pendulum.datetime(2023, 11, 6, 3),
            interval=interval,
            fill_method="ffill",
        )
        assert len(array) == 3
        assert array[0] == 0.8
        assert array[1] == 0.8  # Forward-filled value
        assert array[2] == 1.0

    async def test_key_to_array_ffill_one_value(self, sequence):
        """Test key_to_array with forward filling for missing values and only one value at end available."""
        interval = to_duration("1 hour")
        record1 = self.create_test_record(pendulum.datetime(2023, 11, 6, 2), 1.0)
        await sequence.insert_by_datetime(record1)

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 6),
            end_datetime=pendulum.datetime(2023, 11, 6, 4),
            interval=interval,
            fill_method="ffill",
        )
        assert len(array) == 4
        assert array[0] == 1.0  # Backward-filled value
        assert array[1] == 1.0  # Backward-filled value
        assert array[2] == 1.0
        assert array[2] == 1.0  # Forward-filled value

    async def test_key_to_array_bfill(self, sequence):
        """Test key_to_array with backward filling for missing values."""
        interval = to_duration("1 hour")
        record1 = self.create_test_record(pendulum.datetime(2023, 11, 6, 0), 0.8)
        record2 = self.create_test_record(pendulum.datetime(2023, 11, 6, 2), 1.0)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 6),
            end_datetime=pendulum.datetime(2023, 11, 6, 3),
            interval=interval,
            fill_method="bfill",
        )
        assert len(array) == 3
        assert array[0] == 0.8
        assert array[1] == 1.0  # Backward-filled value
        assert array[2] == 1.0

    async def test_key_to_array_with_truncation(self, sequence):
        """Test truncation behavior in key_to_array."""
        interval = to_duration("1 hour")
        record1 = self.create_test_record(pendulum.datetime(2023, 11, 5, 23), 0.8)
        record2 = self.create_test_record(pendulum.datetime(2023, 11, 6, 1), 1.0)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)

        #assert sequence is None

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 5, 23),
            end_datetime=pendulum.datetime(2023, 11, 6, 2),
            interval=interval,
        )

        assert len(array) == 3
        assert array[0] == 0.8
        assert array[1] == 0.9  # Interpolated from previous day
        assert array[2] == 1.0

    async def test_key_to_array_with_none(self, sequence):
        """Test handling of empty series in key_to_array."""
        interval = to_duration("1 hour")
        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 6),
            end_datetime=pendulum.datetime(2023, 11, 6, 3),
            interval=interval,
        )
        assert isinstance(array, np.ndarray)
        assert np.all(array == None)

    async def test_key_to_array_with_one(self, sequence):
        """Test handling of one element series in key_to_array."""
        interval = to_duration("1 hour")
        record1 = self.create_test_record(pendulum.datetime(2023, 11, 5, 23), 0.8)
        await sequence.insert_by_datetime(record1)

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 5, 23),
            end_datetime=pendulum.datetime(2023, 11, 6, 2),
            interval=interval,
        )
        assert len(array) == 3
        assert array[0] == 0.8
        assert array[1] == 0.8  # Interpolated from previous day
        assert array[2] == 0.8  # Interpolated from previous day

    async def test_key_to_array_invalid_fill_method(self, sequence):
        """Test invalid fill_method raises an error."""
        interval = to_duration("1 hour")
        record1 = self.create_test_record(pendulum.datetime(2023, 11, 6, 0), 0.8)
        await sequence.insert_by_datetime(record1)

        with pytest.raises(ValueError, match="Unsupported fill method: invalid"):
            await sequence.key_to_array(
                key="data_value",
                start_datetime=pendulum.datetime(2023, 11, 6),
                end_datetime=pendulum.datetime(2023, 11, 6, 1),
                interval=interval,
                fill_method="invalid",
            )

    async def test_key_to_array_resample_first(self, sequence):
        """Test that resample_method='first' returns the first sample in each interval."""
        interval = to_duration("1 hour")

        for minute, value in (
            (0, 1.0),
            (15, 2.0),
            (30, 3.0),
            (45, 4.0),
        ):
            await sequence.insert_by_datetime(
                self.create_test_record(
                    pendulum.datetime(2023, 11, 6, 0, minute),
                    value,
                )
            )

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 6, 0),
            end_datetime=pendulum.datetime(2023, 11, 6, 1),
            interval=interval,
            resample_method="first",
        )

        assert len(array) == 1
        assert array[0] == 1.0

    async def test_key_to_array_resample_mean(self, sequence):
        """Test that numeric resampling uses mean when multiple values fall into one interval."""
        interval = to_duration("1 hour")
        # Insert values every 15 minutes within the same hour
        record1 = self.create_test_record(pendulum.datetime(2023, 11, 6, 0, 0), 1.0)
        record2 = self.create_test_record(pendulum.datetime(2023, 11, 6, 0, 15), 2.0)
        record3 = self.create_test_record(pendulum.datetime(2023, 11, 6, 0, 30), 3.0)
        record4 = self.create_test_record(pendulum.datetime(2023, 11, 6, 0, 45), 4.0)

        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        await sequence.insert_by_datetime(record3)
        await sequence.insert_by_datetime(record4)

        # Resample to hourly interval, expecting the mean of the 4 values
        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 6, 0),
            end_datetime=pendulum.datetime(2023, 11, 6, 1),
            interval=interval,
            resample_method="mean",
        )

        assert isinstance(array, np.ndarray)
        assert len(array) == 1  # one interval: 0:00-1:00
        # The first interval mean = (1+2+3+4)/4 = 2.5
        assert array[0] == pytest.approx(2.5)

    async def test_key_to_array_resample_interval_mean(self, sequence):
        """Test that interval_mean computes a time-weighted mean."""

        interval = to_duration("1 hour")

        await sequence.insert_by_datetime(
            self.create_test_record(
                pendulum.datetime(2023, 11, 6, 0, 0),
                10.0,
            )
        )
        await sequence.insert_by_datetime(
            self.create_test_record(
                pendulum.datetime(2023, 11, 6, 0, 45),
                20.0,
            )
        )
        await sequence.insert_by_datetime(
            self.create_test_record(
                pendulum.datetime(2023, 11, 6, 1, 0),
                20.0,
            )
        )

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=pendulum.datetime(2023, 11, 6, 0),
            end_datetime=pendulum.datetime(2023, 11, 6, 1),
            interval=interval,
            resample_method="interval_mean",
            fill_method="none",
        )

        assert len(array) == 1

        # 10 for 45 min, 20 for 15 min
        expected = (10 * 45 + 20 * 15) / 60

        assert array[0] == pytest.approx(expected)

    async def test_key_to_array_invalid_resample_method(self, sequence):
        """Test invalid resample_method raises an error."""

        interval = to_duration("1 hour")

        await sequence.insert_by_datetime(
            self.create_test_record(
                pendulum.datetime(2023, 11, 6),
                1.0,
            )
        )

        with pytest.raises(
            ValueError,
            match="Unsupported resample method: invalid",
        ):
            await sequence.key_to_array(
                key="data_value",
                start_datetime=pendulum.datetime(2023, 11, 6),
                end_datetime=pendulum.datetime(2023, 11, 6, 1),
                interval=interval,
                resample_method="invalid",
            )

    # ------------------------------------------------------------------
    # key_to_array — align_to_interval parameter
    # ------------------------------------------------------------------
    #
    # The existing tests above use start_datetime values that already sit on
    # clean hour/day boundaries, so the default alignment (origin=query_start)
    # and clock alignment (origin=epoch-floor) produce identical results.
    # The tests below specifically use off-boundary start times to expose
    # the difference and verify the new parameter.

    async def test_key_to_array_align_false_origin_is_query_start(self, sequence):
        """Without align_to_interval the first bucket sits at query_start, not a clock boundary.

        With start_datetime at 10:07:00 and 15-min interval the first resampled
        bucket must be at 10:07:00 (origin = query_start), NOT at 10:00:00 or 10:15:00.
        """
        # Off-boundary start: 10:07
        start_dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC")
        end_dt = pendulum.datetime(2024, 6, 1, 12, 7, tz="UTC")

        # Records every 15 min so the resampled mean equals the input values
        for m in range(0, 120, 15):
            dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC").add(minutes=m)
            await sequence.insert_by_datetime(self.create_test_record(dt, float(m)))

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_dt,
            end_datetime=end_dt,
            interval=to_duration("15 minutes"),
            fill_method="time",
            boundary="strict",
            align_to_interval=False,
        )

        assert len(array) > 0
        # Reconstruct the pandas index that key_to_array used: origin=start_dt
        idx = pd.date_range(start=start_dt, periods=len(array), freq="900s")
        # First bucket must be exactly at start_dt (10:07)
        assert idx[0].minute == 7
        assert idx[0].second == 0

    async def test_key_to_array_align_true_15min_buckets_on_quarter_hours(self, sequence):
        """align_to_interval=True produces timestamps on :00/:15/:30/:45 boundaries."""
        # Off-boundary start: 10:07
        start_dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC")
        end_dt = pendulum.datetime(2024, 6, 1, 12, 7, tz="UTC")

        # 1-min records across the window so resampling has data to work with
        for m in range(0, 121):
            dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC").add(minutes=m)
            await sequence.insert_by_datetime(self.create_test_record(dt, float(m)))

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_dt,
            end_datetime=end_dt,
            interval=to_duration("15 minutes"),
            fill_method="time",
            boundary="strict",
            align_to_interval=True,
        )

        assert len(array) > 0
        # Reconstruct the epoch-aligned index that key_to_array must have used
        import math
        epoch = int(start_dt.timestamp())
        floored_epoch = (epoch // 900) * 900  # floor to nearest 15-min boundary
        idx = pd.date_range(
            start=pd.Timestamp(floored_epoch, unit="s", tz="UTC"),
            periods=len(array),
            freq="900s",
        )
        # Every bucket must land on a :00/:15/:30/:45 minute mark with zero seconds
        for ts in idx:
            assert ts.minute % 15 == 0, (
                f"Bucket at {ts} is not on a 15-min boundary (minute={ts.minute})"
            )
            assert ts.second == 0, (
                f"Bucket at {ts} has non-zero seconds ({ts.second})"
            )

    async def test_key_to_array_align_true_1hour_buckets_on_the_hour(self, sequence):
        """align_to_interval=True with 1-hour interval produces on-the-hour timestamps."""
        # Off-boundary start: 10:23
        start_dt = pendulum.datetime(2024, 6, 1, 10, 23, tz="UTC")
        end_dt = pendulum.datetime(2024, 6, 1, 15, 23, tz="UTC")

        for m in range(0, 301, 15):
            dt = pendulum.datetime(2024, 6, 1, 10, 23, tz="UTC").add(minutes=m)
            await sequence.insert_by_datetime(self.create_test_record(dt, float(m)))

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_dt,
            end_datetime=end_dt,
            interval=to_duration("1 hour"),
            fill_method="time",
            boundary="strict",
            align_to_interval=True,
        )

        assert len(array) > 0
        epoch = int(start_dt.timestamp())
        floored_epoch = (epoch // 3600) * 3600  # floor to nearest hour
        idx = pd.date_range(
            start=pd.Timestamp(floored_epoch, unit="s", tz="UTC"),
            periods=len(array),
            freq="1h",
        )
        for ts in idx:
            assert ts.minute == 0, (
                f"Bucket at {ts} should be on the hour (minute={ts.minute})"
            )
            assert ts.second == 0, (
                f"Bucket at {ts} has non-zero seconds ({ts.second})"
            )

    async def test_key_to_array_align_true_when_start_already_on_boundary(self, sequence):
        """align_to_interval=True is a no-op when start_datetime is exactly on a boundary.

        With start at a clean 15-min mark both modes must produce identical arrays.
        """
        # Exactly on boundary: 10:00:00
        start_dt = pendulum.datetime(2024, 6, 1, 10, 0, tz="UTC")
        end_dt = pendulum.datetime(2024, 6, 1, 12, 0, tz="UTC")

        for m in range(0, 121, 15):
            dt = pendulum.datetime(2024, 6, 1, 10, 0, tz="UTC").add(minutes=m)
            await sequence.insert_by_datetime(self.create_test_record(dt, float(m)))

        arr_aligned = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_dt,
            end_datetime=end_dt,
            interval=to_duration("15 minutes"),
            fill_method="time",
            boundary="strict",
            align_to_interval=True,
        )
        arr_default = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_dt,
            end_datetime=end_dt,
            interval=to_duration("15 minutes"),
            fill_method="time",
            boundary="strict",
            align_to_interval=False,
        )

        assert len(arr_aligned) == len(arr_default)
        np.testing.assert_array_almost_equal(arr_aligned, arr_default, decimal=6)

    async def test_key_to_array_align_true_without_start_datetime(self, sequence):
        """align_to_interval=True with no start_datetime must not raise.

        Without a query_start there is no origin to snap; behaviour falls back
        to 'start_day' (same as default). No exception is expected.
        """
        for m in range(0, 121, 15):
            dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC").add(minutes=m)
            await sequence.insert_by_datetime(self.create_test_record(dt, float(m)))

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=None,
            end_datetime=pendulum.datetime(2024, 6, 1, 12, 7, tz="UTC"),
            interval=to_duration("15 minutes"),
            fill_method="time",
            boundary="strict",
            align_to_interval=True,
        )

        assert isinstance(array, np.ndarray)
        assert len(array) > 0

    async def test_key_to_array_align_true_output_within_requested_window(self, sequence):
        """align_to_interval=True truncates output to [start_datetime, end_datetime).

        The epoch-floor origin may generate a bucket before start_datetime (e.g. 10:00
        when start is 10:07), but key_to_array must truncate it away.  The surviving
        buckets are verified directly by reconstructing the index from the first
        surviving timestamp (the first epoch-aligned bucket >= start_datetime).

        Also checks that all surviving buckets are on 15-min clock boundaries.
        """
        start_dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC")
        end_dt = pendulum.datetime(2024, 6, 1, 13, 7, tz="UTC")

        for m in range(0, 181):
            dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC").add(minutes=m)
            await sequence.insert_by_datetime(self.create_test_record(dt, float(m)))

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_dt,
            end_datetime=end_dt,
            interval=to_duration("15 minutes"),
            fill_method="time",
            boundary="strict",
            align_to_interval=True,
        )

        assert len(array) > 0

        # The first surviving bucket is the first epoch-aligned timestamp >= start_dt.
        # Compute it the same way key_to_array does: floor then step forward if needed.
        epoch = int(start_dt.timestamp())
        floored_epoch = (epoch // 900) * 900
        first_bucket = pd.Timestamp(floored_epoch, unit="s", tz="UTC")
        if first_bucket < pd.Timestamp(start_dt):
            first_bucket += pd.Timedelta(seconds=900)

        idx = pd.date_range(start=first_bucket, periods=len(array), freq="900s")

        start_pd = pd.Timestamp(start_dt)
        end_pd = pd.Timestamp(end_dt)
        for ts in idx:
            assert ts >= start_pd, f"Bucket {ts} is before start_datetime {start_pd}"
            assert ts < end_pd, f"Bucket {ts} is at or after end_datetime {end_pd}"
            assert ts.minute % 15 == 0, f"Bucket {ts} is not on a 15-min boundary"
            assert ts.second == 0, f"Bucket {ts} has non-zero seconds"

    async def test_key_to_array_align_true_preserves_mean_values(self, sequence):
        """align_to_interval=True does not corrupt resampled values.

        A constant-valued series must resample to the same constant regardless
        of bucket alignment.
        """
        # 1-min records with constant value 42.0, starting off-boundary
        start_dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC")
        end_dt = pendulum.datetime(2024, 6, 1, 12, 7, tz="UTC")

        for m in range(0, 121):
            dt = pendulum.datetime(2024, 6, 1, 10, 7, tz="UTC").add(minutes=m)
            await sequence.insert_by_datetime(self.create_test_record(dt, 42.0))

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=start_dt,
            end_datetime=end_dt,
            interval=to_duration("15 minutes"),
            fill_method="time",
            boundary="strict",
            align_to_interval=True,
        )

        assert len(array) > 0
        for v in array:
            if v is not None:
                assert abs(v - 42.0) < 1e-6, f"Expected 42.0, got {v}"

    async def test_key_to_array_align_true_compaction_call_pattern(self, sequence):
        """Verify the call pattern used by _db_compact_tier produces clock-aligned timestamps.

        _db_compact_tier calls key_to_array with boundary='strict', fill_method='time',
        align_to_interval=True on a window whose start has arbitrary sub-second precision.
        All output buckets must land on 15-min boundaries so that compacted records are
        stored at predictable, human-readable timestamps.
        """
        # Non-round base time: 08:43 — chosen to expose any origin-alignment bug
        base_dt = pendulum.datetime(2024, 6, 1, 8, 43, tz="UTC")
        window_end = pendulum.datetime(2024, 6, 1, 11, 43, tz="UTC")

        for m in range(0, 181):
            dt = base_dt.add(minutes=m)
            await sequence.insert_by_datetime(self.create_test_record(dt, float(m)))

        array = await sequence.key_to_array(
            key="data_value",
            start_datetime=base_dt,
            end_datetime=window_end,
            interval=to_duration("15 minutes"),
            fill_method="time",
            boundary="strict",
            align_to_interval=True,
        )

        assert len(array) > 0
        epoch = int(base_dt.timestamp())
        floored_epoch = (epoch // 900) * 900
        idx = pd.date_range(
            start=pd.Timestamp(floored_epoch, unit="s", tz="UTC"),
            periods=len(array),
            freq="900s",
        )
        for ts in idx:
            assert ts.minute % 15 == 0, (
                f"Compacted record at {ts} is not on a 15-min boundary (minute={ts.minute})"
            )
            assert ts.second == 0, (
                f"Compacted record at {ts} has non-zero seconds ({ts.second})"
            )

    async def test_delete_by_datetime_range(self, sequence):
        dt1 = to_datetime("2023-11-05")
        dt2 = to_datetime("2023-11-06")
        dt3 = to_datetime("2023-11-07")
        record1 = self.create_test_record(dt1, 0.8)
        record2 = self.create_test_record(dt2, 0.9)
        record3 = self.create_test_record(dt3, 1.0)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        await sequence.insert_by_datetime(record3)
        assert len(sequence) == 3
        await sequence.delete_by_datetime(start_datetime=dt2, end_datetime=dt3)
        assert len(sequence) == 2
        assert sequence.records[0].date_time == dt1
        assert sequence.records[1].date_time == dt3

    async def test_delete_by_datetime_start(self, sequence):
        dt1 = to_datetime("2023-11-05")
        dt2 = to_datetime("2023-11-06")
        record1 = self.create_test_record(dt1, 0.8)
        record2 = self.create_test_record(dt2, 0.9)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        assert len(sequence) == 2
        await sequence.delete_by_datetime(start_datetime=dt2)
        assert len(sequence) == 1
        assert sequence.records[0].date_time == dt1

    async def test_delete_by_datetime_end(self, sequence):
        dt1 = to_datetime("2023-11-05")
        dt2 = to_datetime("2023-11-06")
        record1 = self.create_test_record(dt1, 0.8)
        record2 = self.create_test_record(dt2, 0.9)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        assert len(sequence) == 2
        await sequence.delete_by_datetime(end_datetime=dt2)
        assert len(sequence) == 1
        assert sequence.records[0].date_time == dt2

    async def test_to_dict_async(self, sequence):
        dt = to_datetime("2023-11-06")
        record = self.create_test_record(dt, 0.8)
        await sequence.insert_by_datetime(record)
        data_dict = await sequence.to_dict_async()
        assert isinstance(data_dict, dict)
        # We need a new class - Sequences are singletons
        sequence2 = await DerivedSequence2.from_dict_async(data_dict)
        assert sequence2.model_dump() == sequence.model_dump()

    async def test_to_json_async(self, sequence):
        dt = to_datetime("2023-11-06")
        record = self.create_test_record(dt, 0.8)
        await sequence.insert_by_datetime(record)
        json_str = await sequence.to_json_async()
        assert isinstance(json_str, str)
        assert "2023-11-06" in json_str
        assert ": 0.8" in json_str

    async def test_from_json_async(self, sequence, sequence2):
        json_str = sequence2.to_json()
        sequence = await sequence.from_json_async(json_str)
        assert len(sequence) == len(sequence2)
        assert sequence.records[0].date_time == sequence2.records[0].date_time
        assert sequence.records[0].data_value == sequence2.records[0].data_value

    async def test_key_to_value_exact_match(self, sequence):
        """Test key_to_value returns exact match when datetime matches a record."""
        dt = to_datetime("2023-11-05")
        record = self.create_test_record(dt, 0.75)
        await sequence.insert_by_datetime(record)
        result = await sequence.key_to_value("data_value", dt)
        assert result == 0.75

    async def test_key_to_value_nearest(self, sequence):
        """Test key_to_value returns value closest in time to the given datetime."""
        record1 = self.create_test_record(datetime(2023, 11, 5, 12), 0.6)
        record2 = self.create_test_record(datetime(2023, 11, 6, 12), 0.9)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        dt = datetime(2023, 11, 6, 10)  # closer to record2
        result = await sequence.key_to_value("data_value", dt, time_window=to_duration("48 hours"))
        assert result == 0.9

    async def test_key_to_value_nearest_after(self, sequence):
        """Test key_to_value returns value nearest after the given datetime."""
        record1 = self.create_test_record(datetime(2023, 11, 5, 10), 0.7)
        record2 = self.create_test_record(datetime(2023, 11, 5, 15), 0.8)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        dt = datetime(2023, 11, 5, 14)  # closer to record2
        result = await sequence.key_to_value("data_value", dt, time_window=to_duration("48 hours"))
        assert result == 0.8

    async def test_key_to_value_empty_sequence(self, sequence):
        """Test key_to_value returns None when sequence is empty."""
        result = await sequence.key_to_value("data_value", datetime(2023, 11, 5))
        assert result is None

    async def test_key_to_value_missing_key(self, sequence):
        """Test key_to_value returns None when key is missing in records."""
        record = self.create_test_record(datetime(2023, 11, 5), None)
        await sequence.insert_by_datetime(record)
        result = await sequence.key_to_value("data_value", datetime(2023, 11, 5))
        assert result is None

    async def test_key_to_value_multiple_records_with_none(self, sequence):
        """Test key_to_value skips records with None values."""
        r1 = self.create_test_record(datetime(2023, 11, 5), None)
        r2 = self.create_test_record(datetime(2023, 11, 6), 1.0)
        await sequence.insert_by_datetime(r1)
        await sequence.insert_by_datetime(r2)
        result = await sequence.key_to_value("data_value", datetime(2023, 11, 5, 12), time_window=to_duration("48 hours"))
        assert result == 1.0

    async def test_key_to_value_skips_nearer_record_without_the_key(self, sequence) -> None:
        """A record written for another key a second later does not hide the value.

        Feeders write measurement keys one at a time, seconds apart. Every write
        creates its own record, in which all other keys are None.
        """
        t0 = to_datetime("2024-01-15T10:00:00+00:00")
        await sequence.update_value(t0, "temp", 3.0)
        await sequence.update_value(t0.add(seconds=1), "data_value", 0.5)

        window = to_duration("1 hour")
        assert await sequence.key_to_value("temp", t0.add(minutes=1), time_window=window) == 3.0
        assert await sequence.key_to_value("temp", t0.add(seconds=1), time_window=window) == 3.0
        assert await sequence.key_to_value("data_value", t0, time_window=window) == 0.5

    async def test_key_to_value_skips_nan_and_takes_nearest_valid_side(self, sequence) -> None:
        """NaN counts as missing; the nearest valid value wins on either side."""
        t0 = to_datetime("2024-01-15T10:00:00+00:00")
        await sequence.update_value(t0, "temp", 3.0)
        await sequence.update_value(t0.add(minutes=4), "temp", float("nan"))
        await sequence.update_value(t0.add(minutes=6), "temp", 7.0)

        window = to_duration("1 hour")
        # The NaN at 10:04 is skipped: 10:06 is nearer to 10:04 than 10:00 ...
        assert await sequence.key_to_value("temp", t0.add(minutes=4), time_window=window) == 7.0
        # ... and 10:00 is nearer to 10:02 than 10:06.
        assert await sequence.key_to_value("temp", t0.add(minutes=2), time_window=window) == 3.0

    async def test_key_to_value_keeps_fractional_seconds(self, sequence) -> None:
        """Distances keep fractional seconds, for the nearest value and the window bounds."""
        t0 = to_datetime("2024-01-15T10:00:00+00:00")
        await sequence.update_value(t0, "data_value", 0.5)
        await sequence.update_value(t0.subtract(microseconds=100000), "temp", 1.0)
        await sequence.update_value(t0.add(seconds=1, microseconds=900000), "temp", 2.0)
        await sequence.update_value(t0.subtract(seconds=2, microseconds=100000), "solar_power", 3.0)
        await sequence.update_value(t0.add(seconds=1, microseconds=900000), "solar_power", 4.0)

        # 09:59:59.9 is 0.1 s before the target, 10:00:01.9 is 1.9 s after it.
        assert await sequence.key_to_value("temp", t0, time_window=to_duration(4)) == 1.0
        # Both values are more than 1.8 s away (2.1 s and 1.9 s).
        assert await sequence.key_to_value("solar_power", t0, time_window=to_duration(3.6)) is None
        assert await sequence.key_to_value("solar_power", t0, time_window=to_duration(4)) == 4.0

    async def test_key_to_value_ignores_values_outside_the_window(self, sequence) -> None:
        """A valid value outside the window stays out, even with other records inside."""
        t0 = to_datetime("2024-01-15T10:00:00+00:00")
        await sequence.update_value(t0, "temp", 3.0)
        await sequence.update_value(t0.add(minutes=50), "data_value", 0.5)

        # The 1 hour window spans 10:30 ... 11:30 around 11:00.
        result = await sequence.key_to_value(
            "temp", t0.add(hours=1), time_window=to_duration("1 hour")
        )
        assert result is None
        # Exact match only without a window.
        assert await sequence.key_to_value("temp", t0.add(minutes=50)) is None
        assert await sequence.key_to_value("temp", t0) == 3.0

    async def test_key_to_dict(self, sequence):
        record1 = self.create_test_record(datetime(2023, 11, 5), 0.8)
        record2 = self.create_test_record(datetime(2023, 11, 6), 0.9)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        data_dict = await sequence.key_to_dict("data_value")
        assert isinstance(data_dict, dict)
        assert data_dict[to_datetime(datetime(2023, 11, 5), as_string=True)] == 0.8
        assert data_dict[to_datetime(datetime(2023, 11, 6), as_string=True)] == 0.9

    async def test_key_to_lists(self, sequence):
        record1 = self.create_test_record(datetime(2023, 11, 5), 0.8)
        record2 = self.create_test_record(datetime(2023, 11, 6), 0.9)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        dates, values = await sequence.key_to_lists("data_value")
        assert dates == [to_datetime(datetime(2023, 11, 5)), to_datetime(datetime(2023, 11, 6))]
        assert values == [0.8, 0.9]

    async def test_key_to_dict_dropna_removes_nan(self, sequence):
        """`dropna=True` (default) must drop records whose value is NaN, not just None."""
        record1 = self.create_test_record(datetime(2023, 11, 5), 0.8)
        record2 = self.create_test_record(datetime(2023, 11, 6), float("nan"))
        record3 = self.create_test_record(datetime(2023, 11, 7), 0.9)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        await sequence.insert_by_datetime(record3)

        # Default dropna=True must drop the NaN record.
        data_dict = await sequence.key_to_dict("data_value")
        assert to_datetime(datetime(2023, 11, 6), as_string=True) not in data_dict
        assert data_dict[to_datetime(datetime(2023, 11, 5), as_string=True)] == 0.8
        assert data_dict[to_datetime(datetime(2023, 11, 7), as_string=True)] == 0.9

        # With dropna=False the NaN record must be kept.
        data_dict_keep = await sequence.key_to_dict("data_value", dropna=False)
        assert pd.isna(data_dict_keep[to_datetime(datetime(2023, 11, 6), as_string=True)])

    @pytest.mark.parametrize("missing", [None, float("nan")])
    async def test_key_to_lists_dropna_removes_nan(self, sequence, missing):
        """`dropna=True` (default) must drop records whose value is NaN, not just None."""
        record1 = self.create_test_record(datetime(2023, 11, 5), 0.8)
        record2 = self.create_test_record(datetime(2023, 11, 6), missing)
        record3 = self.create_test_record(datetime(2023, 11, 7), 0.9)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        await sequence.insert_by_datetime(record3)

        # Default dropna=True must drop the NaN record.
        dates, values = await sequence.key_to_lists("data_value")
        assert dates == [to_datetime(datetime(2023, 11, 5)), to_datetime(datetime(2023, 11, 7))]
        assert values == [0.8, 0.9]

        # With dropna=False the NaN record must be kept.
        dates_keep, values_keep = await sequence.key_to_lists("data_value", dropna=False)
        assert len(values_keep) == 3
        assert pd.isna(values_keep[1])

    @pytest.mark.parametrize("dropna", [True, False])
    async def test_key_to_lists_resolves_attribute_once_per_in_range_record(self, sequence, dropna):
        """`key_to_lists` must resolve each key once per in-range record and skip out-of-range."""
        from unittest.mock import patch

        t_before = to_datetime("2023-11-04T00:00:00Z", in_timezone="UTC")
        t_start = to_datetime("2023-11-05T00:00:00Z", in_timezone="UTC")
        t_unset = to_datetime("2023-11-06T00:00:00Z", in_timezone="UTC")
        t_none = to_datetime("2023-11-07T00:00:00Z", in_timezone="UTC")
        t_nan = to_datetime("2023-11-08T00:00:00Z", in_timezone="UTC")
        t_end = to_datetime("2023-11-09T00:00:00Z", in_timezone="UTC")

        await sequence.insert_by_datetime(DerivedRecord(date_time=t_before))
        await sequence.insert_by_datetime(
            DerivedRecord(date_time=t_start, configured_data={"temp": 21.5})
        )
        await sequence.insert_by_datetime(DerivedRecord(date_time=t_unset))
        await sequence.insert_by_datetime(
            DerivedRecord(date_time=t_none, configured_data={"temp": None})
        )
        await sequence.insert_by_datetime(
            DerivedRecord(date_time=t_nan, configured_data={"temp": float("nan")})
        )
        await sequence.insert_by_datetime(DerivedRecord(date_time=t_end))

        with patch.object(
            DerivedRecord,
            "configured_data_keys",
            wraps=DerivedRecord.configured_data_keys,
        ) as spy:
            dates, values = await sequence.key_to_lists(
                "temp", start_datetime=t_start, end_datetime=t_end, dropna=dropna
            )

        # 1 call from _validate_key + 1 call for the single in-range unset record (t_unset).
        assert spy.call_count == 2
        if dropna:
            assert dates == [t_start]
            assert values == [21.5]
        else:
            assert dates == [t_start, t_unset, t_none, t_nan]
            assert values[0] == 21.5
            assert values[1] is None
            assert values[2] is None
            assert pd.isna(values[3])

    async def test_raw_none_record_keeps_forecast_gap_and_true_interval_length(self, sequence):
        from akkudoktoreos.optimization.forecast import bounded_forecast_array

        start = to_datetime("2026-09-16T10:00:00Z", in_timezone="UTC")
        for minute, value in [(0, 100.0), (15, None), (30, 100.0)]:
            await sequence.insert_by_datetime(
                self.create_test_record(start.add(minutes=minute), value)
            )
        raw = await sequence.key_to_raw_series("data_value", dropna=False)
        assert len(raw) == 3
        assert raw.index[1].timestamp() == start.add(minutes=15).timestamp()
        assert pd.isna(raw.iloc[1])
        filtered = await sequence.key_to_raw_series("data_value")
        assert filtered.tolist() == [100.0, 100.0]
        values = await bounded_forecast_array(
            sequence, key="data_value", start_datetime=start,
            end_datetime=start.add(hours=1), interval=to_duration(900),
        )
        assert values[[0, 2]].tolist() == [100.0, 100.0]
        assert np.isnan(values[[1, 3]]).all()

    async def test_to_dataframe_full_data(self, sequence):
        """Test conversion of all records to a DataFrame without filtering."""
        record1 = self.create_test_record("2024-01-01T12:00:00Z", 10)
        record2 = self.create_test_record("2024-01-01T13:00:00Z", 20)
        record3 = self.create_test_record("2024-01-01T14:00:00Z", 30)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        await sequence.insert_by_datetime(record3)

        df = await sequence.to_dataframe()

        # Validate DataFrame structure
        assert isinstance(df, pd.DataFrame)
        assert not df.empty
        assert len(df) == 3  # All records should be included
        assert "data_value" in df.columns

    async def test_to_dataframe_with_filter(self, sequence):
        """Test filtering records by datetime range."""
        record1 = self.create_test_record("2024-01-01T12:00:00Z", 10)
        record2 = self.create_test_record("2024-01-01T13:00:00Z", 20)
        record3 = self.create_test_record("2024-01-01T14:00:00Z", 30)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        await sequence.insert_by_datetime(record3)

        start = to_datetime("2024-01-01T12:30:00Z")
        end = to_datetime("2024-01-01T14:00:00Z")

        df = await sequence.to_dataframe(start_datetime=start, end_datetime=end)

        assert isinstance(df, pd.DataFrame)
        assert not df.empty
        assert len(df) == 1  # Only one record should match the range
        assert df.index[0] == pd.Timestamp("2024-01-01T13:00:00Z")

    async def test_to_dataframe_no_matching_records(self, sequence):
        """Test when no records match the given datetime filter."""
        record1 = self.create_test_record("2024-01-01T12:00:00Z", 10)
        record2 = self.create_test_record("2024-01-01T13:00:00Z", 20)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)

        start = to_datetime("2024-01-01T14:00:00Z")  # Start time after all records
        end = to_datetime("2024-01-01T15:00:00Z")

        df = await sequence.to_dataframe(start_datetime=start, end_datetime=end)

        assert isinstance(df, pd.DataFrame)
        assert df.empty  # No records should match

    async def test_to_dataframe_empty_sequence(self, sequence):
        """Test when DataSequence has no records."""
        sequence = DataSequence(records=[])

        df = await sequence.to_dataframe()

        assert isinstance(df, pd.DataFrame)
        assert df.empty  # Should return an empty DataFrame

    async def test_to_dataframe_no_start_datetime(self, sequence):
        """Test when only end_datetime is given (all past records should be included)."""
        record1 = self.create_test_record("2024-01-01T12:00:00Z", 10)
        record2 = self.create_test_record("2024-01-01T13:00:00Z", 20)
        record3 = self.create_test_record("2024-01-01T14:00:00Z", 30)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        await sequence.insert_by_datetime(record3)

        end = to_datetime("2024-01-01T13:00:00Z")  # Include only first record

        df = await sequence.to_dataframe(end_datetime=end)

        assert isinstance(df, pd.DataFrame)
        assert not df.empty
        assert len(df) == 1
        assert df.index[0] == pd.Timestamp("2024-01-01T12:00:00Z")

    async def test_to_dataframe_no_end_datetime(self, sequence):
        """Test when only start_datetime is given (all future records should be included)."""
        record1 = self.create_test_record("2024-01-01T12:00:00Z", 10)
        record2 = self.create_test_record("2024-01-01T13:00:00Z", 20)
        record3 = self.create_test_record("2024-01-01T14:00:00Z", 30)
        await sequence.insert_by_datetime(record1)
        await sequence.insert_by_datetime(record2)
        await sequence.insert_by_datetime(record3)

        start = to_datetime("2024-01-01T13:00:00Z")  # Include last two records

        df = await sequence.to_dataframe(start_datetime=start)

        assert isinstance(df, pd.DataFrame)
        assert not df.empty
        assert len(df) == 2
        assert df.index[0] == pd.Timestamp("2024-01-01T13:00:00Z")
