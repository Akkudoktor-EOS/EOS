"""Tests of the Modbus TCP transport of the device controller threads (controlmodbus.py).

A fake ``ModbusTcpClient`` stands in for pymodbus: no device and no network are needed.
"""

from dataclasses import dataclass
from typing import Any, Optional

import pytest
from pymodbus import FramerType

from akkudoktoreos.adapter.controllers import controlmodbus
from akkudoktoreos.adapter.controllers.controlabc import (
    ControlCommand,
    ControlDiagnosticLog,
    ControlSharedDataStore,
)
from akkudoktoreos.adapter.controllers.controlmodbus import (
    UNIT_KWARG,
    ModbusStats,
    ModbusTcpControllerThreadBase,
    ModbusTcpMonitorThreadBase,
)
from akkudoktoreos.utils.datetimeutil import to_datetime


class FakeResponse:
    def __init__(self, registers: Optional[list[int]] = None, error: bool = False) -> None:
        self.registers = registers or []
        self._error = error

    def isError(self) -> bool:  # noqa: N802 - the pymodbus name
        return self._error

    def __str__(self) -> str:
        return "ExceptionResponse(0x02)"


class FakeClient:
    """Records the calls of the transport; answers with the queued responses."""

    instances: list["FakeClient"] = []
    connects = True

    def __init__(self, host: str, port: int, timeout: float, framer: FramerType) -> None:
        self.args = (host, port, timeout, framer)
        self.calls: list[tuple[str, int, Any, dict[str, Any]]] = []
        self.responses: list[FakeResponse] = []
        self.closed = False
        FakeClient.instances.append(self)

    def connect(self) -> bool:
        return FakeClient.connects

    def close(self) -> None:
        self.closed = True

    def _answer(
        self, name: str, address: int, payload: Any, kwargs: dict[str, Any]
    ) -> FakeResponse:
        self.calls.append((name, address, payload, kwargs))
        return self.responses.pop(0)

    def read_input_registers(self, address: int, count: int, **kwargs: Any) -> FakeResponse:
        return self._answer("input", address, count, kwargs)

    def read_holding_registers(self, address: int, count: int, **kwargs: Any) -> FakeResponse:
        return self._answer("holding", address, count, kwargs)

    def write_registers(self, address: int, values: list[int], **kwargs: Any) -> FakeResponse:
        return self._answer("write", address, values, kwargs)


class FakeModbusThread(ModbusTcpMonitorThreadBase):
    def _read_status(self) -> dict[str, Any]:
        return {}


@dataclass(frozen=True, kw_only=True)
class PowerCommand(ControlCommand):
    power_w: int = 0


class FakeModbusController(ModbusTcpControllerThreadBase[PowerCommand]):
    def _read_status(self) -> dict[str, Any]:
        return {}

    def _apply_command(self, command: PowerCommand) -> None:
        self._write_registers(40149, (0, command.power_w))

    def _enter_safe_state(self) -> None:
        self._write_registers(40151, (0, 803))


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> type[FakeClient]:
    FakeClient.instances = []
    FakeClient.connects = True
    monkeypatch.setattr(controlmodbus, "ModbusTcpClient", FakeClient)
    return FakeClient


def make_thread(log: Optional[ControlDiagnosticLog] = None, **kwargs: Any) -> FakeModbusThread:
    return FakeModbusThread(
        "battery",
        ControlSharedDataStore(),
        log if log is not None else ControlDiagnosticLog(capacity=100),
        host="192.0.2.10",
        **kwargs,
    )


def connected_thread(
    responses: list[FakeResponse], log: Optional[ControlDiagnosticLog] = None
) -> tuple[FakeModbusThread, FakeClient]:
    thread = make_thread(log, unit_id=3)
    thread._connect()
    (client,) = FakeClient.instances
    client.responses = responses
    return thread, client


class TestModbusStats:
    def test_add_accumulates_and_keeps_the_snapshot_unchanged(self) -> None:
        empty = ModbusStats()
        stats = empty.add(10.0, failed=False).add(30.0, failed=True)

        assert (stats.count, stats.errors, stats.total_ms) == (2, 1, 40.0)
        assert (stats.max_ms, stats.last_ms, stats.mean_ms) == (30.0, 30.0, 20.0)
        assert empty == ModbusStats()
        assert empty.mean_ms == 0.0


class TestConnection:
    def test_connect_opens_a_client_with_the_settings(self, fake_client: type[FakeClient]) -> None:
        thread = make_thread(port=8080, timeout=1.5, framer=FramerType.RTU)

        thread._connect()

        (client,) = fake_client.instances
        assert client.args == ("192.0.2.10", 8080, 1.5, FramerType.RTU)
        thread._disconnect()
        assert client.closed
        thread._disconnect()  # a second disconnect is a no-op

    def test_failed_connect_closes_the_client_and_raises(
        self, fake_client: type[FakeClient]
    ) -> None:
        fake_client.connects = False
        thread = make_thread()

        with pytest.raises(ConnectionError, match="cannot connect to 192.0.2.10:502"):
            thread._connect()

        (client,) = fake_client.instances
        assert client.closed

    def test_register_access_without_connection_raises_and_is_recorded(
        self, fake_client: type[FakeClient]
    ) -> None:
        log = ControlDiagnosticLog(capacity=10)
        thread = make_thread(log)

        with pytest.raises(ConnectionError, match="not connected"):
            thread._read_input_registers(30775)

        (entry,) = log.drain()
        assert entry.event == "modbus_read"
        assert entry.data["error"].startswith("ConnectionError")
        assert thread.modbus_stats()["read"].errors == 1


class TestRegisterAccess:
    def test_reads_use_the_function_of_their_kind_and_the_unit_id(
        self, fake_client: type[FakeClient]
    ) -> None:
        thread, client = connected_thread([FakeResponse([1, 2]), FakeResponse([7])])

        assert thread._read_input_registers(30775) == [1, 2]
        assert thread._read_holding_registers(40149, count=1) == [7]

        assert client.calls == [
            ("input", 30775, 2, {UNIT_KWARG: 3}),
            ("holding", 40149, 1, {UNIT_KWARG: 3}),
        ]

    def test_successful_read_is_counted_and_recorded(self, fake_client: type[FakeClient]) -> None:
        log = ControlDiagnosticLog(capacity=10)
        thread, _ = connected_thread([FakeResponse([1, 2])], log)

        thread._read_input_registers(30775)

        (entry,) = log.drain()
        assert entry.event == "modbus_read"
        assert {key: entry.data[key] for key in ("kind", "address", "count", "words", "error")} == {
            "kind": "input",
            "address": 30775,
            "count": 2,
            "words": (1, 2),
            "error": None,
        }
        assert entry.data["ms"] >= 0.0
        stats = thread.modbus_stats()
        assert (stats["read"].count, stats["read"].errors, stats["write"].count) == (1, 0, 0)

    def test_error_response_raises_and_is_recorded_without_words(
        self, fake_client: type[FakeClient]
    ) -> None:
        log = ControlDiagnosticLog(capacity=10)
        thread, _ = connected_thread([FakeResponse(error=True)], log)

        with pytest.raises(OSError, match="Modbus read @40149 failed"):
            thread._read_holding_registers(40149)

        (entry,) = log.drain()
        assert entry.data["words"] is None
        assert entry.data["error"].startswith("OSError")
        assert thread.modbus_stats()["read"].errors == 1

    def test_write_sends_the_values_and_is_counted_and_recorded(
        self, fake_client: type[FakeClient]
    ) -> None:
        log = ControlDiagnosticLog(capacity=10)
        thread, client = connected_thread([FakeResponse(), FakeResponse(error=True)], log)

        thread._write_registers(40149, (0, 1000))
        with pytest.raises(OSError, match="Modbus write @40151 failed"):
            thread._write_registers(40151, (0, 803))

        assert client.calls[0] == ("write", 40149, [0, 1000], {UNIT_KWARG: 3})
        ok, failed = log.drain()
        assert (ok.event, ok.data["values"], ok.data["error"]) == ("modbus_write", (0, 1000), None)
        assert failed.data["error"].startswith("OSError")
        write = thread.modbus_stats()["write"]
        assert (write.count, write.errors) == (2, 1)

    def test_statistics_are_collected_without_diagnostic_log_and_can_be_reset(
        self, fake_client: type[FakeClient]
    ) -> None:
        log = ControlDiagnosticLog(capacity=0)
        thread, _ = connected_thread([FakeResponse([1, 2])], log)

        thread._read_input_registers(30775)

        assert log.drain() == ()
        assert thread.modbus_stats()["read"].count == 1
        thread.reset_modbus_stats()
        assert thread.modbus_stats() == {"read": ModbusStats(), "write": ModbusStats()}


class TestControllerThread:
    def test_settings_of_both_bases_are_taken(self, fake_client: type[FakeClient]) -> None:
        with pytest.raises(ValueError, match="refresh_interval"):
            FakeModbusController(
                "battery",
                ControlSharedDataStore(),
                ControlDiagnosticLog(capacity=0),
                host="192.0.2.10",
                refresh_interval=0,
            )

    def test_commands_and_safe_state_are_written_over_modbus(
        self, fake_client: type[FakeClient]
    ) -> None:
        thread = FakeModbusController(
            "battery",
            ControlSharedDataStore(),
            ControlDiagnosticLog(capacity=0),
            host="192.0.2.10",
            unit_id=3,
            refresh_interval=30.0,
        )
        thread._connect()
        (client,) = fake_client.instances
        client.responses = [FakeResponse(), FakeResponse()]

        thread._apply_command(PowerCommand(date_time=to_datetime(in_timezone="UTC"), power_w=1000))
        thread._enter_safe_state()

        assert thread.refresh_interval == 30.0
        assert client.calls == [
            ("write", 40149, [0, 1000], {UNIT_KWARG: 3}),
            ("write", 40151, [0, 803], {UNIT_KWARG: 3}),
        ]
