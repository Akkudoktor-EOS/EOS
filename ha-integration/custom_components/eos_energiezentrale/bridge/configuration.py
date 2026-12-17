"""Where the configuration lives: global settings in the entry, every device in its own subentry.

Storages, PV inverters, vehicles and household appliances are config subentries (Home Assistant
2025.3 and later), so the integration page offers "add" for each kind and "reconfigure" for each
device. The energy core still reads one options mapping; ``entry_options`` builds it from the
entry and its subentries, with ``devices`` and ``vehicles`` as before. Nothing else keeps a copy.

Version 1 entries kept the devices in the options as JSON lists. ``migrated`` turns each row into a
subentry without changing the row, so device identifiers (``<entry>_storage_<id>``,
``<entry>_vehicle_<id>``) and unique ids of the entities stay the same. A single storage or a
single wallbox from before the device lists keeps its flat options (``battery_type`` or
``wallbox_type`` …): its subentry carries them marked ``legacy`` or ``single``, because a list
would change the controller and the entity ids.

Household appliances stay in the file the panel writes; their subentry only names the appliance
(``appliance_id``), see ``bridge/appliance_entries.py``.
"""
from copy import deepcopy
import json

from ..const import DEFAULTS
from ..energy.control.devices import device_rows
from ..energy.control.drivers import BATTERY_DRIVERS

ENTRY_VERSION = 2
STORAGE = 'storage'
INVERTER = 'inverter'
VEHICLE = 'vehicle'
APPLIANCE = 'appliance'
DEVICE_TYPES = (STORAGE, INVERTER)
# Kind of a row of the device list for each subentry type.
KINDS = {STORAGE: 'battery', INVERTER: 'inverter'}
# Options of a single wallbox (before the vehicle list) and the vehicle row field each comes from.
SINGLE_VEHICLE = {'vehicle_name': 'name', 'vehicle_resource': 'resource', 'car_soc_entity': 'soc_entity',
                  'car_soc_scale': 'soc_scale', 'car_range_entity': 'range_entity', 'capacity_wh': 'capacity_wh',
                  'charging_efficiency': 'charging_efficiency', 'max_current_a': 'max_current_a',
                  'max_phases': 'max_phases', 'wallbox_type': 'wallbox_type'}
VEHICLE_FIELDS = frozenset({'id', 'name', 'resource', 'soc_entity', 'soc_scale', 'range_entity', 'capacity_wh',
                            'charging_efficiency', 'max_current_a', 'max_phases', 'wallbox_type',
                            'wallbox_parameters', 'connected_entity'})
# Options that only devices own; the options flow no longer offers them.
# Answers of the guided setup about the tariff; shown again when it runs once more, not read by the control.
GUIDED_TARIFF = 'guided_tariff'
DEVICE_OPTIONS = frozenset({'devices', 'vehicles', 'battery_type', 'battery_parameters', 'wallbox_parameters',
                            *SINGLE_VEHICLE})


def subentry_rows(subentries, kind):
    """Data of the subentries of one type, in the order they were added."""
    return [dict(subentry.data) for subentry in subentries.values() if subentry.subentry_type == kind]


def legacy_storage(row):
    """Options of a single storage from before the device list, or None."""
    legacy = row.get('legacy')
    return legacy if isinstance(legacy, dict) else None


def storage_options(rows):
    """``devices`` (and for a single old storage its plugin) as the energy core reads them."""
    if len(rows) == 1 and legacy_storage(rows[0]) is not None:
        legacy = legacy_storage(rows[0])
        return {'devices': 'null', 'battery_type': legacy['battery_type'],
                'battery_parameters': legacy['battery_parameters']}
    devices = []
    for row in rows:
        legacy = legacy_storage(row)
        # An old single storage next to listed devices is converted like the device manager did.
        devices.extend(device_rows({**DEFAULTS, **legacy, 'devices': 'null'}) if legacy is not None
                       else [{key: value for key, value in row.items() if key not in ('legacy', 'topology')}])
    return {'devices': json.dumps(devices)}


def vehicle_options(rows):
    """``vehicles`` or, for the single wallbox of an older installation, its flat options."""
    if not any(row.get('wallbox_type', 'none') != 'none' for row in rows):
        # Vehicles charge at a wallbox of the list; without any (the last one was deleted on the
        # integration page) they wait until one is added again instead of failing the setup.
        return {'vehicles': '[]', 'wallbox_type': 'none'}
    if len(rows) == 1 and rows[0].get('single'):
        row = rows[0]
        values = {option: row[field] for option, field in SINGLE_VEHICLE.items() if field in row}
        values.update(vehicles='[]', wallbox_parameters=json.dumps(row.get('wallbox_parameters', {})))
        return values
    return {'vehicles': json.dumps([{key: value for key, value in row.items() if key in VEHICLE_FIELDS}
                                    for row in rows])}


def options_from(base, subentries):
    """Options of the energy core: global settings with the devices of the subentries."""
    values = {**DEFAULTS, **base}
    values.update(storage_options(subentry_rows(subentries, STORAGE) + subentry_rows(subentries, INVERTER)))
    values.update(vehicle_options(subentry_rows(subentries, VEHICLE)))
    return values


def entry_options(entry):
    """Options of a config entry as the energy core reads them (see the module docstring)."""
    base = {key: value for key, value in {**entry.data, **entry.options}.items() if key != GUIDED_TARIFF}
    if entry.version < ENTRY_VERSION:
        return {**DEFAULTS, **base}
    return options_from(base, entry.subentries)


def global_options(entry):
    """Settings of the whole site, without what the devices own."""
    return {key: value for key, value in {**DEFAULTS, **entry.data, **entry.options}.items()
            if key not in DEVICE_OPTIONS}


def unique_id(kind, identity):
    """Unique id of a subentry; Home Assistant checks it across all subentry types of the entry."""
    return f'{kind}:{identity}'


def title(row, fallback):
    name = str(row.get('name') or '').strip()
    return name or fallback


def split(values):
    """Subentries for the devices of version 1 options: (type, title, unique id, data)."""
    result = []
    raw = values.get('devices', 'null')
    rows = json.loads(raw) if isinstance(raw, str) else deepcopy(raw)
    if rows is None:
        if values.get('battery_type', 'none') != 'none':
            # The device identifier of the single storage was always <entry>_storage_primary.
            factory = BATTERY_DRIVERS.get(values['battery_type'])
            name = factory.info.name if factory is not None else values['battery_type']
            result.append((STORAGE, name, unique_id(STORAGE, 'primary'), {
                'id': 'primary', 'name': '', 'legacy': {'battery_type': values['battery_type'],
                                                        'battery_parameters': values.get('battery_parameters', '{}')}}))
    else:
        for row in rows:
            kind = STORAGE if row.get('kind') == 'battery' else INVERTER
            result.append((kind, title(row, row['id']), unique_id(kind, row['id']), row))
    raw = values.get('vehicles', '[]')
    vehicles = json.loads(raw) if isinstance(raw, str) else deepcopy(raw)
    if vehicles:
        result.extend((VEHICLE, title(row, row['id']), unique_id(VEHICLE, row['id']), row) for row in vehicles)
    elif values.get('wallbox_type', 'none') != 'none':
        row = {field: values[option] for option, field in SINGLE_VEHICLE.items() if option in values}
        row.update(id='vehicle1', single=True, wallbox_parameters=json.loads(values.get('wallbox_parameters', '{}')))
        result.append((VEHICLE, title(row, 'E-Auto'), unique_id(VEHICLE, 'vehicle1'), row))
    return result


def device_identifier(entry_id, kind, data):
    """Identifier of the Home Assistant device of a subentry (see ``bridge/devices.py``)."""
    if kind == STORAGE:
        return f"{entry_id}_storage_{data['id']}"
    if kind == VEHICLE:
        return f'{entry_id}_vehicle' if data.get('single') else f"{entry_id}_vehicle_{data['id']}"
    if kind == APPLIANCE and data.get('appliance_id'):
        return f"{entry_id}_appliance_{data['appliance_id']}"
    return None


def migrated(hass, entry):
    """Version 1 to 2: devices from the options into subentries; everything else stays."""
    from homeassistant.config_entries import ConfigSubentry
    from types import MappingProxyType

    values = {**DEFAULTS, **entry.data, **entry.options}
    taken = {subentry.unique_id for subentry in entry.subentries.values()}
    for kind, name, identity, data in split(values):
        if identity in taken:
            continue
        hass.config_entries.async_add_subentry(entry, ConfigSubentry(
            data=MappingProxyType(data), subentry_type=kind, title=name, unique_id=identity))
    strip = {'devices', 'vehicles'}
    hass.config_entries.async_update_entry(
        entry, version=ENTRY_VERSION,
        data={key: value for key, value in entry.data.items() if key not in strip},
        options={key: value for key, value in entry.options.items() if key not in strip})
    return True
