"""Storages, cars, wallboxes and appliances Home Assistant already knows, as candidates for the setup.

``detect`` is a pure function over records of the device and entity registries (and the energy
dashboard): no network, no state changes. Each candidate names its kind, a plain name, how sure the
match is and the fields it fills (plugin parameters or entities). Known integrations are listed in
``INTEGRATIONS``; any other device is matched by the rules of ``_battery_device`` and the like.

``verified`` in ``INTEGRATIONS`` says whether the integration is part of Home Assistant core
(``homeassistant/components/<domain>`` of the installed version); the others are recognized by the
name of their integration and are untested.
"""
from dataclasses import dataclass, field

from .device_pages import APPLIANCE_WORDS, CAR_PLATFORMS, GENERIC_PLATFORMS, HINTS, Hint, _fit, _text

STORAGE, VEHICLE, WALLBOX, APPLIANCE = 'storage', 'vehicle', 'wallbox', 'appliance'
HIGH, LOW = 'high', 'low'


@dataclass(frozen=True)
class Integration:
    """What a device of an integration is, and the plugin that drives it (None: the generic one)."""
    kind: str
    plugin: str | None = None
    verified: bool = False


# One table for every integration that is recognized; extend here. ``verified``: part of HA core 2026.12.
INTEGRATIONS = {
    # Storages and hybrid inverters
    'huawei_solar': Integration(STORAGE, 'huawei_modbus'),
    'victron_gx': Integration(STORAGE, 'victron_gx', True),
    'victron_mqtt': Integration(STORAGE, 'victron_ha'),
    'fronius_modbus': Integration(STORAGE, 'fronius'),
    'fronius': Integration(STORAGE, 'fronius_modbus', True),
    'solaredge': Integration(STORAGE, None, True),
    'sma': Integration(STORAGE, None, True),
    'solarman': Integration(STORAGE, None, True),
    'growatt_server': Integration(STORAGE, None, True),
    'goodwe': Integration(STORAGE, None, True),
    'sungrow': Integration(STORAGE),
    'deye': Integration(STORAGE),
    # Cars
    **{domain: Integration(VEHICLE, None, domain in ('tesla_fleet', 'teslemetry', 'tessie', 'bmw_connected_drive',
                                                       'renault', 'nissan_leaf', 'volvo'))
       for domain in (*CAR_PLATFORMS, 'volvo')},
    # Wallboxes
    'goecharger_api2': Integration(WALLBOX, 'goe_http_v2'),
    'goecharger': Integration(WALLBOX, 'goe_http_v2'),
    'nrgkick': Integration(WALLBOX, 'nrgkick', True),
    'ocpp': Integration(WALLBOX, 'ocpp'),
    'easee': Integration(WALLBOX, 'generic'),
    'wallbox': Integration(WALLBOX, 'generic', True),
    'keba': Integration(WALLBOX, 'generic', True),
    'openwbmqtt': Integration(WALLBOX, 'generic'),
    # Household appliances
    'home_connect': Integration(APPLIANCE, None, True),
    'miele': Integration(APPLIANCE, None, True),
    'lg_thinq': Integration(APPLIANCE, None, True),
    'electrolux': Integration(APPLIANCE, None, True),
    'electrolux_status': Integration(APPLIANCE),
}
# Smart plugs and switches: an appliance when the names say which one.
PLUG_PLATFORMS = frozenset({'shelly', 'tasmota', 'tplink', 'fritzbox', 'zha', 'mqtt'})
SWITCHES = ('switch', 'button')
# Words of a kind for the name of a candidate.
KIND_NAMES = {STORAGE: 'Speicher', VEHICLE: 'E-Auto', WALLBOX: 'Wallbox', APPLIANCE: 'Gerät'}
# Fields a storage plugin needs from Home Assistant, and the generic battery's.
GENERIC_STORAGE = ('soc', 'charge_power', 'discharge_power', 'mode', 'charge_limit', 'discharge_limit')
GENERIC_WALLBOX = ('power', 'plugged', 'enable', 'current', 'phases')
CAR = {'soc_entity': ('sensor',), 'range_entity': ('sensor',), 'connected_entity': ('binary_sensor',)}


@dataclass(frozen=True)
class EntityRecord:
    """One entity as the registry and its state describe it."""
    entity_id: str
    device_id: str | None = None
    platform: str | None = None
    device_class: str | None = None
    unit: str | None = None
    name: str = ''

    @property
    def domain(self):
        return self.entity_id.split('.', 1)[0]

    def attributes(self):
        return {'device_class': self.device_class, 'unit_of_measurement': self.unit, 'friendly_name': self.name}


@dataclass(frozen=True)
class DeviceRecord:
    """One HA device: its name, maker and model."""
    id: str
    name: str = ''
    manufacturer: str = ''
    model: str = ''


@dataclass(frozen=True)
class Candidate:
    """A device found in Home Assistant that can be added with few or no questions."""
    key: str
    kind: str
    name: str
    confidence: str
    title: str = ''
    plugin: str | None = None
    values: dict = field(default_factory=dict)
    device_id: str | None = None


def best(entities, hint, domains, taken=()):
    """The entity of ``entities`` that fits ``hint`` best (``device_pages._fit``), or None."""
    found, score = None, 0
    for row in entities:
        if row.domain not in domains or row.entity_id in taken:
            continue
        points = _fit(hint, row.attributes(), _text(row.entity_id, row.attributes()))
        if points > score:
            found, score = row.entity_id, points
    return found


def fill(entities, keys, domains, taken=()):
    """Entities for ``keys`` from one device, each used once: (values, all found)."""
    values, used = {}, set(taken)
    for key in keys:
        entity_id = best(entities, HINTS.get(key), domains.get(key, ('sensor',)), used)
        if entity_id:
            values[key] = entity_id
            used.add(entity_id)
    return values, len(values) == len(keys)


def plain_name(device, kind):
    """'Huawei LUNA2000 (Speicher)': maker and model, else the device name, with the kind."""
    words = []
    for part in (device.manufacturer, device.model) if device.manufacturer or device.model else (device.name,):
        for word in str(part or '').split():
            if word.lower() not in {existing.lower() for existing in words}:
                words.append(word)
    return f"{' '.join(words) or device.name or device.id} ({KIND_NAMES[kind]})"


def _platform(entities):
    platforms = [row.platform for row in entities if row.platform and row.platform not in GENERIC_PLATFORMS]
    return max(set(platforms), key=platforms.count) if platforms else None


def _has(entities, domain, device_class=None, units=()):
    return any(row.domain == domain and (device_class is None or row.device_class == device_class)
               and (not units or row.unit in units) for row in entities)


def _battery_device(entities):
    """A storage by its entities: a battery state of charge in % next to power sensors."""
    return _has(entities, 'sensor', 'battery', ('%',)) and _has(entities, 'sensor', 'power')


def _car_device(entities):
    """A car by its entities: a state of charge with a range or a plug, without power sensors of a storage."""
    return _has(entities, 'sensor', 'battery', ('%',)) and (
        _has(entities, 'sensor', 'distance') or _has(entities, 'binary_sensor', 'plug'))


def _appliance_kind(device, entities):
    text = ' '.join((device.name, device.model, *(row.entity_id + ' ' + row.name for row in entities))).lower()
    text = text.replace('ü', 'ue').replace('ä', 'ae').replace('ö', 'oe')
    return next((kind for kind, words in APPLIANCE_WORDS.items() if words and any(word in text for word in words)), None)


def detect(devices, entities, dashboard=None, taken=(), registries=None):
    """Candidates per kind (storage, vehicle, wallbox, appliance), surest first.

    ``devices`` and ``entities`` are registry records, ``dashboard`` the energy dashboard
    (``battery_soc`` and ``device_consumption`` entities), ``taken`` the entities devices of this setup
    use already (their devices are left out), ``registries`` the plugins per kind (``{'battery': {...},
    'wallbox': {...}}``) for the fields a plugin needs.
    """
    dashboard = dashboard or {}
    registries = registries or {}
    taken = set(taken)
    by_device = {}
    for row in entities:
        if row.device_id:
            by_device.setdefault(row.device_id, []).append(row)
    battery_soc = dashboard.get('battery_soc')
    consumption = set(dashboard.get('device_consumption') or ())
    found = {STORAGE: [], VEHICLE: [], WALLBOX: [], APPLIANCE: []}
    for device in devices:
        rows = sorted(by_device.get(device.id, ()), key=lambda row: row.entity_id)
        if not rows or any(row.entity_id in taken for row in rows):
            continue
        platform = _platform(rows)
        known = INTEGRATIONS.get(platform)
        kind = known.kind if known else None
        if kind is None and platform in PLUG_PLATFORMS:
            kind = APPLIANCE
        if kind is None and _car_device(rows) and not _has(rows, 'sensor', 'power'):
            kind = VEHICLE
        if kind is None and (_battery_device(rows) or any(row.entity_id == battery_soc for row in rows)):
            kind = STORAGE
        if kind is None and any(row.entity_id in consumption for row in rows):
            kind = APPLIANCE
        candidate = _candidate(kind, known, device, rows, registries, battery_soc, consumption)
        if candidate is not None:
            found[kind].append(candidate)
    return {kind: sorted(rows, key=lambda row: (row.confidence != HIGH, row.name)) for kind, rows in found.items()}


def _make(key, kind, device, confidence, plugin, values):
    name = plain_name(device, kind)
    return Candidate(key, kind, name, confidence, name.rsplit(' (', 1)[0], plugin, values, device.id)


def _candidate(kind, known, device, rows, registries, battery_soc, consumption):
    key = f'{kind}:{device.id}'
    if kind == STORAGE:
        if not _has(rows, 'sensor', 'battery', ('%',)):
            return None  # The inverter or meter of a storage integration, not its battery.
        plugin = known.plugin if known and known.plugin else 'generic'
        factory = registries.get('battery', {}).get(plugin)
        keys = GENERIC_STORAGE if factory is None else tuple(
            row.key for row in factory.configuration if row.kind == 'entity' and row.required)
        domains = {row.key: row.domains for row in factory.configuration} if factory is not None else {
            'mode': ('select', 'input_select'), 'charge_limit': ('number', 'input_number'),
            'discharge_limit': ('number', 'input_number')}
        values, complete = fill(rows, keys, domains)
        # A plugin talking to the device itself needs its address; the dashboard battery is sure.
        sure = (known is not None and (complete or not keys)) or any(row.entity_id == battery_soc for row in rows)
        return _make(key, kind, device, HIGH if sure and complete else LOW, plugin, values)
    if kind == VEHICLE:
        values, _ = fill(rows, tuple(CAR), CAR)
        if 'soc_entity' not in values:
            return None
        return _make(key, kind, device, HIGH if known else LOW, None, values)
    if kind == WALLBOX:
        plugin = known.plugin if known else 'generic'
        factory = registries.get('wallbox', {}).get(plugin)
        keys = tuple(row.key for row in factory.configuration if row.kind == 'entity' and row.required) \
            if factory is not None else GENERIC_WALLBOX
        domains = {row.key: row.domains for row in factory.configuration} if factory is not None else {}
        values, complete = fill(rows, keys, domains)
        return _make(key, kind, device, HIGH if complete else LOW, plugin, values)
    if kind == APPLIANCE:
        appliance = _appliance_kind(device, rows)
        listed = any(row.entity_id in consumption for row in rows)
        if appliance is None and not (known or listed):
            return None  # A plug whose names say nothing: a lamp as likely as a washing machine.
        appliance = appliance or 'other'
        power = best(rows, Hint('power', ('W', 'kW')), ('sensor',))
        switch = best(rows, Hint(None, (), ('power', 'start', 'program', 'switch', 'schalter', 'steckdose',
                                            'relay', 'socket', 'on_off')), SWITCHES) or next(
            (row.entity_id for row in rows if row.domain in SWITCHES), None)
        values = {'kind': appliance, **({'power_entity': power} if power else {}), **({'entity': switch} if switch else {})}
        sure = appliance != 'other' and switch is not None and (known is not None or power is not None)
        return _make(key, kind, device, HIGH if sure else LOW, None, values)
    return None


def pair(vehicles, wallboxes):
    """The wallbox of each car: with one car and one wallbox they belong together; else none is guessed."""
    if len(vehicles) == 1 and len(wallboxes) == 1:
        return {vehicles[0].key: wallboxes[0]}
    return {}


def records(hass):
    """Device and entity records of Home Assistant's registries and states (event loop, no I/O)."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    devices = [DeviceRecord(row.id, row.name_by_user or row.name or '', row.manufacturer or '', row.model or '')
               for row in dr.async_get(hass).devices]
    entities = []
    for row in er.async_get(hass).entities.values():
        state = hass.states.get(row.entity_id)
        attributes = state.attributes if state is not None else {}
        entities.append(EntityRecord(
            row.entity_id, row.device_id, row.platform,
            attributes.get('device_class') or row.device_class or row.original_device_class,
            attributes.get('unit_of_measurement') or row.unit_of_measurement,
            str(attributes.get('friendly_name') or row.name or row.original_name or '')))
    return devices, entities
