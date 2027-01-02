"""Tests for the MQTT adapter."""

import json
import time
from unittest.mock import MagicMock, patch

import numpy as np
import paho.mqtt.client as paho
import pytest
from pydantic import ValidationError

from akkudoktoreos.adapter import mqtt as mqtt_module
from akkudoktoreos.adapter.adapter import AdapterCommonSettings
from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
from akkudoktoreos.adapter.mqtt import (
    MQTTAdapter,
    MQTTAdapterCommonSettings,
    MQTTPublisher,
    resolve_broker,
)
from akkudoktoreos.core.coreabc import get_adapter
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.utils.datetimeutil import to_datetime


class TestMQTTAdapterCommonSettings:
    def test_mqtt_is_a_provider_publishing_everything_by_default(self):
        settings = AdapterCommonSettings()
        assert "MQTT" in settings.providers
        assert settings.mqtt.solution_keys is None and settings.mqtt.device_ids is None

    def test_paho_is_not_imported_at_module_level(self):
        # paho is imported on the first connect, so EOS without MQTT never loads it
        assert not hasattr(mqtt_module, "mqtt")

    @pytest.mark.parametrize(
        "host",
        [
            "core..mosquitto",
            "x" * 64 + ".local",
            # each passed the IDNA check, then failed only at runtime as "not reachable"
            "mqtt://core-mosquitto",
            "core-mosquitto:1883",
            "192.0.2.10:1883",
            "[2001:db8::1]:1883",
            "core mosquitto",
            "core-mosquitto/",
            " core-mosquitto",
        ],
    )
    def test_malformed_host_rejected(self, host):
        with pytest.raises(ValidationError, match="port"):
            MQTTAdapterCommonSettings(host=host)

    @pytest.mark.parametrize(
        "host", ["core-mosquitto", "broker.example.com", "192.0.2.10", "2001:db8::1", "::1"]
    )
    def test_host_name_and_ip_address_accepted(self, host):
        assert MQTTAdapterCommonSettings(host=host).host == host

    @pytest.mark.parametrize(
        "field, value",
        [
            ("discovery_prefix", "#"),
            ("discovery_prefix", ""),
            # Home Assistant ignores the discovery topic "homeassistant//sensor/..." silently
            ("discovery_prefix", "homeassistant/"),
            ("base_topic", "eos/+"),
            ("base_topic", ""),
        ],
    )
    def test_invalid_topic_rejected(self, field, value):
        with pytest.raises(ValidationError):
            MQTTAdapterCommonSettings(**{field: value})

    @pytest.mark.parametrize("prefix", ["homeassistant", "site/homeassistant"])
    def test_discovery_prefix_accepted(self, prefix):
        assert MQTTAdapterCommonSettings(discovery_prefix=prefix).discovery_prefix == prefix


class TestResolveBroker:
    def test_resolve_explicit_wins(self, monkeypatch):
        monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
        with patch("akkudoktoreos.adapter.mqtt.requests.get") as get:
            broker = resolve_broker(
                MQTTAdapterCommonSettings(host="broker", username="u", password="p")
            )
        get.assert_not_called()
        assert broker == {"host": "broker", "port": 1883, "username": "u", "password": "p"}

    def test_resolve_supervisor(self, monkeypatch):
        monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
        resp = MagicMock()
        resp.json.return_value = {
            "data": {"host": "core-mosquitto", "port": 1883, "username": "addons", "password": "x"}
        }
        with patch("akkudoktoreos.adapter.mqtt.requests.get", return_value=resp) as get:
            broker = resolve_broker(MQTTAdapterCommonSettings())
        assert broker == {
            "host": "core-mosquitto",
            "port": 1883,
            "username": "addons",
            "password": "x",
        }
        args, kwargs = get.call_args
        assert args[0] == "http://supervisor/services/mqtt"
        assert kwargs["headers"]["Authorization"] == "Bearer t"
        assert kwargs["timeout"] == 10

    def test_resolve_none_raises(self, monkeypatch):
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        with pytest.raises(RuntimeError):
            resolve_broker(MQTTAdapterCommonSettings())

    def test_resolve_supervisor_port_null(self, monkeypatch):
        monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
        resp = MagicMock()
        resp.json.return_value = {"data": {"host": "h", "port": None}}
        with patch("akkudoktoreos.adapter.mqtt.requests.get", return_value=resp):
            assert resolve_broker(MQTTAdapterCommonSettings())["port"] == 1883


class TestMQTTPublisher:
    @pytest.fixture
    def pub(self):
        with patch("paho.mqtt.client.Client") as client_cls:
            publisher = MQTTPublisher(MQTTAdapterCommonSettings(host="broker"))
            yield publisher, client_cls.return_value

    @staticmethod
    def _published(client):
        return {c.args[0]: c for c in client.publish.call_args_list}

    @staticmethod
    def _discovery_count(client):
        return sum("/config" in c.args[0] for c in client.publish.call_args_list)

    def test_publish_sends_discovery_state_attributes(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_battery1", 42, {"a": 1})
        calls = self._published(client)
        disc = calls["homeassistant/sensor/eos/eos_battery1/config"]
        cfg = json.loads(disc.args[1])
        assert cfg["unique_id"] == "akkudoktor_eos_eos_battery1"
        assert cfg["default_entity_id"] == "sensor.eos_battery1"
        assert "object_id" not in cfg
        assert cfg["state_topic"] == "eos/eos_battery1/state"
        assert cfg["json_attributes_topic"] == "eos/eos_battery1/attributes"
        assert "availability_topic" not in cfg
        assert cfg["device"]["identifiers"] == ["akkudoktor_eos"]
        assert cfg["device"]["name"] == "Akkudoktor EOS"
        assert cfg["name"] == "battery1"
        assert "state_class" not in cfg and "unit_of_measurement" not in cfg
        assert calls["eos/eos_battery1/state"].args[1] == "42"
        attrs = json.loads(calls["eos/eos_battery1/attributes"].args[1])
        assert attrs == {"a": 1}
        for c in client.publish.call_args_list:
            assert c.kwargs["qos"] == 1 and c.kwargs["retain"] is True

    @pytest.mark.parametrize(
        "object_id, fields",
        [
            (
                "eos_grid_feedin_energy_wh",
                {
                    "unit_of_measurement": "Wh",
                    "state_class": "measurement",
                    "suggested_display_precision": 0,
                },
            ),
            ("eos_costs_amt", {"state_class": "measurement", "suggested_display_precision": 2}),
            ("eos_battery1_soc_factor", {"state_class": "measurement"}),
            ("eos_battery1_charge_op_mode", {}),
            ("eos_elec_price_amt_kwh", {}),
        ],
    )
    def test_discovery_fields_by_key_suffix(self, pub, object_id, fields):
        publisher, client = pub
        publisher.publish_entity(object_id, 1)
        cfg = json.loads(
            self._published(client)[f"homeassistant/sensor/eos/{object_id}/config"].args[1]
        )
        assert {k: cfg.get(k) for k in fields} == fields
        if not fields:
            assert "state_class" not in cfg
        assert cfg["name"] == object_id.removeprefix("eos_").replace("_", " ")

    def test_base_topic_keeps_instances_apart(self):
        # e.g. a test and a production EOS on one broker: one entity each, not a shared one
        def discovery(base_topic):
            with patch("paho.mqtt.client.Client") as client_cls:
                publisher = MQTTPublisher(
                    MQTTAdapterCommonSettings(host="broker", base_topic=base_topic)
                )
                publisher.publish_entity("eos_heatpump1", "on")
            calls = self._published(client_cls.return_value)
            topic = next(t for t in calls if t.endswith("/config"))
            return topic, json.loads(calls[topic].args[1])

        topic_a, cfg_a = discovery("eos")
        topic_b, cfg_b = discovery("eos_b")
        # the default base topic keeps the discovery topic and IDs of existing installations
        assert topic_a == "homeassistant/sensor/eos/eos_heatpump1/config"
        assert cfg_a["unique_id"] == "akkudoktor_eos_eos_heatpump1"
        assert topic_b == "homeassistant/sensor/eos_b/eos_heatpump1/config"
        assert cfg_b["unique_id"] == "akkudoktor_eos_b_eos_heatpump1"
        assert cfg_b["state_topic"] == "eos_b/eos_heatpump1/state"
        assert cfg_b["device"]["identifiers"] == ["akkudoktor_eos_b"]
        assert cfg_b["device"]["name"] == "Akkudoktor EOS (eos_b)"
        assert cfg_b["default_entity_id"] == cfg_a["default_entity_id"] == "sensor.eos_heatpump1"

    def test_nested_base_topic_gives_valid_node_id(self):
        # Home Assistant accepts only letters, digits, "_" and "-" in the node ID
        with patch("paho.mqtt.client.Client") as client_cls:
            publisher = MQTTPublisher(
                MQTTAdapterCommonSettings(host="broker", base_topic="site/eos-test")
            )
            publisher.publish_entity("eos_x", 1)
        calls = self._published(client_cls.return_value)
        cfg = json.loads(calls["homeassistant/sensor/site_eos-test/eos_x/config"].args[1])
        assert cfg["unique_id"] == "akkudoktor_site_eos-test_eos_x"
        assert cfg["state_topic"] == "site/eos-test/eos_x/state"

    def test_no_discovery_for_other_brokers(self):
        with patch("paho.mqtt.client.Client") as client_cls:
            publisher = MQTTPublisher(
                MQTTAdapterCommonSettings(host="broker", homeassistant_discovery=False)
            )
            publisher.publish_entity("eos_x", 1)
        topics = [c.args[0] for c in client_cls.return_value.publish.call_args_list]
        assert topics == ["eos/eos_x/state", "eos/eos_x/attributes"]

    def test_string_state_gets_no_state_class(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_heater_factor", "self_consumption")
        cfg = json.loads(
            self._published(client)["homeassistant/sensor/eos/eos_heater_factor/config"].args[1]
        )
        assert "state_class" not in cfg

    def test_discovery_every_publish(self, pub):
        # a cleared retained config (entity removed in Home Assistant) comes back next run
        publisher, client = pub
        publisher.publish_entity("eos_x", 1)
        publisher.publish_entity("eos_x", 2)
        assert self._discovery_count(client) == 2

    def test_failing(self, pub):
        publisher, client = pub
        assert not publisher.failing  # not connected yet
        publisher.publish_entity("eos_x", 1)
        client.on_connect_fail(client, None)
        assert publisher.failing
        client.on_connect(client, None, None, MagicMock(is_failure=False), None)
        assert not publisher.failing
        client.on_connect(client, None, None, MagicMock(is_failure=True), None)
        assert publisher.failing  # login refused
        publisher.publish_entity("eos_x", 2)  # drops the client, retries in 60 s
        assert publisher.failing

    def test_failing_without_broker(self):
        publisher = MQTTPublisher(MQTTAdapterCommonSettings())
        with patch("akkudoktoreos.adapter.mqtt.resolve_broker", side_effect=RuntimeError("x")):
            publisher.publish_entity("eos_x", 1)
        assert publisher.failing
        with patch("time.monotonic", return_value=time.monotonic() + 3600):
            assert publisher.failing  # also after the back-off, e.g. at the next run

    def test_lwt_and_online(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_x", 1)
        client.will_set.assert_called_once_with("eos/status", "offline", qos=1, retain=True)
        client.on_connect(client, None, None, MagicMock(is_failure=False), None)
        client.publish.assert_any_call("eos/status", "online", qos=1, retain=True)

    def test_state_types(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_a", np.float64(0.5))
        publisher.publish_entity("eos_b", None)
        calls = self._published(client)
        assert calls["eos/eos_a/state"].args[1] == "0.5"
        assert calls["eos/eos_b/state"].args[1] == "None"

    def test_broker_error_does_not_raise_and_backs_off(self, pub):
        publisher, client = pub
        client.connect_async.side_effect = OSError("down")
        publisher.publish_entity("eos_x", 1)
        publisher.publish_entity("eos_y", 1)  # within back-off: no new attempt
        assert client.connect_async.call_count == 1
        client.publish.assert_not_called()
        publisher._retry_after = 0  # back-off elapsed
        client.connect_async.side_effect = None
        publisher.publish_entity("eos_x", 1)
        assert client.connect_async.call_count == 2
        client.publish.assert_called()

    def test_resolve_failure_backs_off(self, pub):
        publisher, client = pub
        with patch(
            "akkudoktoreos.adapter.mqtt.resolve_broker", side_effect=RuntimeError("x")
        ) as rb:
            publisher.publish_entity("eos_x", 1)
            publisher.publish_entity("eos_y", 1)
        assert rb.call_count == 1

    def test_nan_and_numpy_serialization(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_a", float("nan"), {"f": np.float64(0.5), "n": float("nan")})
        calls = self._published(client)
        assert calls["eos/eos_a/state"].args[1] == "None"
        attrs = json.loads(calls["eos/eos_a/attributes"].args[1])
        assert attrs == {"f": 0.5, "n": None}

    def test_an_unchanged_value_gives_unchanged_messages(self, pub):
        """No time stamp in the attributes: Home Assistant sees no change (#1735)."""
        publisher, client = pub
        publisher.publish_entity("eos_battery1", "idle", {"operation_mode_factor": 0.0})
        first = [(c.args[0], c.args[1]) for c in client.publish.call_args_list]
        client.publish.reset_mock()
        publisher.publish_entity("eos_battery1", "idle", {"operation_mode_factor": 0.0})
        assert [(c.args[0], c.args[1]) for c in client.publish.call_args_list] == first

    def test_discovery_fields_are_added(self, pub):
        publisher, client = pub
        publisher.publish_entity(
            "eos_last_update", "2026-12-20T05:00:00Z", discovery={"device_class": "timestamp"}
        )
        calls = self._published(client)
        cfg = json.loads(calls["homeassistant/sensor/eos/eos_last_update/config"].args[1])
        assert cfg["device_class"] == "timestamp"
        assert calls["eos/eos_last_update/state"].args[1] == "2026-12-20T05:00:00Z"

    def test_refused_connect_no_online_and_reconnects(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_x", 1)
        client.reset_mock()
        reason = MagicMock(is_failure=True)
        reason.configure_mock(**{"__str__.return_value": "Not authorized"})
        with patch("akkudoktoreos.adapter.mqtt.logger") as log:
            client.on_connect(client, None, None, reason, None)
        log.error.assert_called_once()
        assert "Not authorized" in log.error.call_args.args[0]
        client.publish.assert_not_called()
        client.disconnect.assert_called_once()
        # within back-off: dropped, no new client
        with patch("paho.mqtt.client.Client") as cls:
            publisher.publish_entity("eos_x", 1)
            cls.assert_not_called()
            client.loop_stop.assert_called_once()
            publisher._retry_after = 0  # back-off elapsed
            publisher.publish_entity("eos_x", 1)
            cls.assert_called_once()

    def test_refused_after_outage_publishes_first_run(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_x", 1)
        client.on_disconnect(client, None, None, MagicMock(is_failure=True), None)
        client.on_connect(client, None, None, MagicMock(is_failure=True), None)  # new credentials
        publisher._retry_after = 0  # back-off elapsed
        client.publish.reset_mock()
        publisher.publish_entity("eos_x", 2)  # new client, CONNACK still pending
        assert self._published(client)["eos/eos_x/state"].args[1] == "2"
        assert "homeassistant/sensor/eos/eos_x/config" in self._published(client)

    def test_malformed_host_is_logged(self):
        # e.g. a host from the Supervisor; configured hosts are validated in the settings
        publisher = MQTTPublisher(MQTTAdapterCommonSettings(host="broker"))
        with (
            patch(
                "akkudoktoreos.adapter.mqtt.resolve_broker",
                return_value={"host": "core..mosquitto", "port": 1883, "username": None},
            ),
            patch("paho.mqtt.client.Client") as client_cls,
            patch("akkudoktoreos.adapter.mqtt.logger") as log,
        ):
            publisher.publish_entity("eos_x", 1)
        client_cls.assert_not_called()
        log.error.assert_called_once()

    def test_unreachable_broker_logs_once_and_queues_nothing(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_x", 1)
        with patch("akkudoktoreos.adapter.mqtt.logger") as log:
            client.on_connect_fail(client, None)
            client.on_connect_fail(client, None)  # paho retries in the background
        log.warning.assert_called_once()
        client.publish.reset_mock()
        publisher.publish_entity("eos_x", 2)  # offline: nothing queued
        client.publish.assert_not_called()
        client.on_connect(client, None, None, MagicMock(is_failure=False), None)  # broker back
        publisher.publish_entity("eos_x", 3)
        assert "homeassistant/sensor/eos/eos_x/config" in self._published(client)
        assert self._published(client)["eos/eos_x/state"].args[1] == "3"

    def test_stop_publishes_offline(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_x", 1)
        publisher.stop()
        client.publish.assert_called_with("eos/status", "offline", qos=1, retain=True)
        client.disconnect.assert_called_once()
        client.loop_stop.assert_called_once()

    def test_disconnect_failure_logs_warning(self, pub):
        publisher, client = pub
        publisher.publish_entity("eos_x", 1)
        with patch("akkudoktoreos.adapter.mqtt.logger") as log:
            client.on_disconnect(client, None, None, MagicMock(is_failure=True), None)
        log.warning.assert_called_once()


@pytest.fixture
def adapter(config_eos):
    config_eos.set_nested_value("adapter/provider", ["MQTT"])
    ad = MQTTAdapter()
    ad._publisher = None  # the provider is a singleton
    ad._published_solution_keys = set()
    ad._unconfirmed = []
    ems = MagicMock()
    ems.stage.return_value = EnergyManagementStage.CONTROL_DISPATCH
    object.__setattr__(ad, "ems", ems)
    yield ad
    ad._publisher = None
    ad._published_solution_keys = set()
    ad._unconfirmed = []


class TestMQTTAdapter:
    @pytest.fixture
    def publisher(self, adapter):
        with (
            patch.object(MQTTAdapter, "_get_publisher") as get,
            patch(
                "akkudoktoreos.adapter.mqtt.active_solution_values",
                return_value={"costs_amt": 0.5, "grid_wh": 10.0, "date_time": "2026-12-11"},
            ),
            patch(
                "akkudoktoreos.adapter.mqtt.active_instruction_states",
                return_value={
                    "battery1": ("self_consumption", {"operation_mode_factor": 1.0}),
                    "ev11": ("idle", {"operation_mode_factor": 0.0}),
                },
            ),
        ):
            yield get.return_value

    @staticmethod
    def _object_ids(publisher):
        return [c.args[0] for c in publisher.publish_entity.call_args_list]

    def test_provider_id(self, adapter):
        assert adapter.provider_id() == "MQTT"

    @pytest.mark.asyncio
    async def test_a_key_the_solution_drops_becomes_unknown(self, adapter, publisher):
        """The broker retains the last value, e.g. a PV charge limit that no longer applies."""
        module = "akkudoktoreos.adapter.mqtt.active_solution_values"
        limit = {"costs_amt": 0.5, "battery1_pv_charge_limit_w": 800.0}
        sent = []
        for values in (limit, {"costs_amt": 0.4}, {}, limit):
            publisher.publish_entity.reset_mock()
            with patch(module, return_value=dict(values)):
                await adapter.update_data()
            states = {c.args[0]: c.args[1] for c in publisher.publish_entity.call_args_list}
            sent.append(states.get("eos_battery1_pv_charge_limit_w", "not sent"))
        # Without a solution the last values stay.
        assert sent == [800.0, None, "not sent", 800.0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("offline", [False, True], ids=["online", "offline-when-dropped"])
    async def test_a_dropped_key_is_sent_once(self, adapter, offline):
        """Sent with every run, it would bring back an entity the user removed as documented."""
        module = "akkudoktoreos.adapter.mqtt.active_solution_values"
        adapter._publisher = MQTTPublisher(adapter.config.adapter.mqtt)
        adapter._publisher._client = client = MagicMock()
        sent = []
        values = [{"costs_amt": 0.5, "battery2_soc_factor": 0.8}] + [{"costs_amt": 0.4}] * 3
        with patch("akkudoktoreos.adapter.mqtt.active_instruction_states", return_value={}):
            for run, solution in enumerate(values):
                adapter._publisher._offline = offline and run == 1
                client.reset_mock()
                with patch(module, return_value=dict(solution)):
                    await adapter.update_data()
                states = {c.args[0]: c.args[1] for c in client.publish.call_args_list}
                sent.append(states.get("eos/eos_battery2_soc_factor/state"))
        assert sent == (["0.8", None, "None", None] if offline else ["0.8", "None", None, None])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("offline", [False, True], ids=["filtered", "offline"])
    async def test_a_dropped_key_that_was_never_sent_stays_unsent(self, adapter, offline):
        """Its discovery message would create an entity, e.g. for a removed battery."""
        module = "akkudoktoreos.adapter.mqtt.active_solution_values"
        adapter._publisher = MQTTPublisher(adapter.config.adapter.mqtt)
        adapter._publisher._client = client = MagicMock()
        adapter._publisher._offline = offline
        adapter.config.adapter.mqtt.solution_keys = None if offline else ["costs_amt"]
        with patch("akkudoktoreos.adapter.mqtt.active_instruction_states", return_value={}):
            with patch(module, return_value={"costs_amt": 0.5, "battery2_soc_factor": 0.8}):
                await adapter.update_data()
            adapter._publisher._offline = False
            adapter.config.adapter.mqtt.solution_keys = None
            with patch(module, return_value={"costs_amt": 0.4}):
                await adapter.update_data()
        topics = [c.args[0] for c in client.publish.call_args_list]
        assert "eos/eos_costs_amt/state" in topics
        assert not [topic for topic in topics if "battery2" in topic]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "runs, received",
        [
            pytest.param(
                [(True, "old", False), (False, "old", True)],
                [[], []],
                id="value-lost-with-refused-login",
            ),
            pytest.param(
                [(True, "old", True), (False, "new", False)] + [(False, "new", True)] * 2,
                [["0.8"], [], ["None"], []],
                id="none-lost-with-refused-login",
            ),
            pytest.param(
                [(False, "old", False), (True, "old", True)] + [(False, "old", True)] * 2,
                [[], ["0.8"], ["None"], []],
                id="value-delivered-by-the-reconnecting-run",
            ),
            pytest.param(
                [(True, "old", None)] + [(False, "old", True)] * 3,
                [[], ["0.8"], ["None"], []],
                id="dropped-while-the-value-is-queued",
            ),
            pytest.param(
                [(True, "old", True), (False, "new", None)] + [(False, "new", True)] * 2,
                [["0.8"], [], ["None"], []],
                id="none-still-queued",
            ),
        ],
    )
    async def test_only_delivered_messages_count_as_sent(self, adapter, runs, received):
        """The broker answers after the run. Each run: battery in solution, password, accepted.

        Accepted is None while the broker has not answered the login yet.
        """
        settings = adapter.config.adapter.mqtt
        settings.host = "broker"
        result = []
        with (
            patch("akkudoktoreos.adapter.mqtt.active_instruction_states", return_value={}),
            patch("akkudoktoreos.adapter.mqtt.active_solution_values") as solution,
            patch.object(paho.Client, "connect_async"),
            patch.object(paho.Client, "loop_start"),
        ):
            for with_battery, password, accepted in runs:
                settings.password = password
                solution.return_value = {"costs_amt": 0.5}
                if with_battery:
                    solution.return_value["battery2_soc_factor"] = 0.8
                await adapter.update_data()
                publisher = adapter._publisher
                client = publisher._client
                if accepted is not None:
                    reason = MagicMock(is_failure=not accepted)
                    publisher._on_connect(client, None, None, reason, None)
                publisher._retry_after = 0  # back-off elapsed
                messages = list(client._out_messages.values()) if accepted else []
                for message in messages:
                    client._do_on_publish(message.mid, None, None)  # the broker's PUBACK
                topic = "eos/eos_battery2_soc_factor/state"
                result.append([m.payload.decode() for m in messages if m.topic == topic])
        assert result == received

    @pytest.mark.asyncio
    @pytest.mark.parametrize("field, value", [("base_topic", "site2"), ("host", "broker2")])
    async def test_a_key_dropped_with_a_new_broker_or_topic_stays_unsent(
        self, adapter, field, value
    ):
        """None would create an entity where the key was never published."""
        settings = adapter.config.adapter.mqtt
        settings.host = "broker"
        with (
            patch("akkudoktoreos.adapter.mqtt.active_instruction_states", return_value={}),
            patch("akkudoktoreos.adapter.mqtt.active_solution_values") as solution,
            patch("paho.mqtt.client.Client") as client,
        ):
            solution.return_value = {"costs_amt": 0.5, "battery2_soc_factor": 0.8}
            await adapter.update_data()
            client.return_value.reset_mock()
            setattr(settings, field, value)
            solution.return_value = {"costs_amt": 0.4}
            await adapter.update_data()
        topics = [c.args[0] for c in client.return_value.publish.call_args_list]
        assert f"{settings.base_topic}/eos_costs_amt/state" in topics
        assert not [topic for topic in topics if "battery2" in topic]

    @pytest.mark.asyncio
    async def test_publishes_everything_by_default(self, adapter, publisher):
        await adapter.update_data()
        assert self._object_ids(publisher) == [
            "eos_costs_amt",
            "eos_grid_wh",
            "eos_battery1",
            "eos_ev11",
            "eos_last_update",
        ]
        publisher.publish_entity.assert_any_call(
            "eos_battery1", "self_consumption", {"operation_mode_factor": 1.0}
        )
        last = publisher.publish_entity.call_args_list[-1]
        assert last.kwargs["discovery"] == {"device_class": "timestamp"}
        assert to_datetime(last.args[1]) is not None

    @pytest.mark.asyncio
    async def test_last_update_is_the_time_of_a_run(self, adapter, publisher):
        """Between two runs only instructions are sent, the solution values stay as they are."""
        adapter.ems.stage.return_value = EnergyManagementStage.INSTRUCTION_DISPATCH
        with patch("akkudoktoreos.adapter.mqtt.active_solution_values", return_value={}):
            await adapter.update_data()
        assert self._object_ids(publisher) == ["eos_battery1", "eos_ev11"]

    @pytest.mark.asyncio
    async def test_no_last_update_without_published_values(self, adapter, publisher):
        adapter.config.adapter.mqtt.solution_keys = ["unknown"]
        adapter.config.adapter.mqtt.device_ids = []
        await adapter.update_data()
        publisher.publish_entity.assert_not_called()

    @pytest.mark.asyncio
    async def test_publishes_selected_keys_and_devices(self, adapter, publisher):
        adapter.config.adapter.mqtt.solution_keys = ["costs_amt"]
        adapter.config.adapter.mqtt.device_ids = ["ev11"]
        await adapter.update_data()
        assert self._object_ids(publisher) == ["eos_costs_amt", "eos_ev11", "eos_last_update"]

    @pytest.mark.asyncio
    async def test_publishes_only_at_control_dispatch(self, adapter, publisher):
        adapter.ems.stage.return_value = EnergyManagementStage.DATA_ACQUISITION
        await adapter.update_data()
        publisher.publish_entity.assert_not_called()

    @pytest.mark.asyncio
    async def test_not_selected_closes_the_connection(self, adapter):
        adapter.config.adapter.provider = ["HomeAssistant"]
        publisher = MagicMock()
        adapter._publisher = publisher
        await adapter.update_data()
        publisher.stop.assert_called_once()
        publisher.publish_entity.assert_not_called()
        assert adapter._publisher is None

    def test_equal_settings_from_new_instance_reuse_publisher(self, adapter):
        # The config rebuilds its models on every change; equal values must not reconnect.
        first = adapter._get_publisher(MQTTAdapterCommonSettings(host="broker"))
        assert adapter._get_publisher(MQTTAdapterCommonSettings(host="broker")) is first

    def test_changed_filters_keep_connection(self, adapter):
        settings = MQTTAdapterCommonSettings(host="broker")
        first = adapter._get_publisher(settings)
        settings.device_ids = ["battery1"]
        assert adapter._get_publisher(settings) is first

    def test_publishes_to_homeassistant(self, adapter, config_eos):
        config_eos.set_nested_value("adapter/provider", ["MQTT"])
        config_eos.adapter.mqtt.host = "broker"
        assert adapter.publishes_to_homeassistant("costs_amt")  # first run: before any connect
        assert not adapter.publishes_to_homeassistant("date_time")
        config_eos.adapter.mqtt.device_ids = ["battery1"]
        assert adapter.publishes_to_homeassistant("battery1", device=True)
        assert not adapter.publishes_to_homeassistant("ev11", device=True)
        adapter._get_publisher(config_eos.adapter.mqtt)
        with patch.object(MQTTPublisher, "failing", new=True):
            assert not adapter.publishes_to_homeassistant("costs_amt")
        config_eos.adapter.mqtt.homeassistant_discovery = False
        assert not adapter.publishes_to_homeassistant("costs_amt")
        config_eos.adapter.mqtt.homeassistant_discovery = True
        config_eos.set_nested_value("adapter/provider", ["HomeAssistant"])
        assert not adapter.publishes_to_homeassistant("costs_amt")

    @pytest.mark.parametrize("token, publishes", [(None, False), ("t", True)])
    def test_publishes_to_homeassistant_without_host(
        self, adapter, config_eos, monkeypatch, token, publishes
    ):
        # Without host and Supervisor the publisher fails before connecting: the Home
        # Assistant adapter must write the entities already in the first run.
        config_eos.set_nested_value("adapter/provider", ["MQTT"])
        config_eos.adapter.mqtt.host = None
        if token is None:
            monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        else:
            monkeypatch.setenv("SUPERVISOR_TOKEN", token)
        assert adapter.publishes_to_homeassistant("costs_amt") is publishes

    def test_changed_settings_reconnect(self, adapter):
        settings = MQTTAdapterCommonSettings(host="broker")
        with patch("paho.mqtt.client.Client") as client_cls:
            first = adapter._get_publisher(settings)
            first.publish_entity("eos_x", 1)
            settings.host = "other"  # changed in place, as the config does
            second = adapter._get_publisher(settings)
        assert second is not first
        assert second.settings.host == "other"
        client_cls.return_value.disconnect.assert_called_once()
        client_cls.return_value.loop_stop.assert_called_once()


@pytest.mark.asyncio
async def test_each_entity_delivered_once(config_eos):
    """Home Assistant adapter, then MQTT adapter, as the container runs them."""
    config_eos.set_nested_value("adapter/provider", ["HomeAssistant", "MQTT"])
    ha = config_eos.adapter.homeassistant
    ha.solution_entity_ids = ["sensor.eos_costs_amt", "sensor.eos_grid_wh"]
    ha.device_instruction_entity_ids = ["sensor.eos_battery1", "sensor.eos_ev11"]
    config_eos.adapter.mqtt.host = "broker"
    config_eos.adapter.mqtt.solution_keys = ["costs_amt"]
    config_eos.adapter.mqtt.device_ids = ["battery1"]
    ems = MagicMock()
    ems.stage.return_value = EnergyManagementStage.CONTROL_DISPATCH
    values = {"costs_amt": 0.5, "grid_wh": 1.0}
    states = {
        "battery1": ("idle", {"operation_mode_factor": 0.0}),
        "ev11": ("idle", {"operation_mode_factor": 0.0}),
    }
    with (
        patch("akkudoktoreos.adapter.homeassistant.active_solution_values", return_value=values),
        patch("akkudoktoreos.adapter.homeassistant.active_instruction_states", return_value=states),
        patch("akkudoktoreos.adapter.mqtt.active_solution_values", return_value=values),
        patch("akkudoktoreos.adapter.mqtt.active_instruction_states", return_value=states),
        patch.object(HomeAssistantAdapter, "set_entity_state") as set_state,
        patch("paho.mqtt.client.Client") as client_cls,
    ):
        for provider in get_adapter().providers:
            object.__setattr__(provider, "ems", ems)
        MQTTAdapter()._publisher = None  # the provider is a singleton
        await get_adapter().update_data()
        MQTTAdapter().stop()
    rest = sorted(c.args[0] for c in set_state.call_args_list)
    mqtt_states = sorted(
        c.args[0]
        for c in client_cls.return_value.publish.call_args_list
        if c.args[0].endswith("/state")
    )
    assert rest == ["sensor.eos_ev11", "sensor.eos_grid_wh"]
    # eos_last_update is MQTT only: the Home Assistant adapter has no such entity.
    assert mqtt_states == [
        "eos/eos_battery1/state",
        "eos/eos_costs_amt/state",
        "eos/eos_last_update/state",
    ]
