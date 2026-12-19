"""General configuration settings for simulated devices for optimization."""

import json
from typing import Any, Optional, TextIO, cast

from loguru import logger
from pydantic import Field, computed_field, field_validator, model_validator

from akkudoktoreos.config.configabc import ConfigScope, SettingsBaseModel
from akkudoktoreos.core.cache import CacheFileStore
from akkudoktoreos.core.coreabc import ConfigMixin, SingletonMixin
from akkudoktoreos.core.emplan import ResourceStatus
from akkudoktoreos.core.pydantic import ConfigDict, PydanticBaseModel
from akkudoktoreos.devices.settings.batterysettings import (
    BATTERY_DEFAULT_CHARGE_RATES as BATTERY_DEFAULT_CHARGE_RATES,
)
from akkudoktoreos.devices.settings.batterysettings import (
    BatteriesCommonSettings,
)
from akkudoktoreos.devices.settings.formersettings import move_former_import_limit
from akkudoktoreos.devices.settings.gridsettings import GridConnectionSettings
from akkudoktoreos.devices.settings.heatsourcesettings import HeatSourceSettings
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.devices.settings.invertersettings import InverterCommonSettings
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime

# Device maps whose keys must equal the ``device_id`` of their entries, see
# ``DevicesCommonSettings.validate_device_ids``.
DEVICE_MAP_GROUPS = (
    "batteries",
    "electric_vehicles",
    "inverters",
    "home_appliances",
    "heat_sources",
)


class DevicesCommonSettings(SettingsBaseModel):
    """Configuration for all controllable devices in the simulation.

    Every device collection is a ``dict[str, <Settings>]`` keyed by
    ``device_id``.  This makes config paths stable regardless of
    declaration order and lets each device settings class build its own
    config path from ``self.device_id`` without needing an external index.
    """

    # ---- Batteries ----
    batteries: Optional[dict[str, BatteriesCommonSettings]] = Field(
        default=None,
        json_schema_extra={
            "description": "Stationary battery storage devices, keyed by device_id.",
            "examples": [
                {
                    "bat0": {
                        "device_id": "bat0",
                        "profile_adjustment": {"nominal_capacity_wh": 8000},
                        "ports": [],
                    }
                }
            ],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )
    max_batteries: Optional[int] = Field(
        default=None,
        ge=0,
        json_schema_extra={
            "description": "Maximum number of batteries allowed.",
            "examples": [1],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )

    # ---- Electric vehicles ----
    electric_vehicles: Optional[dict[str, BatteriesCommonSettings]] = Field(
        default=None,
        json_schema_extra={
            "description": "Electric vehicle battery packs, keyed by device_id.",
            "examples": [
                {
                    "ev0": {
                        "device_id": "ev0",
                        "profile_adjustment": {"nominal_capacity_wh": 60000},
                        "ports": [],
                    }
                }
            ],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )
    max_electric_vehicles: Optional[int] = Field(
        default=None,
        ge=0,
        json_schema_extra={
            "description": "Maximum number of EVs allowed.",
            "examples": [1],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )

    # ---- Inverters ----
    inverters: Optional[dict[str, InverterCommonSettings]] = Field(
        default=None,
        json_schema_extra={
            "description": "Inverter devices, keyed by device_id.",
            "examples": [{}],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )
    max_inverters: Optional[int] = Field(
        default=None,
        ge=0,
        json_schema_extra={
            "description": "Maximum number of inverters allowed.",
            "examples": [1],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )

    # ---- Controllable home appliances ----
    home_appliances: dict[str, HomeApplianceCommonSettings] = Field(
        default_factory=dict,
        json_schema_extra={
            "description": "Shiftable home appliance devices, keyed by device_id.",
            "examples": [
                {
                    "dishwasher": {
                        "device_id": "dishwasher",
                        "consumption_wh": 1500,
                        "duration_h": 2.0,  # required field
                        "ports": [{"bus_id": "bus_ac", "port_id": "p_ac", "direction": "sink"}],
                    },
                },
            ],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )
    max_home_appliances: Optional[int] = Field(
        default=None,
        ge=0,
        json_schema_extra={
            "description": "Maximum number of home appliances allowed.",
            "examples": [3],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )

    # Heat sources are planned by the device by device optimizer only. They are deliberately
    # not registered as active devices, but their measurement keys count in measurement_keys below.
    heat_sources: dict[str, HeatSourceSettings] = Field(
        default_factory=dict,
        json_schema_extra={
            "description": (
                "Heat sources keyed by device_id. The device by device optimizer plans each "
                "enabled heat source with a thermal zone as a device; nothing is actuated."
            ),
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
        },
    )

    # ---- Grid connection ----
    grid_connection: GridConnectionSettings = Field(
        default_factory=GridConnectionSettings,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": "Limits of the grid connection point of the installation.",
            "examples": [{"import_limit_w": 11000, "export_limit_w": 7000}],
        },
    )

    @model_validator(mode="before")
    @classmethod
    def _move_former_import_limit(cls, value: Any) -> Any:
        return move_former_import_limit(value) if isinstance(value, dict) else value

    @field_validator(*DEVICE_MAP_GROUPS, mode="before")
    @classmethod
    def validate_device_ids(cls, value: Any) -> Any:
        """Keep map keys and device identities consistent without mutating callers."""
        if not isinstance(value, dict):
            return value
        result = {}
        for key, device in value.items():
            if isinstance(device, dict):
                device = dict(device)
                device.setdefault("device_id", key)
                device_id = device["device_id"]
            else:
                device_id = device.device_id
            if device_id != key:
                raise ValueError(f"device_id {device_id!r} must match map key {key!r}")
            result[key] = device
        return result

    @field_validator("electric_vehicles", mode="after")
    @classmethod
    def _default_vehicle_profile(
        cls, vehicles: Optional[dict[str, BatteriesCommonSettings]]
    ) -> Optional[dict[str, BatteriesCommonSettings]]:
        """Choose the AC charger profile only for vehicles without an explicit profile."""
        if vehicles is None:
            return None
        return {key: vehicle.as_vehicle() for key, vehicle in vehicles.items()}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_keys(self) -> list[str]:
        """All measurement keys across all configured devices."""
        keys: list[str] = []
        for device_dict in [
            self.batteries,
            self.electric_vehicles,
            self.inverters,
            self.home_appliances,
            self.heat_sources,
        ]:
            for device in (device_dict or {}).values():
                keys.extend(device.measurement_keys or [])
        return keys

    def check_device_profiles(self) -> tuple[list[str], list[str]]:
        """Check that every device with a profile can be resolved from it.

        Covers batteries, electric vehicles and inverters, see
        ``BatteriesCommonSettings.check_profile`` and
        ``InverterCommonSettings.check_profile``.

        Returns:
            ``(errors, warnings)`` of all these devices, each message naming its
            device.
        """
        errors: list[str] = []
        warnings: list[str] = []
        for device_dict in (self.batteries, self.electric_vehicles, self.inverters):
            for device in (device_dict or {}).values():
                device_errors, device_warnings = device.check_profile()
                errors.extend(device_errors)
                warnings.extend(device_warnings)
        return errors, warnings

    def devices_using_profile(self, kind: str, name: str) -> list[str]:
        """Return the IDs of the batteries, electric vehicles and inverters that use a profile.

        Args:
            kind: Profile kind, e.g. ``battery``.
            name: Profile name.

        Returns:
            The device IDs, in configuration order.
        """
        return [
            device.device_id
            for device_dict in (self.batteries, self.electric_vehicles, self.inverters)
            for device in (device_dict or {}).values()
            if device.uses_profile(kind, name)
        ]


# Type used for indexing: (resource_id, optional actuator_id)
class ResourceKey(PydanticBaseModel):
    """Key identifying a resource and optionally an actuator."""

    resource_id: str
    actuator_id: Optional[str] = None

    model_config = ConfigDict(frozen=True)

    def __hash__(self) -> int:
        """Returns a stable hash based on the resource_id and actuator_id.

        Returns:
            int: Hash value derived from the resource_id and actuator_id.
        """
        return hash(self.resource_id + self.actuator_id if self.actuator_id else "")

    def as_tuple(self) -> tuple[str, Optional[str]]:
        """Return the key as a tuple for internal dictionary indexing."""
        return (self.resource_id, self.actuator_id)

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, ResourceKey):
            return NotImplemented
        return self.resource_id == other.resource_id and self.actuator_id == other.actuator_id


class ResourceRegistry(SingletonMixin, ConfigMixin, PydanticBaseModel):
    """Registry for collecting and retrieving device status reports for simulations.

    Maintains the latest and optionally historical status reports for each resource.
    """

    keep_history: bool = False
    history_size: int = 100

    latest: dict[ResourceKey, ResourceStatus] = Field(
        default_factory=dict,
        json_schema_extra={
            "description": "Latest resource status that was reported per resource key.",
            "example": [],
        },
    )
    history: dict[ResourceKey, list[tuple[DateTime, ResourceStatus]]] = Field(
        default_factory=dict,
        json_schema_extra={
            "description": "History of resource stati that were reported per resource key.",
            "example": [],
        },
    )

    @model_validator(mode="after")
    def _enforce_history_limits(self) -> "ResourceRegistry":
        """Ensure history list lengths respect the history_size limit."""
        if self.keep_history:
            for key, records in self.history.items():
                if len(records) > self.history_size:
                    self.history[key] = records[-self.history_size :]
        return self

    def update_status(self, key: ResourceKey, status: ResourceStatus) -> None:
        """Update the latest status and optionally store in history.

        Args:
            key (ResourceKey): Identifier for the resource.
            status (ResourceStatus): Status report to store.
        """
        self.latest[key] = status
        if self.keep_history:
            timestamp = getattr(status, "transition_timestamp", None) or to_datetime()
            self.history.setdefault(key, []).append((timestamp, status))
            if len(self.history[key]) > self.history_size:
                self.history[key] = self.history[key][-self.history_size :]

    def status_latest(self, key: ResourceKey) -> Optional[ResourceStatus]:
        """Retrieve the most recent status for a resource."""
        return self.latest.get(key)

    def status_history(self, key: ResourceKey) -> list[tuple[DateTime, ResourceStatus]]:
        """Retrieve historical status reports for a resource."""
        if not self.keep_history:
            raise RuntimeError("History tracking is disabled.")
        return self.history.get(key, [])

    def status_exists(self, key: ResourceKey) -> bool:
        """Check if a status report exists for the given resource.

        Args:
            key (ResourceKey): Identifier for the resource.
        """
        return key in self.latest

    def save(self) -> None:
        """Save the registry to file."""
        # Make explicit cast to make mypy happy
        cache_file = cast(
            TextIO, CacheFileStore().create(key="resource_registry", mode="w+", suffix=".json")
        )
        cache_file.seek(0)
        cache_file.write(self.model_dump_json(indent=4))
        cache_file.truncate()  # Important to remove leftover data!

    def load(self) -> None:
        """Load registry state from file and update the current instance."""
        cache_file = CacheFileStore().get(key="resource_registry")
        if cache_file:
            try:
                cache_file.seek(0)
                data = json.load(cache_file)
                loaded = self.__class__.model_validate(data)

                self.keep_history = loaded.keep_history
                self.history_size = loaded.history_size
                self.latest = loaded.latest
                self.history = loaded.history
            except Exception as e:
                logger.error("Can not load resource registry: {}", e)
