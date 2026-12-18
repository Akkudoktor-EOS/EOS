"""Home Assistant devices: the EOS hub, every storage, every vehicle and every household appliance.

Each entity belongs to exactly one device. Identifiers derive from the config entry and the stored id of
the device, never from its name, so renaming keeps the device. Unique ids of entities do not depend on
their device: moving an entity to another device keeps its entity id, history and automations.

The device of a storage, vehicle or appliance belongs to its config subentry, so the integration page
shows it in the card of that subentry; only the hub stays outside of any subentry. Home Assistant keeps
a device in one subentry and moves it when an entity of it is added with another one, so all entities of
a device are added with the subentry of their device (``entity.add_entities``). Deleting a subentry
deletes its device and entities; entities of the site that sat on it get their entity id back when they
are added again.
"""
from dataclasses import dataclass
import json

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo

from ..const import DOMAIN
from ..energy.control.drivers import BATTERY_DRIVERS, WALLBOX_DRIVERS
from .configuration import APPLIANCE, VEHICLE, device_identifier

HUB_NAME = 'EOS Energiezentrale'
HUB_MANUFACTURER = 'Community'
HUB_MODEL = 'Energiemanager für Akkudoktor-EOS'
# Entities of the storage (or storage group) and of the vehicle control. Everything else describes the
# whole site and stays on the hub.
STORAGE_KEYS = frozenset({
    'battery', 'battery_charge', 'battery_discharge', 'battery_soc', 'battery_mode', 'battery_limits_confirmed',
    'control_battery', 'battery_pv_support', 'battery_pv_start', 'battery_min_soc', 'battery_max_soc',
    'battery_pv_min_soc', 'battery_pv_wait_s', 'battery_pv_surplus_w'})
# Daily settings without a vehicle id change the first vehicle, also in a fleet.
VEHICLE_KEYS = frozenset({'target_soc', 'pv_target_soc', 'pv', 'fast', 'phase_auto', 'schedule', 'departure',
                          'departure_time'})
# Values and control of the whole vehicle area; in a fleet they add up all vehicles and stay on the hub.
VEHICLE_AREA_KEYS = frozenset({'car', 'car_soc', 'car_soc_factor', 'car_mode', 'car_status', 'control_vehicle'})


@dataclass(frozen=True)
class Device:
    """One device as Home Assistant shows it."""
    identifier: str
    name: str
    model: str | None = None


@dataclass(frozen=True)
class SiteDevices:
    """The configured storages and vehicles; ``primary`` is the vehicle the daily settings change."""
    hub: Device
    storages: tuple[Device, ...]
    vehicles: tuple[Device, ...]
    primary: Device | None
    fleet: bool

    @property
    def storage(self):
        """The device of the storage entities: the only storage; a group of several stays on the hub."""
        return self.storages[0] if len(self.storages) == 1 else self.hub

    def vehicle(self, identity=None):
        """The device of a vehicle by its id; without an id the vehicle of the single wallbox."""
        if identity is None:
            return self.primary if not self.fleet and self.primary else self.hub
        return next((device for device in self.vehicles
                     if device.identifier == vehicle_identifier(self.hub.identifier, identity)), self.hub)

    def for_key(self, key):
        """The device of a site-wide entity by its key."""
        if key in STORAGE_KEYS:
            return self.storage
        if key in VEHICLE_KEYS:
            return self.primary or self.hub
        if key in VEHICLE_AREA_KEYS:
            return self.vehicle()
        return self.hub


def names_device(device, hub):
    """The device is a storage, vehicle or appliance of its own: its entities leave the device kind out.

    Home Assistant puts the device name in front, so the page reads "Ladestand" on "Hausakku" and
    "Ladeleistung" on "E-Auto". On the hub (a storage group, the sums of a fleet) the name keeps it."""
    return device.identifier != hub.identifier


def vehicle_identifier(entry_id, identity=None):
    return f'{entry_id}_vehicle' if identity is None else f'{entry_id}_vehicle_{identity}'


def appliance_identifier(entry_id, identity):
    return f'{entry_id}_appliance_{identity}'


def appliance_rows(data):
    """The household appliances of a snapshot; None while they are unknown, e.g. with an unreadable file.

    Unknown appliances keep their devices and entities: a damaged file must not delete them."""
    if not isinstance(data, dict) or not isinstance(data.get('appliances'), list) \
            or data.get('appliances_status') == 'unreadable':
        return None
    return [row for row in data['appliances'] if isinstance(row, dict) and isinstance(row.get('id'), str)]


def appliance_device(entry_id, row):
    return Device(appliance_identifier(entry_id, row['id']), str(row.get('name') or row['id']))


def plugin_name(registry, identifier):
    info = getattr(registry.get(identifier), 'info', None)
    return getattr(info, 'name', None)


# Plain model of the wallbox whose plugin name says little on a device card.
WALLBOX_MODELS = {'generic': 'Wallbox über Home Assistant'}


def wallbox_model(identifier):
    """A vehicle without its own wallbox ("none") has no model."""
    return None if identifier == 'none' else WALLBOX_MODELS.get(identifier) or plugin_name(WALLBOX_DRIVERS, identifier)


def site_options(app):
    """Options of the whole site; in a fleet the first vehicle's own options hide the vehicle list."""
    options = getattr(app, 'global_options', None)
    return options if isinstance(options, dict) else app.config.options


def _rows(value):
    """Device or vehicle rows stored as JSON text in the options (already validated at setup)."""
    rows = json.loads(value) if isinstance(value, str) else value
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else None


# Plain models of storages whose plugin name says little on a device card.
STORAGE_MODELS = {'generic': 'Speicher über Home Assistant'}


def storage_model(identifier):
    return STORAGE_MODELS.get(identifier) or plugin_name(BATTERY_DRIVERS, identifier)


def storage_devices(entry_id, options):
    rows = _rows(options.get('devices', 'null'))
    if rows is None:
        # A single storage configured before the device list; the device list later keeps this id.
        model = storage_model(options.get('battery_type'))
        return (Device(f'{entry_id}_storage_primary', model or 'Storage', model),)
    return tuple(Device(f"{entry_id}_storage_{row['id']}", str(row.get('name') or row['id']),
                        storage_model(row.get('plugin')))
                 for row in rows if row.get('kind') == 'battery' and isinstance(row.get('id'), str))


def vehicle_devices(entry_id, app):
    """Every vehicle with its wallbox plugin as model, and the vehicle the daily settings change.

    Returns ``(devices, primary, fleet)``. Vehicles without their own wallbox are left out."""
    controllers = getattr(app, 'controllers', None)
    if isinstance(controllers, list) and controllers:
        # A vehicle without its own wallbox has no entities of its own: it gets no empty device.
        devices = tuple(Device(vehicle_identifier(entry_id, row['id']), str(row.get('name') or row['id']),
                               wallbox_model(row.get('wallbox_type', 'nrgkick')))
                        for row in _rows(site_options(app).get('vehicles', '[]')) or []
                        if isinstance(row.get('id'), str) and row.get('wallbox_type', 'nrgkick') != 'none')
        first = vehicle_identifier(entry_id, controllers[0][0])
        return devices, next((device for device in devices if device.identifier == first), None), True
    options = app.config.options
    wallbox = options.get('wallbox_type', 'none')
    if wallbox == 'none':
        return (), None, False
    name = str(options.get('vehicle_name') or '').strip() or 'E-Auto'
    device = Device(vehicle_identifier(entry_id), name, wallbox_model(wallbox))
    return (device,), device, False


def site_devices(coordinator):
    """Devices that follow from the configuration; it only changes with a reload of the entry."""
    entry_id, app = coordinator.entry.entry_id, coordinator.app
    vehicles, primary, fleet = vehicle_devices(entry_id, app)
    return SiteDevices(Device(entry_id, HUB_NAME, HUB_MODEL),
                       storage_devices(entry_id, site_options(app)),
                       vehicles, primary, fleet)


def device_subentries(entry):
    """Subentry id of every device that belongs to a subentry, by device identifier.

    The hub, a storage group and the sums of a fleet belong to no subentry and are missing."""
    result = {}
    for subentry in entry.subentries.values():
        kind, data = subentry.subentry_type, subentry.data
        if not isinstance(data.get('appliance_id' if kind == APPLIANCE else 'id'), str):
            # E.g. an appliance of the first setup that is not stored yet.
            continue
        identifier = device_identifier(entry.entry_id, kind, data)
        if identifier is not None:
            result[identifier] = subentry.subentry_id
        if kind == VEHICLE:
            # A single wallbox keeps its device while it runs alone, in a vehicle list it is listed by id.
            result.setdefault(vehicle_identifier(entry.entry_id, data['id']), subentry.subentry_id)
    return result


def device_info(device, hub):
    """Device of an entity. The hub keeps the identity it always had; the others hang below it."""
    if device.identifier == hub.identifier:
        return DeviceInfo(identifiers={(DOMAIN, hub.identifier)}, name=HUB_NAME, manufacturer=HUB_MANUFACTURER,
                          model=HUB_MODEL)
    return DeviceInfo(identifiers={(DOMAIN, device.identifier)}, name=device.name, model=device.model)


class DeviceSync:
    """Keeps the device registry in line with the configuration and removes devices that are gone.

    Storages and vehicles follow the configuration, which changes with a reload; household appliances
    follow the snapshot, as they are added and removed in the panel. Devices exist before their entities,
    so they start below the hub (Home Assistant takes the link only as a device id), in its area and in
    their subentry. Devices of deleted storages, vehicles and appliances are removed together with their
    entities.
    """

    def __init__(self, hass, coordinator):
        self.hass, self.coordinator = hass, coordinator
        self.synced = None

    def expected(self):
        devices = site_devices(self.coordinator)
        entry_id = self.coordinator.entry.entry_id
        rows = appliance_rows(self.coordinator.data)
        appliances = None if rows is None else tuple(appliance_device(entry_id, row) for row in rows)
        # An appliance subentry deleted on the integration page comes back with a new id.
        return (*devices.storages, *devices.vehicles), appliances, device_subentries(self.coordinator.entry)

    @callback
    def update(self):
        expected = self.expected()
        if expected == self.synced:
            return
        devices, appliances, subentries = expected
        children = (*devices, *(appliances or ()))
        registry = dr.async_get(self.hass)
        entry_id = self.coordinator.entry.entry_id
        hub = registry.async_get_or_create(config_entry_id=entry_id, identifiers={(DOMAIN, entry_id)},
                                           name=HUB_NAME, manufacturer=HUB_MANUFACTURER, model=HUB_MODEL)
        wanted = {(DOMAIN, entry_id)}
        known = {identifier for entry in dr.async_entries_for_config_entry(registry, entry_id)
                 for identifier in entry.identifiers}
        for device in children:
            identifier = (DOMAIN, device.identifier)
            wanted.add(identifier)
            subentry_id = subentries.get(device.identifier)
            if (existing := registry.async_get_device_by_identifier(identifier, entry_id)) is not None:
                self.place(registry, existing, subentry_id)
            entry = registry.async_get_or_create(config_entry_id=entry_id, config_subentry_id=subentry_id,
                                                 identifiers={identifier}, name=device.name, model=device.model)
            changes = {'via_device_id': hub.id} if entry.via_device_id != hub.id else {}
            if identifier not in known and entry.area_id is None and hub.area_id is not None:
                # Its entities were in the area of the hub so far; a new device starts there as well.
                changes['area_id'] = hub.area_id
            if changes:
                registry.async_update_device(entry.id, **changes)
        unknown = f'{entry_id}_appliance_' if appliances is None else None
        for entry in dr.async_entries_for_config_entry(registry, entry_id):
            if unknown and any(domain == DOMAIN and value.startswith(unknown) for domain, value in entry.identifiers):
                continue
            if not entry.identifiers & wanted:
                self.remove(registry, entry, hub)
        self.synced = expected

    def place(self, registry, device, subentry_id):
        """Move a device with its entities into its subentry, e.g. a device of an earlier version.

        The entities move first: Home Assistant deletes the entities of a device that stay in the
        subentry the device leaves. Entity ids, unique ids and history stay the same."""
        if device.config_subentry_id == subentry_id:
            return
        entities = er.async_get(self.hass)
        for entity in er.async_entries_for_device(entities, device.id, include_disabled_entities=True):
            if entity.config_entry_id == self.coordinator.entry.entry_id and entity.config_subentry_id != subentry_id:
                entities.async_update_entity(entity.entity_id, config_subentry_id=subentry_id)
        registry.async_update_device(device.id, new_config_subentry_id=subentry_id)

    def remove(self, registry, device, hub):
        """Remove a device with the entities that exist only for it, e.g. ``<device>_car_soc``.

        Entities of the whole site or storage group keep their entity id: they wait on the hub until
        their platform places them again, e.g. after a change from one wallbox to a vehicle list.
        """
        entities = er.async_get(self.hass)
        owned = tuple(value + '_' for domain, value in device.identifiers if domain == DOMAIN)
        for entity in er.async_entries_for_device(entities, device.id, include_disabled_entities=True):
            if entity.config_entry_id == self.coordinator.entry.entry_id and not entity.unique_id.startswith(owned):
                entities.async_update_entity(entity.entity_id, device_id=hub.id, config_subentry_id=None)
        # Every device belongs to this entry only; the entity registry removes the rest with it.
        registry.async_remove_device(device.id)
