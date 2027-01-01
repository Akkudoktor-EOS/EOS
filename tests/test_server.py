import asyncio
import importlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional, Union
from unittest.mock import AsyncMock, Mock

import lmdb
import psutil
import pytest
import requests
import uvicorn
import yaml
from conftest import cleanup_eos_eosdash, is_owned_pid
from loguru import logger
from pydantic import ValidationError

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configabc import is_home_assistant_addon
from akkudoktoreos.core.dataabc import DataContainer
from akkudoktoreos.core.version import __version__
from akkudoktoreos.server import server as server_module
from akkudoktoreos.server.retentionmanager import RetentionManager
from akkudoktoreos.server.server import (
    ServerCommonSettings,
    fix_data_directories_permissions,
    get_default_host,
    get_default_port,
    get_host_ip,
    switch_user,
    wait_for_port_free,
)


def test_temp_directory_alias_is_contained(
    tmp_path: Path,
    is_in_test_dir: Callable[[Path, str], bool],
    symlink_or_skip: Callable[[Path, Path], None],
) -> None:
    """Resolved path containment accepts aliases but rejects sibling directories."""
    target = tmp_path / "server"
    target.mkdir()
    alias = tmp_path / "alias"
    symlink_or_skip(alias, target)

    assert is_in_test_dir(alias / "config.json", str(target))
    assert is_in_test_dir(target / "config.json", str(alias))
    assert not is_in_test_dir(tmp_path / "server-other" / "config.json", str(target))


class TestServer:
    def test_server_setup_for_class(self, server_setup_for_class, is_in_test_dir):
        """Ensure server is started."""
        server = server_setup_for_class["server"]
        eos_dir = server_setup_for_class["eos_dir"]

        # Assure server is running
        result = requests.get(f"{server}/v1/health", timeout=2)
        assert result.status_code == HTTPStatus.OK
        health = result.json()
        assert health["status"] == "alive"
        assert health["version"] == __version__

        result = requests.get(f"{server}/v1/config", timeout=2)
        assert result.status_code == HTTPStatus.OK

        # Get testing config
        config_json = result.json()
        config_folder_path = Path(config_json["general"]["config_folder_path"])
        config_file_path = Path(config_json["general"]["config_file_path"])
        data_folder_path = Path(config_json["general"]["data_folder_path"])
        data_ouput_path = Path(config_json["general"]["data_output_path"])
        # Assure we are working in test environment
        assert is_in_test_dir(config_folder_path, eos_dir)
        assert is_in_test_dir(config_file_path, eos_dir)
        assert is_in_test_dir(data_folder_path, eos_dir)
        assert is_in_test_dir(data_ouput_path, eos_dir)

    def test_health_has_no_last_run_datetime_before_the_first_run(
        self, server_setup_for_class: dict[str, Union[str, int]]
    ) -> None:
        """A server that started without an energy management run answers no last run time."""
        server = server_setup_for_class["server"]

        result = requests.get(f"{server}/v1/health", timeout=2)
        assert result.status_code == HTTPStatus.OK
        health = result.json()
        assert health["energy-management"]["last_run_datetime"] is None


class TestServerSettingsValidation:
    """Test the validation of ServerCommonSettings: HA add-on ports and mDNS options."""

    def test_ha_addon_default_ports_ok(self, config_eos, monkeypatch):
        """Default ports are accepted in HA addon mode."""
        monkeypatch.setattr("akkudoktoreos.server.server.is_home_assistant_addon", lambda: True)
        assert config_eos.server.port == get_default_port()  # 8503
        assert config_eos.server.eosdash_port == get_default_port() + 1  # 8504

    def test_server_port_restriction_in_ha_addon(self, config_eos, monkeypatch):
        """Server port must be the default (8503) in HA addon mode."""
        monkeypatch.setattr("akkudoktoreos.server.server.is_home_assistant_addon", lambda: True)
        with pytest.raises(ValidationError) as excinfo:
            config_eos.server.port = 9000
        assert "Server port number `8503` for Home Assistant add-on can not be changed" in str(
            excinfo.value
        )

    def test_eosdash_port_restriction_in_ha_addon(self, config_eos, monkeypatch):
        """EOSdash port must be the default (8504) in HA addon mode."""
        monkeypatch.setattr("akkudoktoreos.server.server.is_home_assistant_addon", lambda: True)
        with pytest.raises(ValidationError) as excinfo:
            config_eos.server.eosdash_port = 9001
        assert "EOSdash port number `8504` for Home Assistant add-on can not be changed" in str(
            excinfo.value
        )

    def test_ports_allowed_when_not_ha_addon(self, config_eos):
        """Custom ports are allowed when not in HA addon mode."""
        # is_home_assistant_addon() returns False by default in this test environment
        config_eos.server.port = 9000
        config_eos.server.eosdash_port = 9001
        assert config_eos.server.port == 9000
        assert config_eos.server.eosdash_port == 9001

    def test_mdns_defaults(self) -> None:
        """mDNS is enabled and announces the detected addresses by default."""
        settings = ServerCommonSettings()
        assert settings.mdns_enabled is True
        assert settings.mdns_host is None

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("198.51.100.10", "198.51.100.10"), ("2001:DB8::1", "2001:db8::1"), (None, None)],
    )
    def test_valid_mdns_host(self, value: Optional[str], expected: Optional[str]) -> None:
        """IP addresses are accepted and normalized."""
        assert ServerCommonSettings(mdns_host=value).mdns_host == expected

    @pytest.mark.parametrize(
        "value",
        ["eos.example.com", "127.0.0.1", "::1", "0.0.0.0", "::", "fe80::1", "169.254.1.1", "224.0.0.251"],
    )
    def test_invalid_mdns_host(self, value: str) -> None:
        """Host names and addresses other hosts can not reach are refused."""
        with pytest.raises(ValidationError, match="mDNS host"):
            ServerCommonSettings(mdns_host=value)

    def test_mdns_set_through_config(self, config_eos: ConfigEOS) -> None:
        """The options can be set through the configuration."""
        config_eos.set_nested_value("server/mdns_enabled", False)
        config_eos.set_nested_value("server/mdns_host", "198.51.100.10")
        assert config_eos.server.mdns_enabled is False
        assert config_eos.server.mdns_host == "198.51.100.10"


@pytest.mark.skipif(os.name == "nt", reason="Needs POSIX users")
class TestSwitchUser:
    """The servers do not go on as root if they shall run as another user."""

    @pytest.fixture
    def user(self) -> str:
        """Name of an existing user, the one that runs the tests."""
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name

    @pytest.fixture
    def as_root(self, monkeypatch, user):
        """Let the process look like a process of root that may not switch the user."""
        root = SimpleNamespace(pw_name="root")
        account = SimpleNamespace(pw_name=user, pw_uid=12345, pw_gid=12345, pw_dir="/")

        def denied(*args):
            raise PermissionError("not permitted")

        monkeypatch.setattr(server_module.os, "geteuid", lambda: 0)
        monkeypatch.setattr(server_module.os, "getuid", lambda: 0)
        for name in ("setgroups", "setgid", "setuid"):
            monkeypatch.setattr(server_module.os, name, denied)
        monkeypatch.setattr(
            server_module,
            "pwd",
            SimpleNamespace(
                getpwuid=lambda uid: root, getpwnam=lambda name: {user: account, "root": root}[name]
            ),
        )

    def test_failure_as_root_stops_the_start(self, as_root, user):
        with pytest.raises(RuntimeError, match="does not start as root"):
            switch_user(user)
        with pytest.raises(RuntimeError, match="does not start as root"):
            switch_user("unknown")

    def test_root_on_purpose(self, as_root):
        switch_user(None)
        switch_user("root")

    def test_without_root_the_user_is_kept(self, user):
        """A container that is started with another user can not switch, but is not root."""
        if os.getuid() == 0:
            pytest.skip("The tests run as root")
        switch_user(user)
        switch_user("unknown")

    @pytest.mark.parametrize("module, run", [("eos", "run_eos"), ("eosdash", "run_eosdash")])
    def test_servers_do_not_start(self, config_eos, monkeypatch, module, run):
        """The failure reaches the start functions before they open a port."""
        monkeypatch.setattr("sys.argv", [module])
        server = importlib.import_module(f"akkudoktoreos.server.{module}")

        def failed(run_as_user):
            raise RuntimeError("switch failed")

        monkeypatch.setattr(server, "switch_user", failed)
        for name in ("wait_for_port_free", "get_config", "setup_eos_config"):
            monkeypatch.setattr(server, name, lambda *args, **kwargs: config_eos, raising=False)
        monkeypatch.setattr(
            server, "fix_data_directories_permissions", lambda run_as_user: None, raising=False
        )
        monkeypatch.setattr(server.uvicorn, "run", lambda *args, **kwargs: pytest.fail("started"))
        with pytest.raises(RuntimeError, match="switch failed"):
            getattr(server, run)()


@pytest.mark.skipif(os.name == "nt", reason="Needs POSIX users")
class TestFixDataDirectoriesPermissions:
    @pytest.fixture
    def data(self, config_eos, monkeypatch, tmp_path):
        """The only data directory."""
        data = tmp_path / "owned"
        data.mkdir()
        folders = SimpleNamespace(
            data_folder_path=data, data_output_path=None, config_folder_path=None
        )
        config = SimpleNamespace(general=folders, cache=SimpleNamespace(path=lambda: None))
        monkeypatch.setattr(server_module, "get_config", lambda: config)
        return data

    def test_links_are_not_followed(self, data, tmp_path, monkeypatch):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "file").touch()
        (data / "file").touch()
        (data / "link").symlink_to(outside / "file")
        (data / "directory").symlink_to(outside)
        changed = {}

        def chown(path, uid, gid, *, follow_symlinks=True):
            changed[Path(path).relative_to(tmp_path).as_posix()] = follow_symlinks

        monkeypatch.setattr(server_module.os, "chown", chown)

        fix_data_directories_permissions()

        assert changed.pop("owned")
        assert changed == {"owned/file": False, "owned/link": False, "owned/directory": False}

    @pytest.mark.parametrize("error", [PermissionError("denied"), OSError("read-only")])
    def test_error_in_an_empty_directory_is_reported(self, data, monkeypatch, caplog, error):
        def chown(*args, **kwargs):
            raise error

        monkeypatch.setattr(server_module.os, "chown", chown)

        fix_data_directories_permissions()

        assert str(data) in caplog.text


def wait_for_eosdash(eosdash_server: str, timeout: float) -> int:
    """Return the PID of the EOSdash that answers the health check."""
    deadline = time.monotonic() + timeout
    error = "no answer"
    while True:
        try:
            response = requests.get(f"{eosdash_server}/eosdash/health", timeout=2)
            if response.status_code == HTTPStatus.OK:
                return response.json()["pid"]
            error = f"{response.status_code}, {response.text}"
        except requests.RequestException as ex:
            error = str(ex)
        if time.monotonic() >= deadline:
            pytest.fail(f"Connection to {eosdash_server}/eosdash/health failed: {error}")
        time.sleep(0.5)


class TestSaveEOSState:
    """Saving EOS state flushes the active database after saving dirty records."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("database_open", [True, False])
    async def test_flush_follows_database_saves(
        self, database_open: bool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from akkudoktoreos.server import eos

        calls: list[str] = []

        async def record(action: str) -> None:
            calls.append(action)

        monkeypatch.setattr(
            eos, "get_prediction", lambda: SimpleNamespace(save=lambda: record("prediction"))
        )
        monkeypatch.setattr(
            eos, "get_measurement", lambda: SimpleNamespace(save=lambda: record("measurement"))
        )
        monkeypatch.setattr(
            eos,
            "get_database",
            lambda: SimpleNamespace(
                is_open=database_open,
                flush=lambda: record("flush"),
                resume_writes=lambda: False,
            ),
        )
        monkeypatch.setattr(eos, "cache_save", lambda: calls.append("cache"))

        await eos.save_eos_state()

        flush = ["flush"] if database_open else []
        assert calls == ["measurement", *flush, "prediction", *flush, "cache"]

    @pytest.fixture
    def measurement(self, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
        """Measurements that only count their saves."""
        from akkudoktoreos.server import eos

        measurement = SimpleNamespace(save=AsyncMock())
        monkeypatch.setattr(eos, "get_measurement", lambda: measurement)
        return measurement

    @pytest.fixture
    def update_lock(self, monkeypatch: pytest.MonkeyPatch) -> asyncio.Lock:
        """The lock an update of the predictions holds while the providers download their data."""
        from akkudoktoreos.server import eos

        class Predictions(DataContainer):
            """Has no providers, and a lock of its own."""

        predictions = Predictions()
        monkeypatch.setattr(eos, "get_prediction", lambda: predictions)
        return predictions._container_lock

    @pytest.mark.asyncio
    async def test_a_stop_does_not_wait_for_a_prediction_update(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        measurement: SimpleNamespace,
        update_lock: asyncio.Lock,
    ) -> None:
        """A provider can take longer than the container has for its stop; the rest is saved."""
        from akkudoktoreos.server import eos
        from akkudoktoreos.server.rest.starteosdash import EOSDASH_STOP_TIMEOUT

        addon = yaml.safe_load((Path(__file__).parents[1] / "config.yaml").read_text("utf-8"))
        waits = eos.GRACEFUL_SHUTDOWN_SECONDS + eos.JOBS_SHUTDOWN_SECONDS
        assert waits + 2 * eos.SAVE_TIMEOUT_SECONDS + EOSDASH_STOP_TIMEOUT < addon["timeout"]

        cache_save = Mock()
        monkeypatch.setattr(eos, "cache_save", cache_save)
        monkeypatch.setattr(eos, "SAVE_TIMEOUT_SECONDS", 0.05)

        async with update_lock:
            await asyncio.wait_for(eos.save_eos_state(), timeout=1)

        measurement.save.assert_awaited_once()
        cache_save.assert_called_once()
        assert "The save of the predictions did not end within" in caplog.text

    @pytest.mark.asyncio
    async def test_the_grid_load_does_not_make_a_stop_longer(
        self, monkeypatch: pytest.MonkeyPatch, measurement: SimpleNamespace
    ) -> None:
        """Its save runs beside that of the predictions, so they share the time limit."""
        from akkudoktoreos.server import eos

        started = asyncio.Event()

        async def grid_load_save() -> None:
            started.set()

        monkeypatch.setattr(eos, "GridLoad", lambda: SimpleNamespace(save=grid_load_save))
        monkeypatch.setattr(eos, "save_predictions", started.wait)
        monkeypatch.setattr(eos, "cache_save", Mock())

        await asyncio.wait_for(eos.save_eos_state(), timeout=1)

        assert started.is_set()

    @pytest.mark.asyncio
    async def test_the_periodic_save_of_the_measurements_is_a_job_of_its_own(
        self,
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
        measurement: SimpleNamespace,
        update_lock: asyncio.Lock,
    ) -> None:
        """It ends during a prediction update: the manager starts no job again that still waits."""
        from akkudoktoreos.server import eos

        class JobsRegistered(Exception):
            """Ends the startup after the part under test."""

        jobs: list[Callable] = []

        def run(manager: RetentionManager, **kwargs: Any) -> None:
            for job in manager._jobs.values():
                if job.interval_attr == "database/autosave_interval_sec":
                    jobs.append(job.func)
            raise JobsRegistered

        monkeypatch.setattr(RetentionManager, "run", run)
        monkeypatch.setattr(eos, "load_eos_state", AsyncMock())
        monkeypatch.setattr(eos, "set_cache_folder", Mock())
        with pytest.raises(JobsRegistered):
            async with eos.lifespan(eos.app):
                pass

        async with update_lock:
            tasks = [asyncio.create_task(job()) for job in jobs]
            done, _ = await asyncio.wait(tasks, timeout=1, return_when=asyncio.FIRST_COMPLETED)
            assert len(done) == 1
            measurement.save.assert_awaited_once()
        await asyncio.gather(*tasks)


class TestShutdownTask:
    """The shutdown that the admin endpoints start in the background."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("flush_fails", "cache_fails"),
        [(False, False), (True, False), (True, True)],
    )
    async def test_it_ends_without_an_exception(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        flush_fails: bool,
        cache_fails: bool,
    ) -> None:
        """The task saves, stops EOSdash and signals the process, then simply returns.

        An exception left in the task is logged as "Task exception was never retrieved".
        """
        from akkudoktoreos.server import eos

        calls: list[str] = []

        async def record(name: str) -> None:
            calls.append(name)

        async def no_wait(seconds: float) -> None:
            calls.append(f"sleep {seconds}")

        async def flush() -> None:
            await record("flush")
            if flush_fails:
                raise lmdb.DiskError("disk unavailable")

        def save_cache() -> None:
            calls.append("cache")
            if cache_fails:
                raise OSError("disk unavailable")

        monkeypatch.setattr(
            eos, "get_prediction", lambda: SimpleNamespace(save=lambda: record("prediction"))
        )
        monkeypatch.setattr(
            eos, "get_measurement", lambda: SimpleNamespace(save=lambda: record("measurement"))
        )
        monkeypatch.setattr(
            eos,
            "get_database",
            lambda: SimpleNamespace(is_open=True, flush=flush, resume_writes=lambda: False),
        )
        monkeypatch.setattr(eos, "cache_save", save_cache)
        monkeypatch.setattr(eos, "stop_eosdash", lambda: record("stop eosdash"))
        monkeypatch.setattr(eos, "terminate_eos", lambda: calls.append("terminate"))
        monkeypatch.setattr(eos.asyncio, "sleep", no_wait)

        await eos.server_shutdown_task()

        assert calls == [
            "measurement",
            "flush",
            "prediction",
            "flush",
            "cache",
            "sleep 5",
            "stop eosdash",
            "terminate",
        ]
        assert ("Could not save EOS measurements" in caplog.text) == flush_fails
        assert ("Could not save EOS predictions" in caplog.text) == flush_fails
        assert ("Could not save EOS cache" in caplog.text) == cache_fails

    @pytest.mark.asyncio
    async def test_a_failed_save_does_not_prevent_the_rest(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Each part is saved on its own, and the process still ends."""
        from akkudoktoreos.server import eos

        calls: list[str] = []

        class Storage:
            def __init__(self, name: str) -> None:
                self.name = name

            async def save(self) -> None:
                calls.append(self.name)
                raise RuntimeError("disk full")

        async def no_wait(seconds: float) -> None:
            """Do not wait."""

        async def broken_stop() -> None:
            raise RuntimeError("EOSdash does not stop")

        monkeypatch.setattr(eos, "get_prediction", lambda: Storage("predictions"))
        monkeypatch.setattr(eos, "get_measurement", lambda: Storage("measurements"))
        monkeypatch.setattr(eos, "cache_save", lambda: calls.append("cache"))
        monkeypatch.setattr(eos, "stop_eosdash", broken_stop)
        monkeypatch.setattr(eos, "terminate_eos", lambda: calls.append("terminate"))
        monkeypatch.setattr(eos.asyncio, "sleep", no_wait)

        with pytest.raises(RuntimeError, match="EOSdash"):
            await eos.server_shutdown_task()

        assert calls == ["measurements", "predictions", "cache", "terminate"]
        assert "Could not save EOS measurements" in caplog.text

    @pytest.fixture
    def main_process(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        """EOS is the main process of a Linux container (PID 1). The signal handlers are restored."""
        from akkudoktoreos.server import eos

        # Only for EOS: psutil also reads the PID, and Windows has no process 1.
        container_os = {
            "name": "posix",
            "getpid": lambda: 1,
            # Never send a signal to the real process 1.
            "kill": lambda pid, sig: signal.raise_signal(sig),
        }
        monkeypatch.setattr(eos, "os", SimpleNamespace(**{**vars(os), **container_os}))
        handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        yield
        for sig, handler in handlers.items():
            signal.signal(sig, handler)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stop", [None, "before", "after", "endpoint"])
    async def test_a_stop_after_a_restart_request_stops(
        self,
        monkeypatch: pytest.MonkeyPatch,
        config_eos: ConfigEOS,
        main_process: None,
        stop: Optional[str],
    ) -> None:
        """The signal of the container comes before or after the one EOS sends to itself."""
        from akkudoktoreos.server import eos

        received: list[int] = []
        restarts: list[Any] = []
        signal.signal(signal.SIGTERM, lambda sig, frame: received.append(sig))
        monkeypatch.setattr(eos, "_restart_environment", None)
        monkeypatch.setattr(eos, "save_eos_state", AsyncMock())
        monkeypatch.setattr(eos, "start_server_shutdown", Mock())
        monkeypatch.setattr(eos.os, "execve", lambda *args: restarts.append(args))

        await eos.fastapi_admin_server_restart_post()
        if stop == "before":
            signal.raise_signal(signal.SIGTERM)
        elif stop == "endpoint":
            await eos.fastapi_admin_server_shutdown_post()
        eos.terminate_eos()
        if stop == "after":
            signal.raise_signal(signal.SIGTERM)
        eos.restart_in_place()

        assert len(restarts) == (stop is None)
        assert len(received) == (2 if stop in ("before", "after") else 1)

    @pytest.mark.usefixtures("main_process")
    def test_the_main_process_ends_after_the_shutdown(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Uvicorn raises the signal again at its end. Linux ignores it for PID 1 by default."""
        from akkudoktoreos.server import eos

        exits: list[int] = []
        monkeypatch.setattr(eos.os, "_exit", exits.append)

        eos.end_main_process_on_stop()
        server = uvicorn.Server(uvicorn.Config(eos.app))
        with server.capture_signals():
            signal.raise_signal(signal.SIGTERM)
            assert server.should_exit
            assert exits == []  # Uvicorn shuts down first
        assert exits == [0]

    @pytest.mark.asyncio
    async def test_the_main_process_of_a_container_restarts_in_place(
        self, monkeypatch: pytest.MonkeyPatch, config_eos: ConfigEOS, main_process: None
    ) -> None:
        """A new process would end with the container, whose main process (PID 1) is EOS."""
        from akkudoktoreos.server import eos

        calls: list[Any] = []

        async def no_save() -> None:
            """Save nothing."""

        monkeypatch.setattr(eos, "_restart_environment", None)
        monkeypatch.setattr(eos, "save_eos_state", no_save)
        monkeypatch.setattr(eos, "start_server_shutdown", lambda: calls.append("shutdown"))
        monkeypatch.setattr(eos.subprocess, "Popen", lambda *args, **kwargs: calls.append("Popen"))
        monkeypatch.setattr(eos.os, "execve", lambda *args: calls.append(args))
        monkeypatch.setattr(sys, "argv", ["eos.py", "--host", "192.0.2.1"])

        eos.restart_in_place()
        assert calls == []

        assert (await eos.fastapi_admin_server_restart_post())["pid"] == 1
        eos.restart_in_place()

        stop, (program, arguments, environment) = calls
        assert stop == "shutdown"
        assert (program, arguments) == (
            sys.executable,
            [sys.executable, "eos.py", "--host", "192.0.2.1"],
        )
        assert environment["EOS_CONFIG_DIR"] == str(config_eos.general.config_folder_path)

    @pytest.mark.parametrize(
        ("os_name", "expected"),
        [("nt", ("raise", signal.SIGINT)), ("posix", ("kill", signal.SIGTERM))],
    )
    def test_terminate_signals_the_own_process(self, monkeypatch, os_name, expected):
        """On Windows EOS raises SIGINT in itself: a CTRL_C_EVENT for its pid is not delivered."""
        from akkudoktoreos.server import eos

        sent: list[tuple[str, int]] = []
        monkeypatch.setattr(eos.os, "name", os_name)
        monkeypatch.setattr(eos.signal, "raise_signal", lambda sig: sent.append(("raise", sig)))
        monkeypatch.setattr(eos.os, "kill", lambda pid, sig: sent.append(("kill", sig)))

        eos.terminate_eos()

        assert sent == [expected]

    @pytest.mark.asyncio
    async def test_the_endpoint_keeps_the_task(self, monkeypatch):
        """The event loop holds tasks only weakly; EOS keeps the shutdown task until it ends."""
        from akkudoktoreos.server import eos

        started = asyncio.Event()
        release = asyncio.Event()

        async def shutdown() -> None:
            started.set()
            await release.wait()

        monkeypatch.setattr(eos, "server_shutdown_task", shutdown)

        await eos.fastapi_admin_server_shutdown_post()
        await started.wait()

        assert len(eos.background_shutdown_tasks) == 1
        release.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not eos.background_shutdown_tasks


class TestServerStartStop:
    @pytest.mark.asyncio
    async def test_forward_stream_truncates_very_long_line(self, monkeypatch, tmp_path):
        """Test logging from EOSdash can also handle very long lines."""

        eos_dir = tmp_path
        monkeypatch.setenv("EOS_DIR", str(eos_dir))
        monkeypatch.setenv("EOS_CONFIG_DIR", str(eos_dir))

        # Import after env vars are set
        from akkudoktoreos.server.rest import starteosdash
        from akkudoktoreos.server.rest.starteosdash import (
            EOSDASH_LOG_MAX_LINE_BYTES,
            _eosdash_log_worker,
            forward_stream,
        )

        # ---- Queue + worker of this test ----
        # A queue left behind by an earlier test of this process (test_server_start_eosdash)
        # has no worker and belongs to a closed event loop. monkeypatch restores the value.
        log_queue: asyncio.Queue = asyncio.Queue(maxsize=10)
        monkeypatch.setattr(starteosdash, "eosdash_log_queue", log_queue)
        worker_task = asyncio.create_task(_eosdash_log_worker())

        long_message = "X" * (EOSDASH_LOG_MAX_LINE_BYTES + 10_000)
        raw_line = f"INFO some.module:123 some_func - {long_message}\n"
        raw_bytes = raw_line.encode()

        reader = asyncio.StreamReader()
        reader.feed_data(raw_bytes)
        reader.feed_eof()

        # ---- Capture Loguru output ----
        records = []

        def sink(message):
            records.append(message.record)

        logger_id = logger.add(sink, level="INFO")

        try:
            await forward_stream(reader)

            # Allow log worker to flush queue
            await asyncio.sleep(0)

        finally:
            logger.remove(logger_id)

            # Clean shutdown of worker (important for pytest)
            log_queue.put_nowait(None)
            await worker_task

        # ---- Assert ----
        assert len(records) == 1, "Expected exactly one log record"

        record = records[0]
        msg = record["message"]

        assert msg.endswith("[TRUNCATED]"), "Expected truncation marker"
        assert len(msg) <= EOSDASH_LOG_MAX_LINE_BYTES + 20

    @pytest.mark.asyncio
    async def test_forward_stream_ends_at_eof(self, monkeypatch, tmp_path):
        """The last line needs no newline, and only the rest of a too long line is dropped."""
        monkeypatch.setenv("EOS_DIR", str(tmp_path))
        monkeypatch.setenv("EOS_CONFIG_DIR", str(tmp_path))

        from akkudoktoreos.server.rest import starteosdash

        class Reader(asyncio.StreamReader):
            """Fails instead of hanging if it is read again and again after its end."""

            reads = 0

            async def readuntil(self, separator=b"\n"):
                self.reads += 1
                assert self.reads < 100, "Endless loop"
                return await super().readuntil(separator)

        monkeypatch.setattr(starteosdash, "eosdash_log_queue", None)
        monkeypatch.setattr(starteosdash, "EOSDASH_LOG_MAX_LINE_BYTES", 100)
        reader = Reader(limit=64)
        long_line = b"INFO | " + b"X" * 300
        reader.feed_data(long_line + b"\nINFO | second\nINFO | last")
        reader.feed_eof()
        messages = []
        logger_id = logger.add(lambda message: messages.append(message.record["message"]))
        try:
            await starteosdash.forward_stream(reader)
        finally:
            logger.remove(logger_id)

        assert messages[0].startswith("XXX")
        assert messages[0].endswith("[TRUNCATED]")
        assert messages[1:] == ["second", "last"]

    @pytest.mark.asyncio
    async def test_forward_stream_drops_lines_when_queue_is_full(self, monkeypatch, tmp_path):
        """Lines that do not fit into the log queue are dropped with a single warning."""

        eos_dir = tmp_path
        monkeypatch.setenv("EOS_DIR", str(eos_dir))
        monkeypatch.setenv("EOS_CONFIG_DIR", str(eos_dir))

        # Import after env vars are set
        from akkudoktoreos.server.rest import starteosdash
        from akkudoktoreos.server.rest.starteosdash import forward_stream

        # A queue for one entry and no worker: the second and the third line find it full.
        log_queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        monkeypatch.setattr(starteosdash, "eosdash_log_queue", log_queue)
        monkeypatch.setattr(starteosdash, "eosdash_last_drop_warning", float("-inf"))

        reader = asyncio.StreamReader()
        reader.feed_data(
            b"INFO | some/module.py:123 | some_func | first\n"
            b"INFO | some/module.py:124 | some_func | second\n"
            b"a line without log metadata\n"
        )
        reader.feed_eof()

        records = []

        def sink(message):
            records.append(message.record)

        logger_id = logger.add(sink, level="WARNING")
        try:
            await forward_stream(reader)
        finally:
            logger.remove(logger_id)

        assert log_queue.qsize() == 1
        drop_warnings = [record for record in records if "queue full" in record["message"]]
        assert len(drop_warnings) == 1, "Expected one rate-limited warning for two dropped lines"

    @pytest.mark.eos_server
    @pytest.mark.asyncio
    async def test_server_start_eosdash(self, config_eos, monkeypatch, tmp_path):
        """Test the EOSdash server startup from EOS.

        Do not use any fixture as this will make pytest the owner of the EOSdash port.
        The test binds the fixed EOSdash port itself, hence the ``eos_server`` marker.

        Tests that:
        1. EOSdash starts via the supervisor
        2. The /eosdash/health endpoint returns OK
        3. EOSdash reports correct status and version
        4. EOSdash can be terminated cleanly
        """
        eos_dir = tmp_path
        monkeypatch.setenv("EOS_DIR", str(eos_dir))
        monkeypatch.setenv("EOS_CONFIG_DIR", str(eos_dir))

        # Import with environment vars set to prevent creation of EOS.config.json in wrong dir.
        from akkudoktoreos.server.rest import starteosdash

        # The supervisor creates the log queue in this test's event loop. monkeypatch
        # removes it again, so no later test of the process finds a queue of a closed loop.
        monkeypatch.setattr(starteosdash, "eosdash_log_queue", None)

        config_eos.server.host = get_default_host()
        config_eos.server.port = 8503
        config_eos.server.eosdash_host = config_eos.server.host
        config_eos.server.eosdash_port = 8504
        timeout = 120

        eosdash_server = f"http://{config_eos.server.eosdash_host}:{config_eos.server.eosdash_port}"

        # Port may be blocked
        assert wait_for_port_free(
            config_eos.server.eosdash_port, timeout=120, waiting_app_name="EOSdash"
        )

        owned_processes: list[psutil.Process] = []
        try:
            await starteosdash.supervise_eosdash()
            process = starteosdash.eosdash_proc
            assert process is not None, "EOSdash supervisor did not start a process"
            owned_processes.append(psutil.Process(process.pid))

            startup = False
            error = ""
            for _ in range(int(timeout / 3)):
                try:
                    resp = requests.get(f"{eosdash_server}/eosdash/health", timeout=2)
                    if resp.status_code == HTTPStatus.OK:
                        startup = True
                        break
                    error = f"{resp.status_code}, {str(resp.content)}"
                except requests.RequestException as ex:
                    error = str(ex)
                await asyncio.sleep(3)

            assert startup, f"Connection to {eosdash_server}/eosdash/health failed: {error}"
            health = resp.json()
            assert health.get("status") == "alive"
            assert health.get("version") == __version__
            assert is_owned_pid(owned_processes[0], health.get("pid"))

            # Terminate the process started by this test, then reap it via asyncio.
            process.terminate()
            await asyncio.wait_for(process.wait(), timeout=timeout)
            try:
                resp = requests.get(f"{eosdash_server}/eosdash/health", timeout=2)
            except requests.RequestException:
                pass
            else:
                assert resp.status_code != HTTPStatus.OK
        finally:
            cleanup_eos_eosdash(
                host=config_eos.server.host,
                port=config_eos.server.port,
                eosdash_host=config_eos.server.eosdash_host,
                eosdash_port=config_eos.server.eosdash_port,
                server_timeout=timeout,
                owned_processes=owned_processes,
                config_dir=str(config_eos.general.config_folder_path),
            )
            if starteosdash.eosdash_proc is not None:
                await asyncio.wait_for(starteosdash.eosdash_proc.wait(), timeout=timeout)

    @pytest.mark.skipif(os.name == "nt", reason="Needs POSIX signals")
    @pytest.mark.asyncio
    async def test_stop_eosdash_terminates_the_process(self, monkeypatch, tmp_path):
        """EOSdash ends when EOS asks it to."""
        monkeypatch.setenv("EOS_DIR", str(tmp_path))
        monkeypatch.setenv("EOS_CONFIG_DIR", str(tmp_path))

        from akkudoktoreos.server.rest import starteosdash

        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            monkeypatch.setattr(starteosdash, "eosdash_proc", process)

            await starteosdash.stop_eosdash()

            assert process.returncode == -signal.SIGTERM
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()

    @pytest.mark.skipif(os.name == "nt", reason="Needs POSIX signals")
    @pytest.mark.asyncio
    async def test_stop_eosdash_kills_after_the_timeout(self, monkeypatch, tmp_path):
        """EOSdash that ignores the request is killed when EOS waited long enough."""
        monkeypatch.setenv("EOS_DIR", str(tmp_path))
        monkeypatch.setenv("EOS_CONFIG_DIR", str(tmp_path))

        from akkudoktoreos.server.rest import starteosdash

        # The child prints when its handler ignores SIGTERM.
        ignore_sigterm = (
            "import signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "print('ready', flush=True)\n"
            "time.sleep(60)\n"
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            ignore_sigterm,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout = process.stdout
            assert stdout is not None
            assert await stdout.readline() == b"ready\n"
            monkeypatch.setattr(starteosdash, "eosdash_proc", process)
            monkeypatch.setattr(starteosdash, "EOSDASH_STOP_TIMEOUT", 0.5)

            await starteosdash.stop_eosdash()

            assert process.returncode == -signal.SIGKILL
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()

    @pytest.mark.skipif(os.name == "nt", reason="The stop of EOSdash is verified on POSIX only")
    @pytest.mark.parametrize("stop", ["shutdown endpoint", "SIGTERM"])
    def test_server_shutdown_stops_eosdash(self, server_setup_for_function, stop):
        """The EOSdash that EOS started ends with EOS, and its port is closed."""
        server = server_setup_for_function["server"]
        eosdash_server = server_setup_for_function["eosdash_server"]
        timeout = server_setup_for_function["timeout"]

        eosdash = psutil.Process(wait_for_eosdash(eosdash_server, timeout))

        if stop == "SIGTERM":
            result = requests.get(f"{server}/v1/health", timeout=2)
            assert result.status_code == HTTPStatus.OK
            psutil.Process(result.json()["pid"]).send_signal(signal.SIGTERM)
        else:
            result = requests.post(f"{server}/v1/admin/server/shutdown", timeout=2)
            assert result.status_code == HTTPStatus.OK

        _, alive = psutil.wait_procs([eosdash], timeout=timeout)
        assert not alive, "EOSdash outlived the EOS that started it"
        with pytest.raises(requests.RequestException):
            requests.get(f"{eosdash_server}/eosdash/health", timeout=2)

    @pytest.mark.skipif(os.name == "nt", reason="Server restart not supported on Windows")
    def test_server_restart_stops_the_old_eosdash(self, server_setup_for_function):
        """After a restart the EOSdash of the new EOS serves the dashboard."""
        server = server_setup_for_function["server"]
        eosdash_server = server_setup_for_function["eosdash_server"]
        timeout = server_setup_for_function["timeout"]

        old_eosdash = psutil.Process(wait_for_eosdash(eosdash_server, timeout))

        result = requests.post(f"{server}/v1/admin/server/restart", timeout=2)
        assert result.status_code == HTTPStatus.OK
        new_pid = result.json()["pid"]

        _, alive = psutil.wait_procs([old_eosdash], timeout=timeout)
        assert not alive, "The EOSdash from before the restart is still alive"

        eosdash_pid = wait_for_eosdash(eosdash_server, timeout)
        assert eosdash_pid != old_eosdash.pid
        assert psutil.Process(eosdash_pid).ppid() == new_pid

    @pytest.mark.skipif(os.name == "nt", reason="Server restart not supported on Windows")
    def test_server_restart(self, server_setup_for_function, is_system_test, is_in_test_dir):
        """Test server restart."""
        server = server_setup_for_function["server"]
        eos_dir = server_setup_for_function["eos_dir"]
        timeout = server_setup_for_function["timeout"]

        result = requests.get(f"{server}/v1/config")
        assert result.status_code == HTTPStatus.OK

        # Get testing config
        config_json = result.json()
        config_folder_path = Path(config_json["general"]["config_folder_path"])
        config_file_path = Path(config_json["general"]["config_file_path"])
        data_folder_path = Path(config_json["general"]["data_folder_path"])
        data_ouput_path = Path(config_json["general"]["data_output_path"])
        cache_file_path = data_folder_path.joinpath(config_json["cache"]["subpath"]).joinpath(
            "cachefilestore.json"
        )
        # Assure we are working in test environment
        assert is_in_test_dir(config_folder_path, eos_dir)
        assert is_in_test_dir(config_file_path, eos_dir)
        assert is_in_test_dir(data_folder_path, eos_dir)
        assert is_in_test_dir(data_ouput_path, eos_dir)

        if is_system_test:
            # Prepare cache entry and get cached data
            result = requests.put(f"{server}/v1/config/weather/provider", json="BrightSky")
            assert result.status_code == HTTPStatus.OK

            result = requests.post(f"{server}/v1/prediction/update/BrightSky")
            assert result.status_code == HTTPStatus.OK

            result = requests.get(f"{server}/v1/prediction/series?key=weather_temp_air")
            assert result.status_code == HTTPStatus.OK
            data = result.json()
            assert data["data"] != {}

            result = requests.put(f"{server}/v1/config/file")
            assert result.status_code == HTTPStatus.OK

        # Save cache
        result = requests.post(f"{server}/v1/admin/cache/save")
        assert result.status_code == HTTPStatus.OK
        cache = result.json()

        assert cache_file_path.exists()

        result = requests.get(f"{server}/v1/admin/cache")
        assert result.status_code == HTTPStatus.OK
        cache = result.json()

        result = requests.get(f"{server}/v1/health")
        assert result.status_code == HTTPStatus.OK
        pid = result.json()["pid"]

        result = requests.post(f"{server}/v1/admin/server/restart")
        assert result.status_code == HTTPStatus.OK
        assert "Restarting EOS.." in result.json()["message"]
        new_pid = result.json()["pid"]

        # Wait for server to shut down
        for retries in range(10):
            try:
                result = requests.get(f"{server}/v1/health", timeout=2)
                if result.status_code == HTTPStatus.OK:
                    pid = result.json()["pid"]
                    if pid == new_pid:
                        # Already started
                        break
                else:
                    break
            except Exception as ex:
                break
            time.sleep(3)

        # Assure EOS is up again
        startup = False
        error = ""
        for retries in range(int(timeout / 5)):
            try:
                result = requests.get(f"{server}/v1/health", timeout=2)
                if result.status_code == HTTPStatus.OK:
                    startup = True
                    break
                error = f"{result.status_code}, {str(result.content)}"
            except Exception as ex:
                error = str(ex)
            time.sleep(5)

        assert startup, f"Connection to {server}/v1/health failed: {error}"
        assert result.json()["status"] == "alive"
        pid = result.json()["pid"]
        assert pid == new_pid
        # No run happened since the start of the new EOS.
        assert result.json()["energy-management"]["last_run_datetime"] is None

        result = requests.get(f"{server}/v1/admin/cache")
        assert result.status_code == HTTPStatus.OK
        new_cache = result.json()

        assert cache.items() <= new_cache.items()

        if is_system_test:
            result = requests.get(f"{server}/v1/config")
            assert result.status_code == HTTPStatus.OK
            assert result.json()["weather"]["provider"] == "BrightSky"

            # Wait for initialisation task to have finished
            time.sleep(5)

            result = requests.get(f"{server}/v1/prediction/series?key=weather_temp_air")
            assert result.status_code == HTTPStatus.OK
            assert result.json() == data

        # Shutdown the newly created server
        result = requests.post(f"{server}/v1/admin/server/shutdown")
        assert result.status_code == HTTPStatus.OK
        assert "Stopping EOS.." in result.json()["message"]
        new_pid = result.json()["pid"]


class TestServerWithEnv:
    eos_env = {
        "EOS_SERVER__EOSDASH_PORT": "8555",
    }

    def test_server_setup_for_class(self, server_setup_for_class):
        """Ensure server is started with environment passed to configuration."""
        server = server_setup_for_class["server"]

        assert server_setup_for_class["eosdash_port"] == int(
            self.eos_env["EOS_SERVER__EOSDASH_PORT"]
        )

        result = requests.get(f"{server}/v1/config")
        assert result.status_code == HTTPStatus.OK

        # Get testing config
        config_json = result.json()

        # Assure config got configuration from environment
        assert config_json["server"]["eosdash_port"] == int(
            self.eos_env["EOS_SERVER__EOSDASH_PORT"]
        )


class TestServerReload:
    """EOS with uvicorn's auto-reload (``server.reload``, used by ``make run-dev``)."""

    STARTUP_TIMEOUT_S = 90

    @staticmethod
    def free_port() -> int:
        """Return a free TCP port on the default host that EOS accepts (1024..49151).

        Starts above the ports of the other server tests (8503, 8504, 8555).
        """
        for port in range(8513, 8600):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                try:
                    sock.bind((get_default_host(), port))
                except OSError:
                    continue
                return port
        pytest.fail("No free port for the EOS reload test in 8513..8599")

    @staticmethod
    def stop_process_tree(process: subprocess.Popen) -> None:
        """Stop a process and all of its descendants (reloader, worker)."""
        try:
            parent = psutil.Process(process.pid)
            processes = [*parent.children(recursive=True), parent]
        except psutil.NoSuchProcess:
            return
        for proc in processes:
            try:
                proc.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(processes, timeout=15)
        for proc in alive:
            try:
                proc.kill()
            except psutil.NoSuchProcess:
                pass
        process.wait(timeout=15)

    def test_server_starts_with_reload(self, tmp_path: Path) -> None:
        """The reload worker initializes the singletons that run_eos() set up in the parent.

        The worker process imports the app afresh. Without initialization in the
        app's lifespan, the startup fails with 'access before init'.
        """
        eos_dir = tmp_path / "eos"
        eos_dir.mkdir()
        # An empty config file, so EOS does not fall back to the user's config file.
        (eos_dir / "EOS.config.json").write_text("{}", encoding="utf-8")
        host = get_default_host()
        port = self.free_port()
        env = os.environ.copy()
        env.update(
            {
                "EOS_DIR": str(eos_dir),
                "EOS_CONFIG_DIR": str(eos_dir),
                "PYTHONIOENCODING": "utf-8",
            }
        )
        log_path = tmp_path / "eos.log"
        with log_path.open("w", encoding="utf-8") as log_file:
            # cwd: the reloader watches the working directory, not the repository.
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "akkudoktoreos.server.eos",
                    "--host",
                    host,
                    "--port",
                    str(port),
                    "--reload",
                    "true",
                    "--startup_eosdash",
                    "false",
                ],
                cwd=tmp_path,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
            try:
                health: dict = {}
                deadline = time.monotonic() + self.STARTUP_TIMEOUT_S
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        response = requests.get(f"http://{host}:{port}/v1/health", timeout=2)
                        if response.status_code == HTTPStatus.OK:
                            health = response.json()
                            break
                    except requests.RequestException:
                        pass
                    time.sleep(1)
                worker_pids = {
                    child.pid for child in psutil.Process(process.pid).children(recursive=True)
                } if process.poll() is None else set()
            finally:
                self.stop_process_tree(process)

        log = log_path.read_text(encoding="utf-8", errors="replace")
        assert health.get("status") == "alive", f"EOS with --reload did not start:\n{log}"
        assert "before init" not in log, log
        # The app runs in the reload worker, a child of the started process.
        assert health.get("pid") in worker_pids


class TestEosdashRedirect:
    """Redirects to EOSdash must target an address the client can reach.

    See https://github.com/Akkudoktor-EOS/EOS/issues/1320: the redirect was built from
    the EOSdash bind address, so remote clients were sent to their own localhost.
    """

    @pytest.fixture
    def client(self, config_eos):
        from fastapi.testclient import TestClient

        from akkudoktoreos.server.eos import app

        config_eos.server.eosdash_host = "127.0.0.1"
        config_eos.server.eosdash_port = 8504
        return TestClient(app, follow_redirects=False)

    @pytest.mark.parametrize("host", ["localhost:8503", "127.0.0.1:8503"])
    def test_root_redirect_uses_request_host(self, client, host):
        """The root redirect points to the host the client used, not to the bind address."""
        response = client.get("/", headers={"Host": host})
        assert response.status_code == HTTPStatus.SEE_OTHER
        assert response.headers["location"] == f"http://{host.split(':')[0]}:8504/"

    def test_root_redirect_uses_host_ip_of_the_eos_machine(self, client):
        """Access by the IP address of the EOS machine redirects to that address."""
        host_ip = get_host_ip()
        response = client.get("/", headers={"Host": f"{host_ip}:8503"})
        assert response.status_code == HTTPStatus.SEE_OTHER
        assert response.headers["location"] == f"http://{host_ip}:8504/"

    def test_root_redirect_ignores_untrusted_forwarded_headers(self, client):
        """Raw forwarding headers cannot override the public dashboard address."""
        response = client.get(
            "/",
            headers={
                "Host": "localhost",
                "X-Forwarded-Host": "eos.example.com",
                "X-Forwarded-Proto": "https",
            },
        )
        assert response.status_code == HTTPStatus.SEE_OTHER
        assert response.headers["location"] == "http://localhost:8504/"

    def test_root_redirect_keeps_local_host(self, client):
        """Local access still redirects to the local EOSdash."""
        response = client.get("/", headers={"Host": "127.0.0.1:8503"})
        assert response.status_code == HTTPStatus.SEE_OTHER
        assert response.headers["location"] == "http://127.0.0.1:8504/"

    def test_untrusted_request_host_is_not_reflected(self, client):
        """An unknown Host header must not become the redirect target."""
        response = client.get("/", headers={"Host": "attacker.example"})
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert "attacker.example:8504" not in response.text
        assert "eosdash_public_url" in response.text

    def test_untrusted_request_host_on_unknown_path(self, client):
        """The 404 page offers no link for an unknown Host header."""
        response = client.get("/no-such-page", headers={"Host": "attacker.example"})
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert "attacker.example:8504" not in response.text

    def test_eosdash_path_redirect_keeps_path(self, client):
        """The path is preserved when redirecting to EOSdash."""
        response = client.get("/eosdash/health", headers={"Host": "localhost:8503"})
        assert response.status_code == HTTPStatus.SEE_OTHER
        assert response.headers["location"] == "http://localhost:8504/eosdash/health"

    def test_encoded_path_stays_in_dashboard_path(self, client, config_eos) -> None:
        """Escaped filename characters stay in the path under the public base URL."""
        config_eos.server.eosdash_public_url = "https://energy.example.com/dashboard"
        path = "/eosdash/export%3Fweekly%23summary"

        response = client.get(path, headers={"Host": "localhost:8503"})

        assert response.status_code == HTTPStatus.SEE_OTHER
        assert response.headers["location"] == f"https://energy.example.com/dashboard{path}"

    @pytest.mark.parametrize(
        ("path", "expected"),
        [("eosdash/assets/../health", "eosdash/health"), ("eosdash/assets/..", "eosdash/")],
    )
    def test_sanitizer_normalizes_path_segments(self, path: str, expected: str) -> None:
        """Dot segments resolve before the path is appended to the dashboard base."""
        from akkudoktoreos.server.eos import _sanitize_redirect_path

        assert _sanitize_redirect_path(path) == expected

    @pytest.mark.parametrize(
        "path",
        [
            "/eosdash:payload",
            "/eosdash+custom:payload",
            "/eosdash:%09payload",
            "/eosdash:%0Apayload",
        ],
    )
    def test_scheme_bearing_path_is_rejected(self, client, path):
        """User paths must not replace the configured dashboard URL with a scheme."""
        response = client.get(path, headers={"Host": "localhost:8503"})
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert "location" not in response.headers

    @pytest.mark.parametrize(
        "path",
        ["eosdash:payload", "./eosdash:payload", "eosdash:\tpayload", "eosdash:\npayload"],
    )
    def test_sanitizer_rejects_schemes_after_normalization(self, path):
        """Normalization must not turn an accepted path into a scheme-bearing URL."""
        from akkudoktoreos.server.eos import _sanitize_redirect_path

        assert _sanitize_redirect_path(path) is None

    def test_unknown_path_error_page_links_to_request_host(self, client):
        """The 404 page links to EOSdash on the host the client used."""
        response = client.get("/no-such-page", headers={"Host": "localhost:8503"})
        assert response.status_code == HTTPStatus.NOT_FOUND
        # The link must be real HTML, the error page escapes the message it is given.
        assert "&lt;a href" not in response.text
        # Compare the whole link target, a substring check would also accept a foreign host.
        hrefs = [href for href in re.findall(r'href="([^"]*)"', response.text) if href != "/docs"]
        assert hrefs == ["http://localhost:8504/"]

    def test_error_page_escapes_request_url(self, client):
        """A crafted URL is shown as text, never as markup."""
        response = client.get(
            "/%3Cscript%3Ealert(1)%3C/script%3E", headers={"Host": "localhost:8503"}
        )
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert "<script>alert(1)</script>" not in response.text

    @pytest.mark.parametrize("host", ["[::1]", "[::1]:8503"])
    def test_direct_ipv6_preserves_address(self, client, host):
        """An IPv6 address keeps its brackets in the redirect."""
        response = client.get("/", headers={"Host": host})
        assert response.headers["location"] == "http://[::1]:8504/"

    def test_untrusted_ipv6_host_is_not_reflected(self, client):
        """An IPv6 address that the configuration does not know is not reflected."""
        response = client.get("/", headers={"Host": "[2001:db8::1234]:8503"})
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert "2001:db8::1234" not in response.headers.get("location", "")

    @pytest.mark.parametrize(
        "public_url",
        [
            "https://energy.example.com",
            "https://energy.example.com:443",
            "https://energy.example.com:9443/dashboard",
            "https://[2001:db8::1234]/dashboard",
        ],
    )
    def test_public_url_preserves_proxy_port_and_prefix(self, client, config_eos, public_url):
        config_eos.server.eosdash_public_url = public_url + "/"
        headers = {"Host": "internal:8503", "X-Forwarded-Host": "wrong.example"}
        response = client.get("/", headers=headers)
        assert response.headers["location"] == public_url + "/"
        response = client.get("/eosdash/health", headers=headers)
        assert response.headers["location"] == public_url + "/eosdash/health"
        response = client.get("/missing", headers=headers)
        hrefs = [href for href in re.findall(r'href="([^"]*)"', response.text) if href != "/docs"]
        assert hrefs == [public_url + "/"]

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "/dashboard",
            "//example.com",
            "ftp://example.com",
            "https://user:password@example.com",
            "https://example.com?token=a",
            "https://example.com#fragment",
            "https://example.com:99999",
            "https://example.com:0",
            "https://example.com\\evil",
            "https://example.com/\nheader",
            "https://example.com/a b",
        ],
    )
    def test_invalid_public_url_rejected(self, config_eos, value):
        with pytest.raises(ValueError):
            config_eos.server.eosdash_public_url = value

    @pytest.mark.parametrize(
        ("header", "prefix"),
        [(None, ""), ("/eos/", "/eos"), ("/v1", "/v1"), ("//evil.example", "")],
    )
    def test_api_docs_use_path_prefix_of_proxy(self, client, header, prefix):
        """The API documentation, its server and the links to it keep a valid path prefix."""
        headers = {"Host": "localhost:8503"}
        if header:
            headers["X-Forwarded-Prefix"] = header
        assert f"url: '{prefix}/openapi.json'" in client.get("/docs", headers=headers).text
        servers = client.get("/openapi.json", headers=headers).json().get("servers")
        assert servers == ([{"url": prefix}] if prefix else None)
        response = client.get("/site-map", headers=headers)
        assert response.headers["location"] == f"{prefix}/docs"
        assert client.get("/v1/health", headers=headers).status_code == HTTPStatus.OK
        missing = client.get("/missing", headers=headers).text
        assert f'href="{prefix}/docs"' in missing
        assert f"http://localhost:8503{prefix}/missing" in missing

    def test_invalid_eos_public_url_rejected(self, config_eos):
        """Both public URLs share the validation, the error names the setting."""
        with pytest.raises(ValueError, match="eos_public_url must be"):
            config_eos.server.eos_public_url = "eos.example.com"
