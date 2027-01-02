"""Home Assistant adapter."""

import asyncio
import threading
import time
from functools import partial
from typing import Any, Callable, NamedTuple, Optional, Union, get_args, override

import requests
from loguru import logger
from pydantic import BaseModel, Field, PrivateAttr, computed_field, field_validator
from urllib3.exceptions import ConnectTimeoutError

from akkudoktoreos.adapter.adapterabc import AdapterProvider
from akkudoktoreos.adapter.dispatch import (
    active_instruction_states,
    active_solution_values,
    plan_status,
)
from akkudoktoreos.adapter.mqtt import MQTTAdapter
from akkudoktoreos.config.homeassistantaccess import (
    HomeAssistantAccessSettings,
    homeassistant_api,
)
from akkudoktoreos.core.coreabc import documentation_mode, get_adapter
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.utils.datetimeutil import to_datetime

HOMEASSISTANT_ENTITY_ID_PREFIX = "sensor.eos_"
PLAN_STATUS_ENTITY_ID = "sensor.akkudoktor_eos_plan_status"
PLAN_STATUS_OWNER_KEY = "eos_plan_status_source"
PLAN_STATUS_OWNER_VALUE = "akkudoktoreos"

# Time [s] the list of Home Assistant entity IDs is reused. The configuration lists them on
# every read; each fresh list is a request for all Home Assistant states.
ENTITY_IDS_TTL_S = 60.0
# Time [s] a failed request for the entity IDs is not repeated.
ENTITY_IDS_FAILURE_TTL_S = 30.0

# Factor from each Home Assistant unit to the unit EOS stores.
_UNIT_FACTORS: dict[str, dict[str, float]] = {
    "W": {"W": 1.0, "kW": 1000.0, "MW": 1_000_000.0},
    "Wh": {"Wh": 1.0, "kWh": 1000.0, "MWh": 1_000_000.0},
    "kW": {"W": 0.001, "kW": 1.0, "MW": 1000.0, "Wp": 0.001, "kWp": 1.0, "MWp": 1000.0},
    "kWh": {"Wh": 0.001, "kWh": 1.0, "MWh": 1000.0},
    "factor": {"%": 0.01, "factor": 1.0},
}
_TEMPERATURE_TO_DEGC: dict[str, Callable[[float], float]] = {
    "°C": lambda v: v,
    "°F": lambda v: (v - 32.0) * 5.0 / 9.0,
    "K": lambda v: v - 273.15,
}


def convert_to_expected_unit(value: float, unit: Optional[str], expected_unit: str) -> float:
    """Convert a Home Assistant reading to the unit EOS stores.

    Args:
        value: The reading.
        unit: The ``unit_of_measurement`` of the entity. ``None`` or empty: the reading is
            taken to be in ``expected_unit`` already.
        expected_unit: One of ``"W"``, ``"Wh"``, ``"kW"``, ``"kWh"``, ``"degC"`` or ``"factor"``.

    Returns:
        The reading in ``expected_unit``.

    Raises:
        ValueError: If ``unit`` cannot be converted to ``expected_unit``.
    """
    if not unit:
        return value
    if expected_unit == "degC":
        if unit in _TEMPERATURE_TO_DEGC:
            return _TEMPERATURE_TO_DEGC[unit](value)
    elif unit in _UNIT_FACTORS.get(expected_unit, {}):
        return value * _UNIT_FACTORS[expected_unit][unit]
    raise ValueError(f"Unit '{unit}' cannot be converted to '{expected_unit}'.")


# Settings in kW or kWh. The end of the name does not tell it: prices end with _kwh, too.
_KILO_SETTINGS: dict[str, str] = {
    "peakpower": "kW",
    "nominal_total_peakpower_kw": "kW",
    "calibration_prior_kwh": "kWh",
    "frost_energy_per_defrost_kwh": "kWh",
    "loadakkudoktor_year_energy_kwh": "kWh",
}

# Entities of settings whose unit is unknown and that were already reported.
_reported_units: set[tuple[str, str, str]] = set()


def _convert_config_value(
    config_key: str, entity_id: str, value: Union[bool, float, str], unit: Optional[str]
) -> Union[bool, float, str]:
    """Convert the value of an entity to the unit of a setting in W, Wh, kW or kWh.

    A unit that cannot be converted is reported once.

    Args:
        config_key: The path of the setting.
        entity_id: The entity, for the warning.
        value: The value of the entity.
        unit: The unit of the entity, ``None`` if it has none.

    Returns:
        The value in the unit of the setting. The value of any other setting, a value without a
        unit or with one that cannot be converted, and one that is not a number are returned
        unchanged.
    """
    # An item of a list is in the unit of the list, e.g. load_profile_power_w/1. A list index may
    # carry a sign, e.g. load_profile_power_w/-1 for the last item, so strip "+" and "-" as well.
    setting = config_key.rstrip("/+-0123456789")
    if setting.endswith(("_w", "/inverter_paco")):
        expected_unit = "W"
    elif setting.endswith("_wh"):
        expected_unit = "Wh"
    else:
        expected_unit = _KILO_SETTINGS.get(setting.rpartition("/")[2], "")
    if not expected_unit or not unit or unit == expected_unit or isinstance(value, (bool, str)):
        return value
    # 2.01 kWh are 2009.9999999999998 Wh, but a capacity and inverter_paco are whole numbers.
    if expected_unit in ("kW", "kWh"):
        digits = 6
    else:
        digits = 3 if setting.endswith("_w") else 0
    try:
        return round(convert_to_expected_unit(value, unit, expected_unit), digits)
    except ValueError:
        if (config_key, entity_id, unit) not in _reported_units:
            _reported_units.add((config_key, entity_id, unit))
            logger.warning(
                f"Entity '{entity_id}' has the unit '{unit}', config key '{config_key}' is in "
                f"{expected_unit}: the value is not converted."
            )
        return value


def _is_boolean_setting(config: PydanticBaseModel, config_key: str) -> bool:
    """Whether an existing setting is on or off.

    Args:
        config: The configuration.
        config_key: The path of the setting.
    """
    current = config.get_nested_value(config_key)
    if current is not None:
        return isinstance(current, bool)
    # Not set: only the type of the field tells it, e.g. Optional[bool].
    group, _, name = config_key.strip("/").rpartition("/")
    parent = config.get_nested_value(group) if group else config
    field = type(parent).model_fields.get(name) if isinstance(parent, BaseModel) else None
    return field is not None and bool in get_args(field.annotation)


class HomeAssistantUnreachable(RuntimeError):
    """Home Assistant did not answer: the remaining requests of a stage are not sent."""


class _EntityIdsCache(NamedTuple):
    """The Home Assistant entity IDs, reused until ``expires_at`` (time.monotonic())."""

    expires_at: float
    entity_ids: list[str]


def _cannot_connect(error: requests.ConnectionError) -> bool:
    """Whether no connection could be established, unlike a connection broken in a request.

    requests wraps the urllib3 error, e.g. ``ConnectionError(MaxRetryError(reason=
    NewConnectionError))`` for a refused connection or an unknown host, but
    ``ConnectionError(ProtocolError("Connection aborted.", RemoteDisconnected))`` for a
    connection closed during the request.
    """
    if isinstance(error, requests.ConnectTimeout):
        return True
    cause: Any = error
    for _depth in range(5):  # The wrapping is shallow; stop on unexpected cycles
        for candidate in (cause, getattr(cause, "reason", None)):
            # NewConnectionError (also NameResolutionError) is a ConnectTimeoutError
            if isinstance(candidate, ConnectTimeoutError):
                return True
        args = getattr(cause, "args", ())
        if not args or not isinstance(args[0], BaseException):
            return False
        cause = args[0]
    return False


class HomeAssistantAdapterCommonSettings(HomeAssistantAccessSettings):
    """Common settings for the home assistant adapter."""

    config_entity_ids: Optional[dict[str, str]] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Mapping of EOS config keys to Home Assistant entity IDs.\n"
                "The config key has to be given by a ‘/’-separated path\n"
                "e.g. devices/batteries/battery1/profile_adjustment/nominal_capacity_wh\n"
                "Devices are addressed by their device_id. The setting must exist.\n"
                "For settings in W, Wh, kW or kWh, the unit of the entity is converted, e.g. from kW to W.\n"
                "A state such as on or off is only applied to a setting that is on or off."
            ),
            "examples": [
                {
                    "devices/batteries/battery1/profile_adjustment/nominal_capacity_wh": "sensor.battery1_capacity",
                }
            ],
        },
    )

    load_emr_entity_ids: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": "Entity ID(s) of load energy meter readings [kWh]",
            "examples": [
                ["sensor.load_energy_total_kwh"],
                ["sensor.load_emr1_kwh", "sensor.load_emr2_kwh"],
            ],
        },
    )

    grid_export_emr_entity_ids: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": "Entity ID(s) of export to grid energy meter readings [kWh]",
            "examples": [
                ["sensor.grid_export_energy_total_kwh"],
            ],
        },
    )

    grid_import_emr_entity_ids: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": "Entity ID(s) of import from grid energy meter readings [kWh]",
            "examples": [
                ["sensor.grid_import_energy_total_kwh"],
            ],
        },
    )

    pv_production_emr_entity_ids: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": "Entity ID(s) of PV production energy meter readings [kWh]",
            "examples": [
                ["sensor.pv_energy_total_kwh"],
                ["sensor.pv_emr1_kwh", "sensor.pv_emr2_kwh"],
            ],
        },
    )

    device_measurement_entity_ids: Optional[dict[str, str]] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Mapping of EOS device measurement keys to Home Assistant entity IDs. "
                "Registered keys such as 'battery1-soc-factor' are accepted; legacy "
                "underscore spellings are resolved when they uniquely match a registered key."
            ),
            "examples": [
                {
                    "ev11-soc-factor": "sensor.ev11_soc_factor",
                    "battery1-soc-factor": "sensor.battery1_soc_factor",
                }
            ],
        },
    )

    device_instruction_entity_ids: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Entity IDs for device (resource) instructions to be updated by EOS.\n"
                f"The device ids (resource ids) have to be prepended by '{HOMEASSISTANT_ENTITY_ID_PREFIX}' to build the entity_id.\n"
                f"E.g. The instruction for device id 'battery1' becomes the entity_id "
                f"'{HOMEASSISTANT_ENTITY_ID_PREFIX}battery1'."
            ),
            "examples": [
                [
                    f"{HOMEASSISTANT_ENTITY_ID_PREFIX}battery1",
                ]
            ],
        },
    )

    publish_plan_status: bool = Field(
        default=False,
        json_schema_extra={
            "description": (
                "Publish sensor.akkudoktor_eos_plan_status with plan validity, dispatch time and selected "
                "instructions in one snapshot. Automations must check its age and validity."
            )
        },
    )

    solution_entity_ids: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Entity IDs for optimization solution keys to be updated by EOS.\n"
                f"The solution keys have to be prepended by '{HOMEASSISTANT_ENTITY_ID_PREFIX}' to build the entity_id.\n"
                f"E.g. solution key 'battery1_idle_op_mode' becomes the entity_id "
                f"'{HOMEASSISTANT_ENTITY_ID_PREFIX}battery1_idle_op_mode'."
            ),
            "examples": [
                [
                    f"{HOMEASSISTANT_ENTITY_ID_PREFIX}battery1_idle_mode_mode",
                ]
            ],
        },
    )

    # Computed fields
    @computed_field  # type: ignore[prop-decorator]
    @property
    def homeassistant_entity_ids(self) -> list[str]:
        """Entity IDs available at Home Assistant."""
        if documentation_mode():
            # Documentation shows no runtime state.
            return []
        try:
            adapter_eos = get_adapter()
            provider = adapter_eos.provider_by_id("HomeAssistant")
        except Exception:
            return []
        if not isinstance(provider, HomeAssistantAdapter):
            raise TypeError("HomeAssistant provider must be a HomeAssistantAdapter")
        return provider.cached_homeassistant_entity_ids()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def eos_solution_entity_ids(self) -> list[str]:
        """Entity IDs for optimization solution available at EOS."""
        if documentation_mode():
            # Documentation shows no runtime state.
            return []
        try:
            adapter_eos = get_adapter()
            provider = adapter_eos.provider_by_id("HomeAssistant")
        except Exception:
            return []
        if not isinstance(provider, HomeAssistantAdapter):
            raise TypeError("HomeAssistant provider must be a HomeAssistantAdapter")
        try:
            result = provider.get_eos_solution_entity_ids()
        except Exception:
            return []
        return result

    @computed_field  # type: ignore[prop-decorator]
    @property
    def eos_device_instruction_entity_ids(self) -> list[str]:
        """Entity IDs for energy management instructions available at EOS."""
        if documentation_mode():
            # Documentation shows no runtime state.
            return []
        try:
            adapter_eos = get_adapter()
            provider = adapter_eos.provider_by_id("HomeAssistant")
        except Exception:
            return []
        if not isinstance(provider, HomeAssistantAdapter):
            raise TypeError("HomeAssistant provider must be a HomeAssistantAdapter")
        try:
            result = provider.get_eos_device_instruction_entity_ids()
        except Exception:
            return []
        return result

    # Validators
    @field_validator("solution_entity_ids", mode="after")
    @classmethod
    def validate_solution_entity_ids(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        if value is None:
            return None
        for entity_id in value:
            if not entity_id.startswith(HOMEASSISTANT_ENTITY_ID_PREFIX):
                raise ValueError(
                    f"Invalid optimization solution entity id '{entity_id}': prefix '{HOMEASSISTANT_ENTITY_ID_PREFIX}' expected."
                )
        return value

    @field_validator("device_instruction_entity_ids", mode="after")
    @classmethod
    def validate_device_instruction_entity_ids(
        cls, value: Optional[list[str]]
    ) -> Optional[list[str]]:
        if value is None:
            return None
        for entity_id in value:
            if not entity_id.startswith(HOMEASSISTANT_ENTITY_ID_PREFIX):
                raise ValueError(
                    f"Invalid instruction entity id '{entity_id}': prefix '{HOMEASSISTANT_ENTITY_ID_PREFIX}' expected."
                )
        return value


class HomeAssistantAdapter(AdapterProvider):
    _legacy_device_measurement_key_warning_emitted: bool = PrivateAttr(default=False)
    # (measurement key, entity ID, stored unit, channel unit) that were already reported.
    _reported_measurement_units: set[tuple[str, str, str, str]] = PrivateAttr(default_factory=set)
    # Solution keys a solution contained since the start of EOS, or that were warned about
    _known_solution_keys: set[str] = PrivateAttr(default_factory=set)
    # (monotonic expiry, entity IDs) of the last request for the entity IDs.
    _entity_ids_cache: Optional[_EntityIdsCache] = PrivateAttr(default=None)
    _entity_ids_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @classmethod
    @override
    def provider_id(cls) -> str:
        """Return the unique identifier for the adapter provider."""
        return "HomeAssistant"

    def _api_base_and_headers(self) -> tuple[str, dict[str, str]]:
        """Return the Home Assistant REST API base URL and request headers (``homeassistant_api``).

        Raises:
            RuntimeError: If no access token is available.
        """
        return homeassistant_api(self.config.adapter.homeassistant, "adapter.homeassistant")

    def get_homeassistant_entity_ids(self) -> list[str]:
        """Retrieve the available entity IDs from Home Assistant.

        Returns:
            list[str]: The available entity IDs, or [].

        Example:
            >>> entity_ids = get_homeassistant_entity_ids()
            >>> print(entity_ids)
            ["sensor.pv_all", "sensor.battery1_soc"]
        """
        base_url, headers = self._api_base_and_headers()

        entity_ids = []

        url = f"{base_url}/states"
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.ok:
            data = resp.json()
            entity_ids = [
                entity["entity_id"]
                for entity in data
                if not entity["entity_id"].startswith(HOMEASSISTANT_ENTITY_ID_PREFIX)
                and entity["entity_id"] != PLAN_STATUS_ENTITY_ID
            ]
            debug_msg = f"homeassistant_entity_ids: {entity_ids}"
            logger.debug(debug_msg)
        else:
            error_msg = f"Failed to read entity states: {resp.text}"
            logger.error(error_msg)
            raise ValueError(error_msg)

        return sorted(entity_ids)

    def cached_homeassistant_entity_ids(self) -> list[str]:
        """The available entity IDs, reused for ``ENTITY_IDS_TTL_S``.

        A failed request gives ``[]`` and is not repeated for ``ENTITY_IDS_FAILURE_TTL_S``, so
        an unreachable Home Assistant does not delay every read of the configuration.

        Returns:
            list[str]: The available entity IDs, or [].
        """
        with self._entity_ids_lock:
            cache = self._entity_ids_cache
            if cache is not None and time.monotonic() < cache.expires_at:
                return list(cache.entity_ids)
            try:
                entity_ids = self.get_homeassistant_entity_ids()
                ttl_s = ENTITY_IDS_TTL_S
            except Exception as e:
                logger.debug(f"Home Assistant entity IDs are not available: {e}")
                entity_ids = []
                ttl_s = ENTITY_IDS_FAILURE_TTL_S
            # From the end of the request: it may have waited for its timeout.
            self._entity_ids_cache = _EntityIdsCache(time.monotonic() + ttl_s, entity_ids)
            return list(entity_ids)

    async def _request[T](self, call: Callable[..., T], *args: Any) -> T:
        """Run a blocking Home Assistant request in a worker thread.

        The requests wait up to their timeout: on the event loop they would stop the REST API
        and all other tasks meanwhile.

        Raises:
            HomeAssistantUnreachable: If no connection to Home Assistant can be established,
                e.g. refused, unknown host or connect timeout. A read timeout or a connection
                broken during the request concerns only this request: the caller handles it
                like other errors of one entity.
        """
        try:
            return await asyncio.to_thread(call, *args)
        except requests.ConnectionError as e:
            if not _cannot_connect(e):
                raise  # Broken during the request, e.g. "Connection aborted": only this one
            raise HomeAssistantUnreachable(f"Home Assistant is not reachable: {e}") from e

    def _meter_groups(self) -> list[tuple[Optional[list[str]], str]]:
        """The configured meter entity IDs with the name of their measurement key list."""
        homeassistant = self.config.adapter.homeassistant
        return [
            (homeassistant.load_emr_entity_ids, "load_emr_keys"),
            (homeassistant.grid_export_emr_entity_ids, "grid_export_emr_keys"),
            (homeassistant.grid_import_emr_entity_ids, "grid_import_emr_keys"),
            (homeassistant.pv_production_emr_entity_ids, "pv_production_emr_keys"),
        ]

    def _register_meter_keys(self) -> None:
        """Register each meter entity ID as measurement key, e.g. in ``load_emr_keys``.

        The predictions use the readings stored under these keys, also those of former runs,
        so they are registered before Home Assistant is asked, also if it is not reachable.
        The key stays while the entity is configured: to stop using a meter, remove its
        entity ID from the adapter settings.
        """
        for entity_ids, keys_name in self._meter_groups():
            if not entity_ids:
                continue
            try:
                # One change under the configuration lock; it counts as a settings change.
                self.config.add_to_nested_list(f"measurement/{keys_name}", entity_ids)
            except Exception as e:
                # E.g. a measurement channel of another unit under the same key. The other
                # meters and the rest of the data acquisition go on.
                logger.error(f"Cannot register the meters {entity_ids} in {keys_name}: {e}")

    async def _read_energy_meters(self, entity_ids: Optional[list[str]]) -> None:
        """Read energy meter entities and store them under their entity ID.

        Args:
            entity_ids: The configured meter entity IDs.
        """
        if not entity_ids:
            return
        # A meter reading is a momentary value: energy is interpolated between readings, so
        # one stamped with the start of its slot would move the energy to an earlier time.
        measured_at = self.ems.observation_datetime
        for entity_id in entity_ids:
            try:
                measurement_value = await self._request(
                    self._read_measurement_value, entity_id, "kWh"
                )
                if measurement_value is not None:
                    await self.measurement.update_value(measured_at, entity_id, measurement_value)
            except HomeAssistantUnreachable:
                raise
            except Exception as e:
                logger.error(f"{e}")

    def _entity_id_from_solution_key(self, key: str) -> str:
        return HOMEASSISTANT_ENTITY_ID_PREFIX + key

    def get_eos_solution_entity_ids(self) -> list[str]:
        """Retrieve the available entity IDs for the EOS optimization solution.

        Returns:
            list[str]: The available entity IDs, or [].
        """
        solution_entity_ids = []
        try:
            optimization_solution_keys = self.config.optimization.keys
            for key in sorted(optimization_solution_keys):
                solution_entity_ids.append(self._entity_id_from_solution_key(key))
        except Exception:
            solution_entity_ids = []
        return solution_entity_ids

    @staticmethod
    def _resolve_device_measurement_key(measurement_key: str, registered_keys: set[str]) -> str:
        """Resolve a legacy underscore alias to one registered device measurement key."""
        if measurement_key in registered_keys:
            return measurement_key

        aliases = {key for key in registered_keys if key.replace("-", "_") == measurement_key}
        if len(aliases) == 1:
            return next(iter(aliases))
        if len(aliases) > 1:
            logger.warning(
                "Ambiguous legacy device measurement key '{}'; leaving it unchanged.",
                measurement_key,
            )
        return measurement_key

    def _entity_id_from_resource_id(self, resource_id: str) -> str:
        return HOMEASSISTANT_ENTITY_ID_PREFIX + resource_id

    def get_eos_device_instruction_entity_ids(self) -> list[str]:
        """Retrieve the available entity IDs for the EOS energy management plan instructions.

        Returns:
            list[str]: The available entity IDs, or [].
        """
        instruction_entity_ids = []
        plan = self.ems.plan()
        if plan:
            resource_ids = plan.get_resources()
            for resource_id in resource_ids:
                instruction_entity_ids.append(self._entity_id_from_resource_id(resource_id))
        return sorted(instruction_entity_ids)

    def _plan_status_entity_available(self) -> bool:
        """Allow the status entity only if absent or already created by EOS."""
        base_url, headers = self._api_base_and_headers()
        response = requests.get(
            f"{base_url}/states/{PLAN_STATUS_ENTITY_ID}",
            headers=headers,
            timeout=10,
            allow_redirects=False,
        )
        if response.status_code == 404:
            return True
        response.raise_for_status()
        payload = response.json()
        attributes = payload.get("attributes") if isinstance(payload, dict) else None
        return (
            isinstance(attributes, dict)
            and attributes.get(PLAN_STATUS_OWNER_KEY) == PLAN_STATUS_OWNER_VALUE
        )

    def set_entity_state(
        self, entity_id: str, state_value: str, attributes: dict | None = None
    ) -> None:
        """Post or update a Home Assistant entity state.

        Args:
            entity_id (str): The Home Assistant entity ID to update.
            state_value (str): The new state value for the entity.
            attributes (dict | None): Optional dictionary of additional attributes.

        Raises:
            requests.RequestException: If the HTTP request to Home Assistant fails.

        Example:
            >>> set_entity_state("sensor.energy_optimizer_status", "running")
        """
        base_url, headers = self._api_base_and_headers()

        url = f"{base_url}/states/{entity_id}"
        data = {"state": state_value, "attributes": attributes or {}}
        resp = requests.post(url, headers=headers, json=data, timeout=10)
        if resp.status_code not in (200, 201):
            error_msg = f"Failed to update {entity_id}: {resp.text}"
            logger.error(error_msg)
            raise ValueError(error_msg)
        else:
            debug_msg = f"Updated {entity_id} = {state_value}"
            logger.debug(debug_msg)

    def get_entity_state(self, entity_id: str) -> str:
        """Retrieve the current state of an entity from Home Assistant.

        Args:
            entity_id (str): The Home Assistant entity ID to query.

        Returns:
            str: The current state of the entity.

        Example:
            >>> state = get_entity_state("switch.living_room_lamp")
            >>> print(state)
            "on"
        """
        return self.get_entity_state_and_unit(entity_id)[0]

    def get_entity_state_and_unit(self, entity_id: str) -> tuple[str, Optional[str]]:
        """Retrieve the state and the unit of measurement of an entity in one request.

        Reading both from one response keeps the value and its unit consistent.

        Args:
            entity_id (str): The Home Assistant entity ID to query.

        Returns:
            tuple[str, Optional[str]]: The current state and the unit of measurement of the
            entity, ``None`` if it has none.

        Raises:
            ValueError: If Home Assistant does not answer the request successfully.
        """
        base_url, headers = self._api_base_and_headers()

        url = f"{base_url}/states/{entity_id}"
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.ok:
            data = resp.json()
            debug_msg = f"{entity_id}: {data['state']}"
            logger.debug(debug_msg)
            unit = (data.get("attributes") or {}).get("unit_of_measurement")
            return data["state"], unit if isinstance(unit, str) else None
        else:
            error_msg = f"Failed to read {entity_id}: {resp.text}"
            logger.error(error_msg)
            raise ValueError(error_msg)

    def _convert_entity_state(self, state: str) -> Union[bool, float, str, None]:
        """Convert a Home Assistant entity state to a Python value.

        This method converts the raw ``state`` string of a Home Assistant entity
        into an appropriate Python type, following Home Assistant's global
        state model and commonly used domain semantics.

        Conversion rules:

        **Availability states**
        - ``"unavailable"``, ``"unknown"``, ``"none"`` → ``None``

        **Binary / boolean states**
        Used by binary sensors and many device domains:
        - ``"on"``, ``"true"``, ``"yes"``, ``"open"``, ``"opening"``,
        ``"locked"``, ``"home"``, ``"detected"``, ``"active"`` → ``True``
        - ``"off"``, ``"false"``, ``"no"``, ``"closed"``, ``"closing"``,
        ``"unlocked"``, ``"not_home"``, ``"clear"``, ``"idle"`` → ``False``

        **Numeric states**
        - Values that can be parsed as numbers are converted to ``float``.
        This covers most sensor entities (temperature, power, energy, etc.).

        **Other states**
        - Any remaining states (e.g. ``"playing"``, ``"paused"``,
        ``"cooling"``, ``"heating"``, ``"standby"``, ``"jammed"``) are
        returned as their original string value.

        The input state is normalized using ``strip()`` and ``lower()`` before
        conversion. If numeric conversion fails, the original unmodified
        state string is returned.

        Args:
            state: Raw entity state as provided by Home Assistant.

        Returns:
            The converted entity state as one of:
            ``None``, ``bool``, ``float``, or ``str``.
        """
        raw_state = state
        value = state.strip().lower()

        # Availability / unknown states
        if value in {"unavailable", "unknown", "none"}:
            return None

        # States that semantically represent True
        if value in {
            "on",
            "true",
            "yes",
            "y",
            "open",
            "opening",
            "locked",
            "home",
            "detected",
            "active",
        }:
            return True

        # States that semantically represent False
        if value in {
            "off",
            "false",
            "no",
            "n",
            "closed",
            "closing",
            "unlocked",
            "not_home",
            "clear",
            "idle",
        }:
            return False

        # Numeric states (sensors, counters, percentages, etc.)
        try:
            return float(value)
        except ValueError:
            # Preserve original state for enums and free-text states
            return raw_state

    @staticmethod
    def _expected_unit(measurement_key: str) -> Optional[str]:
        """Return the unit EOS stores under a device measurement key, if it is defined."""
        if measurement_key.endswith("-soc-factor"):
            return "factor"
        if measurement_key.endswith("-degc"):
            return "degC"
        if measurement_key.endswith("-w"):
            return "W"
        return None

    def _warn_wrong_channel_unit(
        self,
        measurement_key: str,
        entity_id: str,
        unit: Optional[str],
        expected_unit: Optional[str],
    ) -> None:
        """Warn once when a device measurement is not stored in the unit of its channel.

        A key with a unit suffix is stored in the unit of the suffix, any other key as read. EOS
        reads the value in the unit of the measurement channel, so a stored value of another
        scale is wrong (e.g. kW on a channel in W). A unit of the same scale (``°C`` for
        ``degC``) is fine.

        Args:
            measurement_key: The key the reading is stored under.
            entity_id: The Home Assistant entity ID that was read.
            unit: The ``unit_of_measurement`` of the entity, ``None`` if it has none.
            expected_unit: The unit the reading was converted to, ``None`` if it was not.
        """
        stored_unit = expected_unit or unit
        if not stored_unit:
            return
        try:
            channel = self.measurement.measurement_channel(measurement_key)
        except ValueError:
            return  # EOS defines no unit for this key
        if stored_unit == channel.unit:
            return
        try:
            channel_unit = "factor" if channel.unit == "1" else channel.unit
            if convert_to_expected_unit(1.0, stored_unit, channel_unit) == 1.0:
                return
        except ValueError:
            pass  # Another quantity or an unknown unit
        report = (measurement_key, entity_id, stored_unit, channel.unit)
        if report in self._reported_measurement_units:
            return
        self._reported_measurement_units.add(report)
        if expected_unit:
            logger.warning(
                f"The reading of entity '{entity_id}' is stored in '{stored_unit}', because this "
                f"is the unit of the end of the measurement key '{measurement_key}', but the "
                f"measurement channel of the key is in '{channel.unit}': the value will be "
                f"wrong. Set the channel to '{stored_unit}', or use a key with another end."
            )
            return
        advice = f"Convert the value to '{channel.unit}' in Home Assistant"
        # Only W/kW and Wh/kWh can be chosen. A meter of the *_emr_keys has to stay in kWh.
        if {stored_unit, channel.unit} in ({"W", "kW"}, {"Wh", "kWh"}) and not any(
            measurement_key in (getattr(self.config.measurement, keys_name) or [])
            for _entity_ids, keys_name in self._meter_groups()
        ):
            advice += f", or set the unit of the channel to '{stored_unit}'"
        logger.warning(
            f"Entity '{entity_id}' has the unit '{stored_unit}', but the measurement key "
            f"'{measurement_key}' is in '{channel.unit}': the value is stored unconverted and "
            f"will be wrong. {advice}."
        )

    def _read_measurement_value(
        self,
        entity_id: str,
        expected_unit: Optional[str] = None,
        measurement_key: Optional[str] = None,
    ) -> Optional[float]:
        """Read the state of an entity as a numeric measurement value.

        The state is converted with :meth:`_convert_entity_state`. An entity that is
        ``unavailable``, ``unknown`` or ``none`` is a missing reading, not an error.

        Args:
            entity_id: The Home Assistant entity ID to read.
            expected_unit: The unit EOS stores (see :func:`convert_to_expected_unit`). The
                reading is converted from the unit of the entity. ``None``: no conversion.
            measurement_key: The key the reading is stored under, to warn once if the value is
                not in the unit of its measurement channel. ``None``: no check.

        Returns:
            The measurement value, or ``None`` when the entity has no state, or is
            unavailable or unknown.

        Raises:
            ValueError: If the state is not numeric, e.g. ``"playing"`` or ``"on"``, or the
                unit of the entity cannot be converted to ``expected_unit``.
        """
        state, unit = self.get_entity_state_and_unit(entity_id)
        if not state:
            return None
        value = self._convert_entity_state(state)
        if value is None:
            logger.debug(f"Entity {entity_id} is {state}: no measurement value this run")
            return None
        if isinstance(value, (bool, str)):
            raise ValueError(f"State '{state}' of entity '{entity_id}' is not a number.")
        if expected_unit is not None:
            try:
                value = convert_to_expected_unit(value, unit, expected_unit)
            except ValueError as e:
                raise ValueError(f"Entity '{entity_id}': {e}") from e
        if measurement_key:
            self._warn_wrong_channel_unit(measurement_key, entity_id, unit, expected_unit)
        return value

    @override
    async def _update_data(self) -> None:
        stage = self.ems.stage()
        try:
            if stage == EnergyManagementStage.DATA_ACQUISITION:
                await self._acquire_data()
            if stage == EnergyManagementStage.CONTROL_DISPATCH:
                await self._dispatch_control()
        except HomeAssistantUnreachable as e:
            # One message instead of one timeout per entity; the update time stays unchanged.
            logger.error(f"{e}: remaining requests of stage {stage} are skipped.")

    async def _acquire_data(self) -> None:
        """Read configuration values and measurements from Home Assistant."""
        self._register_meter_keys()
        # Device states (e.g. SoC) are read now: stamp them with the unrounded run
        # time, not the slot start, so freshness checks see their real age (#1447).
        measured_at = self.ems.observation_datetime
        # Sync configuration
        entity_ids = self.config.adapter.homeassistant.config_entity_ids
        if entity_ids:
            for (
                config_key,
                entity_id,
            ) in entity_ids.items():
                try:
                    state, unit = await self._request(self.get_entity_state_and_unit, entity_id)
                    logger.debug(f"Entity {entity_id}: {state}")
                    value = self._convert_entity_state(state)
                    if value is None:
                        # Entity unavailable or unknown: keep the configured value.
                        # 0 and False are values and are applied.
                        continue
                    try:
                        # Only update an existing setting. Setting a path that names
                        # no setting, e.g. a device that is not configured, would
                        # silently add a new device.
                        self.config.get_nested_value(config_key)
                    except (AttributeError, IndexError, KeyError) as e:
                        raise ValueError(f"not an existing setting: {e}") from e
                    if isinstance(value, bool) and not _is_boolean_setting(self.config, config_key):
                        # A number would accept True and False as 1 and 0.
                        raise ValueError(
                            f"the state '{state}' is read as {value}, but the setting takes "
                            "neither True nor False"
                        )
                    value = _convert_config_value(config_key, entity_id, value, unit)
                    self.config.set_nested_value(config_key, value)
                except HomeAssistantUnreachable:
                    raise
                except Exception as e:
                    logger.error(f"Cannot set '{config_key}' from entity '{entity_id}': {e}")

        # Retrieve measurements necessary for device simulations
        entity_ids = self.config.adapter.homeassistant.device_measurement_entity_ids
        if entity_ids:
            registered_measurement_keys = set(self.config.devices.measurement_keys)
            for (
                measurement_key,
                entity_id,
            ) in entity_ids.items():
                resolved_measurement_key = self._resolve_device_measurement_key(
                    measurement_key, registered_measurement_keys
                )
                if resolved_measurement_key != measurement_key:
                    if not self._legacy_device_measurement_key_warning_emitted:
                        logger.warning(
                            "Legacy device measurement key '{}' mapped to registered key '{}'.",
                            measurement_key,
                            resolved_measurement_key,
                        )
                        self._legacy_device_measurement_key_warning_emitted = True
                    measurement_key = resolved_measurement_key
                if entity_id:
                    try:
                        measurement_value = await self._request(
                            self._read_measurement_value,
                            entity_id,
                            self._expected_unit(measurement_key),
                            measurement_key,
                        )
                        if measurement_value is not None:
                            await self.measurement.update_value(
                                measured_at, measurement_key, measurement_value
                            )
                    except HomeAssistantUnreachable:
                        raise
                    except Exception as e:
                        logger.error(f"{e}")

        # Meter readings for the load, grid and PV predictions
        for meter_entity_ids, _keys_name in self._meter_groups():
            await self._read_energy_meters(meter_entity_ids)

        # We got data - mark the update time
        self.update_datetime = to_datetime()

    async def _dispatch_control(self) -> None:
        """Send the active solution values and instructions to Home Assistant."""
        # entities the MQTT adapter publishes to Home Assistant are not written here
        mqtt_adapter = get_adapter().provider_by_id("MQTT")

        def by_mqtt(key: str, device: bool = False) -> bool:
            return isinstance(mqtt_adapter, MQTTAdapter) and (
                mqtt_adapter.publishes_to_homeassistant(key, device)
            )

        solution_values = active_solution_values(self.ems)
        if solution_values:  # none or outdated: keep the last values
            self._known_solution_keys |= solution_values.keys()
            for entity_id in self.config.adapter.homeassistant.solution_entity_ids or []:
                solution_key = entity_id[len(HOMEASSISTANT_ENTITY_ID_PREFIX) :]
                if by_mqtt(solution_key):
                    continue
                if solution_key not in self._known_solution_keys:
                    self._known_solution_keys.add(solution_key)  # warn once
                    logger.warning(
                        "The solution has no value '{}' for the entity '{}', which is set to "
                        "unknown. Check the name in adapter.homeassistant.solution_entity_ids, "
                        "unless the value exists only at times, e.g. a PV charge limit.",
                        solution_key,
                        entity_id,
                    )
                try:
                    value = solution_values.get(solution_key)
                    await self._request(
                        self.set_entity_state,
                        entity_id,
                        # e.g. no PV charge limit any more: do not keep the last one
                        "unknown" if value is None else value,
                    )
                except HomeAssistantUnreachable:
                    raise
                except Exception as e:
                    logger.error(f"{e}")
        dispatch_time = to_datetime(in_timezone="UTC")
        instruction_states = active_instruction_states(self.ems, dispatch_time)
        for entity_id in self.config.adapter.homeassistant.device_instruction_entity_ids or []:
            resource_id = entity_id[len(HOMEASSISTANT_ENTITY_ID_PREFIX) :]
            if resource_id not in instruction_states or by_mqtt(resource_id, device=True):
                continue
            state, attributes = instruction_states[resource_id]
            try:
                await self._request(self.set_entity_state, entity_id, state, attributes)
            except HomeAssistantUnreachable:
                raise
            except Exception as e:
                logger.error(f"{e}")

        if self.config.adapter.homeassistant.publish_plan_status:
            resources = {
                entity_id[len(HOMEASSISTANT_ENTITY_ID_PREFIX) :]
                for entity_id in self.config.adapter.homeassistant.device_instruction_entity_ids
                or []
            }
            try:
                state, attributes = plan_status(self.ems.plan(), dispatch_time, resources)
            except Exception as e:
                logger.error("Cannot capture Home Assistant plan status: {}", e)
                return
            await self._after_provider_updates(
                partial(self._publish_plan_status, state, attributes)
            )

    async def _publish_plan_status(self, state: str, attributes: dict[str, Any]) -> None:
        """Publish the captured snapshot after checking ownership of the status entity."""
        try:
            if not await self._request(self._plan_status_entity_available):
                logger.error(
                    "Cannot publish plan status: '{}' belongs to another entity.",
                    PLAN_STATUS_ENTITY_ID,
                )
                return
            attributes[PLAN_STATUS_OWNER_KEY] = PLAN_STATUS_OWNER_VALUE
            await self._request(self.set_entity_state, PLAN_STATUS_ENTITY_ID, state, attributes)
        except Exception as e:
            logger.error("Cannot publish Home Assistant plan status: {}", e)
