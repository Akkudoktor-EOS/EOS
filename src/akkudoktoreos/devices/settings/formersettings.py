"""Compatibility with EOS device settings from before device profiles.

Before device profiles, the size, power limits and efficiencies of a battery or an inverter
were fields of the device. They are fields of its ``profile_adjustment`` now. The functions
here convert the former fields of the configuration file, the environment variables and the
clients. A value that can not be converted unambiguously is an error, it is never dropped.
"""

import json
import math
from typing import TYPE_CHECKING, Any, Optional

from pydantic import BaseModel

if TYPE_CHECKING:
    from akkudoktoreos.devices.devices import DevicesCommonSettings

# Battery profile without limits of its own, as before battery profiles.
LEGACY_BATTERY_PROFILE = "legacy-flat"
LEGACY_INVERTER_PROFILE = "legacy-flat"

_BATTERY_FIELDS: dict[str, tuple[str, Any]] = {
    "capacity_wh": ("nominal_capacity_wh", 8000),
    "max_charge_power_w": ("max_charge_power_w", 5000.0),
    "charging_efficiency": ("charge_efficiency", 0.88),
    "discharging_efficiency": ("discharge_efficiency", 0.88),
}
# Device collection -> former field -> (field of the profile adjustment, former default)
FORMER_FIELDS: dict[str, dict[str, tuple[str, Any]]] = {
    "batteries": _BATTERY_FIELDS,
    "electric_vehicles": _BATTERY_FIELDS,
    "inverters": {
        "max_power_w": ("nominal_power_w", None),
        "max_ac_charge_power_w": ("max_ac_charge_power_w", None),
        "ac_to_dc_efficiency": ("ac_to_dc_efficiency", 1.0),
        "dc_to_ac_efficiency": ("dc_to_ac_efficiency", 1.0),
        "dc_to_ac_efficiency_curve": ("dc_to_ac_efficiency_curve", None),
        "ac_charge_limits_total_charge": ("ac_charge_limits_total_charge", False),
    },
}
# Inverter field of PR #1531, the import limit of the grid connection now.
FORMER_IMPORT_LIMIT = "max_grid_import_power_w"
PROFILE_KEYS = ("battery_profile", "inverter_profile", "profile_adjustment")


# Released configuration versions with the flat device model. Missing fields on these
# versions use historical defaults, even when no flat device field remains in the file.
FORMER_VERSIONS = {"0.2.0", "0.3.0", "0.4.0rc1", "0.4.0rc2", "0.4.0rc3"}


def is_former_version(settings: Any) -> bool:
    """Return whether settings name a version before device profiles in ``general.version``."""
    general = settings.get("general") if isinstance(settings, dict) else None
    return isinstance(general, dict) and str(general.get("version")) in FORMER_VERSIONS


def uses_direct_marketing(settings: Any, current: Any = None) -> bool:
    """Return whether settings use direct marketing, else whether the current tariff does.

    Args:
        settings: All settings of a file or of a client.
        current: The current settings of the feed-in tariff, if any.
    """
    name = "direct_marketing_enabled"
    tariff = settings.get("feedintariff") if isinstance(settings, dict) else None
    if isinstance(tariff, dict) and name in tariff:
        return tariff[name] is True
    return getattr(current, name, False) is True


def has_former_fields(group: str, item: Any) -> bool:
    """Return whether the settings of a device hold a former field."""
    return isinstance(item, dict) and any(name in item for name in FORMER_FIELDS.get(group, {}))


def convert_former_device(
    group: str, item: dict[str, Any], complete: bool, direct_marketing: bool = False
) -> dict[str, Any]:
    """Return the settings of a device with the former fields converted.

    Args:
        group: Device collection, e.g. ``batteries``.
        item: Settings of the device, not changed.
        complete: Whether these are all settings of a device without a device profile. The
            former defaults then apply to the fields that are left out.
        direct_marketing: Whether direct marketing is used. PV charging of a battery could then
            be switched off without a setting.

    Raises:
        ValueError: For an empty value, or if the new field has another value.
    """
    fields = FORMER_FIELDS[group]
    device = {name: value for name, value in item.items() if name not in fields}
    values = {name: default for name, (_, default) in fields.items()} if complete else {}
    values.update({name: item[name] for name in fields if name in item})
    if complete and group == "inverters":
        # Before device profiles the load forecast was the only source of idle load.
        device["inverter_profile"] = LEGACY_INVERTER_PROFILE
    elif complete:
        device["battery_profile"] = LEGACY_BATTERY_PROFILE
        if group == "batteries" and direct_marketing:
            device.setdefault("pv_charge_switchable", True)
        if values["max_charge_power_w"] is None:
            values["max_charge_power_w"] = values["capacity_wh"]  # as no limit before
    adjustment = dict(item.get("profile_adjustment") or {})
    for name, value in values.items():
        field, default = fields[name]
        if value is None and default is not None:
            raise ValueError(f"'{name}' must not be empty.")
        # The charge power of a battery also limited discharging.
        targets = [field, "max_discharge_power_w"] if name == "max_charge_power_w" else [field]
        for target in targets:
            if adjustment.setdefault(target, value) != value:
                raise ValueError(f"'{name}' contradicts 'profile_adjustment.{target}'.")
    return {**device, "profile_adjustment": adjustment}


def move_former_import_limit(devices: dict[str, Any]) -> dict[str, Any]:
    """Return device settings with the lowest import limit as the one of the grid connection.

    Args:
        devices: Settings of all devices, not changed. A collection may be a list.

    Raises:
        ValueError: If a former limit is not above 0. There is no such limit anymore.
    """
    inverters = devices.get("inverters")
    items = inverters.values() if isinstance(inverters, dict) else inverters
    if not isinstance(items, (list, type({}.values()))):
        return devices
    former = [
        i[FORMER_IMPORT_LIMIT] for i in items if isinstance(i, dict) and FORMER_IMPORT_LIMIT in i
    ]
    if not former:
        return devices

    def rest(item: Any) -> Any:
        if not isinstance(item, dict):
            return item
        return {name: value for name, value in item.items() if name != FORMER_IMPORT_LIMIT}

    result = dict(devices)
    result["inverters"] = (
        {key: rest(item) for key, item in inverters.items()}
        if isinstance(inverters, dict)
        else [rest(item) for item in items]
    )
    if any(isinstance(limit, bool) for limit in former):
        raise ValueError(f"'{FORMER_IMPORT_LIMIT}' must be a number.")
    try:
        limits = [float(limit) for limit in former if limit is not None]
    except (TypeError, ValueError):  # Its message holds the value, but not the name
        raise ValueError(f"'{FORMER_IMPORT_LIMIT}' must be a number.") from None
    if any(not 0 < limit < math.inf for limit in limits):
        raise ValueError(f"'{FORMER_IMPORT_LIMIT}' must be above 0.")
    grid = devices.get("grid_connection") or {}
    grid = grid.model_dump(exclude_unset=True) if isinstance(grid, BaseModel) else dict(grid)
    if grid.get("import_limit_w") is not None:
        limits.append(float(grid["import_limit_w"]))
    if limits:
        result["grid_connection"] = {**grid, "import_limit_w": min(limits)}
    return result


def convert_former_source(settings: dict[str, Any]) -> dict[str, Any]:
    """Return the settings of a settings source, e.g. the environment, with device fields converted.

    The import limit is moved later, as the lowest limit of all sources applies.
    """
    devices = settings.get("devices")
    if not isinstance(devices, dict):
        return settings
    devices = dict(devices)
    for group in FORMER_FIELDS.keys() & devices.keys():
        if not isinstance(devices[group], dict):
            continue
        devices[group] = dict(devices[group])
        for key, item in devices[group].items():
            if not has_former_fields(group, item):
                continue
            curve = item.get("dc_to_ac_efficiency_curve")
            if isinstance(curve, str):  # The environment does not decode unknown fields
                item = {**item, "dc_to_ac_efficiency_curve": json.loads(curve)}
            devices[group][key] = convert_former_device(group, item, False)
    return {**settings, "devices": devices}


def _has_own_limits(device: Any) -> bool:
    """Return whether a device has settings its former fields can not express."""
    adjustment = device.profile_adjustment
    if hasattr(device, "inverter_profile"):
        return (
            device.inverter_profile not in (LEGACY_INVERTER_PROFILE, "generic-hybrid")
            or adjustment.max_power_w is not None
        )
    # A profile that the device does not name is its default, e.g. generic-ev of a vehicle.
    own_profile = "battery_profile" in device.model_fields_set and device.battery_profile not in (
        LEGACY_BATTERY_PROFILE,
        "generic-lfp",
    )
    return (
        own_profile
        or adjustment.max_charge_power_w != adjustment.max_discharge_power_w
        or device.grid_export_rates == []
    )


def convert_client_devices(
    devices: dict[str, Any],
    current: "DevicesCommonSettings",
    replace: bool = False,
    former_version: bool = False,
    direct_marketing: bool = False,
) -> dict[str, Any]:
    """Return the devices a client sends with the former fields converted.

    Args:
        devices: Settings of the devices, not changed. The same object is returned if it has
            no former field.
        current: The current settings.
        replace: Whether the devices replace the current ones. Otherwise they are merged.
        former_version: Whether the client names a version before device profiles, see
            `is_former_version`. New devices then have the former defaults, as in a file.
        direct_marketing: Whether direct marketing is used, see `convert_former_device`.

    Raises:
        ValueError: If a value can not be converted, or a limit would be lost or raised that
            the former fields can not express.
    """
    result = dict(devices)
    changed = False
    for group in FORMER_FIELDS.keys() & devices.keys():
        items = devices[group]
        if not isinstance(items, dict):
            continue
        result[group] = dict(items)
        for key, item in items.items():
            device = (getattr(current, group) or {}).get(key)
            former = has_former_fields(group, item) or (
                former_version
                and device is None
                and isinstance(item, dict)
                and not any(k in item for k in PROFILE_KEYS)
            )
            # The former import limit is moved below, but its client does not know own limits.
            if not former and not (
                group == "inverters" and isinstance(item, dict) and FORMER_IMPORT_LIMIT in item
            ):
                continue
            complete = (replace or device is None) and not any(k in item for k in PROFILE_KEYS)
            if (
                device is not None
                and (complete or "max_charge_power_w" in item and group != "inverters")
                and _has_own_limits(device)
            ):
                raise ValueError(f"devices/{group}/{key} has settings that need the new fields.")
            if former:
                result[group][key] = convert_former_device(group, item, complete, direct_marketing)
                changed = True
    moved = move_former_import_limit(result)
    if moved is not result:
        changed = True
        limit: Optional[float] = (moved.get("grid_connection") or {}).get("import_limit_w")
        current_limit = current.grid_connection.import_limit_w
        if current_limit is not None and (limit is None or limit > current_limit):
            raise ValueError(
                f"'{FORMER_IMPORT_LIMIT}' can not raise the limit; set "
                "devices/grid_connection/import_limit_w."
            )
        if replace and limit is not None and devices.get("grid_connection") is None:
            # Only the import limit changes. The other settings, e.g. the export limit, are kept.
            grid = current.grid_connection.model_dump(exclude_unset=True)
            moved = {**moved, "grid_connection": {**grid, "import_limit_w": limit}}
    if replace and changed and "grid_connection" not in moved:
        moved = {**moved, "grid_connection": current.grid_connection}
    return moved if changed else devices


def convert_client_value(
    path: str, value: Any, current: "DevicesCommonSettings", direct_marketing: bool = False
) -> tuple[str, Any, Optional[float]]:
    """Convert a value a client sets by its configuration path.

    Returns:
        ``(path, value, import limit)``: what to set instead. The import limit of the grid
        connection, if not None, has to be set as well.

    Raises:
        ValueError: See `convert_client_devices`.
    """
    keys = path.strip("/").split("/")
    if keys[0] != "devices":
        return path, value, None
    group = keys[1] if len(keys) > 1 else ""
    if not group and isinstance(value, dict):
        devices = convert_client_devices(value, current, True, direct_marketing=direct_marketing)
        return path, devices, None
    if len(keys) == 2 and group in FORMER_FIELDS:
        devices = convert_client_devices(
            {group: value}, current, True, direct_marketing=direct_marketing
        )
        if devices[group] is value:
            return path, value, None
        grid = devices.get("grid_connection")
        limit = grid.get("import_limit_w") if isinstance(grid, dict) else None
        return path, devices[group], limit
    if len(keys) != 4 or group not in FORMER_FIELDS:
        return path, value, None
    device_id, field = keys[2:]
    if group == "inverters" and field == FORMER_IMPORT_LIMIT:
        devices = convert_client_devices({group: {device_id: {field: value}}}, current)
        limit = (devices.get("grid_connection") or {}).get("import_limit_w")
        return "devices/grid_connection/import_limit_w", limit, None
    if field not in FORMER_FIELDS[group]:
        return path, value, None
    devices = convert_client_devices({group: {device_id: {field: value}}}, current)
    adjustment = devices[group][device_id]["profile_adjustment"]
    device = (getattr(current, group) or {}).get(device_id)
    if device is not None:
        present = device.profile_adjustment.model_dump(exclude_unset=True)
        adjustment = {**present, **adjustment}
    return f"devices/{group}/{device_id}/profile_adjustment", adjustment, None
