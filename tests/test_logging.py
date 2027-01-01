"""Test Module for logging Module."""
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from loguru import logger

from akkudoktoreos.core.logging import (
    InterceptHandler,
    QuietAccessFilter,
    _iter_lines_reverse,
    effective_console_level,
    logging_track_config,
    logging_until_configured,
    read_file_log,
    uvicorn_log_config,
)
from akkudoktoreos.server import eos
from akkudoktoreos.server.rest.cli import cli_parse_args
from akkudoktoreos.server.server import ServerCommonSettings
from akkudoktoreos.utils.datetimeutil import to_datetime

# -----------------------------
# logsettings
# -----------------------------

class TestLoggingCommonSettings:
    def teardown_method(self):
        """Reset Loguru after each test to avoid handler contamination."""
        logger.remove()

    def test_valid_console_level_sets_logging(self, config_eos, caplog):
        config_eos.track_nested_value("/logging", logging_track_config)
        config_eos.set_nested_value("/logging/console_level", "INFO")
        assert config_eos.get_nested_value("/logging/console_level") == "INFO"
        assert config_eos.logging.console_level == "INFO"
        assert any("console: INFO" in message for message in caplog.messages)

    def test_valid_console_level_calls_tracking_callback(self, config_eos):
        with patch("akkudoktoreos.core.logging.logging_track_config") as mock_setup:
            config_eos.track_nested_value("/logging", mock_setup)
            config_eos.set_nested_value("/logging/console_level", "INFO")
            assert config_eos.get_nested_value("/logging/console_level") == "INFO"
            assert config_eos.logging.console_level == "INFO"
            mock_setup.assert_called_once()


class TestCredentialsInLogs:
    """The log handlers must not add request URLs or variable values."""

    def teardown_method(self):
        logger.remove()

    def test_urllib3_debug_messages_are_dropped(self):
        messages: list[str] = []
        logger.add(lambda message: messages.append(str(message)), level=0)
        for name, level in (("urllib3.connectionpool", logging.DEBUG), ("other", logging.DEBUG)):
            record = logging.LogRecord(name, level, "", 0, f"GET /key-12345 {name}", None, None)
            InterceptHandler().emit(record)

        assert len(messages) == 1
        assert "other" in messages[0]

    def test_handlers_show_no_variable_values(self, config_eos):
        with patch("akkudoktoreos.core.logging.logger.add", return_value=0) as add:
            config_eos.logging.file_level = "INFO"
            logging_track_config(config_eos, "logging", None, None)

        assert add.call_args_list
        assert all(call.kwargs["diagnose"] is False for call in add.call_args_list)

    def test_no_variable_values_while_the_configuration_loads(self, capsys):
        """A failed migration must not show the token next to its traceback."""
        logging_until_configured()
        token = "key-" + str(12345)
        try:
            raise ValueError(len(token) * "x")
        except ValueError:
            logger.exception("Migration failed")
        output = capsys.readouterr().err
        assert "Migration failed" in output
        assert "key-12345" not in output


class TestLoggingLevels:
    @pytest.fixture(autouse=True)
    def handlers(self):
        yield
        logger.remove()

    def test_environment_level_is_not_saved(self, config_eos, monkeypatch):
        """A level that only comes from the environment stays out of the configuration."""
        monkeypatch.setenv("EOS_LOGGING__LEVEL", "DEBUG")
        logging_track_config(config_eos, "logging", None, None)

        assert effective_console_level(config_eos) == "DEBUG"
        assert config_eos.logging.console_level is None
        assert config_eos.logging.file_level is None

    @pytest.mark.parametrize(
        "value, console, file",
        [
            ("debug", "DEBUG", "DEBUG"),
            ("Warning", "WARNING", "WARNING"),
            ("none", "INFO", None),
            ("NONE", "INFO", None),
            ("", "INFO", None),
        ],
    )
    def test_environment_level_is_spelled_like_a_setting(
        self, config_eos, monkeypatch, value, console, file
    ):
        """Upper and lower case are the same, and ``none`` is no level."""
        monkeypatch.setenv("EOS_LOGGING__LEVEL", value)
        with patch("akkudoktoreos.core.logging.logger.add", return_value=0) as add:
            logging_track_config(config_eos, "logging", None, None)

        levels = [call.kwargs["level"] for call in add.call_args_list]
        assert levels == [console] + ([file] if file else [])

    def test_log_file_that_can_not_be_opened(self, config_eos):
        """The change stays in use as a whole, and later changes do not take it back."""
        log_file = config_eos.logging.file_path
        log_file.mkdir(parents=True)  # a folder can not be opened as file
        logging_track_config(config_eos, "logging", None, None)
        config_eos.track_nested_value("/logging", logging_track_config)
        messages: list[str] = []
        logger.add(lambda message: messages.append(str(message)), level="ERROR")

        http = TestClient(eos.app)
        response = http.put("/v1/config", json={"logging": {"file_level": "DEBUG"}})
        assert response.status_code == 200
        assert any("logging' did not take full effect" in message for message in messages)
        assert config_eos.logging.file_level == "DEBUG"

        assert http.put("/v1/config", json={"prediction": {"hours": 72}}).status_code == 200
        assert config_eos.logging.file_level == "DEBUG"

    def test_every_way_to_set_the_level_takes_effect(self, config_eos):
        """A merge and a reset report the change like a single value."""
        levels = []
        config_eos.track_nested_value(
            "/logging", lambda config, *_: levels.append(config.logging.console_level)
        )

        config_eos.merge_settings_from_dict({"logging": {"console_level": "ERROR"}})
        config_eos.merge_settings_from_dict({"prediction": {"hours": 72}})
        config_eos.reset_settings()

        assert levels == ["ERROR", None]


class TestCommandLine:
    @pytest.mark.parametrize("option", ["--log_level", "--log-level"])
    def test_log_level(self, option):
        assert cli_parse_args([option, "DEBUG"])[0].log_level == "DEBUG"

    def test_reload_is_taken_from_the_configuration(self, config_eos, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["eos"])
        monkeypatch.setenv("EOS_SERVER__RELOAD", "true")
        config_eos.reset_settings()
        assert config_eos.server.reload is True


class TestQuietAccessLog:
    """Polling requests are hidden from the uvicorn access log, except when debugging."""

    def teardown_method(self):
        logger.remove()

    @staticmethod
    def _access_record(request_path: str) -> logging.LogRecord:
        return logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            "",
            0,
            '%s - "%s %s HTTP/%s" %d',
            ("127.0.0.1:1", "GET", request_path, "1.1", 200),
            None,
        )

    @classmethod
    def _passes(cls, log_level: str, request_path: str) -> bool:
        config = uvicorn_log_config(log_level)
        has_filter = bool(config["handlers"]["access"].get("filters"))
        record = cls._access_record(request_path)
        return QuietAccessFilter().filter(record) if has_filter else True

    @pytest.mark.parametrize("path", ["/v1/health", "/eosdash/footer"])
    def test_polling_requests_are_dropped(self, path):
        assert self._passes("info", path) is False

    def test_other_requests_are_kept(self):
        assert self._passes("info", "/v1/config") is True

    @pytest.mark.parametrize("level", ["debug", "trace", "DEBUG"])
    def test_polling_requests_are_kept_when_debugging(self, level):
        assert self._passes(level, "/v1/health") is True

    @pytest.mark.parametrize(
        "path, level",
        [("/v1/health", "DEBUG"), ("/eosdash/footer", "DEBUG"), ("/v1/config", "INFO")],
    )
    def test_intercept_handler_logs_polling_requests_at_debug(self, path, level):
        # After a runtime logging config change, InterceptHandler gets the access log
        levels: list[str] = []
        logger.add(lambda message: levels.append(message.record["level"].name), level=0)

        InterceptHandler().emit(self._access_record(path))

        assert levels == [level]


# -----------------------------
# read_file_log
# -----------------------------

LOG_START = to_datetime("2026-11-27T10:00:00+00:00")


@pytest.fixture
def serialized_log(tmp_path):
    """Write records through a sink configured like the EOS file sink (``serialize=True``).

    Record ``i`` is logged at ``LOG_START + i minutes``: ``info 0`` .. ``info 299``, a warning
    ``snow: coverage <i>%`` after ``info 50``, ``info 150`` and ``info 250``, then ``last line``.
    """
    path = tmp_path / "eos.log"
    sink_id = logger.add(path, serialize=True, level="DEBUG", format="{message}")
    minute = 0

    def log_at(level: str, message: str) -> None:
        nonlocal minute
        at = LOG_START.add(minutes=minute)

        def set_time(record):
            record["time"] = at

        logger.patch(set_time).log(level, message)
        minute += 1

    for i in range(300):
        log_at("INFO", f"info {i}")
        if i % 100 == 50:
            log_at("WARNING", f"snow: coverage {i}%")
    log_at("ERROR", "last line")
    logger.remove(sink_id)
    return path


def _messages(logs: list[dict]) -> list[str]:
    return [log["record"]["message"] for log in logs]


class TestReadFileLog:
    def test_level_filter(self, serialized_log):
        logs = read_file_log(serialized_log, limit=10, level="warning")
        assert _messages(logs) == [
            "snow: coverage 50%",
            "snow: coverage 150%",
            "snow: coverage 250%",
        ]

    def test_contains_filter_ignores_case(self, serialized_log):
        assert len(read_file_log(serialized_log, limit=10, contains="COVERAGE")) == 3

    def test_time_filter(self, serialized_log):
        # Minute 2 is "info 2", minute 4 is "info 4".
        logs = read_file_log(
            serialized_log,
            from_time="2026-11-27T10:02:00+00:00",
            to_time="2026-11-27T11:04:00+01:00",
        )
        assert _messages(logs) == ["info 2", "info 3", "info 4"]

    @pytest.mark.parametrize(
        ("timezone", "wall_clock"),
        [
            (None, "2026-11-27T10:02"),  # UTC
            ("Europe/Berlin", "2026-11-27T11:02"),
            ("America/New_York", "2026-11-27T05:02"),
            ("Asia/Kathmandu", "2026-11-27T15:47"),
        ],
    )
    def test_time_without_offset_is_in_given_timezone(self, serialized_log, timezone, wall_clock):
        # All parameters name 10:02 UTC, the time of "info 2".
        logs = read_file_log(
            serialized_log,
            from_time=f"{wall_clock}:00",
            to_time=f"{wall_clock}:30",
            timezone=timezone,
        )
        assert _messages(logs) == ["info 2"]

    def test_invalid_time_raises_value_error(self, serialized_log):
        with pytest.raises(ValueError, match="date/time"):
            read_file_log(serialized_log, from_time="not a time")

    def test_tail_returns_newest_in_file_order(self, serialized_log):
        logs = read_file_log(serialized_log, limit=3, tail=True)
        assert _messages(logs) == ["info 298", "info 299", "last line"]

    def test_tail_with_filter_finds_entry_far_back(self, serialized_log):
        # The newest warning is ~50 lines back, beyond any window of `limit * 5` lines.
        logs = read_file_log(serialized_log, limit=1, tail=True, level="WARNING")
        assert _messages(logs) == ["snow: coverage 250%"]

    def test_without_tail_returns_oldest_matches(self, serialized_log):
        logs = read_file_log(serialized_log, limit=2, contains="coverage")
        assert _messages(logs) == ["snow: coverage 50%", "snow: coverage 150%"]

    def test_skips_incomplete_last_line(self, serialized_log):
        with serialized_log.open("a", encoding="utf-8") as f:
            f.write('{"text": "partial", "record": {"mess')
        logs = read_file_log(serialized_log, limit=1, tail=True)
        assert _messages(logs) == ["last line"]

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            read_file_log(tmp_path / "missing.log")


class TestIterLinesReverse:
    @pytest.mark.parametrize("block_size", [1, 7, 64, 65536])
    def test_block_boundaries(self, tmp_path, block_size):
        path = tmp_path / "x.log"
        path.write_bytes("a\nbä\n\nccc\r\nd".encode("utf-8"))
        with path.open("rb") as f:
            got = [line.decode("utf-8").strip() for line in _iter_lines_reverse(f, block_size)]
        assert got == ["d", "ccc", "bä", "a"]


class TestLoggingGetLogEndpoint:
    @pytest.fixture
    def client(self, config_eos, monkeypatch, serialized_log):
        config = SimpleNamespace(
            logging=SimpleNamespace(file_path=serialized_log),
            general=SimpleNamespace(timezone="Europe/Berlin"),
            server=ServerCommonSettings(),
        )
        monkeypatch.setattr(eos, "get_config", lambda: config)
        return TestClient(eos.app)

    def test_tail_with_level(self, client):
        response = client.get(
            "/v1/logging/log", params={"tail": True, "limit": 1, "level": "WARNING"}
        )
        assert response.status_code == 200
        assert _messages(response.json()) == ["snow: coverage 250%"]

    def test_time_without_offset_uses_location_timezone(self, client):
        response = client.get(
            "/v1/logging/log",
            params={"from_time": "2026-11-27T11:02:00", "to_time": "2026-11-27T11:02:30"},
        )
        assert response.status_code == 200
        assert _messages(response.json()) == ["info 2"]

    def test_removed_regex_parameter_is_ignored(self, client):
        # `regex` was removed; clients that still send it get the unfiltered entries.
        response = client.get("/v1/logging/log", params={"regex": "(", "limit": 1})
        assert response.status_code == 200
        assert len(response.json()) == 1
