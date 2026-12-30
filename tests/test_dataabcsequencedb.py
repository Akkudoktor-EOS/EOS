"""Pytest tests for async DataSequence with persistence.

Tests the async DataSequence with database persistence.
"""

from __future__ import annotations

import asyncio
import pickle
import shutil
import tempfile
import time
from pathlib import Path
from typing import AsyncIterator, Optional, Type
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from pydantic import Field

from akkudoktoreos.core.coreabc import get_database, get_measurement
from akkudoktoreos.core.dataabc import DataProvider, DataRecord, DataSequence
from akkudoktoreos.core.database import Database, LMDBDatabase, SQLiteDatabase
from akkudoktoreos.core.databaseabc import (
    DatabaseRecordProtocolLoadPhase,
    DatabaseTimestamp,
)
from akkudoktoreos.measurement.measurement import Measurement, MeasurementDataRecord
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    Duration,
    to_datetime,
    to_duration,
)

# ==================== Test Fixtures ====================

@pytest.fixture
def temp_dir():
    """Create a temporary directory for test databases."""
    temp_path = Path(tempfile.mkdtemp())
    yield temp_path
    shutil.rmtree(temp_path, ignore_errors=True)


@pytest.fixture(params=["LMDB", "SQLite"])
def database_provider(request) -> str:
    """Parametrize all database backend tests."""
    return request.param


@pytest_asyncio.fixture
async def async_database_instance(
    config_eos,
    database_provider: str,
) -> AsyncIterator[Database]:
    """Open a database instance for testing and close it afterwards."""
    config_eos.database.compression_level = 6
    config_eos.database.provider = database_provider

    db = get_database()

    await db.open()

    assert db.provider_id() == database_provider
    assert db.is_open is True

    yield db

    await db.close()

    config_eos.database.provider = None


# ==================== Helpers ====================

async def _clear_sequence_state(sequence) -> None:
    """Clear runtime DB state without re-instantiating the singleton.

    Does _NOT_ initialize the DB state.
    """
    await sequence.db_delete_records()
    try:
        sequence._db_metadata = None
        await sequence.database().set_metadata(None, namespace=sequence.db_namespace())
    except Exception:
        # Database may not be available, just skip
        pass
    try:
        del sequence._db_initialized
    except Exception:
        # May not be set
        pass


async def _reset_sequence_state(sequence) -> None:
    """Reset runtime DB state without re-instantiating the singleton."""
    try:
        sequence.records = []
        del sequence._db_initialized
    except Exception:
        # May not be set
        pass
    await sequence._db_ensure_initialized()


# Sample Data

class SampleDataRecord(DataRecord):
    """Minimal DataRecord for testing."""
    temperature: float = Field(default=0.0)
    humidity: float = Field(default=0.0)
    pressure: Optional[float] = Field(default=0.0)


class SampleDataSequence(DataSequence[SampleDataRecord]):
    """DataSequence subclass with database support."""
    records: list[SampleDataRecord] = Field(default_factory=list)

    @classmethod
    def record_class(cls) -> Type[SampleDataRecord]:
        return SampleDataRecord

    def db_namespace(self) -> str:
        return "SampleDataSequence"


class SampleDataProvider(DataProvider[SampleDataRecord]):
    """DataProvider subclass with database support."""
    records: list[SampleDataRecord] = Field(default_factory=list)

    @classmethod
    def record_class(cls) -> Type[SampleDataRecord]:
        return SampleDataRecord

    def provider_id(self) -> str:
        return "SampleDataProvider"

    def enabled(self) -> bool:
        return True

    async def _update_data(self, force_update: Optional[bool] = False) -> None:
        pass

    def db_namespace(self) -> str:
        return "SampleDataProvider"


# ==================== DatabaseRecordProtocolMixin Tests ====================

@pytest.mark.asyncio
class TestDataSequenceDatabaseProtocol:
    """Tests for DatabaseRecordProtocolMixin via SampleDataSequence."""

    async def test_db_enabled_when_db_open(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        assert sequence.db_enabled is True

    async def test_db_disabled_when_db_closed(self, config_eos):
        config_eos.database.provider = None
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        assert sequence.db_enabled is False

    async def test_nodb_provider_does_not_call_open(self, config_eos, monkeypatch):
        """Disabled providers (None/NoDB) must not repeatedly open the backend.

        `NoDB.is_open` is always False, so without the provider guard every
        `_db_ensure_initialized()` (and thus every record operation) would call
        `Database.open()`.
        """
        config_eos.database.provider = None
        sequence = SampleDataSequence()

        open_mock = AsyncMock()
        monkeypatch.setattr(sequence.database, "open", open_mock)

        await _reset_sequence_state(sequence)
        # Several operations that all funnel through _db_ensure_initialized().
        await sequence._db_ensure_initialized()
        await sequence.db_insert_record(
            SampleDataRecord(date_time=to_datetime("2024-01-01T00:00:00Z"), temperature=1.0)
        )
        await sequence.db_save_records()
        await sequence.db_load_records()

        assert sequence.db_enabled is False
        open_mock.assert_not_called()

    async def test_failed_open_is_not_retried_per_operation(
        self, config_eos, monkeypatch
    ):
        """An unavailable backend must be opened at most once, not per operation.

        The failure is swallowed (falls back to file storage) and the one-shot
        `_db_open_attempted` flag prevents retry/re-log on every record op.
        """
        config_eos.database.provider = "LMDB"
        sequence = SampleDataSequence()

        open_mock = AsyncMock(side_effect=RuntimeError("backend unavailable"))
        monkeypatch.setattr(sequence.database, "open", open_mock)

        # None of these must raise despite the failing backend.
        await _reset_sequence_state(sequence)
        await sequence._db_ensure_initialized()
        await sequence.db_insert_record(
            SampleDataRecord(date_time=to_datetime("2024-01-01T00:00:00Z"), temperature=1.0)
        )
        await sequence.db_save_records()
        await sequence.db_load_records()

        assert sequence.db_enabled is False
        assert open_mock.call_count == 1

        config_eos.database.provider = None

    async def test_insert_and_save_records(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=20.0 + i)
            )

        # All 10 are dirty/new, none persisted yet
        assert len(sequence.records) == 10
        assert len(sequence._db_new_timestamps) == 10

        saved = await sequence.db_save_records()
        assert saved == 10  # 10 inserts + 0 deletes
        assert len(sequence._db_dirty_timestamps) == 0
        assert len(sequence._db_new_timestamps) == 0

    async def test_save_returns_insert_plus_delete_count(self, async_database_instance):
        """db_save_records() return value = saved_inserts + deleted_count."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(5):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        # Persist the 5 records
        await sequence.db_save_records()

        # Delete 2 of them
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=2))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=4))
        deleted = await sequence.db_delete_records(start_timestamp=db_start, end_timestamp=db_end)
        # Insert 3 new ones
        for i in range(10, 13):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )

        result = await sequence.db_save_records()
        # 3 inserts + 2 deletes = 5
        assert result == 5

    async def test_load_records_from_db(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=20.0 + i)
            )
        await sequence.db_save_records()

        # Clear memory, then reload from DB
        await _reset_sequence_state(sequence)
        loaded = await sequence.db_load_records()

        assert loaded == 10
        assert len(sequence.records) == 10
        for i, record in enumerate(sequence.records):
            assert record.temperature == 20.0 + i

    async def test_full_startup_load_prevents_reloading_history_on_first_unbounded_clear(
        self, async_database_instance: Database, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An explicit load finds all rows before bounded writes and the first full clear."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        start = to_datetime("2024-01-01T00:00:00Z", in_timezone="UTC")
        await sequence.db_insert_record(SampleDataRecord(date_time=start, pressure=7.0))
        await sequence.db_insert_record(SampleDataRecord(date_time=start.add(hours=2)))
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        load_records = AsyncMock(wraps=sequence.db_load_records)
        monkeypatch.setattr(SampleDataSequence, "db_load_records", load_records)
        assert await sequence.load()
        telemetry = start.add(hours=1)
        await sequence.update_value(telemetry, "temperature", 19.0)
        load_records.assert_awaited_once_with()
        await sequence.key_delete_by_datetime("pressure")

        load_records.assert_awaited_once_with()
        assert await sequence.key_to_value("temperature", telemetry) == 19.0
        assert [record.pressure for record in sequence.records] == [None, None, None]
        assert not await sequence.load()
        assert load_records.await_count == 2
        assert await sequence.key_to_value("temperature", telemetry) == 19.0

    async def test_measurement_startup_opens_configured_database_before_file_fallback(
        self, async_database_instance: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Use existing persisted measurements at startup and fall back for an empty database."""
        measurement = get_measurement()
        measurement.config.measurement.load_emr_keys = ["startup_meter"]
        measurement._db_reset_state()
        persisted_time = to_datetime("2024-01-01T00:00:00Z", in_timezone="UTC")
        fallback_record = MeasurementDataRecord(
            date_time=persisted_time.add(hours=1), startup_meter=99.0
        )
        fallback_file = tmp_path / "measurement.json"
        fallback_file.write_text(
            '{"records":[' + fallback_record.model_dump_json() + "]}", encoding="utf-8"
        )
        monkeypatch.setattr(Measurement, "_measurement_file_path", lambda _: fallback_file)

        try:
            await measurement.update_value(persisted_time, "startup_meter", 7.0)
            assert await measurement.db_save_records() == 1
            await async_database_instance.close()
            measurement._db_reset_state()
            assert not async_database_instance.is_open

            assert await measurement.load()
            assert async_database_instance.is_open
            assert [record["startup_meter"] for record in measurement.records] == [7.0]
            assert measurement._db_load_phase is DatabaseRecordProtocolLoadPhase.FULL

            assert await measurement.delete_by_datetime() == 1
            assert await measurement.db_save_records() == 1
            await async_database_instance.close()
            measurement._db_reset_state()

            assert await measurement.load()
            assert [record["startup_meter"] for record in measurement.records] == [99.0]
        finally:
            measurement._db_reset_state()

    async def test_load_skips_unreadable_records(self, async_database_instance, caplog):
        """One damaged record neither stops the start of EOS nor gets lost in the database."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base = to_datetime("2024-01-01T00:00:00Z")
        for hour in range(3):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base.add(hours=hour), temperature=float(hour))
            )
        await sequence.db_save_records()
        damaged = sequence._db_key_from_timestamp(
            DatabaseTimestamp.from_datetime(base.add(hours=1))
        )
        await async_database_instance.save_records(
            [(damaged, b"damaged")], namespace=sequence.db_namespace()
        )
        await _reset_sequence_state(sequence)

        assert await sequence.load()

        assert [record.temperature for record in sequence.records] == [0.0, 2.0]
        assert "Skipped 1 unreadable" in caplog.text
        await sequence.save()
        assert await async_database_instance.count_records(namespace=sequence.db_namespace()) == 3

    @pytest.mark.parametrize("former_format", [False, True])
    async def test_repeated_hour_of_a_clock_change_is_kept(
        self, async_database_instance, set_other_timezone, monkeypatch, former_format
    ):
        """Records of 02:30 CEST and 02:30 CET are reloaded and deleted as separate records."""
        set_other_timezone("Europe/Berlin")
        if former_format:
            # Former versions pickled the local time, which drops the fold.
            monkeypatch.setattr(
                SampleDataSequence,
                "_db_serialize_record",
                lambda self, record: self.database.serialize_data(pickle.dumps(record.model_dump())),
            )
        times = ["00:30:00", "01:30:00.250000", "02:30:00"]
        expected = [to_datetime(f"2026-10-25T{utc}Z", in_timezone="UTC") for utc in times]
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        for date_time in expected:
            await sequence.db_insert_record(SampleDataRecord(date_time=date_time))
        await sequence.db_save_records()
        if not former_format:
            stored = [
                pickle.loads(async_database_instance.deserialize_data(data))["date_time"]
                async for _, data in async_database_instance.iterate_records(
                    namespace=sequence.db_namespace()
                )
            ]
            assert stored == expected

        reloaded = SampleDataSequence()
        await _reset_sequence_state(reloaded)
        await reloaded.db_load_records()
        date_times = [record.date_time for record in reloaded.records if record.date_time]
        assert [date_time.in_timezone("UTC") for date_time in date_times] == expected
        assert {date_time.timezone_name for date_time in date_times} == {"Europe/Berlin"}

        await reloaded.db_delete_records()
        await reloaded.db_save_records()
        assert await async_database_instance.count_records(namespace=reloaded.db_namespace()) == 0

    async def test_previous_timestamp_of_a_partly_loaded_range(self, async_database_instance):
        """A record before the loaded range is found in the database."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base = to_datetime("2024-01-01T00:00:00Z")
        stamps = [DatabaseTimestamp.from_datetime(base.add(hours=hour)) for hour in range(10)]
        for hour in (0, 1):
            await sequence.db_insert_record(SampleDataRecord(date_time=base.add(hours=hour)))
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)
        sequence._db_loaded_range = (stamps[5], stamps[9])
        sequence._db_load_phase = DatabaseRecordProtocolLoadPhase.INITIAL

        assert await sequence.db_previous_timestamp(stamps[7]) == stamps[1]

    @pytest.mark.parametrize(
        "stored, loaded, window, expected",
        [
            ([*range(10)], None, (None, 5), [0, 1, 2, 3, 4]),
            ([*range(10)], (2, 5), (3, None), [3, 4, 5, 6, 7, 8, 9]),
            ([0, 1, 2, 3, 7, 8, 9], (5, 9), (5, 9), [5, 6, 7, 8]),
            ([0, 1, 2, 6, 7, 8, 9], (0, 4), (1, 5), [1, 2, 3, 4]),
        ],
        ids=["open start", "open end", "context before", "context after"],
    )
    async def test_key_to_series_of_a_partly_loaded_range(
        self, async_database_instance, stored, loaded, window, expected
    ):
        """Records outside the loaded range count, in the window and as its context."""
        base = to_datetime("2024-01-01T00:00:00Z")
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        for hour in stored:
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base.add(hours=hour), temperature=hour)
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)
        if loaded:
            await sequence._db_ensure_loaded(
                *(DatabaseTimestamp.from_datetime(base.add(hours=hour)) for hour in loaded)
            )

        start, end = (None if hour is None else base.add(hours=hour) for hour in window)
        series = await sequence.key_to_series("temperature", start_datetime=start, end_datetime=end)

        assert series.tolist() == pytest.approx(expected)

    async def test_load_records_with_range(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=20.0 + i)
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        # Load [hours=3, hours=7) → 4 records (3, 4, 5, 6)
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=3))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=7))
        loaded = await sequence.db_load_records(start_timestamp=db_start, end_timestamp=db_end)
        assert loaded == 4
        assert sequence.records[0].temperature == 23.0
        assert sequence.records[-1].temperature == 26.0

    async def test_key_to_value_reads_the_window_end_from_storage(
        self, async_database_instance
    ) -> None:
        """A stored value at the closed upper window bound is found with a cold cache."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        target = to_datetime("2024-01-01T10:00:00Z")
        await sequence.db_insert_record(
            SampleDataRecord(date_time=target.add(seconds=2), temperature=21.0)
        )
        await sequence.db_insert_record(
            SampleDataRecord(
                date_time=target.add(hours=1, seconds=1, microseconds=500000), temperature=22.0
            )
        )
        await sequence.db_save_records()

        # 4 s window: the value 2 s after the target is on the upper bound.
        await _reset_sequence_state(sequence)
        value = await sequence.key_to_value("temperature", target, time_window=to_duration(4))
        assert value == 21.0
        # 3.6 s window: the value 1.5 s after the target is in the last second of the window.
        await _reset_sequence_state(sequence)
        value = await sequence.key_to_value(
            "temperature", target.add(hours=1), time_window=to_duration(3.6)
        )
        assert value == 22.0

    async def test_iterate_records_triggers_lazy_load(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=20.0 + i)
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        # db_iterate_records calls _db_ensure_loaded internally
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=2))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=5))
        records = [record async for record in sequence.db_iterate_records(start_timestamp=db_start, end_timestamp=db_end)]
        assert len(records) == 3
        assert all(r.date_time is not None and base_time.add(hours=2) <= r.date_time < base_time.add(hours=5) for r in records)

    async def test_delete_records(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(6):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=20.0)
            )
        await sequence.db_save_records()

        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=2))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=5))
        deleted = await sequence.db_delete_records(start_timestamp=db_start, end_timestamp=db_end)
        assert deleted == 3

        # Persist the deletions
        await sequence.db_save_records()

        await _reset_sequence_state(sequence)
        await sequence.db_load_records()
        assert len(sequence.records) == 3

    @pytest.mark.parametrize("record_count", [0, 1], ids=("empty", "nonempty"))
    async def test_delete_all_after_full_startup_load(
        self, async_database_instance: Database, record_count: int
    ) -> None:
        """An unbounded wipe can reuse the complete startup load."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        if record_count:
            stamp = to_datetime("2024-01-01T00:00:00Z", in_timezone="UTC")
            await sequence.db_insert_record(SampleDataRecord(date_time=stamp))
            assert await sequence.db_save_records() == record_count
            await _reset_sequence_state(sequence)

        assert await sequence.load() is bool(record_count)
        assert await sequence.delete_by_datetime() == record_count
        assert await sequence.db_save_records() == record_count

        await _reset_sequence_state(sequence)
        assert not await sequence.load()
        assert not sequence.records

    async def test_delete_tombstone_prevents_resurrection(self, async_database_instance):
        """Deleted records must not re-appear when db_load_records is called."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(3):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        await sequence.db_save_records()

        # Delete middle record
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=1))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=2))
        deleted = await sequence.db_delete_records(start_timestamp=db_start, end_timestamp=db_end)
        assert deleted == 1

        # Do NOT persist yet — tombstone lives only in memory
        # Loading should not resurrect the tombstoned record
        loaded = await sequence.db_load_records()
        assert all(r.date_time != base_time.add(hours=1) for r in sequence.records)

    async def test_insert_after_delete_clears_tombstone(self, async_database_instance):
        """Re-inserting a deleted datetime must clear its tombstone."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")
        dt = base_time.add(hours=5)

        await sequence.db_insert_record(SampleDataRecord(date_time=dt, temperature=10.0))
        await sequence.db_save_records()

        db_start = DatabaseTimestamp.from_datetime(dt)
        db_end = sequence._db_timestamp_after(db_start)
        deleted = await sequence.db_delete_records(start_timestamp=db_start, end_timestamp=db_end)
        assert deleted == 1

        await sequence.db_save_records()

        # Re-insert the same datetime
        await sequence.db_insert_record(SampleDataRecord(date_time=dt, temperature=99.0))
        assert dt not in sequence._db_deleted_timestamps
        await sequence.db_save_records()

        await _reset_sequence_state(sequence)
        await sequence.db_load_records()
        assert any(r.date_time == dt and r.temperature == 99.0 for r in sequence.records)

    async def test_db_count_records_memory_only(self):
        """When db is disabled, count reflects memory only."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)

        # Without a live DB, db_enabled is False
        if sequence.db_enabled:
            pytest.skip("DB is open; this test requires it to be closed")

        base_time = to_datetime("2024-01-01T00:00:00Z")
        for i in range(5):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i)),
                mark_dirty=False,
            )
        count = await sequence.db_count_records()
        assert count == 5

    async def test_db_count_records_combined(self, async_database_instance):
        """db_count_records = storage + new_unpersisted - pending_deletes."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        # Persist 10 records
        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        await sequence.db_save_records()

        # Add 3 new unpersisted records
        for i in range(10, 13):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )

        # Delete 2 persisted records (not yet saved)
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=0))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=2))
        deleted = await sequence.db_delete_records(start_timestamp=db_start, end_timestamp=db_end)
        assert deleted == 2

        # storage=10, new=3, pending_deletes=2 → expected=11
        count = await sequence.db_count_records()
        assert count == 11

    async def test_db_timestamp_range_empty(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        min_dt, max_dt = await sequence.db_timestamp_range()
        assert min_dt is None
        assert max_dt is None

    async def test_db_timestamp_range_with_records(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for hours in [0, 5, 10]:
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=hours), temperature=20.0)
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        min_dt, max_dt = await sequence.db_timestamp_range()
        assert min_dt == DatabaseTimestamp.from_datetime(base_time)
        assert max_dt == DatabaseTimestamp.from_datetime(base_time.add(hours=10))

    async def test_db_mark_dirty_triggers_save(self, async_database_instance):
        """Marking a record dirty causes it to be re-saved."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        record = SampleDataRecord(date_time=base_time, temperature=20.0)
        await sequence.db_insert_record(record)
        await sequence.db_save_records()

        # Mutate and mark dirty
        record.temperature = 99.0
        await sequence.db_mark_dirty_record(record)
        await sequence.db_save_records()

        # Reload and verify update was persisted
        await _reset_sequence_state(sequence)
        await sequence.db_load_records()
        assert sequence.records[0].temperature == 99.0

    async def test_delete_key_persists_reset_of_native_default(
        self, async_database_instance: Database
    ) -> None:
        """Reset a native default while leaving a previously stored null unchanged."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        start = to_datetime("2024-01-01T00:00:00Z", in_timezone="UTC")
        await sequence.db_insert_record(SampleDataRecord(date_time=start))
        await sequence.db_insert_record(
            SampleDataRecord(date_time=start.add(hours=1), pressure=None)
        )
        assert await sequence.db_save_records() == 2

        await sequence.key_delete_by_datetime("pressure")
        assert await sequence.db_save_records() == 1

        await _reset_sequence_state(sequence)
        await sequence.db_load_records()
        assert [record.pressure for record in sequence.records] == [None, None]

    async def test_db_vacuum_keep_hours(self, async_database_instance):
        """db_vacuum(keep_hours=N) retains only the last N hours of records."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        # 240 hourly records = 10 days
        for i in range(240):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=20.0)
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        keep_hours = 5 * 24  # keep last 5 days
        deleted = await sequence.db_vacuum(keep_hours=keep_hours)

        # The record exactly keep_hours before the newest one is kept.
        assert deleted == 240 - keep_hours - 1
        count = await sequence.db_count_records()
        assert count == keep_hours + 1

    async def test_db_vacuum_keeps_the_whole_retention_period(self, async_database_instance):
        """One hour of quarter-hour records is kept with a retention of one hour."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T10:00:00Z")
        for i in range(5):
            await sequence.db_insert_record(SampleDataRecord(date_time=base_time.add(minutes=15 * i)))

        assert await sequence.db_vacuum(keep_hours=1) == 0

    async def test_update_during_vacuum_stays_pending(
        self, async_database_instance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A value written while the database saves is saved by the next save."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        when = to_datetime("2024-01-01T10:00:00Z")
        await sequence.update_value(when, "temperature", 5.0)
        save_records = Database.save_records
        writing, written = asyncio.Event(), asyncio.Event()

        async def slow_save(self, *args, **kwargs):
            result = await save_records(self, *args, **kwargs)
            writing.set()
            await written.wait()
            return result

        monkeypatch.setattr(Database, "save_records", slow_save)
        vacuum = asyncio.create_task(sequence.db_vacuum(keep_hours=1))
        await writing.wait()
        update = asyncio.create_task(sequence.update_value(when, "temperature", 12.0))
        await asyncio.sleep(0)
        written.set()
        await asyncio.gather(vacuum, update)

        assert await sequence.db_save_records() == 1
        await _reset_sequence_state(sequence)
        await sequence.db_load_records()
        assert [record.temperature for record in sequence.records] == [12.0]

    async def test_failed_save_keeps_changes_pending(
        self, async_database_instance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed write is repeated by the next save."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        await sequence.update_value(to_datetime("2024-01-01T10:00:00Z"), "temperature", 5.0)
        with monkeypatch.context() as patched:
            patched.setattr(Database, "save_records", AsyncMock(side_effect=RuntimeError("full")))
            with pytest.raises(RuntimeError, match="full"):
                await sequence.save()

        assert await sequence.save()

    async def test_db_vacuum_keep_timestamp(self, async_database_instance):
        """db_vacuum(keep_timestamp=T) deletes everything before T (exclusive)."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        # Keep from hours=5 onward — delete [0, 5), i.e. 5 records
        cutoff = base_time.add(hours=5)
        db_cutoff = DatabaseTimestamp.from_datetime(cutoff)
        deleted = await sequence.db_vacuum(keep_timestamp=db_cutoff)

        assert deleted == 5
        count = await sequence.db_count_records()
        assert count == 5

        # Verify the boundary record (hours=5) was NOT deleted
        await _reset_sequence_state(sequence)
        await sequence.db_load_records()
        assert any(r.date_time == cutoff for r in sequence.records)

    async def test_db_vacuum_no_argument(self, async_database_instance, config_eos):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        record = SampleDataRecord(date_time=base_time, temperature=20.0)
        await sequence.db_insert_record(record)
        await sequence.db_save_records()

        config_eos.database.keep_duration_h = None
        deleted = await sequence.db_vacuum()
        assert deleted == 0

        config_eos.database.keep_duration_h = 0
        deleted = await sequence.db_vacuum()
        assert deleted == 1

    async def test_db_vacuum_ignores_a_record_of_the_future(self, async_database_instance):
        """A reading of a device with a wrong clock does not delete the real ones."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        now = to_datetime(in_timezone="UTC").start_of("hour")
        for offset in (-40, -20, 0, 365 * 24):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=now.add(hours=offset), temperature=1.0)
            )

        assert await sequence.db_vacuum(keep_hours=30) == 1
        assert [r.date_time for r in sequence.records] == [
            now.add(hours=offset) for offset in (-20, 0, 365 * 24)
        ]

    async def test_db_vacuum_keep_hours_zero_deletes_all(self, async_database_instance):
        """keep_hours=0 should delete all records."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(5):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        deleted = await sequence.db_vacuum(keep_hours=0)
        assert deleted == 5
        count = await sequence.db_count_records()
        assert count == 0

    async def test_db_get_stats(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        stats = await sequence.db_get_stats()

        assert stats["enabled"] is True
        assert "backend" in stats
        assert "path" in stats
        assert "memory_records" in stats
        assert "total_records" in stats
        assert "compression_enabled" in stats
        assert "timestamp_range" in stats
        assert stats["timestamp_range"]["min"] == "None"
        assert stats["timestamp_range"]["max"] == "None"

    async def test_db_get_stats_disabled(self, config_eos):
        config_eos.database.provider = None
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        stats = await sequence.db_get_stats()
        assert stats == {"enabled": False}

    async def test_lazy_load_phase_none_to_initial(self, async_database_instance):
        """Phase transitions from NONE to INITIAL when a range is loaded via ensure_loaded."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        assert sequence._db_load_phase is DatabaseRecordProtocolLoadPhase.NONE

        base_time = to_datetime("2024-01-01T00:00:00Z")
        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        # Use db_iterate_records — it calls _db_ensure_loaded which owns phase transitions
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=3))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=7))
        records = [record async for record in sequence.db_iterate_records(start_timestamp=db_start, end_timestamp=db_end)]

        assert sequence._db_load_phase is DatabaseRecordProtocolLoadPhase.INITIAL

    async def test_unbounded_initial_window_prevents_reloading_history(
        self, async_database_instance: Database, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The default lazy initial window loads the full history once."""
        sequence = SampleDataSequence()
        sequence.config.database.initial_load_window_h = None
        await _reset_sequence_state(sequence)
        start = to_datetime("2024-01-01T00:00:00Z", in_timezone="UTC")
        await sequence.db_insert_record(SampleDataRecord(date_time=start, pressure=7.0))
        await sequence.db_insert_record(SampleDataRecord(date_time=start.add(hours=1)))
        assert await sequence.db_save_records() == 2
        await _reset_sequence_state(sequence)

        load_records = AsyncMock(wraps=sequence.db_load_records)
        monkeypatch.setattr(SampleDataSequence, "db_load_records", load_records)
        assert len([record async for record in sequence.db_iterate_records()]) == 2
        assert await sequence.delete_by_datetime() == 2

        assert load_records.await_count == 1
        assert sequence._db_load_phase is DatabaseRecordProtocolLoadPhase.FULL

    async def test_lazy_load_phase_initial_to_full(self, async_database_instance):
        """Phase transitions from INITIAL to FULL when iterate is called without range."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        # Load partial range → INITIAL
        # Use db_iterate_records — it calls _db_ensure_loaded which owns phase transitions
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=3))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=7))
        records = [record async for record in sequence.db_iterate_records(start_timestamp=db_start, end_timestamp=db_end)]
        assert sequence._db_load_phase is DatabaseRecordProtocolLoadPhase.INITIAL

        # Iterate without range → escalates to FULL
        records = [record async for record in sequence.db_iterate_records()]
        assert sequence._db_load_phase is DatabaseRecordProtocolLoadPhase.FULL

    async def test_range_covered_skips_redundant_load(self, async_database_instance):
        """_db_range_covered prevents a second DB query for the same range."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(10):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=2))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=8))
        records = [record async for record in sequence.db_iterate_records(start_timestamp=db_start, end_timestamp=db_end)]

        # Loaded range is now set
        assert sequence._db_loaded_range is not None
        assert sequence._db_range_covered(db_start, db_end) is True

        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=0))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=20))
        assert sequence._db_range_covered(db_start, db_end) is False

    async def test_loaded_range_not_clobbered_by_expansion(self, async_database_instance):
        """Expanding left or right must not narrow the tracked loaded range."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T00:00:00Z")

        for i in range(24):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=base_time.add(hours=i), temperature=float(i))
            )
        await sequence.db_save_records()
        await _reset_sequence_state(sequence)

        # Initial window: hours 8–16
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=8))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=16))
        records = [record async for record in sequence.db_iterate_records(start_timestamp=db_start, end_timestamp=db_end)]

        assert sequence._db_loaded_range is not None
        initial_start, initial_end = sequence._db_loaded_range
        assert initial_start is not None
        assert initial_end is not None

        # Expand left: load hours 4–8
        db_start = DatabaseTimestamp.from_datetime(base_time.add(hours=4))
        db_end = DatabaseTimestamp.from_datetime(base_time.add(hours=16))
        records = [record async for record in sequence.db_iterate_records(start_timestamp=db_start, end_timestamp=db_end)]

        assert sequence._db_loaded_range is not None
        expanded_start, expanded_end = sequence._db_loaded_range
        assert expanded_start is not None
        assert expanded_end is not None

        # Left boundary must have moved left; right must not have shrunk
        assert expanded_start <= initial_start
        assert expanded_end >= initial_end

    async def test_duplicate_insert_raises(self, async_database_instance):
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        dt = to_datetime("2024-01-01T00:00:00Z")

        await sequence.db_insert_record(SampleDataRecord(date_time=dt, temperature=1.0))
        with pytest.raises(ValueError, match="Duplicate timestamp"):
            await sequence.db_insert_record(SampleDataRecord(date_time=dt, temperature=2.0))

    async def test_metadata_round_trip(self, async_database_instance):
        """Metadata can be saved and loaded back correctly."""
        sequence = SampleDataSequence()

        await _clear_sequence_state(sequence)
        assert sequence._db_metadata is None

        await _reset_sequence_state(sequence)
        assert sequence._db_metadata is not None
        created = sequence._db_metadata["created"]
        assert sequence._db_metadata["version"] == 1

        await _reset_sequence_state(sequence)
        assert sequence._db_metadata is not None
        assert sequence._db_metadata["created"] == created
        assert sequence._db_metadata["version"] == 1

    async def test_initial_load_window_respected(self, async_database_instance):
        """db_initial_time_window limits the initial load from DB."""

        class WindowedSequence(SampleDataSequence):
            def db_namespace(self) -> str:
                return "WindowedSequence"

            def db_initial_time_window(self) -> Optional[Duration]:
                return to_duration("2 hours")

        sequence = WindowedSequence()
        await _reset_sequence_state(sequence)
        base_time = to_datetime("2024-01-01T12:00:00Z")

        # Store 24 hourly records centred on base_time
        for i in range(24):
            await sequence.db_insert_record(
                SampleDataRecord(
                    date_time=base_time.subtract(hours=12).add(hours=i),
                    temperature=float(i),
                )
            )
        await sequence.db_save_records()

        await _reset_sequence_state(sequence)

        # Trigger initial window load centred on base_time
        sequence.config.database.initial_load_window_h = 2
        db_center = DatabaseTimestamp.from_datetime(base_time)
        await sequence._db_load_initial_window(center_timestamp=db_center)

        # Only records within ±2h of base_time should be in memory
        assert len(sequence.records) <= 5  # at most 4h window = 4–5 records
        assert sequence._db_load_phase is DatabaseRecordProtocolLoadPhase.INITIAL
