"""Tests of the pause of the database writes for a backup."""

import asyncio
import http.server
import json
import sqlite3
import threading
from http.client import IncompleteRead
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import AsyncMock, Mock
from urllib.error import URLError

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from test_database import SampleDataRecord, SampleDataSequence, _reset_sequence_state

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core import databasepause
from akkudoktoreos.core.coreabc import get_database, get_measurement, get_prediction
from akkudoktoreos.core.database import SQLiteDatabase
from akkudoktoreos.core.databaseabc import DatabaseTimestamp
from akkudoktoreos.core.databasepause import DatabasePausedError, DatabaseWritePause
from akkudoktoreos.measurement.measurement import MeasurementDataRecord
from akkudoktoreos.measurement.quality import MeasurementSample
from akkudoktoreos.prediction.pvakkuadapt import PVForecastAdaptiveAkkudoktor
from akkudoktoreos.prediction.pvakkuadaptstore import PVLearningStore
from akkudoktoreos.server import addonbackup, eos
from akkudoktoreos.server.containerhealthcheck import PORT_FILE_ENV
from akkudoktoreos.utils.datetimeutil import to_datetime


@pytest.fixture(params=["LMDB", "SQLite"])
def backend(request: pytest.FixtureRequest, config_eos: ConfigEOS) -> Iterator[str]:
    """Configure each backend, and end a pause the test left behind."""
    config_eos.database.provider = request.param
    yield request.param
    get_database().resume_writes()


def database_bytes() -> bytes:
    """The file a backup would copy."""
    [path] = [
        path
        for path in get_database().storage_path.iterdir()
        if path.name in ("data.mdb", "data.db")
    ]
    with path.open("rb") as file:  # The file of LMDB has the size of its map, mostly empty.
        return file.read(4 * 1024 * 1024)


def pv_sample(time: pd.Timestamp) -> MeasurementSample:
    return MeasurementSample(key="micro", date_time=to_datetime(time.to_pydatetime()), value=1.0)


# The tables of an archive from before the EOS database held the learning data
LEGACY_ARCHIVE = """
    CREATE TABLE samples (key TEXT, time_ms INTEGER, value REAL, quality TEXT, available_ms INTEGER);
    INSERT INTO samples VALUES ('old', 1, 1.0, 'good', 1);
    CREATE TABLE forecasts (id INTEGER PRIMARY KEY AUTOINCREMENT);
    CREATE TABLE baselines (signature TEXT);
    CREATE TABLE latest (target_ms INTEGER);
    CREATE TABLE metadata (key TEXT, payload TEXT);
"""


class TestDatabaseWritePause:
    def test_a_pause_waits_for_a_running_write_and_refuses_the_next(self) -> None:
        pause = DatabaseWritePause()
        writing, finish, paused = threading.Event(), threading.Event(), threading.Event()

        def write() -> None:
            with pause.writing():
                writing.set()
                finish.wait(5)

        def start_pause() -> None:
            pause.begin()
            pause.wait_for_writes()
            paused.set()

        threads = [threading.Thread(target=write), threading.Thread(target=start_pause)]
        threads[0].start()
        assert writing.wait(5)
        threads[1].start()
        assert not paused.wait(0.05)
        finish.set()
        assert paused.wait(5)
        for thread in threads:
            thread.join(5)
        with pytest.raises(DatabasePausedError), pause.writing():
            pass
        assert pause.resume()
        assert not pause.resume()

    def test_a_pause_fails_if_a_write_does_not_end(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(databasepause, "DRAIN_SECONDS", 0.01)
        pause = DatabaseWritePause()
        with pause.writing():
            pause.begin()
            with pytest.raises(TimeoutError):
                pause.wait_for_writes()
        assert not pause.active

    def test_a_pause_that_ended_while_it_waited_fails(self) -> None:
        """The backup must not go on, as EOS writes again."""
        pause = DatabaseWritePause()
        pause.begin()
        pause.resume()
        with pytest.raises(TimeoutError):
            pause.wait_for_writes()

    def test_writes_go_on_without_the_end_of_the_backup(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        now = [0.0]
        pause = DatabaseWritePause(lambda: now[0])
        pause.begin()
        now[0] = databasepause.MAX_PAUSE_SECONDS - 1
        assert pause.active
        now[0] += 1
        with pause.writing():
            pass
        warnings = caplog.text.count("can be damaged")
        assert warnings
        assert not pause.active
        assert caplog.text.count("can be damaged") == warnings  # Logged once


class TestWritersDuringBackup:
    @pytest.mark.asyncio
    async def test_records_stay_pending_and_are_saved_afterwards(self, backend: str) -> None:
        """New, changed and deleted records and the metadata reach the database after the pause."""
        sequence = SampleDataSequence()
        await _reset_sequence_state(sequence)
        start = to_datetime("2024-01-01T00:00:00Z")
        for hour in range(3):
            await sequence.db_insert_record(
                SampleDataRecord(date_time=start.add(hours=hour), temperature=hour)
            )
        assert await sequence.db_save_records() == 3

        await get_database().pause_writes()
        before = database_bytes()
        await sequence.db_insert_record(
            SampleDataRecord(date_time=start.add(hours=3), temperature=3)
        )
        sequence.records[1].temperature = 10
        await sequence.db_mark_dirty_record(sequence.records[1])
        await sequence.db_delete_records(
            end_timestamp=DatabaseTimestamp.from_datetime(start.add(hours=1))
        )
        assert sequence._db_metadata is not None
        sequence._db_metadata["mark"] = "new"
        await sequence._db_save_metadata(sequence._db_metadata)
        assert await sequence.db_save_records() == 0
        await get_database().flush()
        assert database_bytes() == before
        assert [record.temperature for record in sequence.records] == [10, 2, 3]

        get_database().resume_writes()
        assert await sequence.db_save_records() == 3
        await _reset_sequence_state(sequence)
        await sequence.db_load_records()
        assert [record.temperature for record in sequence.records] == [10, 2, 3]
        metadata = await sequence._db_load_metadata()
        assert metadata is not None and metadata["mark"] == "new"

    def test_the_pv_learning_keeps_its_changes(self, backend: str, tmp_path: Path) -> None:
        """Samples of the backup time are learned at once and stored after it."""
        path = tmp_path / "learning.sqlite3"
        store = PVLearningStore(path)
        first, second = pd.Timestamp("2026-08-01T12:00Z"), pd.Timestamp("2026-08-01T12:15Z")

        def add(time: pd.Timestamp) -> None:
            store.import_samples([pv_sample(time)], time)

        add(first)
        database = get_database()
        database._write_pause.begin()
        before = database_bytes()
        add(second)
        assert database_bytes() == before
        assert store.counts()["samples"] == 2
        assert PVLearningStore(path).counts()["samples"] == 1

        database.resume_writes()
        with store.connection():
            pass
        assert PVLearningStore(path).counts()["samples"] == 2

    def test_the_pv_learning_repeats_an_update_during_a_backup(
        self, backend: str, tmp_path: Path
    ) -> None:
        """Each update imports the last samples and forecasts again; the last value is stored."""
        path = tmp_path / "learning.sqlite3"
        store = PVLearningStore(path)
        time = pd.Timestamp("2026-08-01T12:00Z")
        target = time + pd.Timedelta(minutes=30)
        database = get_database()
        database._write_pause.begin()
        for power in (1.0, 2.0):
            store.import_samples([pv_sample(time)], time)
            store.metadata("status", {"power": power})
            store.remember("signature", time, [(target, {"power_w": power})], "UTC")
            store.remember_long("signature", time, [(target, {"power_w": power})])

        database.resume_writes()
        store.flush()
        stored = PVLearningStore(path)
        assert stored.counts() == store.counts()
        assert stored.metadata("status") == {"power": 2.0}
        with stored.connection() as db:
            [(payload,)] = db.execute("SELECT payload FROM latest").fetchall()
        assert json.loads(payload)["power_w"] == 2.0

    def test_the_weather_archive_changes_only_after_a_backup(
        self, backend: str, tmp_path: Path
    ) -> None:
        """A refused entry is archived, and an old one deleted, by the same calls afterwards."""
        path = tmp_path / "learning.sqlite3"
        store = PVLearningStore(path)
        now = pd.Timestamp("2026-08-01T12:00Z")

        def update(time: pd.Timestamp) -> None:
            times = [(time + pd.Timedelta(minutes=30)).isoformat()]
            store.archive_weather({"minutely_15": {"time": times, "ghi": [1.0]}}, time)
            store.prune(time)

        update(now - pd.Timedelta(days=90))
        get_database()._write_pause.begin()
        before = database_bytes()
        update(now)
        assert database_bytes() == before

        get_database().resume_writes()
        update(now)
        stored = PVLearningStore(path)
        with stored.connection() as db:
            rows = [row["issue_ms"] for row in db.execute("SELECT issue_ms FROM weather")]
        assert rows == [store.milliseconds(now)]

    def test_the_pv_learning_does_not_prepare_changes_during_a_backup(
        self, backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = PVLearningStore(tmp_path / "learning.sqlite3")
        get_database()._write_pause.begin()
        monkeypatch.setattr(store, "_write_changes", lambda: pytest.fail("prepared"))
        store.metadata("status", {"a": 1})
        assert store.metadata("status") == {"a": 1}

    @pytest.mark.parametrize("legacy", [False, True])
    def test_the_pv_learning_starts_during_a_backup(
        self, backend: str, tmp_path: Path, legacy: bool
    ) -> None:
        """A new store, also one that takes over an old archive, writes only after the backup."""
        path = tmp_path / "learning.sqlite3"
        time = pd.Timestamp("2026-08-01T12:00Z")
        if legacy:
            with sqlite3.connect(path) as old:
                old.executescript(LEGACY_ARCHIVE)
        database = get_database()
        asyncio.run(database.open())
        database._write_pause.begin()
        before = database_bytes()
        store = PVLearningStore(path)
        store.import_samples([pv_sample(time)], time)
        expected = 2 if legacy else 1
        assert store.counts()["samples"] == expected
        assert database_bytes() == before
        assert asyncio.run(database.get_metadata(namespace="pvakkuadapt")) is None

        database.resume_writes()
        store.flush()
        assert asyncio.run(database.get_metadata(namespace="pvakkuadapt"))
        assert PVLearningStore(path).counts()["samples"] == expected

        # The marker tells the state at the migration, a later save does not write it again.
        asyncio.run(database.set_metadata(b"kept", namespace="pvakkuadapt"))
        store.flush()
        assert asyncio.run(database.get_metadata(namespace="pvakkuadapt")) == b"kept"

    @pytest.mark.asyncio
    async def test_the_first_use_of_a_namespace_does_not_write(self, backend: str) -> None:
        database = get_database()
        await database.open()
        await database.pause_writes()
        before = database_bytes()
        assert await database.get_metadata(namespace="new") is None
        assert [item async for item in database.iterate_records(namespace="new")] == []
        assert await database.count_records(namespace="new") == 0
        assert await database.get_key_range(namespace="new") == (None, None)
        await database.get_backend_stats(namespace="new")
        await database.flush(namespace="new")
        with pytest.raises(DatabasePausedError):
            await database.save_records([(b"key", b"value")], namespace="new")
        assert database_bytes() == before

        database.resume_writes()
        assert await database.save_records([(b"key", b"value")], namespace="new") == 1
        assert await database.count_records(namespace="new") == 1

    @pytest.mark.asyncio
    async def test_a_database_that_a_backup_keeps_closed_opens_afterwards(
        self, backend: str
    ) -> None:
        sequence = SampleDataSequence()
        await get_database().close()
        await get_database().pause_writes()
        await _reset_sequence_state(sequence)
        start = to_datetime("2024-01-01T00:00:00Z")
        await sequence.db_insert_record(SampleDataRecord(date_time=start, temperature=1))
        assert not get_database().is_open

        get_database().resume_writes()
        assert await sequence.db_save_records() == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stop", [False, True], ids=["autosave", "stop"])
    async def test_the_next_save_stores_the_data_of_the_backup(
        self, backend: str, stop: bool, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Also the PV learning data, that nothing else may access before EOS stops."""
        database = get_database()
        provider = next(
            provider
            for provider in get_prediction().providers
            if isinstance(provider, PVForecastAdaptiveAkkudoktor)
        )
        time = pd.Timestamp("2026-08-01T12:00Z")
        store = await asyncio.to_thread(provider.store)
        measurement = get_measurement()
        await measurement.save()
        await database.pause_writes()
        await asyncio.to_thread(store.import_samples, [pv_sample(time)], time)
        await measurement.insert_by_datetime(
            MeasurementDataRecord(date_time=to_datetime("2026-08-01T12:00:00Z"))
        )
        namespaces = (measurement.db_namespace(), "pvakkuadapt.samples")
        assert [await database.count_records(namespace=name) for name in namespaces] == [0, 0]

        if stop:
            await eos.save_eos_state()
            assert "create a new backup" in caplog.text
        else:
            database.resume_writes()
            await eos.save_measurements()
            await eos.save_predictions()
        assert not database.writes_paused
        assert [await database.count_records(namespace=name) for name in namespaces] == [1, 1]


    @pytest.mark.asyncio
    async def test_failed_pv_learning_data_do_not_keep_the_others_from_being_saved(
        self, backend: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The error is reported, the learning data stays pending, the providers after it are saved."""
        providers = get_prediction().providers
        provider = next(
            provider for provider in providers if isinstance(provider, PVForecastAdaptiveAkkudoktor)
        )
        last: Any = providers[-1]
        assert last is not provider
        time = pd.Timestamp("2026-08-01T12:00Z")
        store = await asyncio.to_thread(provider.store)
        await get_database().pause_writes()
        await asyncio.to_thread(store.import_samples, [pv_sample(time)], time)
        get_database().resume_writes()
        await last.insert_by_datetime(last.record_class()(date_time=to_datetime(time.isoformat())))

        def fail() -> None:
            raise RuntimeError("disk full")

        with monkeypatch.context() as patched:
            patched.setattr(store, "_write_changes", fail)
            with patched.context() as counted:
                flush = AsyncMock()
                counted.setattr(eos, "flush_eos_database", flush)
                with pytest.raises(RuntimeError, match="disk full"):
                    await eos.save_predictions()
                flush.assert_awaited_once()
            response = TestClient(eos.app).post("/v1/admin/database/save")
        assert response.status_code == 500
        assert "disk full" in response.text
        assert await get_database().count_records(namespace=last.db_namespace()) == 1

        await get_prediction().save()
        assert await get_database().count_records(namespace="pvakkuadapt.samples") == 1
        await last.delete_by_datetime()  # The provider is a singleton, other tests use it too.

    @pytest.mark.asyncio
    async def test_a_change_of_the_database_during_a_backup_keeps_the_saves_working(
        self, backend: str, config_eos: ConfigEOS
    ) -> None:
        """The learning data of the former database does not get into the new one."""
        provider = next(
            provider
            for provider in get_prediction().providers
            if isinstance(provider, PVForecastAdaptiveAkkudoktor)
        )
        time = pd.Timestamp("2026-08-01T12:00Z")
        store = await asyncio.to_thread(provider.store)
        await get_database().pause_writes()
        await asyncio.to_thread(store.import_samples, [pv_sample(time)], time)
        config_eos.database.provider = "NoDB"
        get_database().resume_writes()
        await get_prediction().save()

    @pytest.mark.parametrize(
        "backend, open_fails",
        [("LMDB", False), ("SQLite", False), ("LMDB", True)],
        indirect=["backend"],
    )
    @pytest.mark.asyncio
    async def test_a_database_chosen_during_a_backup_opens_with_the_next_save(
        self, backend: str, config_eos: ConfigEOS, open_fails: bool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_eos.measurement.load_emr_keys = ["meter"]
        measurement = get_measurement()
        await measurement.load()
        await get_database().open()
        await get_database().pause_writes()
        config_eos.database.provider = "SQLite" if backend == "LMDB" else "LMDB"
        start = to_datetime("2026-08-01T11:00:00Z")
        await measurement.update_value(start, "meter", 1.0)
        await eos.save_measurements()
        assert not get_database().is_open

        get_database().resume_writes()
        if open_fails:
            open_backend = Mock(side_effect=OSError("disk full"))
            monkeypatch.setattr(SQLiteDatabase, "open", open_backend)
            for minute in (1, 2):
                await measurement.update_value(start.add(minutes=minute), "meter", 2.0)
            open_backend.assert_called_once()
            return

        await eos.save_measurements()
        assert get_database().is_open
        namespace = measurement.db_namespace()
        assert await get_database().count_records(namespace=namespace) == 1

    @pytest.mark.asyncio
    async def test_values_imported_during_a_backup_are_compacted_afterwards(
        self, backend: str
    ) -> None:
        """A compaction during the pause must not count them as done."""
        sequence = SampleDataSequence()
        await get_database().open()
        await _reset_sequence_state(sequence)
        now = to_datetime().start_of("hour")
        await sequence.update_value(now, "temperature", 1.0)
        await sequence.save()
        await get_database().pause_writes()
        for minute in range(120):
            time = now.subtract(hours=12).add(minutes=minute)
            await sequence.update_value(time, "temperature", float(minute))
        await sequence.db_compact()

        get_database().resume_writes()
        await sequence.save()
        await sequence.db_compact()
        assert len(sequence.records) < 60

    def test_a_pv_learning_store_that_fails_to_start_leaves_no_file(
        self, backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        work_path = PVLearningStore(tmp_path / "first.sqlite3")._work_path
        assert work_path is not None
        folder = work_path.parent
        before = set(folder.iterdir())

        def fail(self: PVLearningStore) -> None:
            raise RuntimeError("no answer")

        monkeypatch.setattr(PVLearningStore, "_load_backend", fail)
        with pytest.raises(RuntimeError, match="no answer"):
            PVLearningStore(tmp_path / "second.sqlite3")
        assert set(folder.iterdir()) == before


class TestLockedDatabase:
    """Another program, e.g. a tool for SQLite files, locks the database of EOS."""

    @pytest.mark.parametrize("backend", ["SQLite"], indirect=True)
    @pytest.mark.asyncio
    async def test_the_predictions_wait_only_once_for_the_lock(self, backend: str) -> None:
        """Each provider would wait 5 s, and the predictions are not updated meanwhile."""
        providers: list[Any] = get_prediction().providers[:3]
        await get_prediction().save()
        time = to_datetime("2026-08-01T12:00Z")
        for provider in providers:
            await provider.insert_by_datetime(provider.record_class()(date_time=time))
        database = get_database()
        assert isinstance(database._db, SQLiteDatabase) and database._db.conn is not None
        database._db.conn.execute("PRAGMA busy_timeout = 10")

        other = sqlite3.connect(database.storage_path / "data.db", isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            with pytest.raises(RuntimeError, match="database is locked") as error:
                await get_prediction().save()
        finally:
            other.close()
        assert str(error.value).count("fails on save") == 1

        await get_prediction().save()
        namespaces = [provider.db_namespace() for provider in providers]
        assert [await database.count_records(namespace=name) for name in namespaces] == [1, 1, 1]
        for provider in providers:  # The providers are singletons, other tests use them too.
            await provider.delete_by_datetime()


class TestAddonBackup:
    """The commands of the Supervisor and the endpoints they call."""

    def test_the_endpoints_pause_and_resume(
        self, backend: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = TestClient(eos.app)
        assert client.post("/v1/admin/database/pause").json() == {"paused": True}
        assert get_database().writes_paused
        for action in ("save", "vacuum"):
            assert client.post(f"/v1/admin/database/{action}").status_code == 409
        for resumed in (True, False):
            response = client.post("/v1/admin/database/resume")
            assert response.json() == {"paused": False, "resumed": resumed}
            assert ("create a new backup" in caplog.text) != resumed
        assert client.post("/v1/admin/database/save").status_code == 200

    @pytest.mark.parametrize("provider", [None, "NoDB"])
    def test_no_warning_about_the_backup_without_a_database(
        self, provider: str | None, config_eos: ConfigEOS, caplog: pytest.LogCaptureFixture
    ) -> None:
        config_eos.database.provider = provider
        client = TestClient(eos.app)
        response = client.post("/v1/admin/database/resume")
        assert response.json() == {"paused": False, "resumed": False}

        client.post("/v1/admin/database/pause")
        asyncio.run(eos.save_eos_state())
        assert not get_database().writes_paused
        assert "create a new backup" not in caplog.text

    def test_the_pause_endpoint_fails_if_a_write_does_not_end(
        self, backend: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(databasepause, "DRAIN_SECONDS", 0.01)
        with get_database()._write_pause.writing():
            response = TestClient(eos.app).post("/v1/admin/database/pause")
        assert response.status_code == 503
        assert "did not end" in response.json()["detail"]
        assert not get_database().writes_paused

    @pytest.mark.parametrize(
        "action, status, resumed, expected, message",
        [
            ("pause", 200, True, 0, ""),
            ("pause", 503, True, 1, "pause failed"),
            ("pause", None, True, 0, "without a pause"),
            ("resume", 200, True, 0, ""),
            ("resume", 200, False, 0, "see its log"),
            ("resume", 500, True, 0, "resume failed"),
        ],
    )
    def test_the_command_fails_the_backup_only_if_eos_can_still_write(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        action: str,
        status: int | None,
        resumed: bool,
        expected: int,
        message: str,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Without a status no server listens on the port. A failed pause does not stay behind."""
        monkeypatch.setattr(addonbackup, "START_SECONDS", 0)
        requests: list[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                requests.append(self.path)
                self.send_response(status or 500)
                self.end_headers()
                self.wfile.write(json.dumps({"resumed": resumed}).encode())

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port_file = tmp_path / "port"
        port_file.write_text(str(server.server_port))
        monkeypatch.setenv(PORT_FILE_ENV, str(port_file))
        if status is None:
            server.server_close()
            assert addonbackup.main([action]) == expected
            assert message in capsys.readouterr().err
            return
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            assert addonbackup.main([action]) == expected
        finally:
            server.shutdown()
            thread.join(5)
            server.server_close()
        errors = capsys.readouterr().err
        assert message in errors if message else not errors
        actions = ["pause", "resume"] if (action, status) == ("pause", 503) else [action]
        assert requests == [f"/v1/admin/database/{action}" for action in actions]

    def test_a_pause_waits_for_eos_to_start(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """EOS writes the port file and then listens."""
        answers: list[Exception | None] = [
            FileNotFoundError(),
            URLError(ConnectionRefusedError()),
            None,
        ]

        def request_server(action: str, timeout: float) -> dict[str, bool]:
            assert action == "pause"
            if error := answers.pop(0):
                raise error
            return {"paused": True}

        monkeypatch.setattr(addonbackup, "RETRY_SECONDS", 0)
        monkeypatch.setattr(addonbackup, "request_server", request_server)
        assert addonbackup.main(["pause"]) == 0
        assert not answers

    def test_the_backup_goes_on_before_the_first_start_of_eos(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(addonbackup, "START_SECONDS", 0)
        monkeypatch.setenv(PORT_FILE_ENV, str(tmp_path / "missing"))
        assert addonbackup.main(["pause"]) == 0

    @pytest.mark.parametrize("action, expected", [("pause", 1), ("resume", 0)])
    def test_an_answer_that_breaks_off_is_no_confirmation(
        self,
        monkeypatch: pytest.MonkeyPatch,
        action: str,
        expected: int,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A failed pause does not stay behind, and a good backup does not fail."""
        actions: list[str] = []

        def request_server(action: str, timeout: float) -> dict[str, bool]:
            actions.append(action)
            raise IncompleteRead(b"")

        monkeypatch.setattr(addonbackup, "request_server", request_server)
        assert addonbackup.main([action]) == expected
        assert f"{action} failed" in capsys.readouterr().err
        assert actions == (["pause", "resume"] if action == "pause" else ["resume"])
