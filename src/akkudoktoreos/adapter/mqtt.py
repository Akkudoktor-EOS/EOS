"""MQTT adapter: publishes the plan to an MQTT broker, with Home Assistant discovery."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import time
from typing import TYPE_CHECKING, Any, NamedTuple, Optional, override

import requests
from loguru import logger
from pydantic import Field, PrivateAttr, field_validator

from akkudoktoreos.adapter.adapterabc import AdapterProvider
from akkudoktoreos.adapter.dispatch import (
    DISPATCH_STAGES,
    active_instruction_states,
    active_solution_values,
    clean_value,
)
from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.utils.datetimeutil import to_datetime

if TYPE_CHECKING:  # paho is imported on the first connect, only when MQTT is used
    import paho.mqtt.client as mqtt
    from paho.mqtt.properties import Properties
    from paho.mqtt.reasoncodes import ReasonCode

# Base topic of a single EOS instance; also the node ID of its discovery topics.
DEFAULT_BASE_TOPIC = "eos"


class MQTTAdapterCommonSettings(SettingsBaseModel):
    """Common settings for the MQTT adapter."""

    host: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "MQTT broker host name or IP address, without scheme and port. If unset, the "
                "broker of the Home Assistant Supervisor MQTT service is used."
            ),
            "examples": ["core-mosquitto"],
        },
    )
    port: Optional[int] = Field(
        default=None,
        ge=1,
        le=65535,
        json_schema_extra={
            "description": (
                "MQTT broker port (default 1883). Ignored without 'host': the Supervisor "
                "provides the port."
            ),
            "examples": [1883],
        },
    )
    username: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "MQTT username. Ignored without 'host': the Supervisor provides the login."
            ),
            "examples": ["mqtt_user"],
        },
    )
    password: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "MQTT password. Ignored without 'host': the Supervisor provides the login."
            ),
            "examples": ["secret"],
        },
    )
    discovery_prefix: str = Field(
        default="homeassistant",
        # no MQTT wildcards; no trailing "/": Home Assistant ignores "<prefix>//sensor/..."
        pattern=r"^[^#+]*[^#+/]$",
        json_schema_extra={
            "description": "Home Assistant MQTT discovery prefix.",
            "examples": ["homeassistant"],
        },
    )
    base_topic: str = Field(
        default=DEFAULT_BASE_TOPIC,
        pattern=r"^[^#+]+$",  # no MQTT wildcards
        json_schema_extra={
            "description": (
                "Base topic for state topics. It also sets the node ID of the Home Assistant "
                "discovery topics and the unique IDs, so EOS instances with different base "
                "topics on one broker get separate entities."
            ),
            "examples": ["eos"],
        },
    )
    homeassistant_discovery: bool = Field(
        default=True,
        json_schema_extra={
            "description": (
                "Publish Home Assistant MQTT discovery messages. While set, the Home Assistant "
                "adapter does not write the entities published here through the Home Assistant "
                "API, unless the broker is unreachable or refuses the login. "
                "Unset it for a broker Home Assistant does not use."
            ),
            "examples": [True],
        },
    )
    solution_keys: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Optimization solution keys to publish, e.g. 'costs_amt'. If unset, all keys "
                "of the solution are published (except 'date_time'). An empty list publishes none."
            ),
            "examples": [["costs_amt", "grid_consumption_energy_wh"]],
        },
    )
    device_ids: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Device (resource) IDs whose instructions are published. If unset, the "
                "instructions of all devices are published. An empty list publishes none."
            ),
            "examples": [["battery1", "ev11"]],
        },
    )

    @field_validator("host", mode="after")
    @classmethod
    def validate_host(cls, value: Optional[str]) -> Optional[str]:
        """Reject malformed host names; no DNS lookup, the broker may be down at startup.

        A URL or ``host:port`` would only show up at runtime as an unreachable broker, hidden
        by the fallback of the Home Assistant adapter to its API.

        Raises:
            ValueError: The host contains whitespace, ``/`` or a ``:`` outside an IPv6
                address, or is no valid host name.
        """
        if value is None:
            return value
        error = (
            f"Not a valid MQTT broker host: '{value}'. Give only the host name or IP address, "
            "without scheme or path, and put the port into 'port'."
        )
        if any(char.isspace() for char in value) or "/" in value:
            raise ValueError(error)
        if ":" in value:
            try:
                ipaddress.IPv6Address(value)
            except ValueError as ex:
                raise ValueError(error) from ex
            return value
        try:
            value.encode("idna")
        except UnicodeError as ex:
            raise ValueError(error) from ex
        return value


def broker_known(settings: MQTTAdapterCommonSettings) -> bool:
    """Whether a broker can be resolved: a configured host or the Supervisor.

    Args:
        settings: MQTT adapter settings.
    """
    return bool(settings.host) or bool(os.environ.get("SUPERVISOR_TOKEN"))


def resolve_broker(settings: MQTTAdapterCommonSettings) -> dict[str, Any]:
    """Resolve the MQTT broker connection data.

    A configured ``host`` is used with the configured ``port``, ``username`` and
    ``password``. Without a configured host, the broker of the Home Assistant Supervisor
    MQTT service is used with the port and login the Supervisor provides; the configured
    ``port``, ``username`` and ``password`` are then ignored.

    Args:
        settings: MQTT adapter settings.

    Returns:
        Mapping with the keys ``host``, ``port``, ``username`` and ``password``.

    Raises:
        RuntimeError: No host is configured and ``SUPERVISOR_TOKEN`` is not set.
        requests.RequestException: The Supervisor lookup failed.
    """
    if settings.host:
        return {
            "host": settings.host,
            "port": settings.port or 1883,
            "username": settings.username,
            "password": settings.password,
        }
    if not broker_known(settings):
        raise RuntimeError("No MQTT host configured and no SUPERVISOR_TOKEN available.")
    token = os.environ["SUPERVISOR_TOKEN"]
    response = requests.get(
        "http://supervisor/services/mqtt",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )
    response.raise_for_status()
    data = response.json()["data"]
    return {
        "host": data["host"],
        "port": data.get("port") or 1883,
        "username": data.get("username"),
        "password": data.get("password"),
    }


# Discovery fields by EOS solution key suffix (see optimization.py): unit and state
# class give Home Assistant history graphs and long-term statistics.
_SUFFIX_FIELDS: dict[str, dict[str, Any]] = {
    "_energy_wh": {
        "unit_of_measurement": "Wh",
        "state_class": "measurement",
        "suggested_display_precision": 0,
    },
    "_amt": {"state_class": "measurement", "suggested_display_precision": 2},
    "_factor": {"state_class": "measurement"},
}


# Entity with the time of the last run that published values.
LAST_UPDATE_OBJECT_ID = "eos_last_update"


def discovery_node_id(base_topic: str) -> str:
    """Return the Home Assistant discovery node ID of an EOS instance.

    The node ID keeps the discovery topics and unique IDs of EOS instances with different
    base topics apart. The default base topic ``eos`` gives the node ID ``eos``.

    Args:
        base_topic: Base topic of the state topics, e.g. ``eos`` or ``site/eos``.

    Returns:
        The base topic with every character other than letters, digits, ``_`` and ``-``
        replaced by ``_``, as Home Assistant accepts in discovery topics.
    """
    return re.sub(r"[^a-zA-Z0-9_-]", "_", base_topic)


class SentMessage(NamedTuple):
    """A message handed to paho, which delivers it in the background."""

    client: mqtt.Client
    info: mqtt.MQTTMessageInfo


class MQTTPublisher:
    """Publishes entities to MQTT with Home Assistant discovery (QoS 1, retained)."""

    def __init__(self, settings: MQTTAdapterCommonSettings) -> None:
        self.settings = settings.model_copy()  # snapshot: the config object changes in place
        self._client: Optional[mqtt.Client] = None
        self._status_topic = f"{settings.base_topic}/status"
        self._node_id = discovery_node_id(settings.base_topic)
        # The default instance keeps the device of existing installations.
        self._device_name = "Akkudoktor EOS"
        if settings.base_topic != DEFAULT_BASE_TOPIC:
            self._device_name = f"Akkudoktor EOS ({settings.base_topic})"
        self._retry_after = 0.0
        self._refused = False  # set on paho's thread by a failed CONNACK
        # Set on paho's thread when a connect attempt fails or the connection drops; cleared
        # on connect. While offline nothing is queued: retained values are republished by
        # the next run, so a backlog of outdated values is useless.
        self._offline = False
        # No broker, or the broker refused the login; cleared by the next accepted connect.
        self._failed = False

    @property
    def failing(self) -> bool:
        """Whether publishing is known to fail: broker unreachable, login refused or no broker."""
        return self._offline or self._failed

    def stop(self) -> None:
        """Disconnect from the broker and stop the network thread."""
        if self._client is not None:
            self._pub(self._client, self._status_topic, "offline")  # no last will on disconnect
            self._client.disconnect()
            self._client.loop_stop()
            self._client = None

    def _pub(self, client: mqtt.Client, topic: str, payload: str) -> mqtt.MQTTMessageInfo:
        return client.publish(topic, payload, qos=1, retain=True)

    def delivered(self, message: SentMessage) -> Optional[bool]:
        """Whether the broker got a message.

        Args:
            message: Message returned by ``publish_entity``, also of a former publisher.

        Returns:
            True if the broker confirmed it, None if it is still queued, False if it is lost
            because its connection was closed or the broker refused the login.
        """
        if message.info.is_published():
            return True
        return None if message.client is self._client and not self._refused else False

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: mqtt.ConnectFlags,
        reason: ReasonCode,
        props: Optional[Properties],
    ) -> None:
        if reason.is_failure:
            logger.error(f"MQTT broker refused connection: {reason}")
            self._retry_after = time.monotonic() + 60
            self._refused = True  # publish_entity drops the client (loop_stop not allowed here)
            self._failed = True
            client.disconnect()
            return
        if self._offline:
            logger.info("MQTT broker connected again")
        self._offline = False
        self._failed = False
        self._pub(client, self._status_topic, "online")

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: mqtt.DisconnectFlags,
        reason: ReasonCode,
        props: Optional[Properties],
    ) -> None:
        if reason.is_failure:
            self._set_offline(f"MQTT disconnected: {reason}")

    def _on_connect_fail(self, client: mqtt.Client, userdata: Any) -> None:
        self._set_offline("MQTT broker not reachable, retrying in the background")

    def _set_offline(self, message: str) -> None:
        if not self._offline:  # log once per outage, not on every retry
            logger.warning(message)
        self._offline = True

    def _connect(self) -> None:
        broker = resolve_broker(self.settings)
        broker["host"].encode("idna")  # a malformed name would end paho's thread unnoticed
        import paho.mqtt.client as mqtt

        client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
        if broker["username"]:
            client.username_pw_set(broker["username"], broker["password"])
        client.will_set(self._status_topic, "offline", qos=1, retain=True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_connect_fail = self._on_connect_fail
        client.reconnect_delay_set(max_delay=30)  # runs are dropped until reconnected
        # State of the previous client: its outage must not drop this run.
        self._offline = False
        # paho's thread connects/reconnects; QoS 1 publishes queue meanwhile (no blocking here)
        client.connect_async(broker["host"], broker["port"])
        client.loop_start()
        self._client = client

    def publish_entity(
        self,
        object_id: str,
        state: Any,
        attributes: Optional[dict[str, Any]] = None,
        discovery: Optional[dict[str, Any]] = None,
    ) -> Optional[SentMessage]:
        """Publish an entity with Home Assistant discovery.

        Sends the discovery configuration (if enabled), then the state and the
        attributes. An unchanged value gives unchanged messages, so Home Assistant sees no
        change and automations that react to the entity do not run again. Errors are logged
        and never raised, so an unreachable broker does not stop the energy management run.

        Args:
            object_id: Entity name in the topics, e.g. ``eos_battery1``. Home Assistant
                creates the entity ``sensor.<object_id>``.
            state: Entity state. ``None``, NaN and infinite values are sent as ``None``,
                which Home Assistant shows as unknown.
            attributes: Entity attributes.
            discovery: Further fields of the discovery configuration, e.g. a device class.

        Returns:
            The message with the state, or None if it was not sent, e.g. while the broker is
            unreachable. The broker may still not get it, see ``delivered``.
        """
        sent: Optional[SentMessage] = None
        try:
            if self._refused:  # re-resolve broker: supervisor credentials may have changed
                self._refused = False
                refused_client, self._client = self._client, None
                if refused_client is not None:
                    refused_client.loop_stop()
            if self._client is None:
                if time.monotonic() < self._retry_after:
                    return None
                try:
                    self._connect()
                except Exception:
                    # fixed 60 s back-off; bounds blocking resolve_broker to ~1 try/min
                    self._retry_after = time.monotonic() + 60
                    self._failed = True
                    raise
            client = self._client
            if client is None or self._offline:  # None only for mypy: set by _connect
                return None
            base = f"{self.settings.base_topic}/{object_id}"
            # every run: the retained config may have been cleared, e.g. to remove the entity
            if self.settings.homeassistant_discovery:
                # Node ID from the base topic: EOS instances on one broker get their own
                # entities. With the default base topic "eos" the unique ID stays
                # "akkudoktor_eos_eos_<key>" of existing installations.
                config = {
                    "unique_id": f"akkudoktor_{self._node_id}_{object_id}",
                    "default_entity_id": f"sensor.{object_id}",
                    "name": object_id.removeprefix("eos_").replace("_", " "),
                    "state_topic": f"{base}/state",
                    "json_attributes_topic": f"{base}/attributes",
                    "device": {
                        "identifiers": [f"akkudoktor_{self._node_id}"],
                        "name": self._device_name,
                        "manufacturer": "Akkudoktor",
                    },
                }
                if not isinstance(state, str):  # instruction entities have string states
                    config.update(
                        next((v for k, v in _SUFFIX_FIELDS.items() if object_id.endswith(k)), {})
                    )
                config.update(discovery or {})
                self._pub(
                    client,
                    f"{self.settings.discovery_prefix}/sensor/{self._node_id}/{object_id}/config",
                    json.dumps(config),
                )
            from paho.mqtt.enums import MQTTErrorCode

            state = clean_value(state)
            info = self._pub(client, f"{base}/state", "None" if state is None else str(state))
            # paho keeps the message and sends it once connected, but its is_published() raises
            # for a message that was queued without a connection, even after the delivery.
            info.rc = MQTTErrorCode.MQTT_ERR_SUCCESS
            sent = SentMessage(client, info)
            attrs = {k: clean_value(v) for k, v in (attributes or {}).items()}
            self._pub(client, f"{base}/attributes", json.dumps(attrs, default=str, allow_nan=False))
        except Exception as ex:
            logger.error(f"MQTT publish of {object_id} failed: {ex}")
        return sent


class MQTTAdapter(AdapterProvider):
    """Publishes the active solution values and device instructions to an MQTT broker."""

    _publisher: Optional[MQTTPublisher] = PrivateAttr(default=None)
    # Solution keys the broker got since the start of EOS, to send None once when the solution
    # drops one
    _published_solution_keys: set[str] = PrivateAttr(default_factory=set)
    # Solution key, whether the solution contained it, and its message without confirmation yet
    _unconfirmed: list[tuple[str, bool, SentMessage]] = PrivateAttr(default_factory=list)
    # Broker and topics the two above belong to
    _published_to: Optional[tuple[Any, ...]] = PrivateAttr(default=None)

    @override
    def provider_id(self) -> str:
        """Return the unique identifier for the adapter provider."""
        return "MQTT"

    @override
    async def update_data(self, force_enable: Optional[bool] = False) -> None:
        """Publish at control dispatch; close the connection when MQTT is not selected.

        Args:
            force_enable: If True, publish even if the provider is not selected.
        """
        if not force_enable and not self.enabled():
            async with self._adapter_lock:
                if self._publisher is not None:
                    # Waits for paho's network thread, see _publish
                    await asyncio.to_thread(self.stop)
            return
        await super().update_data(force_enable=force_enable)

    @override
    async def _update_data(self) -> None:
        if self.ems.stage() not in DISPATCH_STAGES:
            return
        # In a worker thread: closing a connection waits for paho's network thread
        publisher = await asyncio.to_thread(self._get_publisher, self.config.adapter.mqtt)
        keys_on_broker = self._keys_on_broker(publisher)
        solution_values = active_solution_values(self.ems)
        dropped: set[str] = set()
        if solution_values:  # none or outdated: keep the last values
            # e.g. no PV charge limit any more: the broker would keep the last one. Only once:
            # the discovery message would bring back an entity the user removed.
            dropped = keys_on_broker - solution_values.keys()
            solution_values.update(dict.fromkeys(sorted(dropped)))
        selected = {key: value for key, value in solution_values.items() if self._selected(key)}
        entities: list[tuple[str, Any, Optional[dict[str, Any]]]] = [
            (f"eos_{key}", value, None) for key, value in selected.items()
        ]
        entities += [
            (f"eos_{device_id}", state, attributes)
            for device_id, (state, attributes) in active_instruction_states(self.ems).items()
            if self._selected(device_id, device=True)
        ]
        messages = await asyncio.to_thread(self._publish, publisher, entities)
        self._unconfirmed += [
            (key, key not in dropped, message)
            for key, message in zip(selected, messages)
            if message is not None
        ]

    def _keys_on_broker(self, publisher: MQTTPublisher) -> set[str]:
        """Return the solution keys with a value on the broker and no message still queued.

        The broker answers after the run that sent a message, so its deliveries are taken over
        here, at the next run. A lost message changes nothing: a lost None is sent again. A key
        with a queued message waits for a later run: until the broker accepts the login, paho
        can send a None ahead of an older value, which would then stay. With another broker or
        other topics nothing was sent there yet. After a change of the login only, the broker
        still has the values.

        Args:
            publisher: The publisher of this run.
        """
        settings = publisher.settings
        target = (settings.host, settings.port, settings.base_topic, settings.discovery_prefix)
        if target != self._published_to:
            self._published_to = target
            self._published_solution_keys = set()
            self._unconfirmed = []
        queued: list[tuple[str, bool, SentMessage]] = []
        for key, in_solution, message in self._unconfirmed:
            delivered = publisher.delivered(message)
            if delivered is None:
                queued.append((key, in_solution, message))
            elif delivered and in_solution:
                self._published_solution_keys.add(key)
            elif delivered:
                self._published_solution_keys.discard(key)
        self._unconfirmed = queued
        return self._published_solution_keys - {key for key, _, _ in queued}

    def _publish(
        self,
        publisher: MQTTPublisher,
        entities: list[tuple[str, Any, Optional[dict[str, Any]]]],
    ) -> list[Optional[SentMessage]]:
        """Publish entities; called in a worker thread while ``_adapter_lock`` is held.

        Asking the Supervisor for the broker and closing a connection wait for up to several
        seconds. On the event loop they would stop the REST API and all other tasks meanwhile.

        Args:
            publisher: MQTT publisher.
            entities: Object ID, state and attributes of each entity.

        Returns:
            The message of each entity, None for one that was not sent.
        """
        messages = [
            publisher.publish_entity(object_id, state, attributes)
            for object_id, state, attributes in entities
        ]
        # Not between two runs: the solution values on the broker are those of the last run.
        if entities and self.ems.stage() == EnergyManagementStage.CONTROL_DISPATCH:
            # The time of the run in its own entity, not in the attributes of the others:
            # a time stamp there would change every entity at every run (#1735).
            publisher.publish_entity(
                LAST_UPDATE_OBJECT_ID,
                to_datetime(in_timezone="UTC", as_string=True),
                discovery={"device_class": "timestamp"},
            )
        return messages

    def _selected(self, key: str, device: bool = False) -> bool:
        """Whether a solution key or device ID is published (filters, not ``date_time``)."""
        settings = self.config.adapter.mqtt
        if device:
            return settings.device_ids is None or key in settings.device_ids
        # date_time: the interval start, not a solution value
        return key != "date_time" and (
            settings.solution_keys is None or key in settings.solution_keys
        )

    def publishes_to_homeassistant(self, key: str, device: bool = False) -> bool:
        """Whether this adapter delivers an entity to Home Assistant, unless known to fail.

        Not yet connected counts as delivering: the Home Assistant adapter runs first, and
        entities it writes before the first discovery would take the entity IDs. Without a
        configured host and without the Supervisor the publisher fails before connecting, so
        this does not count as delivering.

        Args:
            key: Solution key, e.g. ``costs_amt``, or device ID, e.g. ``battery1``.
            device: Whether ``key`` is a device ID.
        """
        return (
            self.enabled()
            and self.config.adapter.mqtt.homeassistant_discovery
            and broker_known(self.config.adapter.mqtt)
            and (self._publisher is None or not self._publisher.failing)
            and self._selected(key, device)
        )

    def _get_publisher(self, settings: MQTTAdapterCommonSettings) -> MQTTPublisher:
        """Return the publisher, rebuilt when the connection settings changed (e.g. in EOSdash)."""
        # model_dump: model equality also compares private attributes (e.g. a per-instance uuid)
        filters = {"solution_keys", "device_ids"}  # read per run, no reconnect needed
        if self._publisher is not None and self._publisher.settings.model_dump(
            exclude=filters
        ) != settings.model_dump(exclude=filters):
            logger.info("MQTT settings changed, reconnecting")
            self.stop()
        if self._publisher is None:
            self._publisher = MQTTPublisher(settings)
        return self._publisher

    def stop(self) -> None:
        """Close the MQTT connection, if any."""
        if self._publisher is None:
            return
        try:
            self._publisher.stop()
        except Exception as ex:
            logger.warning(f"MQTT disconnect failed: {ex}")
        self._publisher = None
