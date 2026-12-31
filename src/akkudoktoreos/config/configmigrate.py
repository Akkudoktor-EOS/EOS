"""Migrate config file to actual version."""

import contextlib
import errno
import json
import os
import shutil
import stat
import tempfile
import types
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Optional,
    Set,
    Tuple,
    Union,
    cast,
    get_args,
    get_origin,
)

from loguru import logger
from pydantic import ValidationError

from akkudoktoreos.config.configabc import validating_partial_update, validating_with
from akkudoktoreos.core.pydantic import BaseModel, deep_merge
from akkudoktoreos.core.version import __version__
from akkudoktoreos.devices.devices import DEVICE_MAP_GROUPS
from akkudoktoreos.devices.settings.formersettings import (
    FORMER_FIELDS,
    PROFILE_KEYS,
    convert_former_device,
    convert_former_source,
    has_former_fields,
    is_former_version,
    move_former_import_limit,
    uses_direct_marketing,
)
from akkudoktoreos.optimization.optimization import planning_setting_path

if TYPE_CHECKING:
    # There are circular dependencies - only import here for type checking
    from akkudoktoreos.config.config import SettingsEOSDefaults


_KEEP_DEFAULT = object()

# Device collections that were lists and are maps keyed by device id now, with the
# prefix of the key a device without device_id gets: "bat" + list position -> "bat0".
_DEVICE_KEY_PREFIXES = {
    "batteries": "bat",
    "electric_vehicles": "ev",
    "inverters": "inv",
    "home_appliances": "appliance",
}


class MigrationError(ValueError):
    """The content of a configuration file can be read, but not be migrated."""


# -----------------------------
# Migration helpers
# -----------------------------


def _validation_errors(error: Exception, section: str = "") -> List[Tuple[str, str]]:
    """Return the setting and the message of each validation error.

    Without the values: one may be a credential.

    Args:
        error: The error of a validation or of `set_nested_value`.
        section: The '/'-separated path of the validated model.

    Returns:
        List[Tuple[str, str]]: The errors, empty if the error does not come from a validation.
    """
    validation = error if isinstance(error, ValidationError) else error.__cause__
    if not isinstance(validation, ValidationError):
        return []
    return [
        (".".join(map(str, (*filter(None, section.split("/")), *detail["loc"]))), detail["msg"])
        for detail in validation.errors(include_input=False, include_context=False)
    ]


@contextlib.contextmanager
def _validating_section(section: str) -> Iterator[None]:
    """Name the settings with their section in the errors of a validation.

    Args:
        section: The '/'-separated path of the validated model.

    Raises:
        ValueError: If the validation fails.
    """
    try:
        yield
    except Exception as e:
        if not (errors := _validation_errors(e, section)):
            raise
        raise ValueError("\n".join(f"{name}: {message}" for name, message in errors)) from None


def _device_key(item: Dict[str, Any], prefix: str, index: int) -> Any:
    """Return the map key of the device at list position *index* of an old device list.

    The key is the device's own ``device_id``, otherwise *prefix* + *index*.
    """
    return item.get("device_id") or f"{prefix}{index}"


def _list_to_device_dict(
    prefix: str,
    migrate_item: Callable[[Dict[str, Any]], None] | None = None,
) -> Callable[[Any], Any]:
    """Return a transform that converts a list of device dicts to a keyed dict.

    Each item must be a dict.  The key is taken from the item's own
    ``device_id`` field when present; otherwise a key is synthesised
    from *prefix* + the zero-based index (e.g. ``"bat0"``, ``"bat1"``).

    A dict that is already keyed by device id is accepted as well. If given,
    *migrate_item* is called with a copy of every item (after the device id was
    set) and migrates it in place, e.g. to rename or drop device specific fields.
    """

    def _transform(value: Any) -> Any:
        if not isinstance(value, (list, dict)):
            return value
        result: Dict[str, Any] = {}
        entries = enumerate(value) if isinstance(value, list) else value.items()
        for index, original in entries:
            if not isinstance(original, dict):
                raise ValueError("Device settings must be an object")
            item = dict(original)
            key = _device_key(item, prefix, index) if isinstance(value, list) else index
            if not isinstance(key, str):
                raise ValueError("Device identifiers must be strings")
            if key in result:
                raise ValueError(f"Duplicate device_id: {key!r}")
            item.setdefault("device_id", key)
            if "levelized_cost_of_storage_kwh" in item:
                item.setdefault(
                    "levelized_cost_of_storage_amt_kwh", item.pop("levelized_cost_of_storage_kwh")
                )
            if migrate_item is not None:
                migrate_item(item)
            result[key] = item
        return result

    return _transform


# Fields of BatteriesCommonSettings that used to be configuration fields and are
# computed from the battery profile and the measurements now. Old values are
# dropped with an error log.
_BATTERY_FIELDS_NOW_COMPUTED = (
    "charging_efficiency",
    "discharging_efficiency",
)

# Former battery fields that describe how the unit differs from its battery
# profile and move into ``profile_adjustment``: (legacy name, adjustment field).
# The first two are fields of the settings before battery profiles, the others
# of the interim settings with battery profiles but without profile adjustment.
_BATTERY_FIELDS_TO_ADJUSTMENT = (
    ("capacity_wh", "nominal_capacity_wh"),
    # max_charge_power_w was the configured charge power limit of the installation.
    ("max_charge_power_w", "max_charge_power_w"),
    ("nominal_capacity_wh", "nominal_capacity_wh"),
    ("max_charge_power_limit_w", "max_charge_power_w"),
    ("max_discharge_power_limit_w", "max_discharge_power_w"),
    # Periodic full charge settings before battery profiles.
    ("full_charge_interval_days", "full_charge_interval_days"),
    ("full_charge_detect_percentage", "full_charge_detect_percentage"),
)

# Former battery fields whose value the battery profile provides now.
# cell_chemistry was informational only; the profile has the chemistry.
_BATTERY_FIELDS_NOW_IN_PROFILE = ("cell_chemistry",)

# Keys that only battery settings with battery profiles have.
_BATTERY_PROFILE_KEYS = (
    "battery_profile",
    "profile_adjustment",
    "nominal_capacity_wh",
    "max_charge_power_limit_w",
    "max_discharge_power_limit_w",
)


def _migrate_battery_item(item: Dict[str, Any]) -> None:
    """Migrate one battery or electric vehicle settings dict in place.

    - The capacity and the charge / discharge power limits of the installation
      move into ``profile_adjustment``: ``capacity_wh`` and ``nominal_capacity_wh``
      become ``nominal_capacity_wh``, ``max_charge_power_w`` and
      ``max_charge_power_limit_w`` become ``max_charge_power_w``,
      ``max_discharge_power_limit_w`` becomes ``max_discharge_power_w``.
    - The periodic full charge interval and detection threshold move into
      ``profile_adjustment`` under their names.
    - A value already present in ``profile_adjustment`` wins over a legacy one.
    - Fields that are computed from the battery profile now, or that the
      profile provides (``cell_chemistry``), are dropped. A dropped efficiency
      is logged as error, as the profile efficiency applies instead.

    Configuration files are written without computed fields, so
    ``max_charge_power_w`` at the top level of a battery in a file is always the
    legacy configuration value.
    """
    raw_adjustment = item.get("profile_adjustment")
    adjustment = dict(raw_adjustment) if isinstance(raw_adjustment, dict) else {}
    for legacy_name, new_name in _BATTERY_FIELDS_TO_ADJUSTMENT:
        if legacy_name in item:
            value = item.pop(legacy_name)
            if value is not None:
                adjustment.setdefault(new_name, value)
    for name in _BATTERY_FIELDS_NOW_COMPUTED:
        value = item.pop(name, None)
        if value is not None:
            logger.error(
                "Battery '{}': '{}' {} is no longer a setting; the efficiency of the "
                "battery profile applies. Adapt the battery profile if needed.",
                item.get("device_id"),
                name,
                value,
            )
    for name in _BATTERY_FIELDS_NOW_IN_PROFILE:
        item.pop(name, None)
    if adjustment:
        item["profile_adjustment"] = adjustment


# Former inverter fields that describe how the unit differs from its inverter
# profile and move into ``profile_adjustment``: (legacy name, adjustment field).
# max_power_w was the rated AC power; with the generic profile it is the
# nominal power of the unit.
_INVERTER_FIELDS_TO_ADJUSTMENT = (
    ("max_power_w", "nominal_power_w"),
    ("max_ac_charge_power_w", "max_ac_charge_power_w"),
)

# Former inverter fields whose value the inverter profile provides now.
_INVERTER_FIELDS_NOW_IN_PROFILE = (
    "ac_to_dc_efficiency",
    "dc_to_ac_efficiency",
    "dc_to_ac_efficiency_curve",
    "ac_charge_limits_total_charge",
)


def _migrate_inverter_item(item: Dict[str, Any]) -> None:
    """Migrate one inverter settings dict in place.

    - ``max_power_w`` becomes ``profile_adjustment.nominal_power_w`` and
      ``max_ac_charge_power_w`` moves into ``profile_adjustment``. A value
      already present in ``profile_adjustment`` wins over a legacy one.
    - A legacy ``ac_to_dc_efficiency`` of 0 disabled AC charging; it becomes
      ``profile_adjustment.max_ac_charge_power_w = 0``.
    - The efficiencies and ``ac_charge_limits_total_charge`` come from the
      inverter profile now and are dropped. Dropping is logged as error, like
      for battery efficiencies, because the simulation then uses the profile
      values.
    """
    raw_adjustment = item.get("profile_adjustment")
    adjustment = dict(raw_adjustment) if isinstance(raw_adjustment, dict) else {}
    for legacy_name, new_name in _INVERTER_FIELDS_TO_ADJUSTMENT:
        if legacy_name in item:
            value = item.pop(legacy_name)
            if value is not None:
                adjustment.setdefault(new_name, value)
    if item.get("ac_to_dc_efficiency") == 0:
        adjustment["max_ac_charge_power_w"] = 0
    dropped = [name for name in _INVERTER_FIELDS_NOW_IN_PROFILE if name in item]
    if item.get("ac_charge_limits_total_charge") is True:
        logger.warning(
            f"Inverter '{item.get('device_id')}': 'ac_charge_limits_total_charge' is a "
            "property of the inverter profile now. The default profile does not limit PV "
            "charging by the AC charge power; select an inverter profile that does."
        )
    for name in dropped:
        item.pop(name)
    if dropped:
        logger.error(
            f"Inverter '{item.get('device_id')}': dropped {', '.join(dropped)}; the values "
            f"of inverter profile '{item.get('inverter_profile', 'generic-hybrid')}' apply. "
            "Adapt the inverter profile if needed."
        )
    if adjustment:
        item["profile_adjustment"] = adjustment


def _migrate_config_entity_ids(value: Any) -> Any:
    """Rewrite Home Assistant config paths of device fields moved into the profile adjustment.

    E.g. ``devices/batteries/bat0/capacity_wh`` becomes
    ``devices/batteries/bat0/profile_adjustment/nominal_capacity_wh``. Paths of
    fields that the battery profile provides now are dropped, because they cannot be set.
    """
    if not isinstance(value, dict):
        return value
    moved = dict(_BATTERY_FIELDS_TO_ADJUSTMENT)
    moved.update((name, field) for name, (field, _) in FORMER_FIELDS["batteries"].items())
    inverter_moved = {name: field for name, (field, _) in FORMER_FIELDS["inverters"].items()}
    result: Dict[str, Any] = {}
    for path, entity_id in value.items():
        parts = path.strip("/").split("/") if isinstance(path, str) else []
        if len(parts) == 4 and parts[0] == "devices" and parts[1] == "inverters":
            if parts[3] in inverter_moved:
                path = "/".join([*parts[:3], "profile_adjustment", inverter_moved[parts[3]]])
        if (
            len(parts) == 4
            and parts[0] == "devices"
            and parts[1] in ("batteries", "electric_vehicles")
        ):
            if parts[3] in moved:
                path = "/".join([*parts[:3], "profile_adjustment", moved[parts[3]]])
            elif parts[3] in _BATTERY_FIELDS_NOW_IN_PROFILE:
                logger.warning(
                    f"Dropping Home Assistant config entity '{entity_id}' for '{path}': "
                    "the value comes from the battery profile now."
                )
                continue
        if isinstance(path, str):
            canonical = planning_setting_path(path)
            if canonical != path and canonical in value:
                continue
            path = canonical
        result[path] = entity_id
    # Before battery profiles the charge power limit also capped discharging,
    # like the migrated profile adjustment does (see _migrate_battery_item).
    for path, entity_id in value.items():
        parts = path.strip("/").split("/") if isinstance(path, str) else []
        if (
            len(parts) == 4
            and parts[0] == "devices"
            and parts[1] in ("batteries", "electric_vehicles")
            and parts[3] == "max_charge_power_w"
        ):
            discharge_path = "/".join([*parts[:3], "profile_adjustment", "max_discharge_power_w"])
            result.setdefault(discharge_path, entity_id)
    return result


def _migrate_config_entity_device_positions(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Rewrite Home Assistant config paths that address a device by its list position.

    Device collections were lists, so ``devices/batteries/0/min_soc_percentage`` addressed the
    first battery. The path gets the key the device migrates to (see `_list_to_device_dict`),
    e.g. ``devices/batteries/battery1/min_soc_percentage``. Paths of collections that are maps
    already are kept. A list position without a device is kept and logged as warning. If a
    rewritten path is configured by device id as well, the rewritten one wins, as only the
    list position addressed a device in a list.

    Args:
        config_data (Dict[str, Any]): The configuration data to migrate.

    Returns:
        Dict[str, Any]: The configuration data, with the rewritten paths in a copy.
    """
    adapter = config_data.get("adapter")
    if not isinstance(adapter, dict):
        return config_data
    homeassistant = adapter.get("homeassistant")
    if not isinstance(homeassistant, dict):
        return config_data
    entity_ids = homeassistant.get("config_entity_ids")
    if not isinstance(entity_ids, dict):
        return config_data
    devices = config_data.get("devices")
    if not isinstance(devices, dict):
        devices = {}

    result: Dict[str, Any] = {}
    by_position: Dict[str, Any] = {}
    for path, entity_id in entity_ids.items():
        parts = path.strip("/").split("/") if isinstance(path, str) else []
        if not (
            len(parts) >= 3
            and parts[0] == "devices"
            and parts[1] in _DEVICE_KEY_PREFIXES
            and parts[2].isdecimal()
            and not isinstance(devices.get(parts[1]), dict)
        ):
            result[path] = entity_id
            continue
        index = int(parts[2])
        items = devices.get(parts[1])
        item = items[index] if isinstance(items, list) and index < len(items) else None
        key = (
            _device_key(item, _DEVICE_KEY_PREFIXES[parts[1]], index)
            if isinstance(item, dict)
            else None
        )
        if not isinstance(key, str):
            logger.warning(
                f"Home Assistant config entity '{entity_id}' for '{path}': there is no device "
                f"at list position {index}. Address the device by its device_id."
            )
            result[path] = entity_id
            continue
        by_position["/".join(["devices", parts[1], key, *parts[3:]])] = entity_id
    for path, entity_id in by_position.items():
        if result.get(path, entity_id) != entity_id:
            logger.warning(
                f"Home Assistant config entity '{result[path]}' for '{path}' is replaced by "
                f"'{entity_id}', which addressed the device by its list position."
            )
        result[path] = entity_id

    homeassistant = {**homeassistant, "config_entity_ids": result}
    return {**config_data, "adapter": {**adapter, "homeassistant": homeassistant}}


def _convert_devices_before_profiles(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Convert the devices of a file from before device profiles, see `formersettings`.

    Only a former field or the version of the file tells that a device is from before device
    profiles: files leave out default values.

    Raises:
        ValueError: If a value can not be converted.
    """
    devices = config_data.get("devices")
    if not isinstance(devices, dict):
        return config_data
    former_version = is_former_version(config_data)
    direct_marketing = uses_direct_marketing(config_data)
    general = config_data.get("general")
    has_version = isinstance(general, dict) and bool(general.get("version"))

    def convert(group: str, item: Any) -> Any:
        if not isinstance(item, dict) or any(key in item for key in PROFILE_KEYS):
            return item
        if former_version or has_former_fields(group, item):
            return convert_former_device(group, item, True, direct_marketing)
        # Historical unversioned exports left the installation defaults out. A
        # versioned profile-based file may omit the same fields deliberately.
        if (
            not has_version
            and group in ("batteries", "electric_vehicles")
            and not any(key in item for key in _BATTERY_PROFILE_KEYS)
        ):
            return {
                **item,
                "profile_adjustment": {
                    "nominal_capacity_wh": 8000,
                    "max_charge_power_w": 5000.0,
                    "max_discharge_power_w": 5000.0,
                },
            }
        return item

    devices = dict(devices)
    for group in FORMER_FIELDS.keys() & devices.keys():
        items = devices[group]
        if isinstance(items, dict):
            devices[group] = {key: convert(group, item) for key, item in items.items()}
        elif isinstance(items, list):
            devices[group] = [convert(group, item) for item in items]
    return {**config_data, "devices": move_former_import_limit(devices)}


# Maps that are keyed by the id of their entries, see `DevicesCommonSettings.validate_device_ids`
# and `ThermalCommonSettings.validate_zone_ids`: (section, map name, id field).
_ID_KEYED_MAPS = (
    *(("devices", group, "device_id") for group in DEVICE_MAP_GROUPS),
    ("thermal", "zones", "zone_id"),
)


def _add_distribution_kinds(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Add the kind of a heat distribution that EOS up to 0.4.2 left out of its file.

    Only air has fan levels, and only water has an emitter type. Both are required.

    Args:
        config_data (Dict[str, Any]): The configuration data to migrate.

    Returns:
        Dict[str, Any]: The configuration data, with the changed zones in a copy.
    """
    thermal = config_data.get("thermal")
    zones = thermal.get("zones") if isinstance(thermal, dict) else None
    if not isinstance(thermal, dict) or not isinstance(zones, dict):
        return config_data
    completed: Dict[Any, Any] = {}
    for key, zone in zones.items():
        distribution = zone.get("distribution") if isinstance(zone, dict) else None
        if isinstance(distribution, dict) and "kind" not in distribution:
            for field, kind in (("fan_levels", "air"), ("emitter_type", "water")):
                if field in distribution:
                    completed[key] = {**zone, "distribution": {"kind": kind, **distribution}}
                    break
    if not completed:
        return config_data
    return {**config_data, "thermal": {**thermal, "zones": {**zones, **completed}}}


def _key_maps_by_id(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Key the device maps and the thermal zones by the id of their entries.

    An entry whose key differs from its ``device_id`` (``zone_id``) moves to the key of its id and
    a warning names both. The id is what other settings refer to, e.g. ``battery_id`` of an
    inverter, ``zone_ids`` of a heat source and the measurement keys of a device; the key only
    addresses the entry in a configuration path. Home Assistant config paths that name the old key
    follow the entry. Entries without an id keep their key.

    Args:
        config_data (Dict[str, Any]): The configuration data to migrate.

    Returns:
        Dict[str, Any]: The configuration data, with the changed maps in a copy.

    Raises:
        ValueError: If two entries of a map would get the same key.
    """
    result = config_data
    renamed: Dict[Tuple[str, str, str], str] = {}  # (section, map, old key) -> new key
    for section, name, id_field in _ID_KEYED_MAPS:
        container = result.get(section)
        entries = container.get(name) if isinstance(container, dict) else None
        if not isinstance(entries, dict):
            continue
        keyed: Dict[Any, Any] = {}
        old_key_of: Dict[Any, Any] = {}
        moved = False
        for key, entry in entries.items():
            entry_id = entry.get(id_field) if isinstance(entry, dict) else None
            new_key = entry_id if isinstance(entry_id, str) and entry_id else key
            if new_key in keyed:
                raise ValueError(
                    f"{section}/{name}: the entries {old_key_of[new_key]!r} and {key!r} both "
                    f"have the {id_field} {new_key!r}. Give every entry its own {id_field}."
                )
            keyed[new_key] = entry
            old_key_of[new_key] = key
            if new_key != key:
                moved = True
                renamed[(section, name, key)] = new_key
                logger.warning(
                    f"{section}/{name}: the entry {key!r} has the {id_field} {new_key!r}. It "
                    f"is stored under {new_key!r}, as other settings refer to the {id_field}."
                )
        if moved:
            result = {**result, section: {**result[section], name: keyed}}
    return _follow_renamed_keys(result, renamed) if renamed else result


def _follow_renamed_keys(
    config_data: Dict[str, Any], renamed: Dict[Tuple[str, str, str], str]
) -> Dict[str, Any]:
    """Rename the old keys of moved entries in the Home Assistant settings, see `_key_maps_by_id`.

    The config paths ``devices/batteries/<old key>/min_soc_percentage`` get the new key. A path
    with the old key addressed the entry, so it wins over a path that has the new key already.
    Measurement keys are not renamed, as a key that starts with the old key may belong to another
    device; a warning names them.
    """
    adapter = config_data.get("adapter")
    homeassistant = adapter.get("homeassistant") if isinstance(adapter, dict) else None
    if not isinstance(adapter, dict) or not isinstance(homeassistant, dict):
        return config_data

    entity_ids = homeassistant.get("config_entity_ids")
    if isinstance(entity_ids, dict):
        kept: Dict[Any, Any] = {}
        moved: Dict[Any, Any] = {}
        for path, entity_id in entity_ids.items():
            parts = path.strip("/").split("/") if isinstance(path, str) else []
            new_key = renamed.get((parts[0], parts[1], parts[2])) if len(parts) >= 3 else None
            if new_key is None:
                kept[path] = entity_id
            else:
                moved["/".join([*parts[:2], new_key, *parts[3:]])] = entity_id
        homeassistant = {**homeassistant, "config_entity_ids": {**kept, **moved}}

    measurement_ids = homeassistant.get("device_measurement_entity_ids")
    if isinstance(measurement_ids, dict):
        for (section, _, old_key), new_key in renamed.items():
            stale = [
                key
                for key in measurement_ids
                if section == "devices" and isinstance(key, str) and key.startswith(f"{old_key}-")
            ]
            if stale:
                logger.warning(
                    f"adapter/homeassistant/device_measurement_entity_ids: {stale} start with the "
                    f"old key {old_key!r} of a device, its measurement keys start with "
                    f"{new_key!r}. Change them by hand."
                )
    return {**config_data, "adapter": {**adapter, "homeassistant": homeassistant}}


# -----------------------------
# Global migration map constant
# -----------------------------
# key: old JSON path, value: either
#   - str (new model path)
#   - tuple[str, Callable[[Any], Any]] (new path + transform)
#   - _KEEP_DEFAULT (keep new default if old value is none or not given)
#   - None (drop)
MIGRATION_MAP: Dict[
    str,
    Union[
        str,  # simple rename
        Tuple[str, Callable[[Any], Any]],  # rename + transform
        Tuple[str, object],  # rename + _KEEP_DEFAULT
        Tuple[str, object, Callable[[Any], Any]],  # rename + _KEEP_DEFAULT + transform
        None,  # drop
    ],
] = {
    # adapter
    # =======
    # - HomeAssistant
    "adapter/homeassistant/optimization_solution_entity_ids": (
        "adapter/homeassistant/solution_entity_ids",
        lambda v: v if isinstance(v, list) else None,
    ),
    "adapter/homeassistant/config_entity_ids": (
        "adapter/homeassistant/config_entity_ids",
        _migrate_config_entity_ids,
    ),
    # - NodeRed
    # devices
    # =======
    # List → dict migration (all device collections)
    # These must come *before* any sub-path entries that reference the old list indices,
    # so the whole collection is moved first; the sub-path None-drops clean up leftovers.
    # - batteries
    #   capacity and installation power limits -> profile_adjustment,
    #   fields that are computed now are dropped
    "devices/batteries": (
        "devices/batteries",
        _list_to_device_dict(_DEVICE_KEY_PREFIXES["batteries"], _migrate_battery_item),
    ),
    "devices/batteries/0/initial_soc_percentage": None,
    # - electric_vehicles
    #   same item migration as for batteries
    "devices/electric_vehicles": (
        "devices/electric_vehicles",
        _list_to_device_dict(_DEVICE_KEY_PREFIXES["electric_vehicles"], _migrate_battery_item),
    ),
    "devices/electric_vehicles/0/initial_soc_percentage": None,
    # - inverters
    #   nominal power and installation limits -> profile_adjustment,
    #   efficiencies come from the inverter profile now
    "devices/inverters": (
        "devices/inverters",
        _list_to_device_dict(_DEVICE_KEY_PREFIXES["inverters"], _migrate_inverter_item),
    ),
    # - home_appliances
    "devices/home_appliances": (
        "devices/home_appliances",
        _list_to_device_dict(_DEVICE_KEY_PREFIXES["home_appliances"]),
    ),
    # elecfee
    # =======
    # - ElecFeeFixed
    # - ElecFeeImport
    # elecprice
    # =========
    "elecprice/charges_kwh": None,
    "elecprice/vat_rate": None,
    # - ElecPriceAkkudoktor
    # - ElecPriceEnergyCharts
    # - ElecPriceFixed
    "elecprice/elecpricefixed/time_windows": "elecprice/elecpricefixed/elecprice_marketprice_amt_kwh",
    # - ElecPriceImport
    "elecprice/provider_settings/ElecPriceImport/import_file_path": "elecprice/elecpriceimport/import_file_path",
    "elecprice/provider_settings/ElecPriceImport/import_json": "elecprice/elecpriceimport/import_json",
    "elecprice/provider_settings/import_file_path": "elecprice/elecpriceimport/import_file_path",
    "elecprice/provider_settings/import_json": "elecprice/elecpriceimport/import_json",
    # feedintariff
    # ============
    # - FeedInTariffFixed
    "feedintariff/feedintarifffixed/feed_in_tariff_kwh": (
        "feedintariff/feedintarifffixed/feed_in_tariff_amt_kwh",
        lambda v: {
            "windows": [
                {"start_time": "00:00", "end_time": "00:00", "value": float(v)},
            ],
        },
    ),
    "feedintariff/provider_settings/FeedInTariffFixed/feed_in_tariff_kwh": (
        "feedintariff/feedintarifffixed/feed_in_tariff_amt_kwh",
        lambda v: {
            "windows": [
                {"start_time": "00:00", "end_time": "00:00", "value": float(v)},
            ],
        },
    ),
    # - FeedInTariffImport
    "feedintariff/provider_settings/FeedInTariffImport/import_file_path": "feedintariff/feedintariffimport/import_file_path",
    "feedintariff/provider_settings/FeedInTariffImport/import_json": "feedintariff/feedintariffimport/import_json",
    # general
    # =======
    "general/data_folder_path": ("general/data_folder_path", _KEEP_DEFAULT),
    # load
    # ====
    # - LoadAkkudoktor
    "load/provider_settings/LoadAkkudoktor/loadakkudoktor_year_energy_kwh": "load/loadakkudoktor/loadakkudoktor_year_energy_kwh",
    "load/provider_settings/loadakkudoktor_year_energy": "load/loadakkudoktor/loadakkudoktor_year_energy_kwh",
    # - LoadVrm
    "load/loadvrm/load_vrm_idsite": "load/vrm/site_id",
    "load/loadvrm/load_vrm_token": "load/vrm/token",
    "load/provider_settings/load_vrm_idsite": "load/vrm/site_id",
    "load/provider_settings/load_vrm_token": "load/vrm/token",
    "load/provider_settings/LoadVrm/load_vrm_idsite": "load/vrm/site_id",
    "load/provider_settings/LoadVrm/load_vrm_token": "load/vrm/token",
    # - LoadImport
    "load/provider_settings/LoadImport/import_file_path": "load/loadimport/import_file_path",
    "load/provider_settings/LoadImport/import_json": "load/loadimport/import_json",
    "load/provider_settings/import_file_path": "load/loadimport/import_file_path",
    "load/provider_settings/import_json": "load/loadimport/import_json",
    # logging
    # =======
    "logging/level": "logging/console_level",
    "logging/root_level": None,
    # measurement
    # ===========
    "measurement/load0_name": "measurement/load_emr_keys/0",
    "measurement/load1_name": "measurement/load_emr_keys/1",
    "measurement/load2_name": "measurement/load_emr_keys/2",
    "measurement/load3_name": "measurement/load_emr_keys/3",
    "measurement/load4_name": "measurement/load_emr_keys/4",
    # optimization
    # ============
    "optimization/interval": None,
    "optimization/ev_available_charge_rates_percent": (
        "devices/electric_vehicles/ev0/charge_rates",
        # The defaults of 0.1.0 were fractions already, despite the name.
        lambda v: [x / 100 for x in v] if max(v, default=0) > 1 else v,
    ),
    # pvforecast
    # ==========
    # - PVForecastAkkudoktor
    # - PVForecastVrm
    "pvforecast/provider_settings/PVForecastVrm/pvforecast_vrm_token": "pvforecast/vrm/token",
    "pvforecast/provider_settings/PVForecastVrm/pvforecast_vrm_idsite": "pvforecast/vrm/site_id",
    "pvforecast/provider_settings/load_vrm_idsite": "pvforecast/vrm/site_id",
    "pvforecast/provider_settings/load_vrm_token": "pvforecast/vrm/token",
    # - PVForecastPVNode
    "pvforecast/provider_settings/PVForecastPVNode/api_key": "pvforecast/pvnode/api_key",
    "pvforecast/provider_settings/PVForecastPVNode/site_id": "pvforecast/pvnode/site_id",
    "pvforecast/provider_settings/PVForecastPVNode/forecast_days": "pvforecast/pvnode/forecast_days",
    # - PVForecastForecastSolar
    "pvforecast/provider_settings/PVForecastForecastSolar/api_key": "pvforecast/forecastsolar/api_key",
    # - PVForecastSolcast
    "pvforecast/provider_settings/PVForecastSolcast/api_key": "pvforecast/solcast/api_key",
    "pvforecast/provider_settings/PVForecastSolcast/site_id": "pvforecast/solcast/site_id",
    # - PVForecastImport
    "pvforecast/provider_settings/PVForecastImport/import_file_path": "pvforecast/pvforecastimport/import_file_path",
    "pvforecast/provider_settings/PVForecastImport/import_json": "pvforecast/pvforecastimport/import_json",
    "pvforecast/provider_settings/import_file_path": "pvforecast/pvforecastimport/import_file_path",
    "pvforecast/provider_settings/import_json": "pvforecast/pvforecastimport/import_json",
    # weather
    # =======
    # - WeatherImport
    "weather/provider_settings/WeatherImport/import_file_path": "weather/weatherimport/import_file_path",
    "weather/provider_settings/WeatherImport/import_json": "weather/weatherimport/import_json",
    "weather/provider_settings/import_file_path": "weather/weatherimport/import_file_path",
    "weather/provider_settings/import_json": "weather/weatherimport/import_json",
}

# -----------------------------
# Global migration stats
# -----------------------------
migrated_source_paths: Set[str] = set()
mapped_count: int = 0
auto_count: int = 0
skipped_paths: List[str] = []


def _site_settings(
    config_data: Dict[str, Any], overrides: Optional[List[Dict[str, Any]]] = None
) -> Any:
    """Return general settings with the site (time zone) that applies to the migrated data.

    Args:
        config_data: The configuration data to migrate.
        overrides: Settings with priority over the data, highest first, see
            ``migrate_config_data``.
    """
    from akkudoktoreos.config.config import (
        _ZONE_FIELDS,
        ConfigEOS,
        SettingsEOSDefaults,
    )

    if overrides is None:
        in_use = ConfigEOS._source_settings
        sources = [config_data, in_use.get("env", {}), in_use.get("dotenv", {})]
    else:
        sources = [*overrides, config_data]
    site: Dict[str, Any] = {}
    for source in reversed(sources):
        general = source.get("general")
        if isinstance(general, dict):
            site |= general
    settings = SettingsEOSDefaults().general
    for name in _ZONE_FIELDS:
        if name in site:
            try:
                setattr(settings, name, site[name])
            except ValueError as e:
                # The migration skips such a value as well: the default applies.
                logger.warning(f"Invalid value of 'general/{name}' ignored: {e}")
    return settings


def migrate_config_data(
    config_data: Dict[str, Any],
    overrides: Optional[List[Dict[str, Any]]] = None,
    reject_invalid: bool = False,
) -> "SettingsEOSDefaults":
    """Migrate configuration data to the current version settings.

    Device times without timezone are local time at the site of the migrated settings, not of the
    configuration in use.

    Args:
        config_data: The configuration data to migrate.
        overrides: Settings that override the data when it is loaded (environment, dotenv),
            highest priority first; they may name another site. None if the data overrides the
            environment, as a backup does: the environment then only supplies a missing site.
        reject_invalid: Raise an error for an invalid value of a setting. By default, the value is
            left out with a warning. Keys that are no settings are always left out.

    Returns:
        SettingsEOSDefaults: The migrated settings.

    Raises:
        ValueError: If a value is not valid and `reject_invalid` is set. The devices and the
            planning settings are always checked, except for what depends on settings that only
            the environment may hold.
    """
    # The environment can hold device settings the data depends on. The setup checks them together,
    # and for a file _check_devices_with() before the migrated one replaces it.
    if overrides is None or any(source.get("devices") for source in overrides):
        partial: contextlib.AbstractContextManager[None] = validating_partial_update()
    else:
        partial = contextlib.nullcontext()
    with validating_with(_site_settings(config_data, overrides)), partial:
        return _migrate_config_data(config_data, reject_invalid)


def _migrate_config_data(
    config_data: Dict[str, Any], reject_invalid: bool = False
) -> "SettingsEOSDefaults":
    """Migrate configuration data within the context of its site, see ``migrate_config_data``."""
    global migrated_source_paths, mapped_count, auto_count, skipped_paths

    # Reset globals at the start of each migration
    migrated_source_paths = set()
    mapped_count = 0
    auto_count = 0
    skipped_paths = []

    from akkudoktoreos.config.config import SettingsEOSDefaults
    from akkudoktoreos.prediction.pvforecastakkudoktorlocal import (
        PVForecastAkkudoktorLocalCommonSettings,
        normalize_akkudoktor_settings,
    )

    # Normalize this provider before the generic field-by-field transfer. Validate
    # coupled bounds together so a transient intermediate default cannot lose them.
    config_data = dict(config_data)
    from akkudoktoreos.optimization.optimization import OptimizationCommonSettings

    pv_settings = normalize_akkudoktor_settings(config_data.get("pvforecast"))
    if isinstance(pv_settings, dict):
        config_data["pvforecast"] = pv_settings
    # Before the device lists become maps: config paths with list positions follow the device id.
    config_data = _migrate_config_entity_device_positions(config_data)
    config_data = _convert_devices_before_profiles(config_data)
    # Before the device maps are validated: an entry may have another key than its device_id.
    config_data = _key_maps_by_id(config_data)
    config_data = _add_distribution_kinds(config_data)

    new_config = SettingsEOSDefaults()
    if isinstance(optimization := config_data.get("optimization"), dict):
        genetic0 = optimization.get("genetic0")
        if (
            optimization.get("algorithm") == "GENETIC0"
            and isinstance(genetic0, dict)
            and "horizon_hours" in genetic0
        ):
            logger.warning(
                "optimization.genetic0.horizon_hours is not used as planning horizon: GENETIC0 "
                "planned up to the end of the forecasts, and the value only limited the charging "
                "of the vehicle. Set optimization.horizon_hours to change the planning horizon."
            )
        # Validate the migrated settings together, including the entire penalties map.
        with _validating_section("optimization"):
            planning = OptimizationCommonSettings.model_validate(optimization)
        new_config.set_nested_value("optimization", planning)
        migrated_source_paths.add("optimization")
        mapped_count += 1
    if isinstance(pv_settings, dict) and "akkudoktor" in pv_settings:
        with _validating_section("pvforecast/akkudoktor"):
            local_settings = PVForecastAkkudoktorLocalCommonSettings.model_validate(
                pv_settings["akkudoktor"]
            )
        new_config.set_nested_value("pvforecast/akkudoktor", local_settings)
        migrated_source_paths.add("pvforecast/akkudoktor")
        mapped_count += 1

    # These dynamic maps contain entries whose required fields must be validated together.
    # A leaf-wise migration can leave a partly initialized heat source or zone behind.
    for path in ("measurement/channels", "presence/zones", "thermal/zones", "devices/heat_sources"):
        value = _get_json_nested_value(config_data, path)
        if value is not None:
            with _validating_section(path.split("/")[0]):
                new_config.set_nested_value(path, value)
            migrated_source_paths.add(path)
            mapped_count += 1

    # 1) Apply explicit migration map
    for old_path, mapping in MIGRATION_MAP.items():
        new_path = None
        transform = None
        keep_default = False

        if mapping is None:
            migrated_source_paths.add(old_path.strip("/"))
            logger.debug(f"🗑️ Migration map: dropping '{old_path}'")
            continue
        if isinstance(mapping, tuple):
            new_path = mapping[0]
            for m in mapping[1:]:
                if m is _KEEP_DEFAULT:
                    keep_default = True
                elif callable(m):
                    transform = cast(Callable[[Any], Any], m)
        else:
            new_path = mapping

        old_value = _get_json_nested_value(config_data, old_path)
        if old_value is None:
            if keep_default:
                migrated_source_paths.add(old_path.strip("/"))
                mapped_count += 1
                logger.debug(f"✅ Migrated mapped '{old_path}' → keeping new default")
            else:
                migrated_source_paths.add(old_path.strip("/"))
                mapped_count += 1
                logger.debug(f"✅ Migrated mapped '{old_path}' → 'None'")
            continue

        try:
            if transform:
                old_value = transform(old_value)
            if old_path == "optimization/ev_available_charge_rates_percent":
                from akkudoktoreos.devices.settings.batterysettings import (
                    BatteriesCommonSettings,
                )

                vehicles = new_config.devices.electric_vehicles
                if not vehicles:
                    vehicles = {"ev0": BatteriesCommonSettings(device_id="ev0")}
                    new_config.devices.electric_vehicles = vehicles
                device_id = next(iter(vehicles))
                new_path = f"devices/electric_vehicles/{device_id}/charge_rates"
            new_config.set_nested_value(new_path, old_value)
            migrated_source_paths.add(old_path.strip("/"))
            mapped_count += 1
            # Without the value: it may be a credential.
            logger.debug(f"✅ Migrated mapped '{old_path}' → '{new_path}'")
        except Exception as e:
            if old_path in (f"devices/{group}" for group in _DEVICE_KEY_PREFIXES):
                # Never lose the limits of the devices: no migration at all.
                with _validating_section("devices"):
                    raise
            if reject_invalid:
                # The message of another error may hold the value, which may be a credential.
                messages = [message for _, message in _validation_errors(e)]
                reason = "; ".join(messages) or "The value is not valid."
                raise ValueError(f"{old_path.replace('/', '.')}: {reason}") from None
            logger.opt(exception=True).warning(
                f"Failed mapped migration '{old_path}' -> '{new_path}': {e}"
            )

    # 2) Automatic migration for remaining fields
    auto_count += _migrate_matching_fields(
        config_data, new_config, migrated_source_paths, skipped_paths
    )
    rejected_paths = [path for path in skipped_paths if _is_setting(new_config, path)]
    if reject_invalid and rejected_paths:
        new_config = _with_rejected_values(new_config, config_data, rejected_paths)
        rejected_paths = []
    SettingsEOSDefaults.model_validate(new_config)

    # 3) Ensure version
    try:
        new_config.set_nested_value("general/version", __version__)
    except Exception as e:
        logger.warning(f"Could not set version on new configuration model: {e}")

    # 4) Log final migration summary
    logger.info(
        f"Migration summary: "
        f"mapped fields: {mapped_count}, automatically migrated: {auto_count}, skipped: {len(skipped_paths)}"
    )
    if skipped_paths:
        logger.debug(f"Skipped paths: {', '.join(skipped_paths)}")
    for path in rejected_paths:
        # Without the value: it may be a credential.
        logger.warning(
            f"The value of '{path}' in the configuration file is not valid any more and was left "
            "out. Set it again."
        )

    logger.success(f"Configuration successfully migrated to version {__version__}.")
    return new_config


def _is_setting(settings: "SettingsEOSDefaults", path: str) -> bool:
    """Return whether a path is a setting of this version. Otherwise, nothing is lost with it."""
    try:
        settings._validate_path_structure(path)
    except Exception:
        return False
    return True


def _leaf_paths(value: Any, path: str) -> List[str]:
    """Return the paths of all values below a path that are neither an object nor a list."""
    if isinstance(value, dict):
        items = list(value.items())
    elif isinstance(value, list):
        items = list(enumerate(value))
    else:
        return [path]
    return [leaf for key, member in items for leaf in _leaf_paths(member, f"{path}/{key}")]


def unknown_settings(config_data: Dict[str, Any]) -> List[str]:
    """Return what the migration of configuration data leaves out, as it is no setting.

    Settings of a former version that were removed on purpose are not included, nor are computed
    values. Neither are the ones within a device: the migration converts a device as a whole, and
    many of its former settings have another name now.

    Args:
        config_data: The configuration data.

    Returns:
        List[str]: The paths, e.g. ``"prediction/hourz"``. For a section without any setting, only
            the path of the section.
    """
    from akkudoktoreos.config.config import SettingsEOSDefaults
    from akkudoktoreos.optimization.optimization import normalize_optimization_settings

    config_data = _strip_computed_fields(config_data, SettingsEOSDefaults)
    settings = migrate_config_data(config_data, reject_invalid=True)
    paths = list(skipped_paths)
    # The migration validates these sections as a whole, which ignores unknown settings.
    optimization = config_data.get("optimization")
    paths += _leaf_paths(normalize_optimization_settings(optimization, False), "optimization")
    for path in ("pvforecast/akkudoktor", "pvforecast/planes"):
        paths += _leaf_paths(_get_json_nested_value(config_data, path), path)
    unknown: List[str] = []
    for path in paths:
        if _get_json_nested_value(config_data, path) is None:
            continue  # Without a value, nothing is lost
        keys = path.split("/")
        parts = ["/".join(keys[: end + 1]) for end in range(len(keys))]
        first = next((part for part in parts if not _is_setting(settings, part)), None)
        if first is None or first in unknown or first in MIGRATION_MAP:
            continue
        if first != "optimization/algorithms":  # A computed value of a former version
            unknown.append(first)
    return unknown


def _with_rejected_values(
    settings: "SettingsEOSDefaults", config_data: Dict[str, Any], paths: List[str]
) -> "SettingsEOSDefaults":
    """Return migrated settings with the values that could not be set one by one.

    Some values are only valid together, e.g. a switch and what it needs. All of them are therefore
    validated at once.

    Args:
        settings: The migrated settings without the values.
        config_data: The data they were migrated from.
        paths: The paths of the values.

    Returns:
        SettingsEOSDefaults: The settings with the values.

    Raises:
        ValidationError: If the settings are not valid with the values.
    """
    data = settings.model_dump(exclude_defaults=True, exclude_computed_fields=True)
    for path in paths:
        value = _get_json_nested_value(config_data, path)
        if value is None:
            continue  # Not set, the default applies
        *parents, key = path.split("/")
        section = data
        for parent in parents:
            if not isinstance(section.get(parent), dict):
                section[parent] = {}
            section = section[parent]
        section[key] = value
    return type(settings).model_validate(data)


# Settings that mean something else when they are empty than when they are missing.
# Battery rates: an empty list controls the plan. Trusted hosts and frame ancestors: an empty list
# allows only the own ones, a missing one allows all. MQTT filters: an empty list publishes nothing, a
# missing one everything.
_MEANINGFUL_EMPTY_LISTS = frozenset(
    {
        "discharge_rates",
        "grid_export_rates",
        "trusted_hosts",
        "frame_ancestors",
        "solution_keys",
        "device_ids",
    }
)
# Time windows: an empty sequence never allows a run, a missing one always does. Without its
# default, the empty list of windows, the sequence is an empty dictionary.
_MEANINGFUL_EMPTY_WINDOWS = frozenset(
    {"time_windows", "cycle_time_windows", "reserve_soc_time_windows"}
)
# Settings whose null switches something off that is on by default.
_SWITCHED_OFF_BY_NULL = (
    "database/autosave_interval_sec",
    "database/compaction_interval_sec",
    "measurement/emr_max_gap_seconds",
    "thermal/electric_power_block_seconds",
    "measurement/historic_hours",
)


def _is_meaningful(path: str, value: Any) -> bool:
    """Return whether an empty value of the setting at a path differs from a missing one."""
    if value is None:
        return path in _SWITCHED_OFF_BY_NULL
    key = path.rsplit("/", 1)[-1]
    if value == []:
        return key in _MEANINGFUL_EMPTY_LISTS
    if value == {}:
        return key in _MEANINGFUL_EMPTY_WINDOWS
    return True


def settings_file_data(settings: "SettingsEOSDefaults") -> dict[str, Any]:
    """Return settings as JSON data for a configuration file.

    Computed fields, defaults and None values are left out, except for a None that switches
    something off that is on by default.

    Args:
        settings (SettingsEOSDefaults): The settings.

    Returns:
        dict[str, Any]: The settings as JSON data.
    """
    # Need model_dump_json (not model_dump) because of special serialisation.
    data: dict[str, Any] = json.loads(
        settings.model_dump_json(
            exclude_computed_fields=True,
            exclude_defaults=True,
            exclude_none=True,
            by_alias=True,
        )
    )
    for path in _SWITCHED_OFF_BY_NULL:
        section, key = path.split("/")
        if getattr(getattr(settings, section), key) is None:
            data.setdefault(section, {})[key] = None
    return data


def remove_empty(obj: Any, path: str = "") -> Any:
    """Prune empty settings except those where empty differs from missing.

    Args:
        obj (Any): The settings, or the part of them at `path`.
        path (str): Path of the part, e.g. "measurement/". Empty for all settings.

    Returns:
        Any: The settings without the empty ones.
    """
    if isinstance(obj, dict):
        cleaned = {k: remove_empty(v, f"{path}{k}/") for k, v in obj.items()}
        return {k: v for k, v in cleaned.items() if _is_meaningful(f"{path}{k}", v)}
    elif isinstance(obj, list):
        cleaned_list = [remove_empty(v, path) for v in obj]
        # Remove empty elements
        return [v for v in cleaned_list if v not in (None, {}, [])]
    else:
        return obj


def _replace_config_file(config_file: Path, content: str, backup_file: Optional[Path]) -> None:
    """Replace the content of the configuration file, atomically where possible.

    The content is written to a temporary file next to the configuration file, which then
    replaces it. If writing fails, the configuration file is left untouched. The new file keeps
    the permission bits of the old one, and its owner where possible. A symbolic link is kept, the
    file it points to is replaced.

    A file that can not be replaced, e.g. a single-file bind mount of a container or a file in a
    read-only folder, is written in place instead, but only if there is a backup of it. If writing
    in place fails, the file is restored from the backup.

    Args:
        config_file (Path): The existing configuration file.
        content (str): The new content of the configuration file.
        backup_file (Optional[Path]): A copy of the configuration file, None if there is none.

    Raises:
        OSError: If the content can not be written.
    """

    def write_in_place(reason: OSError) -> None:
        if backup_file is None:
            raise reason
        logger.debug(f"Could not replace '{config_file}' ({reason}), writing it in place.")
        try:
            with config_file.open("w", encoding="utf-8", newline="\n") as f_out:
                f_out.write(content)
        except OSError:
            shutil.copyfile(backup_file, config_file)
            raise

    config_file = config_file.resolve()
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=config_file.parent, prefix=f".{config_file.name}.", suffix=".tmp"
        )
    except OSError as e:
        if e.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        write_in_place(e)
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f_out:
            f_out.write(content)
            f_out.flush()
            os.fsync(f_out.fileno())
        status = config_file.stat()
        if hasattr(os, "chown"):
            with contextlib.suppress(OSError):  # Only root may give a file away
                os.chown(tmp_name, status.st_uid, status.st_gid)
        os.chmod(tmp_name, stat.S_IMODE(status.st_mode))
        try:
            os.replace(tmp_name, config_file)
        except OSError as e:
            write_in_place(e)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def write_config_file(config_file: Path, content: str) -> None:
    """Write the configuration file. If that fails, the previous content is kept.

    Args:
        config_file (Path): The configuration file. It is created if it does not exist.
        content (str): The new content of the configuration file.

    Raises:
        OSError: If the content can not be written.
    """
    if not config_file.exists():
        try:
            config_file.write_text(content, encoding="utf-8", newline="\n")
        except OSError:
            # The part that was written is no configuration. A symbolic link is kept.
            config_file.resolve().unlink(missing_ok=True)
            raise
        return
    try:
        temporary_directory = tempfile.TemporaryDirectory()
    except OSError as e:
        # No writable temporary directory, e.g. a container with a read-only root file system.
        # The copy is only needed to write the file in place; replacing it works without.
        logger.debug(f"No temporary copy of '{config_file}': {e}")
        _replace_config_file(config_file, content, None)
        return
    with temporary_directory as backup_dir:
        copy = Path(backup_dir) / config_file.name
        backup_file: Optional[Path] = copy
        try:
            shutil.copyfile(config_file, copy)
        except OSError as e:
            logger.debug(f"No temporary copy of '{config_file}': {e}")
            backup_file = None
        _replace_config_file(config_file, content, backup_file)


def _check_devices_with(settings: Dict[str, Any], overrides: List[Dict[str, Any]]) -> None:
    """Check what the migration left out as the environment may hold what a device depends on.

    Any other error of the devices is left to the setup, which checks all settings together.

    Args:
        settings: The migrated content of the file.
        overrides: Settings that override the file, see ``migrate_config_data``.

    Raises:
        ValueError: If the devices are not valid together with the overrides.
    """
    from akkudoktoreos.devices.devices import DevicesCommonSettings

    devices: Dict[str, Any] = {}
    with validating_with(_site_settings(settings, overrides)):
        try:
            for source in (settings, *reversed(overrides)):
                devices = deep_merge(devices, convert_former_source(source).get("devices") or {})
            with validating_partial_update():
                DevicesCommonSettings.model_validate(devices)
        except ValueError:
            return
        with _validating_section("devices"):
            DevicesCommonSettings.model_validate(devices)


def migrate_file_data(
    config_data: Dict[str, Any], overrides: Optional[List[Dict[str, Any]]] = None
) -> Dict[str, Any]:
    """Return the content of a configuration file, migrated to the current version.

    Args:
        config_data: The content of the file.
        overrides: Settings that override the file, see ``migrate_config_data``.

    Raises:
        MigrationError: If the content can not be migrated.
    """
    from akkudoktoreos.config.config import SettingsEOSDefaults

    try:
        new_config = migrate_config_data(
            _strip_computed_fields(config_data, SettingsEOSDefaults), overrides or []
        )
        settings = remove_empty(settings_file_data(new_config))
        if overrides and any(source.get("devices") for source in overrides):
            _check_devices_with(settings, overrides)
        return settings
    except Exception as e:
        raise MigrationError(f"The configuration file could not be migrated: {e}") from e


def migrate_config_file(
    config_file: Path, backup_file: Path, overrides: Optional[List[Dict[str, Any]]] = None
) -> bool:
    """Migrate configuration file to the current version.

    Only a successful migration replaces the file; the old file is copied to the backup file
    right before. A failed migration leaves the file untouched and makes no backup.

    Args:
        config_file: The configuration file.
        backup_file: Where the old file is copied to.
        overrides: Settings that override the file, see ``migrate_config_data``.

    Returns:
        bool: True if up-to-date or successfully migrated, False on failure.
    """
    global migrated_source_paths, mapped_count, auto_count, skipped_paths

    # Reset globals at the start of each migration
    migrated_source_paths = set()
    mapped_count = 0
    auto_count = 0
    skipped_paths = []

    try:
        with config_file.open("r", encoding="utf-8") as f:
            config_data: Dict[str, Any] = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        logger.error(f"Failed to read configuration file '{config_file}': {e}")
        return False

    match config_data:
        case {"general": {"version": v}} if v == __version__:
            logger.debug(f"Configuration file '{config_file}' is up to date (v{v}).")
            return True
        case _:
            logger.info(
                f"Configuration file '{config_file}' is missing current version info. "
                f"Starting migration to v{__version__}..."
            )

    try:
        json_str = json.dumps(
            migrate_file_data(config_data, overrides), indent=4, ensure_ascii=False
        )

        # Backup existing file - we already know it is existing. Copy it: the file stays in
        # place until the migrated configuration replaces it.
        backed_up_file: Optional[Path] = None
        try:
            shutil.copy2(config_file, backup_file)
            backed_up_file = backup_file
            logger.info(f"Backed up old configuration to '{backup_file}'.")
        except Exception as e_copy:
            logger.warning(
                f"Failed to backup existing config ({e_copy}). Continuing without backup."
            )

        # Write migrated configuration
        try:
            _replace_config_file(config_file, json_str, backed_up_file)
        except Exception as e_write:
            logger.error(f"Failed to write migrated configuration to '{config_file}': {e_write}")
            return False

        return True

    except Exception as e:
        logger.exception(f"Unexpected error during migration: {e}")
        return False


def _get_json_nested_value(data: dict, path: str) -> Any:
    """Retrieve a nested value from a JSON-like dict using '/'-separated path."""
    current: Any = data
    for part in path.strip("/").split("/"):
        if isinstance(current, list):
            try:
                part_idx = int(part)
                current = current[part_idx]
            except (ValueError, IndexError):
                return None
        elif isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        else:
            return None
    return current


def _migrate_matching_fields(
    source: Dict[str, Any],
    target_model: Any,
    migrated_source_paths: Set[str],
    skipped_paths: List[str],
    prefix: str = "",
) -> int:
    """Recursively copy matching keys from source dict into target_model using set_nested_value.

    Returns:
        int: number of fields successfully auto-migrated
    """
    count: int = 0
    for key, value in source.items():
        full_path = f"{prefix}/{key}".strip("/")

        if full_path in migrated_source_paths:
            continue

        if isinstance(value, dict) and any("/" in str(k) for k in value):
            # Keys containing "/" (e.g. config paths used as mapping keys) can not be
            # addressed by a "/"-separated path - migrate the whole dict as one value.
            try:
                target_model.set_nested_value(full_path, value)
                count += 1
            except Exception:
                skipped_paths.append(full_path)
        elif isinstance(value, dict):
            count += _migrate_matching_fields(
                value, target_model, migrated_source_paths, skipped_paths, full_path
            )
        else:
            try:
                target_model.set_nested_value(full_path, value)
                count += 1
            except Exception:
                skipped_paths.append(full_path)
                continue
    return count


def _unwrap_model_type(annotation: Any) -> type[BaseModel] | None:
    """Extract a BaseModel subclass from complex typing annotations.

    Supports:
    - Optional[T]
    - T | None
    - Union[T, ...]
    - Annotated[T, ...]
    """
    origin = get_origin(annotation)

    # Direct BaseModel
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation

    # Handle Union / Optional / |
    if origin in (Union, types.UnionType):
        for arg in get_args(annotation):
            model = _unwrap_model_type(arg)
            if model:
                return model
        return None

    # Handle Annotated[T, ...]
    if origin is not None:
        for arg in get_args(annotation):
            model = _unwrap_model_type(arg)
            if model:
                return model

    return None


def _strip_computed_fields(
    data: Any,
    model: type[BaseModel],
) -> Any:
    """Recursively remove computed fields from input data.

    This removes only fields declared via `@computed_field`
    in the Pydantic model hierarchy.

    Unknown fields are preserved to allow later migration handling.

    Args:
        data: Raw JSON-like data.
        model: Target Pydantic model class.

    Returns:
        Cleaned data structure.
    """
    if not isinstance(data, dict):
        return data

    cleaned = dict(data)

    # Remove computed fields at this level
    for field_name in model.model_computed_fields:
        cleaned.pop(field_name, None)

    # Recurse into declared model fields
    for field_name, field in model.model_fields.items():
        if field_name not in cleaned:
            continue

        value = cleaned[field_name]
        annotation = field.annotation
        origin = get_origin(annotation)

        # Dictionary keys are runtime names; the value model still declares computed fields.
        if origin is dict and isinstance(value, dict):
            entry_type = _unwrap_model_type(get_args(annotation)[1])
            if entry_type:
                cleaned[field_name] = {
                    key: _strip_computed_fields(entry, entry_type) for key, entry in value.items()
                }
            continue

        # 1️⃣ Direct nested model or Optional/Union-wrapped model
        nested_model = _unwrap_model_type(annotation)
        if nested_model and isinstance(value, dict):
            cleaned[field_name] = _strip_computed_fields(value, nested_model)
            continue

        # 2️⃣ List of models
        if origin is list:
            item_type = get_args(annotation)[0]
            nested_model = _unwrap_model_type(item_type)

            if nested_model and isinstance(value, list):
                cleaned[field_name] = [
                    _strip_computed_fields(v, nested_model) if isinstance(v, dict) else v
                    for v in value
                ]
            continue

    return cleaned
