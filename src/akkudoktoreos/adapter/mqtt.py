"""MQTT adapter: publishes the plan to an MQTT broker, with Home Assistant discovery."""

from __future__ import annotations

import json
import math
import os
import time
from typing import TYPE_CHECKING, Any, Optional

import requests
from loguru import logger
from pydantic import Field, PrivateAttr, field_validator

from akkudoktoreos.adapter.adapterabc import AdapterProvider
from akkudoktoreos.adapter.dispatch import (
    active_instruction_states,
    active_solution_values,
)
from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.utils.datetimeutil import to_datetime

if TYPE_CHECKING:  # paho is imported on the first connect, only when MQTT is used
    import paho.mqtt.client as mqtt
    from paho.mqtt.properties import Properties
    from paho.mqtt.reasoncodes import ReasonCode


class MQTTAdapterCommonSettings(SettingsBaseModel):
    """Common settings for the MQTT adapter."""

    host: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "description": "MQTT broker host. If unset, the Home Assistant supervisor MQTT service is used.",
            "examples": ["core-mosquitto"],
        },
    )
    port: Optional[int] = Field(
        default=None,
        ge=1,
        le=65535,
        json_schema_extra={"description": "MQTT broker port (default 1883).", "examples": [1883]},
    )
    username: Optional[str] = Field(
        default=None,
        json_schema_extra={"description": "MQTT username.", "examples": ["mqtt_user"]},
    )
    password: Optional[str] = Field(
        default=None,
        json_schema_extra={"description": "MQTT password.", "examples": ["secret"]},
    )
    discovery_prefix: str = Field(
        default="homeassistant",
        pattern=r"^[^#+]+$",  # no MQTT wildcards
        json_schema_extra={
            "description": "Home Assistant MQTT discovery prefix.",
            "examples": ["homeassistant"],
        },
    )
    base_topic: str = Field(
        default="eos",
        pattern=r"^[^#+]+$",  # no MQTT wildcards
        json_schema_extra={"description": "Base topic for state topics.", "examples": ["eos"]},
    )
    homeassistant_discovery: bool = Field(
        default=True,
        json_schema_extra={
            "description": (
                "Publish Home Assistant MQTT discovery messages. While set, the Home Assistant "
                "adapter does not write the entities published here through the Home Assistant "
                "API, unless the broker is unreachable. "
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
                "of the solution are published (except 'date_time')."
            ),
            "examples": [["costs_amt", "grid_consumption_energy_wh"]],
        },
    )
    device_ids: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Device (resource) IDs whose instructions are published. If unset, the "
                "instructions of all devices are published."
            ),
            "examples": [["battery1", "ev11"]],
        },
    )

    @field_validator("host", mode="after")
    @classmethod
    def validate_host(cls, value: Optional[str]) -> Optional[str]:
        """Reject malformed host names; no DNS lookup, the broker may be down at startup."""
        if value is not None:
            try:
                value.encode("idna")
            except UnicodeError as ex:
                raise ValueError(f"Not a valid MQTT broker host: '{value}'") from ex
        return value


def resolve_broker(settings: MQTTAdapterCommonSettings) -> dict[str, Any]:
    """Resolve the MQTT broker connection data.

    Explicitly configured settings win. Without a configured host, the broker of the
    Home Assistant Supervisor MQTT service is used.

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
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise RuntimeError("No MQTT host configured and no SUPERVISOR_TOKEN available.")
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


def _clean(value: Any) -> Any:
    """Numpy scalar -> python; NaN/inf -> None (invalid JSON / meaningless state)."""
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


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


class MQTTPublisher:
    """Publishes entities to MQTT with Home Assistant discovery (QoS 1, retained)."""

    def __init__(self, settings: MQTTAdapterCommonSettings) -> None:
        self.settings = settings.model_copy()  # snapshot: the config object changes in place
        self._client: Optional[mqtt.Client] = None
        self._status_topic = f"{settings.base_topic}/status"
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

    def _pub(self, client: mqtt.Client, topic: str, payload: str) -> None:
        client.publish(topic, payload, qos=1, retain=True)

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
        self, object_id: str, state: Any, attributes: Optional[dict[str, Any]] = None
    ) -> None:
        """Publish an entity with Home Assistant discovery.

        Sends the discovery configuration (if enabled), then the state and the
        attributes (plus ``updated_at``). Errors are logged and never raised, so an
        unreachable broker does not stop the energy management run.

        Args:
            object_id: Entity name in the topics, e.g. ``eos_battery1``. Home Assistant
                creates the entity ``sensor.<object_id>``.
            state: Entity state. ``None``, NaN and infinite values are sent as ``None``,
                which Home Assistant shows as unknown.
            attributes: Entity attributes.
        """
        try:
            if self._refused:  # re-resolve broker: supervisor credentials may have changed
                self._refused = False
                refused_client, self._client = self._client, None
                if refused_client is not None:
                    refused_client.loop_stop()
            if self._client is None:
                if time.monotonic() < self._retry_after:
                    return
                try:
                    self._connect()
                except Exception:
                    # fixed 60 s back-off; bounds blocking resolve_broker to ~1 try/min
                    self._retry_after = time.monotonic() + 60
                    self._failed = True
                    raise
            client = self._client
            if client is None or self._offline:  # None only for mypy: set by _connect
                return
            base = f"{self.settings.base_topic}/{object_id}"
            # every run: the retained config may have been cleared, e.g. to remove the entity
            if self.settings.homeassistant_discovery:
                config = {
                    "unique_id": f"akkudoktor_eos_{object_id}",
                    "default_entity_id": f"sensor.{object_id}",
                    "name": object_id.removeprefix("eos_").replace("_", " "),
                    "state_topic": f"{base}/state",
                    "json_attributes_topic": f"{base}/attributes",
                    "device": {
                        "identifiers": ["akkudoktor_eos"],
                        "name": "Akkudoktor EOS",
                        "manufacturer": "Akkudoktor",
                    },
                }
                if not isinstance(state, str):  # instruction entities have string states
                    config.update(
                        next((v for k, v in _SUFFIX_FIELDS.items() if object_id.endswith(k)), {})
                    )
                self._pub(
                    client,
                    f"{self.settings.discovery_prefix}/sensor/eos/{object_id}/config",
                    json.dumps(config),
                )
            state = _clean(state)
            self._pub(client, f"{base}/state", "None" if state is None else str(state))
            attrs = {k: _clean(v) for k, v in (attributes or {}).items()}
            attrs["updated_at"] = to_datetime(in_timezone="UTC", as_string=True)
            self._pub(client, f"{base}/attributes", json.dumps(attrs, default=str, allow_nan=False))
        except Exception as ex:
            logger.error(f"MQTT publish of {object_id} failed: {ex}")


class MQTTAdapter(AdapterProvider):
    """Publishes the active solution values and device instructions to an MQTT broker."""

    _publisher: Optional[MQTTPublisher] = PrivateAttr(default=None)

    def provider_id(self) -> str:
        """Return the unique identifier for the adapter provider."""
        return "MQTT"

    async def update_data(self, force_enable: Optional[bool] = False) -> None:
        """Publish at control dispatch; close the connection when MQTT is not selected.

        Args:
            force_enable: If True, publish even if the provider is not selected.
        """
        if not force_enable and not self.enabled():
            self.stop()
            return
        await super().update_data(force_enable=force_enable)

    async def _update_data(self) -> None:
        if self.ems.stage() != EnergyManagementStage.CONTROL_DISPATCH:
            return
        publisher = self._get_publisher(self.config.adapter.mqtt)
        for key, value in active_solution_values(self.ems).items():
            if self._selected(key):
                publisher.publish_entity(f"eos_{key}", value)
        for device_id, (state, attributes) in active_instruction_states(self.ems).items():
            if self._selected(device_id, device=True):
                publisher.publish_entity(f"eos_{device_id}", state, attributes)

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
        entities it writes before the first discovery would take the entity IDs.

        Args:
            key: Solution key, e.g. ``costs_amt``, or device ID, e.g. ``battery1``.
            device: Whether ``key`` is a device ID.
        """
        return (
            self.enabled()
            and self.config.adapter.mqtt.homeassistant_discovery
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
