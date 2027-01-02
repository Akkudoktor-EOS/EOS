"""The adapters and the measurement save keep the event loop free while they wait."""

import asyncio
import http.client
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import numpy as np
import pandas as pd
import pytest
import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

import akkudoktoreos.adapter.homeassistant as homeassistant_module
import akkudoktoreos.config.config as config_module
import akkudoktoreos.measurement.measurement as measurement_module
from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
from akkudoktoreos.adapter.mqtt import MQTTAdapter
from akkudoktoreos.adapter.nodered import NodeREDAdapter
from akkudoktoreos.core.coreabc import get_measurement
from akkudoktoreos.core.dataabc import DataSequence
from akkudoktoreos.core.emplan import FRBCInstruction
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.measurement.measurement import Measurement
from akkudoktoreos.server import eos
from akkudoktoreos.utils.datetimeutil import to_datetime


def _connection_refused() -> requests.ConnectionError:
    """The error requests raises if Home Assistant refuses the connection."""
    reason = NewConnectionError(
        None,  # type: ignore[arg-type]
        "Failed to establish a new connection: Connection refused",
    )
    return requests.ConnectionError(MaxRetryError(None, "/api/states", reason))  # type: ignore[arg-type]


def _connection_aborted() -> requests.ConnectionError:
    """The error requests raises if Home Assistant closes the connection during a request."""
    reason = http.client.RemoteDisconnected("Remote end closed connection without response")
    return requests.ConnectionError(ProtocolError("Connection aborted.", reason))


@pytest.fixture(autouse=True)
def cec_databases():
    """These adapter tests need no CEC reference-device data."""
    yield None


class _Adapter:
    """The Home Assistant adapter with synthetic configuration and Home Assistant."""

    _update_data = HomeAssistantAdapter._update_data
    _acquire_data = HomeAssistantAdapter._acquire_data
    _dispatch_control = HomeAssistantAdapter._dispatch_control
    _request = HomeAssistantAdapter._request
    _meter_groups = HomeAssistantAdapter._meter_groups
    _register_meter_keys = HomeAssistantAdapter._register_meter_keys
    _read_energy_meters = HomeAssistantAdapter._read_energy_meters
    _read_measurement_value = HomeAssistantAdapter._read_measurement_value
    _expected_unit = staticmethod(HomeAssistantAdapter._expected_unit)
    _convert_entity_state = HomeAssistantAdapter._convert_entity_state
    _resolve_device_measurement_key = staticmethod(
        HomeAssistantAdapter._resolve_device_measurement_key
    )

    def __init__(self, config, get_entity_state) -> None:
        self.config = config
        self.ems = SimpleNamespace(
            stage=lambda: EnergyManagementStage.DATA_ACQUISITION,
            observation_datetime=object(),
        )
        self.ems_start_datetime = object()
        self.measurement = SimpleNamespace(update_value=AsyncMock())
        self.get_entity_state = get_entity_state
        self.get_entity_state_and_unit = lambda entity_id: (get_entity_state(entity_id), None)
        self.update_datetime = None
        self._legacy_device_measurement_key_warning_emitted = False
        self._known_solution_keys: set[str] = set()


def _configure(config_eos, **homeassistant):
    settings = {
        "config_entity_ids": None,
        "device_measurement_entity_ids": None,
        "load_emr_entity_ids": None,
        "grid_export_emr_entity_ids": None,
        "grid_import_emr_entity_ids": None,
        "pv_production_emr_entity_ids": None,
        **homeassistant,
    }
    for name, value in settings.items():
        setattr(config_eos.adapter.homeassistant, name, value)
    return config_eos


class TestHomeAssistantRequests:
    @pytest.mark.asyncio
    async def test_home_assistant_is_asked_outside_the_event_loop(self, config_eos):
        config = _configure(
            config_eos,
            config_entity_ids={"general/latitude": "sensor.latitude"},
            load_emr_entity_ids=["sensor.load_kwh"],
        )
        loop_thread = threading.get_ident()
        askers: list[int] = []

        def state(_entity_id: str) -> str:
            askers.append(threading.get_ident())
            return "12.5"

        adapter = _Adapter(config, state)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        assert len(askers) == 2
        assert loop_thread not in askers
        adapter.measurement.update_value.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_instructions_are_sent_outside_the_event_loop(self, config_eos):
        config = _configure(config_eos)
        config.adapter.homeassistant.solution_entity_ids = None
        config.adapter.homeassistant.device_instruction_entity_ids = ["sensor.eos_battery1"]
        loop_thread = threading.get_ident()
        senders: list[int] = []
        adapter = _Adapter(config, Mock())
        instruction = Mock(spec=FRBCInstruction)
        instruction.resource_id = "battery1"
        instruction.operation_mode_id = "SELF_CONSUMPTION"
        instruction.operation_mode_factor = 1.0
        instruction.peak_shaving_threshold_w = None
        instruction.pv_charge_limit_w = None
        adapter.ems = SimpleNamespace(
            stage=lambda: EnergyManagementStage.CONTROL_DISPATCH,
            optimization_solution=lambda: None,
            plan=lambda: SimpleNamespace(get_active_instructions=lambda: [instruction]),
        )
        adapter._entity_id_from_resource_id = (  # type: ignore[attr-defined]
            lambda resource_id: "sensor.eos_" + resource_id
        )
        adapter.set_entity_state = (  # type: ignore[attr-defined]
            lambda *_args: senders.append(threading.get_ident())
        )

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        assert len(senders) == 1 and senders[0] != loop_thread

    @pytest.mark.asyncio
    async def test_an_unreachable_home_assistant_is_asked_once_per_stage(
        self, config_eos, monkeypatch
    ):
        config = _configure(
            config_eos,
            load_emr_entity_ids=["sensor.load1_kwh", "sensor.load2_kwh"],
            pv_production_emr_entity_ids=["sensor.pv_kwh"],
        )
        get_entity_state = Mock(side_effect=_connection_refused())
        adapter = _Adapter(config, get_entity_state)
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        # Without the stop, every entity would wait for its own timeout.
        get_entity_state.assert_called_once()
        mock_logger.error.assert_called_once()
        assert "not reachable" in mock_logger.error.call_args.args[0]
        assert adapter.update_datetime is None

    @pytest.mark.asyncio
    async def test_meter_keys_are_registered_also_if_home_assistant_is_unreachable(
        self, config_eos
    ):
        config = _configure(
            config_eos,
            config_entity_ids={"general/latitude": "sensor.latitude"},
            load_emr_entity_ids=["sensor.load_kwh"],
            pv_production_emr_entity_ids=["sensor.pv_kwh"],
        )
        config.measurement.load_emr_keys = None
        config.measurement.pv_production_emr_keys = None
        adapter = _Adapter(config, Mock(side_effect=requests.Timeout("no answer")))

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        # The readings of former runs stay usable for the predictions.
        assert config.measurement.load_emr_keys == ["sensor.load_kwh"]
        assert config.measurement.pv_production_emr_keys == ["sensor.pv_kwh"]

    @pytest.mark.asyncio
    async def test_meter_keys_are_registered_through_the_configuration(self, config_eos):
        config = _configure(config_eos, load_emr_entity_ids=["sensor.load_kwh"])
        config.measurement.load_emr_keys = ["sensor.other_kwh"]
        before = type(config).settings_generation()
        adapter = _Adapter(config, lambda _entity_id: "1.0")

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))
        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        assert config.measurement.load_emr_keys == ["sensor.other_kwh", "sensor.load_kwh"]
        # The change counts as a setting change, once: the key is not added again.
        assert type(config).settings_generation() == before + 1


class TestHomeAssistantFailuresOfOneEntity:
    @pytest.mark.asyncio
    async def test_a_read_timeout_skips_only_its_entity(self, config_eos):
        config = _configure(config_eos, load_emr_entity_ids=["sensor.slow_kwh", "sensor.load_kwh"])

        def state(entity_id: str) -> str:
            if entity_id == "sensor.slow_kwh":
                raise requests.ReadTimeout("no answer in time")
            return "12.5"

        adapter = _Adapter(config, state)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        adapter.measurement.update_value.assert_awaited_once()
        assert adapter.measurement.update_value.await_args.args[1] == "sensor.load_kwh"
        assert adapter.update_datetime is not None

    @pytest.mark.asyncio
    async def test_a_read_timeout_does_not_stop_the_instructions(self, config_eos):
        config = _configure(config_eos)
        config.adapter.homeassistant.solution_entity_ids = None
        config.adapter.homeassistant.device_instruction_entity_ids = [
            "sensor.eos_battery1",
            "sensor.eos_battery2",
        ]
        adapter = _Adapter(config, Mock())
        instructions = []
        for resource_id in ("battery1", "battery2"):
            instruction = Mock(spec=FRBCInstruction)
            instruction.resource_id = resource_id
            instruction.operation_mode_id = "SELF_CONSUMPTION"
            instruction.operation_mode_factor = 1.0
            instruction.peak_shaving_threshold_w = None
            instruction.pv_charge_limit_w = None
            instructions.append(instruction)
        adapter.ems = SimpleNamespace(
            stage=lambda: EnergyManagementStage.CONTROL_DISPATCH,
            optimization_solution=lambda: None,
            plan=lambda: SimpleNamespace(get_active_instructions=lambda: instructions),
        )
        adapter._entity_id_from_resource_id = (  # type: ignore[attr-defined]
            lambda resource_id: "sensor.eos_" + resource_id
        )
        sent: list[str] = []

        def set_entity_state(entity_id, *_args):
            if entity_id == "sensor.eos_battery1":
                raise requests.ReadTimeout("no answer in time")
            sent.append(entity_id)

        adapter.set_entity_state = set_entity_state  # type: ignore[attr-defined]

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        assert sent == ["sensor.eos_battery2"]

    @pytest.mark.asyncio
    async def test_a_meter_key_that_cannot_be_added_does_not_stop_the_acquisition(
        self, config_eos, monkeypatch
    ):
        config = _configure(
            config_eos,
            config_entity_ids={"general/latitude": "sensor.latitude"},
            load_emr_entity_ids=["sensor.load_kwh"],
            pv_production_emr_entity_ids=["sensor.pv_kwh"],
        )
        config.measurement.pv_production_emr_keys = None
        add_to_nested_list = type(config).add_to_nested_list

        def refuse_load_keys(self, path, items):
            if path == "measurement/load_emr_keys":
                raise ValueError("Legacy meter key must remain cumulative_energy in kWh.")
            return add_to_nested_list(self, path, items)

        monkeypatch.setattr(type(config), "add_to_nested_list", refuse_load_keys)
        asked: list[str] = []

        def state(entity_id: str) -> str:
            asked.append(entity_id)
            return "12.5"

        adapter = _Adapter(config, state)
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        assert asked == ["sensor.latitude", "sensor.load_kwh", "sensor.pv_kwh"]
        assert config.measurement.pv_production_emr_keys == ["sensor.pv_kwh"]
        mock_logger.error.assert_called_once()
        assert adapter.update_datetime is not None


class TestHomeAssistantConnectionErrors:
    def _dispatching_adapter(self, config_eos, set_entity_state) -> _Adapter:
        config = _configure(config_eos)
        config.adapter.homeassistant.solution_entity_ids = ["sensor.eos_a", "sensor.eos_b"]
        config.adapter.homeassistant.device_instruction_entity_ids = None
        adapter = _Adapter(config, Mock())
        index = pd.date_range("2026-12-15", periods=1, freq="h", tz="UTC")
        frame = pd.DataFrame({"a": [1.0], "b": [2.0]}, index=index)
        solution = SimpleNamespace(
            solution=SimpleNamespace(to_dataframe=lambda: frame), valid_until=None
        )
        adapter.ems = SimpleNamespace(
            stage=lambda: EnergyManagementStage.CONTROL_DISPATCH,
            optimization_solution=lambda: solution,
            plan=lambda: SimpleNamespace(get_active_instructions=lambda: []),
        )
        adapter.set_entity_state = set_entity_state  # type: ignore[attr-defined]
        return adapter

    @pytest.mark.asyncio
    async def test_a_connection_broken_in_a_request_skips_only_its_entity(self, config_eos):
        sent: list[str] = []

        def set_entity_state(entity_id, *_args):
            if entity_id == "sensor.eos_a":
                raise _connection_aborted()
            sent.append(entity_id)

        adapter = self._dispatching_adapter(config_eos, set_entity_state)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        assert sent == ["sensor.eos_b"]

    @pytest.mark.asyncio
    async def test_a_refused_connection_stops_the_stage(self, config_eos):
        set_entity_state = Mock(side_effect=_connection_refused())
        adapter = self._dispatching_adapter(config_eos, set_entity_state)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        set_entity_state.assert_called_once()

    @pytest.mark.parametrize(
        ("error", "cannot_connect"),
        [
            (_connection_refused(), True),
            (requests.ConnectTimeout("connect timeout"), True),
            (_connection_aborted(), False),
            (requests.ConnectionError("unknown"), False),
        ],
    )
    def test_only_a_connection_that_cannot_be_established_counts(self, error, cannot_connect):
        assert homeassistant_module._cannot_connect(error) is cannot_connect


class TestAddToNestedList:
    def test_only_missing_items_are_added(self, config_eos):
        config_eos.measurement.load_emr_keys = ["a"]

        assert config_eos.add_to_nested_list("measurement/load_emr_keys", ["a", "b"]) is True
        assert config_eos.add_to_nested_list("measurement/load_emr_keys", ["b"]) is False
        assert config_eos.measurement.load_emr_keys == ["a", "b"]

    def test_added_items_are_no_runtime_setting(self, config_eos):
        """A later change of the list in the configuration file still takes effect."""
        config_eos.add_to_nested_list("measurement/load_emr_keys", ["sensor.load_kwh"])

        runtime = type(config_eos)._runtime_settings.get("measurement") or {}
        assert "load_emr_keys" not in runtime

    def test_an_invalid_list_leaves_the_configuration_unchanged(self, config_eos):
        config_eos.measurement.load_emr_keys = ["a"]
        generation = type(config_eos).settings_generation

        before = generation()
        with pytest.raises(ValueError):
            config_eos.add_to_nested_list("measurement/load_emr_keys", ["_reserved", 1.5])
        counted_by_add = generation() - before

        before = generation()
        with pytest.raises(ValueError):
            config_eos.set_nested_value("measurement/load_emr_keys", ["a", "_reserved", 1.5])
        counted_by_set = generation() - before

        assert config_eos.measurement.load_emr_keys == ["a"]
        # Both count a refused change alike, as possibly partly applied.
        assert counted_by_add == counted_by_set == 1

    def test_the_list_is_read_and_written_under_one_lock(self, config_eos, monkeypatch):
        """A change of the list by another thread between read and write is not lost."""
        depth = [0]
        reads_outside: list[str] = []

        class RecordingLock:
            def __enter__(self):
                depth[0] += 1

            def __exit__(self, *_args):
                depth[0] -= 1

        get_nested_value = type(config_eos).get_nested_value

        def recording_get(self, path):
            if depth[0] == 0:
                reads_outside.append(path)
            return get_nested_value(self, path)

        monkeypatch.setattr(config_module, "_settings_lock", RecordingLock())
        monkeypatch.setattr(type(config_eos), "get_nested_value", recording_get)

        config_eos.add_to_nested_list("measurement/load_emr_keys", ["sensor.load_kwh"])

        assert reads_outside == []
        assert "sensor.load_kwh" in config_eos.measurement.load_emr_keys


class TestHomeAssistantEntityIds:
    @pytest.fixture
    def adapter(self, monkeypatch):
        adapter = HomeAssistantAdapter()
        # The adapter is a singleton: the entity list must not outlive the test. Pydantic
        # private attributes cannot be patched with monkeypatch, which deletes them on undo.
        adapter._entity_ids_cache = None
        yield adapter
        adapter._entity_ids_cache = None

    def _answer(self, monkeypatch, clock: list[float], answer: Mock) -> None:
        monkeypatch.setattr(
            HomeAssistantAdapter, "get_homeassistant_entity_ids", lambda _self: answer()
        )
        monkeypatch.setattr(homeassistant_module.time, "monotonic", lambda: clock[0])

    def test_the_entity_ids_are_reused_for_a_while(self, adapter, monkeypatch):
        clock = [1000.0]
        answer = Mock(return_value=["sensor.pv"])
        self._answer(monkeypatch, clock, answer)

        assert adapter.cached_homeassistant_entity_ids() == ["sensor.pv"]
        assert adapter._entity_ids_cache.entity_ids == ["sensor.pv"]
        assert adapter._entity_ids_cache.expires_at == 1000.0 + homeassistant_module.ENTITY_IDS_TTL_S
        clock[0] += homeassistant_module.ENTITY_IDS_TTL_S - 1
        assert adapter.cached_homeassistant_entity_ids() == ["sensor.pv"]
        assert answer.call_count == 1

        clock[0] += 2
        answer.return_value = ["sensor.pv", "sensor.load"]
        assert adapter.cached_homeassistant_entity_ids() == ["sensor.pv", "sensor.load"]
        assert answer.call_count == 2

    def test_a_failed_request_is_not_repeated_on_every_read(self, adapter, monkeypatch):
        clock = [1000.0]
        answer = Mock(side_effect=requests.ConnectionError("refused"))
        self._answer(monkeypatch, clock, answer)

        assert adapter.cached_homeassistant_entity_ids() == []
        assert adapter.cached_homeassistant_entity_ids() == []
        assert answer.call_count == 1

        clock[0] += homeassistant_module.ENTITY_IDS_FAILURE_TTL_S + 1
        answer.side_effect = None
        answer.return_value = ["sensor.pv"]
        assert adapter.cached_homeassistant_entity_ids() == ["sensor.pv"]

    def test_the_reuse_starts_when_the_request_ends(self, adapter, monkeypatch):
        clock = [1000.0]

        def timeout():
            clock[0] += 10  # the request waited for its timeout
            raise requests.Timeout("no answer")

        answer = Mock(side_effect=timeout)
        self._answer(monkeypatch, clock, answer)

        adapter.cached_homeassistant_entity_ids()
        clock[0] += homeassistant_module.ENTITY_IDS_FAILURE_TTL_S - 1
        adapter.cached_homeassistant_entity_ids()

        assert answer.call_count == 1

    def test_a_caller_cannot_change_the_reused_list(self, adapter, monkeypatch):
        self._answer(monkeypatch, [1000.0], Mock(return_value=["sensor.pv"]))

        adapter.cached_homeassistant_entity_ids().append("sensor.added")

        assert adapter.cached_homeassistant_entity_ids() == ["sensor.pv"]


class TestNodeREDRequests:
    @pytest.fixture
    def adapter(self, config_eos):
        config_eos.set_nested_value("adapter/provider", ["NodeRED"])
        adapter = NodeREDAdapter()
        # The adapter is a singleton: restore its state after the test.
        saved = {name: adapter.__dict__.get(name) for name in ("ems", "update_datetime")}
        adapter.update_datetime = None
        ems = Mock()
        ems.stage.return_value = EnergyManagementStage.DATA_ACQUISITION
        object.__setattr__(adapter, "ems", ems)
        yield adapter
        for name, value in saved.items():
            if value is None:
                adapter.__dict__.pop(name, None)
            else:
                object.__setattr__(adapter, name, value)

    @pytest.mark.asyncio
    async def test_node_red_is_asked_outside_the_event_loop(self, adapter, monkeypatch):
        loop_thread = threading.get_ident()
        askers: list[int] = []

        def get(*_args, **_kwargs):
            askers.append(threading.get_ident())
            return Mock(status_code=200)

        monkeypatch.setattr(requests, "get", get)

        await adapter.update_data(force_enable=True)

        assert len(askers) == 1 and askers[0] != loop_thread
        assert adapter.update_datetime is not None

    @pytest.mark.asyncio
    async def test_an_answer_without_json_to_the_data_acquisition_is_accepted(
        self, adapter, monkeypatch
    ):
        response = Mock(status_code=200, text="ok")
        response.json.side_effect = ValueError("no JSON")
        monkeypatch.setattr(requests, "get", Mock(return_value=response))

        await adapter.update_data(force_enable=True)

        assert adapter.update_datetime is not None


class TestMQTTBroker:
    @pytest.fixture
    def adapter(self, config_eos):
        config_eos.set_nested_value("adapter/provider", ["MQTT"])
        config_eos.adapter.mqtt.host = None
        adapter = MQTTAdapter()
        adapter._publisher = None  # the provider is a singleton
        saved = adapter.__dict__.get("ems")
        ems = Mock()
        ems.stage.return_value = EnergyManagementStage.CONTROL_DISPATCH
        object.__setattr__(adapter, "ems", ems)
        yield adapter
        adapter._publisher = None
        adapter._published_solution_keys = set()
        adapter._unconfirmed = []
        if saved is None:
            adapter.__dict__.pop("ems", None)
        else:
            object.__setattr__(adapter, "ems", saved)

    @pytest.mark.asyncio
    async def test_the_supervisor_is_asked_outside_the_event_loop(self, adapter, monkeypatch):
        askers: list[int] = []

        def get(*_args, **_kwargs):
            askers.append(threading.get_ident())
            raise requests.Timeout("no answer")

        monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
        monkeypatch.setattr(requests, "get", get)
        monkeypatch.setattr(
            "akkudoktoreos.adapter.mqtt.active_solution_values", lambda _ems: {"costs_amt": 1.0}
        )
        monkeypatch.setattr(
            "akkudoktoreos.adapter.mqtt.active_instruction_states", lambda _ems: {}
        )

        await adapter.update_data()

        assert len(askers) == 1 and askers[0] != threading.get_ident()

    @pytest.mark.asyncio
    async def test_the_connection_is_closed_outside_the_event_loop(self, adapter):
        closers: list[int] = []
        adapter._publisher = Mock(stop=lambda: closers.append(threading.get_ident()))
        adapter.config.adapter.provider = ["HomeAssistant"]

        await adapter.update_data()

        assert len(closers) == 1 and closers[0] != threading.get_ident()
        assert adapter._publisher is None


class TestMeasurementFileSave:
    @pytest.fixture
    def measurement(self, config_eos, monkeypatch, tmp_path):
        measurement = get_measurement()
        config_eos.measurement.load_emr_keys = ["meter"]
        config_eos.general.data_folder_path = tmp_path
        config_eos.database.provider = None
        measurement._db_reset_state()
        monkeypatch.setattr(DataSequence, "save", AsyncMock(return_value=False))
        # The singleton outlives the event loop of a test: start with a new save lock.
        measurement.__dict__.pop("_file_save_lock_instance", None)
        try:
            yield measurement
        finally:
            measurement.__dict__.pop("_file_save_lock_instance", None)
            measurement._db_reset_state()

    @pytest.mark.asyncio
    async def test_the_measurement_file_is_written_outside_the_event_loop(
        self, measurement, monkeypatch
    ):
        loop_thread = threading.get_ident()
        writers: list[int] = []
        write = measurement_module._write_replacing

        def recording_write(*args) -> None:
            writers.append(threading.get_ident())
            write(*args)

        monkeypatch.setattr(measurement_module, "_write_replacing", recording_write)
        await measurement.update_value(to_datetime("2026-09-16T08:00:00Z"), "meter", 123.5)

        assert await measurement.save()

        assert writers and writers[0] != loop_thread
        path = measurement._measurement_file_path()
        assert path is not None
        assert "123.5" in path.read_text(encoding="utf-8")

    @pytest.mark.asyncio
    async def test_autosave_skips_only_a_current_snapshot(
        self, measurement: Measurement, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A missing file or changed reading must still reach disk."""
        when = to_datetime("2026-09-16T08:00:00Z")
        await measurement.update_value(when, "meter", np.float32(123.5))
        assert await measurement.save()
        path = measurement._measurement_file_path()
        assert path is not None
        assert "123.5" in path.read_text(encoding="utf-8")
        with monkeypatch.context() as patch:
            dump = Mock(side_effect=AssertionError("serialized an unchanged snapshot"))
            patch.setattr(Measurement, "model_dump_json", dump)
            assert await measurement.save(only_if_changed=True)
            dump.assert_not_called()

        record = await measurement.get_by_datetime(when)
        assert record is not None
        record["meter"] = 234.5
        assert await measurement.save(only_if_changed=True)
        assert "234.5" in path.read_text(encoding="utf-8")

        before = path.stat()
        path.write_text(path.read_text(encoding="utf-8").replace("234.5", "345.5"), encoding="utf-8")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert await measurement.save(only_if_changed=True)
        assert "234.5" in path.read_text(encoding="utf-8")
        path.unlink()
        assert await measurement.save(only_if_changed=True)
        assert path.exists()
        if os.name == "posix":
            path.unlink()
            path.symlink_to(path.name)
            assert await measurement.save(only_if_changed=True)
            assert path.is_file() and not path.is_symlink()
        await measurement.delete_by_datetime(None, None)
        assert await measurement.save(only_if_changed=True)
        assert path.read_text(encoding="utf-8") == measurement.model_dump_json(indent=4)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("in_place", [False, True])
    async def test_external_replacement_after_rename(
        self, measurement: Measurement, monkeypatch: pytest.MonkeyPatch, in_place: bool
    ) -> None:
        """A concurrent replacement must not be cached as EOS's own file."""
        await measurement.update_value(to_datetime("2026-09-16T08:00:00Z"), "meter", 123.5)
        path = measurement._measurement_file_path()
        assert path is not None
        replace = Path.replace

        def concurrent_replace(source: Path, target: Path) -> Path:
            result = replace(source, target)
            if target == path and in_place:
                before = path.stat()
                path.write_bytes(path.read_bytes().replace(b"123.5", b"345.5"))
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            elif target == path:
                other = path.with_suffix(".other")
                other.write_text("{}", encoding="utf-8")
                replace(other, target)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", concurrent_replace)
            await eos.autosave_measurements()
        if in_place:
            assert "345.5" in path.read_text(encoding="utf-8")
        else:
            assert path.read_text(encoding="utf-8") == "{}"
        await eos.autosave_measurements()
        assert "123.5" in path.read_text(encoding="utf-8")

    @pytest.mark.asyncio
    async def test_a_reading_changed_during_the_file_check_is_saved(
        self, measurement: Measurement, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A reading that changes during the check and then back must reach the file again."""
        when = to_datetime("2026-09-16T08:00:00Z")
        await measurement.update_value(when, "meter", 1.0)
        assert await measurement.save()
        path = measurement._measurement_file_path()
        assert path is not None
        path.unlink()
        loop = asyncio.get_running_loop()
        signature = measurement_module._file_signature

        def changing_signature(path: Path) -> tuple[int, int, int, int] | None:
            change = measurement.update_value(when, "meter", 2.0)
            asyncio.run_coroutine_threadsafe(change, loop).result(timeout=5)
            return signature(path)

        with monkeypatch.context() as patch:
            patch.setattr(measurement_module, "_file_signature", changing_signature)
            assert await measurement.save(only_if_changed=True)
        assert '"meter": 2.0' in path.read_text(encoding="utf-8")

        await measurement.update_value(when, "meter", 1.0)
        assert await measurement.save(only_if_changed=True)
        assert '"meter": 1.0' in path.read_text(encoding="utf-8")

    @pytest.mark.asyncio
    async def test_concurrent_saves_write_one_after_the_other(self, measurement, monkeypatch):
        active = [0]
        overlaps: list[int] = []
        first_write_started = threading.Event()
        release_first_write = threading.Event()
        write = measurement_module._write_replacing

        def blocking_write(*args: Any) -> tuple[int, int, int, int] | None:
            active[0] += 1
            overlaps.append(active[0])
            if not first_write_started.is_set():
                first_write_started.set()
                release_first_write.wait(timeout=5)
            signature = write(*args)
            active[0] -= 1
            return signature

        monkeypatch.setattr(measurement_module, "_write_replacing", blocking_write)
        await measurement.update_value(to_datetime("2026-09-16T08:00:00Z"), "meter", 1.0)

        first = asyncio.create_task(measurement.save())
        await asyncio.to_thread(first_write_started.wait, 5)
        await measurement.update_value(to_datetime("2026-09-16T08:00:00Z"), "meter", 2.0)
        second = asyncio.create_task(measurement.save(only_if_changed=True))
        # Give the second save the chance to start writing while the first one writes.
        for _ in range(5):
            await asyncio.sleep(0)
        release_first_write.set()

        assert await first and await second
        assert overlaps == [1, 1]

    @pytest.mark.asyncio
    async def test_a_cancelled_save_holds_the_lock_until_its_file_is_written(
        self, measurement, monkeypatch
    ):
        active = [0]
        overlaps: list[int] = []
        first_write_started = threading.Event()
        release_first_write = threading.Event()
        write = measurement_module._write_replacing

        def blocking_write(*args) -> None:
            active[0] += 1
            overlaps.append(active[0])
            if not first_write_started.is_set():
                first_write_started.set()
                release_first_write.wait(timeout=5)
            write(*args)
            active[0] -= 1

        monkeypatch.setattr(measurement_module, "_write_replacing", blocking_write)
        await measurement.update_value(to_datetime("2026-09-16T08:00:00Z"), "meter", 1.0)

        first = asyncio.create_task(measurement.save())
        await asyncio.to_thread(first_write_started.wait, 5)
        first.cancel()
        second = asyncio.create_task(measurement.save())
        for _ in range(5):
            await asyncio.sleep(0)
        release_first_write.set()

        with pytest.raises(asyncio.CancelledError):
            await first
        assert await second
        assert overlaps == [1, 1]

    @pytest.mark.asyncio
    async def test_a_stop_does_not_wait_for_a_slow_disk(
        self,
        measurement: Measurement,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """EOS goes on after the time limit; the previous file stays intact meanwhile."""
        release_write = threading.Event()
        write = measurement_module._write_replacing
        cache_save = Mock()

        def blocking_write(*args: Any) -> None:
            release_write.wait(timeout=5)
            write(*args)

        monkeypatch.setattr(measurement_module, "_write_replacing", blocking_write)
        monkeypatch.setattr(eos, "get_prediction", lambda: SimpleNamespace(save=AsyncMock()))
        monkeypatch.setattr(eos, "cache_save", cache_save)
        monkeypatch.setattr(eos, "SAVE_TIMEOUT_SECONDS", 0.05)
        path = measurement._measurement_file_path()
        assert path is not None
        path.write_text("previous", encoding="utf-8")
        await measurement.update_value(to_datetime("2026-09-16T08:00:00Z"), "meter", 123.5)

        try:
            await asyncio.wait_for(asyncio.shield(eos.save_eos_state()), timeout=0.5)
            cache_save.assert_called_once()
            assert path.read_text(encoding="utf-8") == "previous"
        finally:
            release_write.set()
        async with measurement._file_save_lock:  # held until the file is written
            assert "123.5" in path.read_text(encoding="utf-8")
        assert "The save of the measurements did not end within" in caplog.text
        assert "Could not save" not in caplog.text
