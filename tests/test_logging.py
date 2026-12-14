"""Test Module for logging Module."""
import logging
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from loguru import logger

from akkudoktoreos.core.logging import (
    InterceptHandler,
    logging_track_config,
    read_file_log,
)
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


class TestReadFileLog:
    """Reads what Loguru writes with ``serialize=True``, the format of the EOS log file."""

    @pytest.fixture
    def log_path(self, tmp_path: Path) -> Path:
        """Log file with ten entries, every third of them an error."""
        path = tmp_path / "eos.log"
        handler = logger.add(path, serialize=True, level="DEBUG", format="{message}")
        for i in range(10):
            logger.log("ERROR" if i % 3 == 0 else "INFO", "Übersicht {}", i)
        logger.remove(handler)
        return path

    @staticmethod
    def numbers(logs: list[dict]) -> list[int]:
        return [int(log["record"]["message"].rsplit(" ", 1)[1]) for log in logs]

    @pytest.mark.parametrize(
        "filters, expected",
        [
            ({"limit": 2}, [0, 1]),
            ({"limit": 2, "tail": True}, [8, 9]),
            ({"contains": "übersicht", "limit": 3, "tail": True}, [7, 8, 9]),
            ({"level": "error"}, [0, 3, 6, 9]),
            ({"level": "ERROR", "limit": 2, "tail": True}, [6, 9]),
            # Far from the end of the file compared to the limit
            ({"regex": r" [01]$", "limit": 1, "tail": True}, [1]),
            ({"contains": "missing", "tail": True}, []),
        ],
    )
    def test_filters_and_tail(self, log_path: Path, filters: dict, expected: list[int]) -> None:
        assert self.numbers(read_file_log(log_path, **filters)) == expected

    def test_time_range(self, log_path: Path) -> None:
        """Times without an offset are in the given timezone."""
        timezone = "Asia/Singapore"
        now = to_datetime(in_timezone=timezone)
        before = now.subtract(hours=1).format("YYYY-MM-DD HH:mm:ss")
        after = now.add(hours=1).format("YYYY-MM-DD HH:mm:ss")

        assert len(read_file_log(log_path, from_time=before, to_time=after, timezone=timezone)) == 10
        assert read_file_log(log_path, from_time=after, timezone=timezone) == []
        assert read_file_log(log_path, to_time=before, timezone=timezone) == []
