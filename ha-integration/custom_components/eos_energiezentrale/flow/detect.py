"""Storages, cars, wallboxes and appliances Home Assistant already knows, as candidates for the setup.

``detect`` is a pure function over records of the device and entity registries (and the energy
dashboard, which may be empty): no network, no state changes. Each candidate names its kind, a plain
name, how sure the match is and the fields it fills (plugin parameters or entities).

What a device is comes from its integration (``INTEGRATIONS``) or, for any other device, from its
name, model and entities (``_kind``). A wallbox is never a storage, whatever state of charge it
reports. A device with entities of several kinds (an energy manager: battery, wallbox, heater) is
offered as a storage through Home Assistant with its state of charge only. Battery packs (a BMS per
pack) are left out next to a storage; alone they are one candidate for the measurements.

A field takes an entity only when domain, device class and unit fit, its name says the field and
says nothing of another field or kind (``Role``); a limit or target is no measurement. A field with
no or two equally good entities stays empty: empty is asked, wrong is not noticed.

``INTEGRATIONS`` says per integration whether it is part of Home Assistant core (``verified``,
``homeassistant/components/<domain>`` of the installed version) and whether the rules were checked
against the registry of a real installation (``seen``); the others are recognized by the name of
their integration and are untested.
"""
import re
from dataclasses import dataclass, field, replace

from ..const import DOMAIN
from .device_pages import APPLIANCE_WORDS, CAR_PLATFORMS, GENERIC_PLATFORMS

STORAGE, VEHICLE, WALLBOX, APPLIANCE = 'storage', 'vehicle', 'wallbox', 'appliance'
# Kinds of devices that are no candidate of their own: the packs of a storage and energy managers.
PACK, HUB = 'pack', 'hub'
HIGH, LOW = 'high', 'low'


@dataclass(frozen=True)
class Integration:
    """What a device of an integration is, and the plugin that drives it (None: the generic one).

    ``sure`` False: the plugin is the best match but was not run with this integration; the device is
    offered, never preselected. ``label`` names the device when maker and model say nothing."""
    kind: str
    plugin: str | None = None
    verified: bool = False
    seen: bool = False
    sure: bool = True
    label: str = ''


# One table for every integration that is recognized; extend here. ``verified``: part of HA core 2026.12,
# ``seen``: devices and entities as in the registry of a real installation.
INTEGRATIONS = {
    # Storages and hybrid inverters
    'huawei_solar': Integration(STORAGE, 'huawei_modbus'),
    'victron_gx': Integration(STORAGE, 'victron_gx', True),
    'victron_mqtt': Integration(STORAGE, 'victron_ha'),
    # Victron over Modbus TCP (HACS): its selections and numbers carry neither the options nor the units the
    # plugins for Victron entities need, but the GX answers Modbus TCP, which is all ``victron_modbus`` asks for.
    'victron': Integration(STORAGE, 'victron_modbus', seen=True, sure=False, label='Victron GX'),
    'fronius_modbus': Integration(STORAGE, 'fronius'),
    'fronius': Integration(STORAGE, 'fronius_modbus', True),
    'solaredge': Integration(STORAGE, None, True),
    'sma': Integration(STORAGE, None, True),
    'solarman': Integration(STORAGE, None, True),
    'growatt_server': Integration(STORAGE, None, True),
    'goodwe': Integration(STORAGE, None, True),
    'sungrow': Integration(STORAGE),
    'deye': Integration(STORAGE),
    # Battery packs: one BMS per pack behind the storage
    'bms_ble': Integration(PACK, seen=True),
    'jk_bms': Integration(PACK),
    'batmon': Integration(PACK),
    'daly_bms': Integration(PACK),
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
    'openevse': Integration(WALLBOX, 'generic', True, seen=True),
    'openwbmqtt': Integration(WALLBOX, 'generic'),
    # Household appliances
    'home_connect': Integration(APPLIANCE, None, True),
    'miele': Integration(APPLIANCE, None, True),
    'lg_thinq': Integration(APPLIANCE, None, True),
    'electrolux': Integration(APPLIANCE, None, True),
    'electrolux_status': Integration(APPLIANCE),
}
# Smart plugs and switches: an appliance when the names say which one. MQTT carries anything (Zigbee2MQTT,
# Tasmota, but also storages and chargers): there a device is a plug with a switch of its own, when it is nothing else.
PLUG_PLATFORMS = frozenset({'shelly', 'tasmota', 'tplink', 'fritzbox', 'zha'})
PLUG_BRIDGES = frozenset({'mqtt'})
# Integrations that show the entities of another Home Assistant: the devices themselves are found there.
MIRROR_PLATFORMS = frozenset({'remote_homeassistant'})
# The devices and entities of this integration show what the setup made (a vehicle with its state of charge, its range
# and its power; the model of its wallbox says "go-e Charger"): never a device to set up.
OWN_PLATFORMS = frozenset({DOMAIN})
SWITCHES = ('switch', 'button')
# Words of a kind for the name of a candidate.
KIND_NAMES = {STORAGE: 'Speicher', VEHICLE: 'E-Auto', WALLBOX: 'Wallbox', APPLIANCE: 'Gerät',
              HUB: 'Speicher über Home Assistant', PACK: 'nur Messwerte'}
PACK_TITLE = 'Akkupack'
WALLBOX_CAR = 'E-Auto an der Wallbox'
# Fields a storage plugin needs from Home Assistant, and the generic battery's and wallbox's.
GENERIC_STORAGE = ('soc', 'charge_power', 'discharge_power', 'mode', 'charge_limit', 'discharge_limit')
GENERIC_WALLBOX = ('power', 'enable', 'current', 'phases')
# Either says whether a car is plugged in; the plug sensor needs no mapping of states and comes first.
WALLBOX_PLUG = ('plugged', 'status')
CAR = ('soc_entity', 'range_entity', 'connected_entity')
# Measurements that tell which of the devices of a storage integration is the storage system.
STORAGE_MEASUREMENTS = ('soc', 'battery_power', 'charge_power', 'discharge_power', 'battery_voltage')
# Identifiers of a device shorter than this (a Modbus address, a slot) name no hardware.
HARDWARE_ID_LENGTH = 8

_FOLD = str.maketrans({'ä': 'a', 'ö': 'o', 'ü': 'u', 'ß': 'ss'})


def norm(text):
    """Lower-case words joined by ``_``; umlauts and their spelling as ae, oe, ue become the plain vowel.

    Entity ids drop the dots of an umlaut (``geschirrspuler``), names keep them, people also write
    ``Geschirrspueler``: all three read the same here."""
    text = str(text or '').lower().translate(_FOLD)
    for spelled, vowel in (('ae', 'a'), ('oe', 'o'), ('ue', 'u')):
        text = text.replace(spelled, vowel)
    return '_'.join(re.findall(r'[a-z0-9]+', text))


def W(*words):
    """A vocabulary for ``said``. A word of up to three letters, or written ``=word``, is a whole word;
    several words (``e_auto``) start at a word; any other is found inside longer words too."""
    return tuple(('=' if word.startswith('=') or len(word) <= 3 else '') + norm(word) for word in words)


def said(text, words):
    """How many of ``words`` a normalized text says."""
    padded = f'_{text}_'
    count = 0
    for word in words:
        if word.startswith('='):
            count += f'_{word[1:]}_' in padded
        elif '_' in word:
            count += f'_{word}' in padded
        else:
            count += word in text
    return count


# "Entladen" contains "laden": discharging is checked where charging is asked for.
CHARGE = W('charg', 'lade')
DISCHARGE = W('discharg', 'entlad')
BATTERY = W('batter', 'akku', 'speicher', 'storage', 'ess', 'bms')
INVERTER = W('inverter', 'wechselrichter', 'hybrid')
VEHICLES = W('fahrzeug', 'vehicle', 'e_auto', 'eauto', 'elektroauto', 'ev', 'car', 'pkw')
WALLBOXES = W('wallbox', 'wall_box', 'evse', 'ladestation', 'ladesaule', 'ladepunkt', 'charging_station',
              'charge_point', 'chargepoint', 'ev_charger', 'evcharger', 'car_charger')
# A car by its maker or its software: Tesla (also "Model 3 (TeslaMate)", device ``teslamate_car_1``). A Tesla can
# also be a house battery or a wallbox: those words rule it out.
CAR_NAMES = W('teslamate', 'tesla')
NOT_CARS = W('powerwall', 'wall_connector', 'gateway')
# A car reports its state of charge twice (TeslaMate: battery level and usable battery level): the first is shown.
USABLE = W('usable', 'nutzbar')
# Leading words of the entity ids of one car without a device (``tesla_model_3_``, ``teslamate_car_1_``).
CAR_KEY_WORDS = frozenset({'car', 'model', 's', '3', 'x', 'y'})
# Integrations whose entities may belong to no device (hand-written YAML): Home Assistant has them as sensors.
LOOSE_PLATFORMS = frozenset({'mqtt', 'template'})
# A charger or "Lader" is a wallbox only with a vehicle: a battery charger says the same.
CHARGERS = W('charger', 'lader', 'ladegerat')
HEATERS = W('heiz', 'heat', 'boiler', 'warmwasser', 'warmepumpe')
APPLIANCE_KINDS = {kind: W(*words) for kind, words in APPLIANCE_WORDS.items() if words}
APPLIANCES = tuple(word for kind, words in APPLIANCE_KINDS.items() if kind != 'water_heater' for word in words)
HUBS = W('hems', 'energy_manager', 'energiemanager', 'energy_management', 'energiemanagement', 'ems')
PACKS = W('bms', 'cell', 'zell', 'balanc', 'mosfet')
# What an entity of a storage must not say: it belongs to another device behind the same integration.
FOREIGN = (*VEHICLES, *WALLBOXES, *HEATERS, *APPLIANCES, *W('miner', 'pool'))
# A limit, target or setting is no measurement.
SETTINGS = W('limit', 'grenz', 'max', 'min', 'maxim', 'minim', 'mindest', 'target', 'ziel', 'soll', 'setpoint',
             'set_point', 'vorgabe', 'threshold', 'schwelle', 'reserve', 'setzen', 'health', 'soh', 'gesundheit')
OTHER_POWER = W('pv', 'solar', 'grid', 'netz', '=haus', '=house', '=load', 'verbrauch', 'consum', 'l1', 'l2', 'l3',
                'phase')
NETWORK = W('mqtt', 'ethernet', 'wifi', 'wlan', 'cloud', 'network', 'netzwerk', 'online', 'firmware', 'update')
WATTS = ('W', 'kW')


@dataclass(frozen=True)
class Role:
    """What the entity of a field must be.

    ``classes`` and ``units`` must fit (an entity without device class needs a word of ``words``),
    ``need`` asks for a word of ``words`` in any case, no word of ``avoid`` may appear, ``context``
    must be said by the entity or its device. ``weak`` words only decide between entities that fit."""
    domains: tuple = ('sensor',)
    classes: tuple = ()
    units: tuple = ()
    words: tuple = ()
    weak: tuple = ()
    avoid: tuple = ()
    need: bool = True
    context: tuple = ()
    unitless: bool = False


NUMBERS = ('number', 'input_number')
SELECTS = ('select', 'input_select')
STORAGE_ROLES = {
    'soc': Role(classes=('battery',), units=('%',), words=W('soc', 'state_of_charge', 'ladezustand'),
                weak=BATTERY, avoid=(*SETTINGS, *FOREIGN), need=False),
    # The generic battery reads charging and discharging apart: a signed battery power is neither.
    'charge_power': Role(classes=('power',), units=WATTS, words=CHARGE,
                         avoid=(*DISCHARGE, *SETTINGS, *FOREIGN, *OTHER_POWER)),
    'discharge_power': Role(classes=('power',), units=WATTS, words=DISCHARGE,
                            avoid=(*SETTINGS, *FOREIGN, *OTHER_POWER)),
    'battery_power': Role(classes=('power',), units=WATTS, words=BATTERY,
                          avoid=(*CHARGE, *DISCHARGE, *SETTINGS, *FOREIGN, *OTHER_POWER, *W('bus'))),
    'battery_voltage': Role(classes=('voltage',), units=('V',), words=BATTERY,
                            avoid=(*SETTINGS, *FOREIGN, *CHARGE, *W('cell', 'zell', 'starter', 'mid', 'low', 'delta'))),
    # A selection of modes belongs to the storage only when it or its device says so.
    'mode': Role(SELECTS, words=W('=mode', 'modus', 'betriebsart', 'steuer', 'control'),
                 avoid=(*FOREIGN, *NETWORK, *W('led', 'sprache', 'language', 'log', 'zone', 'input')),
                 context=(*BATTERY, *INVERTER), unitless=True),
    'charge_limit': Role(NUMBERS, units=WATTS, words=CHARGE, avoid=(*DISCHARGE, *FOREIGN)),
    'discharge_limit': Role(NUMBERS, units=WATTS, words=DISCHARGE, avoid=FOREIGN),
}
WALLBOX_ROLES = {
    'power': Role(classes=('power',), units=WATTS, words=CHARGE, weak=W('power', 'leistung'), need=False,
                  avoid=(*SETTINGS, *OTHER_POWER, *W('shaper', 'available', 'verfugbar'))),
    'plugged': Role(('binary_sensor', 'input_boolean'), ('plug',),
                    words=(*VEHICLES, *W('plug', 'cable', 'kabel', 'angesteckt', 'stecker')),
                    avoid=(*NETWORK, *W('lock', 'verriegel')), need=False),
    'status': Role(('sensor', 'input_select'), ('enum',), words=W('status', 'state', 'zustand'),
                   avoid=(*NETWORK, *W('error', 'fehler')), unitless=True),
    # A switch for surplus charging, a limiter or "stop charging" does not release charging.
    'enable': Role(('switch', 'input_boolean'), words=(*W('enable', 'allow', 'erlaub', 'freigabe', 'freigeb'), *CHARGE),
                   avoid=(*OTHER_POWER, *SETTINGS, *NETWORK,
                          *W('uberschuss', 'surplus', 'divert', 'shaper', 'begrenz', 'dimm', '14a', 'stop', 'pause',
                             'lock', 'sperr', 'led', 'eco', 'boost', 'schedule', 'zeitplan', 'timer', 'override',
                             'ubersteuer', '=halt', 'nothalt', 'notaus', 'emergency', 'plan'))),
    'current': Role(NUMBERS, ('current',), ('A',), W('current', 'strom', 'ampere', 'amp', 'charge_rate'), CHARGE,
                    avoid=W('min', 'minim', 'mindest'), need=False),
    # Written by the control: a sensor of the active phases is feedback, not the setting.
    'phases': Role((*NUMBERS, *SELECTS), words=W('phase')),
}
CAR_ROLES = {
    'soc_entity': Role(classes=('battery',), units=('%',), words=W('soc', 'state_of_charge', 'ladezustand'),
                       weak=(*BATTERY, *VEHICLES), need=False,
                       avoid=(*SETTINGS, *USABLE, *W('12v', 'aux', 'starter', 'bordnetz'))),
    # Next to the estimated range a car may report the rated and the ideal one: the estimated one is shown.
    'range_entity': Role(classes=('distance',), units=('km', 'mi'), words=W('range', 'reichweite'), weak=W('estimat', 'est'),
                         avoid=W('odometer', 'kilometerstand', 'mileage', 'service', 'inspektion')),
    'connected_entity': Role(('binary_sensor',), ('plug',), words=W('plug', 'cable', 'kabel', 'angesteckt', 'stecker'),
                             avoid=(*NETWORK, *W('lock', 'verriegel')), need=False),
}
# The usable state of charge, for a car that reports nothing else.
CAR_USABLE_SOC = replace(CAR_ROLES['soc_entity'], avoid=tuple(word for word in CAR_ROLES['soc_entity'].avoid if word not in USABLE))
APPLIANCE_POWER = Role(classes=('power',), units=WATTS, avoid=SETTINGS, need=False)
APPLIANCE_SWITCH = Role(SWITCHES, words=W('power', 'start', 'program', 'switch', 'schalter', 'steckdose', 'relay',
                                          'relais', 'socket', 'on_off'))


@dataclass(frozen=True)
class EntityRecord:
    """One entity as the registry and its state describe it.

    ``key`` is its translation key (the same in every language), ``category`` ``config`` or
    ``diagnostic``; a disabled entity has no state and is never used."""
    entity_id: str
    device_id: str | None = None
    platform: str | None = None
    device_class: str | None = None
    unit: str | None = None
    name: str = ''
    key: str = ''
    category: str | None = None
    disabled: bool = False

    @property
    def domain(self):
        return self.entity_id.split('.', 1)[0]


@dataclass(frozen=True)
class DeviceRecord:
    """One HA device: its name, maker and model, its config entry and what identifies its hardware."""
    id: str
    name: str = ''
    manufacturer: str = ''
    model: str = ''
    entry: str | None = None
    identifiers: tuple = ()


@dataclass(frozen=True)
class Candidate:
    """A device found in Home Assistant that can be added with few or no questions.

    ``wallbox`` is the key of the wallbox a car was found at (``pair``)."""
    key: str
    kind: str
    name: str
    confidence: str
    title: str = ''
    plugin: str | None = None
    values: dict = field(default_factory=dict)
    device_id: str | None = None
    wallbox: str | None = None


@dataclass(frozen=True)
class _Device:
    """A device with its usable entities and the words they and the device say."""
    record: DeviceRecord
    rows: tuple
    texts: dict
    text: str
    platform: str | None
    known: Integration | None


def own_text(row, device):
    """The words of an entity without the name of its device.

    The name of the device starts every entity name and id: next to a device called "PV Wallbox" every
    entity would say PV and wallbox."""
    prefix = norm(device.name)
    parts = []
    for part in (row.entity_id.split('.', 1)[-1], row.name, row.key):
        part = norm(part)
        if prefix and part.startswith(prefix + '_'):
            part = part[len(prefix) + 1:]
        elif part == prefix:
            part = ''
        if part:
            parts.append(part)
    return '_'.join(parts)


def fit(role, row, text, device_text=''):
    """Score of an entity for ``role``; 0 when it does not fit."""
    if row.domain not in role.domains or row.category == 'diagnostic' or said(text, role.avoid):
        return 0
    words = said(text, role.words)
    score = 1
    if role.classes:
        if row.device_class in role.classes:
            score += 2
        elif row.device_class or not words:
            return 0
    if role.units:
        if row.unit not in role.units:
            return 0
        score += 1
    if role.unitless and row.unit or role.need and not words:
        return 0
    if role.context and not (said(text, role.context) or said(device_text, role.context)):
        return 0
    return score + 2 * words + said(text, role.weak)


def best(device, role, taken=(), domains=None):
    """The entity of a device that fits ``role`` best, or None: also when two fit equally well."""
    found, score, tied = None, 0, False
    for row in device.rows:
        if row.entity_id in taken or domains and row.domain not in domains:
            continue
        points = fit(role, row, device.texts[row.entity_id], device.text)
        if points > score:
            found, score, tied = row.entity_id, points, False
        elif points and points == score:
            tied = True
    return None if tied else found


def fill(device, roles, keys, domains=None, taken=()):
    """Entities for ``keys`` from one device, each used once: (values, all found)."""
    values, used = {}, set(taken)
    for key in keys:
        role = roles.get(key)
        entity_id = best(device, role, used, (domains or {}).get(key)) if role is not None else None
        if entity_id:
            values[key] = entity_id
            used.add(entity_id)
    return values, len(values) == len(keys)


def plain_name(device, kind, label=''):
    """'Huawei LUNA2000 (Speicher)': maker and model, else the device name, with the kind."""
    words = []
    for part in (label,) if label else (device.manufacturer, device.model) if device.manufacturer or device.model \
            else (device.name,):
        for word in str(part or '').split():
            if word.lower() not in {existing.lower() for existing in words}:
                words.append(word)
    return f"{' '.join(words) or device.name or device.id} ({KIND_NAMES[kind]})"


def _platform(rows):
    platforms = [row.platform for row in rows if row.platform and row.platform not in GENERIC_PLATFORMS]
    return max(sorted(set(platforms)), key=platforms.count) if platforms else None


def _order(record):
    return plain_name(record, STORAGE).lower()


def _has(rows, domain, device_class=None, units=()):
    return any(row.domain == domain and row.category != 'diagnostic'
               and (device_class is None or row.device_class == device_class)
               and (not units or row.unit in units) for row in rows)


def _state_of_charge(device):
    return _has(device.rows, 'sensor', 'battery', ('%',))


def _battery_device(device):
    """A storage by its entities: a battery state of charge in % next to power sensors."""
    return _state_of_charge(device) and _has(device.rows, 'sensor', 'power')


def _says_car(device):
    """The maker, model, name or identifier of a device says car (Tesla, TeslaMate), not house battery or wallbox."""
    named = said(device.text, CAR_NAMES) or any('teslamate' in identifier for identifier in device.record.identifiers)
    return bool(named) and not said(device.text, NOT_CARS)


def _car_device(device):
    """A car by its entities: a state of charge with a range or a plug. Power sensors belong to a storage, unless the
    device says car: a Tesla reports its charging power."""
    return _state_of_charge(device) and (not _has(device.rows, 'sensor', 'power') or _says_car(device)) and (
        _has(device.rows, 'sensor', 'distance') or _has(device.rows, 'binary_sensor', 'plug'))


def _pack_device(device):
    """A battery pack by its BMS: it says so or reports cells, and has neither modes nor power limits to control."""
    return _state_of_charge(device) and bool(said(device.text, PACKS) or _says(device, PACKS)) and not fill(
        device, STORAGE_ROLES, ('mode', 'charge_limit', 'discharge_limit'))[0]


def _says(device, words):
    """How many entities of a device say one of ``words``."""
    return sum(1 for text in device.texts.values() if said(text, words))


def _wallbox_device(device, named=False):
    """A wallbox by its name or model, or by its entities: a plug sensor, a charging power and a current in A.

    ``named`` also takes a device whose entities are called wallbox (after an energy manager was ruled out)."""
    plug = _has(device.rows, 'binary_sensor', 'plug')
    if said(device.text, WALLBOXES) or said(device.text, CHARGERS) and (plug or _says(device, VEHICLES)):
        return True
    if not named:
        return False
    amps = any(row.domain in NUMBERS and row.unit == 'A' for row in device.rows)
    return _says(device, WALLBOXES) >= 2 or plug and amps and _has(device.rows, 'sensor', 'power')


def _hub_device(device):
    """An energy manager: it says so, or it has a state of charge next to entities of two kinds of other
    devices (wallbox or car, heater, appliance)."""
    if said(device.text, HUBS):
        return True
    kinds = {next((kind for kind, words in enumerate(((*VEHICLES, *WALLBOXES), HEATERS, APPLIANCES))
                   if said(text, words)), None) for text in device.texts.values()}
    return len(kinds - {None}) >= 2 and _state_of_charge(device)


def _appliance_kind(device):
    text = norm(' '.join((device.record.name, device.record.model, *(row.entity_id + ' ' + row.name for row in device.rows))))
    return next((kind for kind, words in APPLIANCE_KINDS.items() if said(text, words)), None)


def _bridged_plug(device):
    """A device of MQTT only with a switch of its own (not a setting): a plug of Zigbee2MQTT or Tasmota."""
    return all(row.platform in PLUG_BRIDGES for row in device.rows) and any(
        row.domain in SWITCHES and row.category is None for row in device.rows)


def _kind(device, battery_soc, consumption):
    """What a device is: its integration says it, else its name, model and entities."""
    kind = device.known.kind if device.known else None
    if kind in (None, STORAGE, PACK) and _wallbox_device(device):
        return WALLBOX  # Whatever state of charge it reports is the car's.
    if kind is not None:
        return kind
    if _hub_device(device):
        return HUB
    if _wallbox_device(device, named=True):
        return WALLBOX
    if device.platform in PLUG_PLATFORMS:
        return APPLIANCE
    if _car_device(device):
        return VEHICLE
    if _pack_device(device):
        return PACK
    if _battery_device(device) or any(row.entity_id == battery_soc for row in device.rows):
        return STORAGE
    if any(row.entity_id in consumption for row in device.rows) or _bridged_plug(device):
        return APPLIANCE
    return None


def _same_hardware(first, second):
    """Whether two HA devices of different config entries are one piece of hardware: an identifier of one
    (its address or serial number) is part of one of the other."""
    return first.entry != second.entry and any(
        mine in theirs or theirs in mine for mine in first.identifiers for theirs in second.identifiers)


def detect(devices, entities, dashboard=None, taken=(), registries=None):
    """Candidates per kind (storage, vehicle, wallbox, appliance), surest first.

    ``devices`` and ``entities`` are registry records, ``dashboard`` the energy dashboard
    (``battery_soc`` and ``device_consumption`` entities; nothing depends on it being set up), ``taken``
    the entities devices of this setup use already (their devices are left out), ``registries`` the
    plugins per kind (``{'battery': {...}, 'wallbox': {...}}``) for the fields a plugin needs.
    """
    dashboard = dashboard or {}
    registries = registries or {}
    taken = set(taken)
    by_device = {}
    for row in entities:
        if row.device_id and row.platform not in MIRROR_PLATFORMS | OWN_PLATFORMS:
            by_device.setdefault(row.device_id, []).append(row)
    battery_soc = dashboard.get('battery_soc')
    consumption = set(dashboard.get('device_consumption') or ())
    kinds = {}
    for record in sorted(devices, key=_order):
        every = by_device.get(record.id, ())
        rows = tuple(sorted((row for row in every if not row.disabled), key=lambda row: row.entity_id))
        if not rows or any(row.entity_id in taken for row in every):
            continue
        platform = _platform(rows)
        device = _Device(record, rows, {row.entity_id: own_text(row, record) for row in rows},
                         norm(' '.join((record.name, record.manufacturer, record.model))), platform,
                         INTEGRATIONS.get(platform))
        kinds.setdefault(_kind(device, battery_soc, consumption), []).append(device)

    storages = [row for row in (_storage(device, registries, battery_soc) for device in _systems(kinds.get(STORAGE, ())))
                if row is not None]
    storages += [row for row in map(_hub, kinds.get(HUB, ())) if row is not None]
    if not storages:
        storages = _packs(kinds.get(PACK, ()))
    wallboxes = _wallboxes(kinds.get(WALLBOX, ()), registries)
    vehicles = [row for row in map(_vehicle, kinds.get(VEHICLE, ())) if row is not None]
    vehicles += _loose_cars(entities, taken)
    if not vehicles:
        # No car integration: the car a wallbox reports is the one to charge there.
        vehicles = [row for row in (_wallbox_car(device, wallbox) for wallbox, device in wallboxes) if row is not None]
    appliances = [row for row in (_appliance(device, consumption) for device in kinds.get(APPLIANCE, ()))
                  if row is not None]
    found = {STORAGE: storages, VEHICLE: vehicles, WALLBOX: [row for row, _ in wallboxes], APPLIANCE: appliances}
    # Sure ones first, else by name (the devices are sorted); a storage stays before an energy manager.
    return {kind: sorted(rows, key=lambda row: row.confidence != HIGH) for kind, rows in found.items()}


def _make(key, kind, device, confidence, plugin, values, label='', **more):
    name = plain_name(device.record, kind, label)
    return Candidate(key, kind, name, confidence, name.rsplit(' (', 1)[0], plugin, values, device.record.id, **more)


def _systems(devices):
    """One device per storage system: of the devices of one config entry the one with the storage's measurements.

    A Victron GX shows its system, its battery monitor and its inverter as three devices, each with a state
    of charge; the plugin reads the system once."""
    systems, single = {}, []
    for device in devices:
        if not _state_of_charge(device):
            continue  # The inverter or meter of a storage integration, not its battery.
        if device.known is None or device.record.entry is None:
            single.append(device)
        else:
            systems.setdefault((device.platform, device.record.entry), []).append(device)
    chosen = [max(group, key=lambda device: len(fill(device, STORAGE_ROLES, STORAGE_MEASUREMENTS)[0]))
              for group in systems.values()]
    return sorted((*single, *chosen), key=lambda device: _order(device.record))


def _storage(device, registries, battery_soc):
    known = device.known
    plugin = known.plugin if known and known.plugin else 'generic'
    factory = registries.get('battery', {}).get(plugin)
    # The generic storage needs none of its control entities (measured only); they are still looked for.
    keys = GENERIC_STORAGE if factory is None or plugin == 'generic' else tuple(
        row.key for row in factory.configuration if row.kind == 'entity' and row.required)
    domains = {row.key: row.domains for row in factory.configuration if row.domains} if factory is not None else {}
    values, complete = fill(device, STORAGE_ROLES, keys, domains)
    if known is None and 'soc' in keys and 'soc' not in values:
        return None  # Its state of charge is a limit or belongs to something else.
    # A plugin talking to the device itself needs its address; the dashboard battery is sure.
    sure = (known is not None and known.sure and (complete or not keys)) or any(
        row.entity_id == battery_soc for row in device.rows)
    return _make(f'{STORAGE}:{device.record.id}', STORAGE, device, HIGH if sure and complete else LOW, plugin, values,
                 known.label if known else '')


def _hub(device):
    """An energy manager as a storage through Home Assistant: its state of charge, nothing to control."""
    values, complete = fill(device, STORAGE_ROLES, ('soc',))
    if not complete:
        return None
    name = plain_name(device.record, HUB)
    return Candidate(f'{STORAGE}:{device.record.id}', STORAGE, name, LOW, name.rsplit(' (', 1)[0], 'generic', values,
                     device.record.id)


def _packs(devices):
    """Battery packs without a storage: one candidate with the state of charge of the first pack."""
    packs = [(device, values) for device, (values, complete) in
             ((device, fill(device, STORAGE_ROLES, ('soc',))) for device in devices) if complete]
    if not packs:
        return []
    device, values = min(packs, key=lambda pack: pack[1]['soc'])
    count = f'{len(packs)} ' if len(packs) > 1 else ''
    name = f"{count}{PACK_TITLE}{'s' if count else ''} ({KIND_NAMES[PACK]})"
    return [Candidate(f'{STORAGE}:{device.record.id}', STORAGE, name, LOW, PACK_TITLE, 'generic', values, device.record.id)]


def _car_values(device):
    """State of charge, range and plug of a car: the usable state of charge only when it is the only one."""
    values, _ = fill(device, CAR_ROLES, CAR)
    if 'soc_entity' not in values:
        values.update(fill(device, {**CAR_ROLES, 'soc_entity': CAR_USABLE_SOC}, ('soc_entity',), taken=values.values())[0])
    return values


def _vehicle(device):
    values = _car_values(device)
    if 'soc_entity' not in values:
        return None
    return _make(f'{VEHICLE}:{device.record.id}', VEHICLE, device, HIGH if device.known or _says_car(device) else LOW,
                 None, values)


def _car_key(row):
    """The leading words of the entity id of a car without a device: ``tesla_1`` of ``sensor.tesla_1_battery``."""
    tokens = [token for token in row.entity_id.split('.', 1)[-1].lower().split('_') if token]
    end = next((index for index, token in enumerate(tokens) if said(token, CAR_NAMES)), None)
    if end is None:
        return None
    while end + 1 < len(tokens) and (tokens[end + 1] in CAR_KEY_WORDS or tokens[end + 1].isdigit()):
        end += 1
    return '_'.join(tokens[:end + 1])


def _loose_cars(entities, taken):
    """Cars of sensors without a device (MQTT sensors written by hand): entities whose ids say Tesla, one car per
    leading words. A state of charge with a range or a plug is needed, and the confidence stays low."""
    groups = {}
    for row in entities:
        if row.device_id is None and row.platform in LOOSE_PLATFORMS and not row.disabled and row.entity_id not in taken \
                and not said(norm(f'{row.entity_id} {row.name}'), NOT_CARS) and (key := _car_key(row)):
            groups.setdefault(key, []).append(row)
    found = []
    for key, rows in sorted(groups.items()):
        record = DeviceRecord(f'loose:{key}', key.replace('_', ' ').title())
        rows = tuple(sorted(rows, key=lambda row: row.entity_id))
        device = _Device(record, rows, {row.entity_id: own_text(row, record) for row in rows}, norm(record.name), None, None)
        values = _car_values(device)
        if 'soc_entity' in values and len(values) > 1:
            name = plain_name(record, VEHICLE)
            # No device: nothing to read the other entities from, the page looks at all of them.
            found.append(Candidate(f'{VEHICLE}:{record.id}', VEHICLE, name, LOW, name.rsplit(' (', 1)[0], None, values, None))
    return found


def _wallboxes(devices, registries):
    """Wallbox candidates with their devices, one per piece of hardware."""
    found = []
    for device in devices:
        row = _wallbox(device, registries)
        if row is None:
            continue
        twin = next((index for index, (_, other) in enumerate(found) if _same_hardware(device.record, other.record)), None)
        if twin is None:
            found.append((row, device))
        elif len(row.values) > len(found[twin][0].values):
            # The same charger through two integrations: the one that fills more fields.
            found[twin] = (row, device)
    return found


def _wallbox(device, registries):
    known = device.known if device.known and device.known.kind == WALLBOX else None
    plugin = known.plugin if known and known.plugin else 'generic'
    factory = registries.get('wallbox', {}).get(plugin)
    fields = {row.key: row for row in factory.configuration if row.kind == 'entity'} if factory is not None else None
    # The generic wallbox is only measured without the entities it is controlled with; they are still looked for.
    keys = GENERIC_WALLBOX if fields is None or plugin == 'generic' else tuple(
        key for key, row in fields.items() if row.required)
    domains = {key: row.domains for key, row in fields.items() if row.domains} if fields is not None else {}
    values, complete = fill(device, WALLBOX_ROLES, keys, domains)
    plugs = [key for key in WALLBOX_PLUG if (fields is None or key in fields) and key not in keys]
    for key in plugs:
        plug, found = fill(device, WALLBOX_ROLES, (key,), domains, values.values())
        if found:
            values.update(plug)
            break
    else:
        complete = complete and not plugs
    if known is None and not values:
        return None  # Called a wallbox, with nothing of one: the charger as a client of the network.
    confidence = HIGH if known is not None and known.sure and complete else LOW
    return _make(f'{WALLBOX}:{device.record.id}', WALLBOX, device, confidence, plugin, values)


def _wallbox_car(device, wallbox):
    """The car a wallbox reports (state of charge, range): to be charged at this wallbox."""
    values, _ = fill(device, CAR_ROLES, ('soc_entity', 'range_entity'))
    if 'soc_entity' not in values:
        return None
    # No title: the wallbox says nothing about the car, the page suggests the usual name.
    return Candidate(f'{VEHICLE}:{device.record.id}', VEHICLE, f'{wallbox.title} ({WALLBOX_CAR})', LOW, '',
                     None, values, device.record.id, wallbox.key)


def _appliance(device, consumption):
    appliance = _appliance_kind(device)
    known = device.known
    listed = any(row.entity_id in consumption for row in device.rows)
    if appliance is None and not (known or listed):
        return None  # A plug whose names say nothing: a lamp as likely as a washing machine.
    appliance = appliance or 'other'
    power = best(device, APPLIANCE_POWER)
    # The switch of the plug itself, not one of its settings (LED, child lock …).
    switches = [row.entity_id for row in device.rows if row.domain in SWITCHES and row.category is None]
    switch = best(device, APPLIANCE_SWITCH, [row.entity_id for row in device.rows if row.category is not None]) or next(
        iter(switches), None)
    values = {'kind': appliance, **({'power_entity': power} if power else {}), **({'entity': switch} if switch else {})}
    sure = appliance != 'other' and switch is not None and (known is not None or power is not None)
    return _make(f'{APPLIANCE}:{device.record.id}', APPLIANCE, device, HIGH if sure else LOW, None, values)


def pair(vehicles, wallboxes):
    """The wallbox of each car: the one it was found at; else, with one car and one wallbox, they belong
    together; else none is guessed."""
    by_key = {row.key: row for row in wallboxes}
    paired = {row.key: by_key[row.wallbox] for row in vehicles if row.wallbox in by_key}
    if not paired and len(vehicles) == 1 and len(wallboxes) == 1:
        return {vehicles[0].key: wallboxes[0]}
    return paired


def _hardware_ids(device):
    """Serial numbers and addresses of a device, letters and digits only; short ones name no hardware."""
    values = {re.sub(r'[^a-z0-9]', '', str(row[-1]).lower()) for row in (*device.identifiers, *device.connections) if row}
    return tuple(sorted(value for value in values if len(value) >= HARDWARE_ID_LENGTH))


def records(hass):
    """Device and entity records of Home Assistant's registries and states (event loop, no I/O)."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    # Home Assistant 2026.12 names the config entry of a device ``config_entry_id``; before, the primary one.
    devices = [DeviceRecord(row.id, row.name_by_user or row.name or '', row.manufacturer or '', row.model or '',
                            row.config_entry_id if hasattr(row, 'config_entry_id') else row.primary_config_entry,
                            _hardware_ids(row))
               for row in dr.async_get(hass).devices]
    entities = []
    for row in er.async_get(hass).entities.values():
        state = hass.states.get(row.entity_id)
        attributes = state.attributes if state is not None else {}
        entities.append(EntityRecord(
            row.entity_id, row.device_id, row.platform,
            attributes.get('device_class') or row.device_class or row.original_device_class,
            attributes.get('unit_of_measurement') or row.unit_of_measurement,
            str(attributes.get('friendly_name') or row.name or row.original_name or ''),
            row.translation_key or '', getattr(row.entity_category, 'value', row.entity_category),
            row.disabled_by is not None))
    return devices, entities
