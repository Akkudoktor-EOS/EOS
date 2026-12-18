"""Which plugin field goes on which device page, the control styles of a plugin and suggestions.

A device is added in small pages (as in the first proof of concept): which device, its key data,
its measurements, then how it is controlled. The pages are built from the plugin descriptors, so
a plugin needs no form code of its own:

- ``measurements`` shows the fields a plugin reads (sensors, address of the device),
- ``control`` is a menu of the control styles the plugin supports (``CONTROL_STYLES``); each style
  page shows only its own fields and sets the switches that select it (e.g. ``control_enabled``),
- rarely changed fields with valid defaults go into the collapsed section "Erweitert".

Entities are suggested from what Home Assistant already has, matched by domain, device class, unit
and words of their id and name. An entity another device or the house already uses is never suggested.
Of the entities that fit, the one closest to what the device already uses wins: the same HA device
(e.g. of the dashboard battery), the integration of the plugin, the leading words of the entity ids
(``ez_akku_``), shared words; one closer to another device comes last (``best_entity``).

A suggestion is rather left empty than wrong (``fits``): a measurement needs a fitting device class or unit, a
power also a word of its role; an entity that sets a limit or a target is no measurement; a name of another kind
of device (wallbox, car, PV, heating) and the devices of cars and wallboxes are never suggested for a storage.
"""
from dataclasses import dataclass
import re

from homeassistant.helpers import entity_registry as er

from ..const import DOMAIN

# Fields of the control page; every other field is read on the measurements page.
CONTROL_KEYS = frozenset({
    'mode', 'charge_limit', 'discharge_limit', 'pv_limit', 'grid_charge', 'grid_discharge', 'grid_charge_supported',
    'grid_discharge_supported', 'mode_map', 'control_enabled', 'legacy_control_enabled', 'remote_control', 'ess_mode',
    'ess_mode_option', 'grid_setpoint', 'release_setpoint', 'release_charge_limit', 'release_discharge_limit',
    'release_charge_current', 'release_discharge_power', 'max_charge_current', 'max_discharge_power',
    'charge_efficiency', 'discharge_efficiency', 'minimum_soc', 'maximum_soc',
})
# Fields with valid defaults that are rarely changed: collapsed under "Erweitert".
ADVANCED_KEYS = frozenset({
    'port', 'unit_id', 'grid_meter_unit_id', 'grid_meter_host', 'grid_meter_port', 'grid_meter_invert',
    'firmware_version', 'read_consumption', 'dc_pv_enabled', 'ac_pv_input_enabled', 'ac_pv_output_enabled',
    'backup_detection_enabled', 'backup_api_url', 'battery_capacity_wh', 'soc_scale', 'release_setpoint',
    'charge_efficiency', 'discharge_efficiency', 'max_charge_current', 'max_discharge_power', 'legacy_control_enabled',
    'minimum_soc', 'maximum_soc', 'nominal_voltage', 'tls_cert', 'tls_key', 'connector', 'configure_meter_values',
    'id_tag', 'phase_feedback', 'bind_address', 'password_env', 'simulate_unplugging', 'status_map', 'phases',
    'battery_power_sign',
})
# The generic storage reads its power from one signed sensor or from one sensor per direction; the page shows the
# way the device has and collapses the other (``power_layout``).
SIGNED_POWER = ('battery_power',)
DIRECTED_POWER = ('charge_power', 'discharge_power')
# The entities the generic wallbox is controlled with; without them it is only measured, so they are collapsed.
WALLBOX_CONTROLS = {'generic': ('enable', 'current', 'phases', 'phase_switching')}
# What each storage plugin knows about "Hängen PV und Speicher an einem Gerät?"; others are asked.
PLUGIN_TOPOLOGY = {'huawei_modbus': 'hybrid', 'deye_modbus': 'hybrid', 'fronius': 'hybrid', 'fronius_modbus': 'hybrid',
                   'victron_ha': 'separate', 'victron_gx': 'separate', 'victron_modbus': 'separate'}
# Values a storage's own inverter may report instead of the house values (PV, AC output, grid); collapsed on the
# measurements page of a storage and never suggested. A Victron following a grid setpoint needs its grid sensor.
INVERTER_SECTION = 'inverter_values'
INVERTER_KEYS = ('solar', 'inverter_ac', 'grid')
CONTROL_NEEDS = {'victron_ha': ('grid',), 'victron_gx': ('grid',)}
# "Hängen PV und Speicher an einem Gerät?": with one device (hybrid inverter) the storage reads the PV and AC power
# of that device on its measurements page; "don't know" is stored as separate.
HYBRID, SEPARATE = 'hybrid', 'separate'
TOPOLOGIES = (HYBRID, SEPARATE)
TOPOLOGY_ANSWERS = ('hybrid', 'separate', 'unknown')
HYBRID_KEYS = ('solar', 'inverter_ac')
# Derived from the "measures the grid connection" switch of the device row (``DeviceSite``).
HIDDEN_KEYS = frozenset({'grid_meter_enabled'})
# The mapping of the generic battery is edited on its own page, entry by entry.
MAPPED = 'mode_map'
MODES = ('auto', 'limits', 'block_discharge', 'grid_charge', 'grid_discharge')


@dataclass(frozen=True)
class ControlStyle:
    """One way of controlling a device: switches it sets and the fields it asks for."""
    key: str
    fixed: tuple = ()
    fields: tuple = ()


VICTRON_SETPOINT = ('ess_mode', 'ess_mode_option', 'grid_setpoint', 'charge_limit', 'discharge_limit',
                    'release_charge_limit', 'release_discharge_limit', 'grid_discharge_supported')
# What each storage plugin (kind 'battery') can do, from its fields (``energy/plugins``). The generic battery is
# only measured without its control entities (``OBSERVED``); to be controlled it needs a mode selection and both
# power limits together. It cannot follow a grid setpoint.
OBSERVED = (('mode', ''), ('charge_limit', ''), ('discharge_limit', ''))
CONTROL_STYLES = {
    'generic': (ControlStyle('observe', OBSERVED),
                ControlStyle('modes', (), ('mode', 'charge_limit', 'discharge_limit', 'grid_charge_supported',
                                           'grid_discharge_supported'))),
    'fronius': (ControlStyle('modes', (), ('mode', 'pv_limit', 'discharge_limit', 'grid_charge', 'grid_discharge')),),
    'victron_ha': (ControlStyle('observe', (('control_enabled', False),)),
                   ControlStyle('setpoint', (('control_enabled', True),), VICTRON_SETPOINT)),
    'victron_gx': (ControlStyle('observe', (('control_enabled', False),)),
                   ControlStyle('setpoint', (('control_enabled', True),), VICTRON_SETPOINT)),
    'victron_modbus': (ControlStyle('observe', (('control_enabled', False),)),
                       ControlStyle('setpoint', (('control_enabled', True),),
                                    ('release_charge_current', 'release_discharge_power', 'grid_discharge_supported'))),
    'huawei_modbus': (ControlStyle('observe', (('remote_control', False),)),
                      ControlStyle('remote', (('remote_control', True),), ('grid_discharge_supported',))),
    'deye_modbus': (ControlStyle('observe', (('remote_control', False),)),
                    ControlStyle('remote', (('remote_control', True),), ('grid_discharge_supported',))),
    'fronius_modbus': (ControlStyle('remote', (), ('grid_discharge_supported',)),),
}
STYLE_KEYS = ('observe', 'modes', 'setpoint', 'remote', 'device')

# Integration (entity platform) of each plugin, for suggestions; the reverse of ``plugin_choice``.
PLUGIN_PLATFORMS = {'huawei_modbus': ('huawei_solar',), 'victron_gx': ('victron_gx',), 'victron_ha': ('victron_mqtt',),
                    'fronius': ('fronius_modbus',), 'fronius_modbus': ('fronius',), 'nrgkick': ('nrgkick',),
                    'goe_http_v2': ('goecharger_api2', 'goecharger')}
# Integrations of cars: their sensors are the vehicle's own measurements.
CAR_PLATFORMS = ('tesla_fleet', 'teslemetry', 'tessie', 'bmw_connected_drive', 'volkswagencarnet',
                 'volkswagen_we_connect_id', 'myskoda', 'renault', 'kia_uvo', 'hyundai_kia_connect', 'mbapi2020',
                 'polestar_api', 'audiconnect', 'smart', 'ford', 'nissan_leaf', 'zoe', 'leaf')


@dataclass(frozen=True)
class Hint:
    """What an entity for a field looks like."""
    device_class: str | None = None
    units: tuple = ()
    words: tuple = ()
    avoid: tuple = ()


DISCHARGE = ('discharg', 'entlad')
HINTS = {
    'soc': Hint('battery', ('%',), ('soc', 'state_of_charge', 'ladezustand', 'battery_level', 'level', 'batterie', 'akku')),
    'charge_power': Hint('power', ('W', 'kW'), ('charg', 'lade', 'laden'), DISCHARGE),
    'discharge_power': Hint('power', ('W', 'kW'), DISCHARGE),
    'battery_power': Hint('power', ('W', 'kW'), ('battery', 'batterie', 'akku', 'storage', 'speicher')),
    'battery_voltage': Hint('voltage', ('V',), ('battery', 'batterie', 'akku')),
    'grid': Hint('power', ('W', 'kW'), ('grid', 'netz', 'meter', 'zaehler')),
    'solar': Hint('power', ('W', 'kW'), ('pv', 'solar', 'dc')),
    'inverter_ac': Hint('power', ('W', 'kW'), ('inverter', 'wechselrichter', 'ac_power', 'active_power', 'wirkleistung')),
    'house_total': Hint('power', ('W', 'kW'), ('consumption', 'verbrauch', 'load', 'house', 'haus', 'home_power')),
    'mode': Hint(None, (), ('mode', 'modus', 'control', 'steuer', 'betriebsart')),
    'ess_mode': Hint(None, (), ('ess', 'mode', 'modus')),
    'charge_limit': Hint(None, (), ('charge', 'lade', 'charging'), DISCHARGE),
    'pv_limit': Hint(None, (), ('pv_charge', 'charge_limit', 'charge', 'lade'), DISCHARGE + ('grid',)),
    'discharge_limit': Hint(None, (), DISCHARGE),
    'grid_charge': Hint(None, (), ('grid_charge', 'netzlad', 'grid'), DISCHARGE),
    'grid_discharge': Hint(None, (), ('grid_discharge', 'export', 'einspeis')),
    'grid_setpoint': Hint(None, (), ('setpoint', 'sollwert', 'grid')),
    # Wallboxes and vehicles
    'power': Hint('power', ('W', 'kW'), ('power', 'leistung', 'charging', 'laden')),
    'status': Hint(None, (), ('status', 'state', 'zustand', 'car')),
    'plugged': Hint('plug', (), ('plug', 'connected', 'verbunden', 'angesteckt', 'cable', 'kabel', 'stecker')),
    'enable': Hint(None, (), ('enable', 'charging', 'laden', 'allow', 'freigabe', 'aktiv')),
    'current': Hint(None, (), ('current', 'strom', 'ampere', 'amp')),
    'phases': Hint(None, (), ('phase',)),
    'switch': Hint(None, (), ('wallbox', 'charger', 'lade', 'socket', 'steckdose')),
    'soc_entity': Hint('battery', ('%',), ('soc', 'state_of_charge', 'ladezustand', 'battery_level', 'battery', 'akku')),
    'range_entity': Hint('distance', ('km', 'mi'), ('range', 'reichweite')),
    'connected_entity': Hint('plug', (), ('plug', 'connected', 'verbunden', 'angesteckt', 'cable', 'kabel', 'charging_cable')),
}


def page_of(key):
    """Page of a storage or inverter field; a wallbox shows all its fields on its control page."""
    return 'control' if key in CONTROL_KEYS else 'measurements'


def page_fields(factory, page):
    """The fields of a storage or inverter plugin on a page, without hidden ones."""
    return tuple(field for field in factory.configuration if page_of(field.key) == page and field.key not in HIDDEN_KEYS)


def inverter_fields(factory, hybrid=False):
    """Fields of a storage plugin for the values of its own inverter (``INVERTER_KEYS``); none for a PV inverter.

    With a hybrid inverter its PV and AC power belong to the storage and stay on the page."""
    if factory.info.kind != 'battery':
        return ()
    needed = (*CONTROL_NEEDS.get(factory.info.identifier, ()), *(HYBRID_KEYS if hybrid else ()))
    return tuple(field for field in page_fields(factory, 'measurements')
                 if field.key in INVERTER_KEYS and field.key not in needed)


def advanced(field, hidden=()):
    """Collapsed under "Erweitert": JSON fields, rarely changed fields with a valid default and those a page
    collapses for this device (``hidden``)."""
    if field.kind == 'json' or field.key in hidden:
        return True
    return field.key in ADVANCED_KEYS and (field.default not in (None, '') or not field.required)


def control_styles(factory):
    """The control styles of a plugin; one style with all control fields for an unknown plugin."""
    keys = {field.key for field in factory.configuration}
    # PV inverter plugins share ids with storage plugins but control nothing.
    known = CONTROL_STYLES.get(factory.info.identifier) if factory.info.kind == 'battery' else None
    if known is not None:
        return tuple(ControlStyle(style.key, tuple((key, value) for key, value in style.fixed if key in keys),
                                  tuple(key for key in style.fields if key in keys)) for style in known)
    fields = tuple(field.key for field in page_fields(factory, 'control') if not advanced(field))
    return (ControlStyle('device', (), fields),) if page_fields(factory, 'control') else ()


def current_style(factory, parameters):
    """The style a stored device uses, or None."""
    styles = control_styles(factory)
    for style in styles:
        if style.fixed and all(parameters.get(key, _default(factory, key)) == value for key, value in style.fixed):
            return style
    return next((style for style in styles if not style.fixed), None)


def _default(factory, key):
    return next((field.default for field in factory.configuration if field.key == key), None)


def style_fields(factory, style):
    """Fields of a style page: the style's own and, collapsed, the rarely changed control fields."""
    fixed = {key for key, _ in style.fixed}
    own = set(style.fields)
    rows = []
    for field in page_fields(factory, 'control'):
        if field.key in fixed or field.key == MAPPED and 'mode' in own:
            continue
        if field.key in own or advanced(field) and style.key != 'observe':
            rows.append(field)
    return tuple(rows)


def power_layout(factory, values=None, suggestions=None):
    """Fields of the generic storage collapsed on its measurements page: one sensor per direction, unless the
    device has those and no signed one."""
    keys = {field.key for field in factory.configuration}
    if factory.info.kind != 'battery' or not set(SIGNED_POWER + DIRECTED_POWER) <= keys:
        return ()
    known = {**(suggestions or {}), **{key: value for key, value in (values or {}).items() if value}}
    directed = any(known.get(key) for key in DIRECTED_POWER) and not any(known.get(key) for key in SIGNED_POWER)
    return SIGNED_POWER if directed else DIRECTED_POWER


def uses_mapping(factory, style):
    """Whether the style continues with the mapping of the modes (generic battery)."""
    return 'mode' in style.fields and any(field.key == MAPPED for field in factory.configuration)


# Suggestions ----------------------------------------------------------------------------------
# Integrations whose entities belong to no particular device (helpers, templates, generic bridges): sharing one
# of them says nothing about two entities belonging together.
GENERIC_PLATFORMS = frozenset({
    'input_boolean', 'input_button', 'input_datetime', 'input_number', 'input_select', 'input_text', 'counter',
    'timer', 'template', 'group', 'homeassistant', 'derivative', 'integration', 'utility_meter', 'statistics',
    'min_max', 'filter', 'threshold', 'trend', 'switch_as_x', 'mqtt', 'modbus', 'rest', 'command_line',
})


@dataclass(frozen=True)
class Affinity:
    """What a device already has in Home Assistant: HA devices, integrations and the words of its entity ids."""
    devices: frozenset = frozenset()
    platforms: frozenset = frozenset()
    names: tuple = ()


def _tokens(entity_id):
    return tuple(token for token in entity_id.split('.', 1)[-1].lower().split('_') if token)


def affinity(hass, entity_ids=(), platforms=()):
    """The affinity of a device from the entities it uses and the integrations of its plugin."""
    registry = er.async_get(hass)
    devices, found, names = set(), set(platforms), []
    for entity_id in entity_ids:
        if not isinstance(entity_id, str) or '.' not in entity_id:
            continue
        entry = registry.async_get(entity_id)
        if entry is not None:
            if entry.device_id:
                devices.add(entry.device_id)
            if entry.platform not in GENERIC_PLATFORMS:
                found.add(entry.platform)
        names.append(_tokens(entity_id))
    return Affinity(frozenset(devices), frozenset(found), tuple(names))


def closeness(entity_id, registry_entry, of):
    """How close an entity is to a device: same HA device, same integration, shared leading words of the id
    (``ez_akku_``), shared words; compared in this order."""
    tokens = _tokens(entity_id)
    prefix = shared = 0
    for name in of.names:
        common = 0
        for mine, theirs in zip(tokens, name):
            if mine != theirs:
                break
            common += 1
        prefix, shared = max(prefix, common), max(shared, len(set(tokens) & set(name)))
    return (registry_entry is not None and registry_entry.device_id is not None and registry_entry.device_id in of.devices,
            registry_entry is not None and registry_entry.platform in of.platforms, prefix, shared)


def same_device(hass, first, second):
    """Whether two entities belong to the same HA device."""
    registry = er.async_get(hass)
    devices = [getattr(registry.async_get(entity_id), 'device_id', None) if entity_id else None
               for entity_id in (first, second)]
    return devices[0] is not None and devices[0] == devices[1]


def _attributes(hass, entity_id, registry_entry):
    state = hass.states.get(entity_id)
    attributes = dict(state.attributes) if state is not None else {}
    if registry_entry is not None:
        attributes.setdefault('device_class', registry_entry.device_class or registry_entry.original_device_class)
        attributes.setdefault('unit_of_measurement', registry_entry.unit_of_measurement)
        attributes.setdefault('friendly_name', registry_entry.name or registry_entry.original_name)
    return attributes


def _text(entity_id, attributes):
    name = str(attributes.get('friendly_name') or '')
    return (entity_id + ' ' + name).lower().replace(' ', '_').replace('-', '_').replace('ä', 'ae').replace('ö', 'oe') \
        .replace('ü', 'ue')


def candidates(hass, platforms=()):
    """Entity ids to suggest from: those of ``platforms`` when Home Assistant has any, else all.

    Never the entities of this integration: its sensors show what the setup computes, no measurement of a device."""
    registry = er.async_get(hass)
    own = {entry.entity_id for entry in registry.entities.values() if entry.platform == DOMAIN}
    if platforms:
        chosen = sorted(entry.entity_id for entry in registry.entities.values()
                        if entry.platform in platforms and entry.entity_id not in own)
        if chosen:
            return chosen
    return sorted({*(entry.entity_id for entry in registry.entities.values()), *hass.states.async_entity_ids()} - own)


def _fit(hint, attributes, text):
    """Score of an entity for ``hint`` (domain checked before); 0 when it does not fit."""
    if any(word in text for word in hint.avoid):
        return 0
    score = 0
    if hint.device_class:
        if attributes.get('device_class') == hint.device_class:
            score += 2
        elif attributes.get('device_class'):
            return 0
    if hint.units:
        if attributes.get('unit_of_measurement') in hint.units:
            score += 1
        elif attributes.get('unit_of_measurement'):
            return 0
    words = sum(1 for word in hint.words if word in text)
    if hint.words and not words and not (hint.device_class and score >= 2):
        return 0
    return score + 2 * words


# Fields that read a measurement; an entity that sets something is never one.
MEASURED = frozenset({'soc', 'charge_power', 'discharge_power', 'battery_power', 'battery_voltage', 'solar',
                      'inverter_ac', 'grid', 'house_total', 'power', 'soc_entity', 'range_entity', 'power_entity'})
# Words of a name: up to three letters or with "$" a whole part of the name, else the beginning of a part.
SETTING_WORDS = ('limit', 'target', 'setpoint', 'sollwert', 'grenz', 'vorgabe', 'ziel', 'max', 'min', 'maximum',
                 'minimum', 'threshold', 'schwelle', 'reserve')
KIND_WORDS = {
    'storage': ('batter', 'akku', 'speicher', 'storage', 'bms', 'powerwall'),
    'vehicle': ('wallbox', 'charger', 'evse', 'ev', 'car', 'auto$', 'fahrzeug', 'vehicle', 'pkw', 'eauto',
                'ladestation', 'ladepunkt', 'ladesaeule', 'chargepoint'),
    'pv': ('pv', 'pv1', 'pv2', 'solar', 'photovolta', 'mppt', 'string'),
    'heat': ('heiz', 'heater', 'heat$', 'heating', 'heatpump', 'waermepumpe', 'wp', 'boiler', 'warmwasser'),
    'appliance': ('geschirrsp', 'spuelmasch', 'dishwash', 'waschmasch', 'washer', 'washing', 'trockner', 'dryer',
                  'kuehlschr', 'gefrier', 'fridge', 'freezer', 'backofen', 'oven$', 'herd$', 'mikrowelle', 'microwave',
                  'kaffee', 'coffee', 'fernseh', 'tv', 'staubsaug', 'vacuum'),
}
# What names the state of charge of a storage, next to its device class.
STORAGE_SOC_WORDS = ('batter', 'akku', 'speicher', 'storage', 'powerwall', 'state_of_charge', 'state_of_energy',
                     'ladezustand')
# Integrations of phones and tablets: their battery is no storage.
PHONE_PLATFORMS = frozenset({'mobile_app', 'ios', 'companion'})
# Names of other kinds of devices that rule an entity out for a device of a kind.
FOREIGN_KINDS = {'battery': ('vehicle', 'pv', 'heat', 'appliance'), 'wallbox': ('storage', 'pv', 'heat', 'appliance'),
                 'vehicle': ('pv', 'heat', 'appliance'), 'appliance': ('storage', 'pv', 'vehicle')}
# Makers whose names hold a word of a kind ("solaredge" is no PV sensor).
BRANDS = frozenset({'solaredge', 'solarman', 'solarwatt', 'solax', 'solis', 'solarlog', 'evcc', 'carlo'})


def _parts(text):
    return [part for part in re.split(r'[^a-z0-9]+', text) if part and part not in BRANDS]


def _named(parts, words):
    """Whether a name has one of ``words`` (see ``SETTING_WORDS`` for how a word matches)."""
    for word in words:
        whole = word.endswith('$') or len(word) <= 3
        word = word.rstrip('$')
        if any(part == word if whole else part.startswith(word) for part in parts):
            return True
    return False


def one_direction(text):
    """Whether a name speaks of charging or of discharging only; a signed power names both or neither."""
    discharging = any(word in text for word in DISCHARGE)
    for word in DISCHARGE:
        text = text.replace(word, ' ')
    return any(word in text for word in ('charg', 'lade')) != discharging


def fits(key, kind, hint, attributes, text):
    """Score of an entity for the field ``key`` of a device of ``kind``, rather 0 than a wrong suggestion.

    Like ``_fit``, and: the name of another kind of device rules the entity out; a measurement is no limit or
    target and needs the device class or the unit of its hint, a power also one of the hint's words.
    """
    parts = _parts(text)
    if key not in INVERTER_KEYS and _named(parts, [word for other in FOREIGN_KINDS.get(kind, ())
                                                    for word in KIND_WORDS[other]]):
        return 0
    if key in MEASURED:
        if _named(parts, SETTING_WORDS):
            return 0
        fitting = (hint.device_class and attributes.get('device_class') == hint.device_class
                   or hint.units and attributes.get('unit_of_measurement') in hint.units)
        if (hint.device_class or hint.units) and not fitting:
            return 0
        if hint.device_class == 'power' and hint.words and not any(word in text for word in hint.words):
            return 0
        if key in SIGNED_POWER and one_direction(text):
            return 0
        joined = '_'.join(parts)
        if key == 'soc' and kind == 'battery' and not (_named(parts, ('soc', 'soe', 'bms'))
                                                       or any(word in joined for word in STORAGE_SOC_WORDS)):
            # Every battery-powered sensor and every car has a state of charge: a storage's says so.
            return 0
    return _fit(hint, attributes, text)


def consumer_devices(hass):
    """HA devices of cars and wallboxes: of a car integration, or with a range or a plug sensor."""
    found = set()
    for entry in er.async_get(hass).entities.values():
        if entry.device_id is None:
            continue
        device_class = entry.device_class or entry.original_device_class
        if entry.platform in CAR_PLATFORMS or device_class in ('distance', 'plug'):
            found.add(entry.device_id)
    return found


def best_entity(hass, hint, domains, pool, taken=(), own=Affinity(), foreign=Affinity(), key=None, kind=None):
    """The entity of ``pool`` that best fits ``hint`` and belongs to the device, or None.

    ``taken`` is never suggested. Of the entities that fit domain, device class and unit, the one closest to
    ``own`` wins (``closeness``), then the one matching more words; an entity closer to ``foreign`` (what other
    devices use) than to ``own`` comes last. With the field ``key`` and the ``kind`` of the device a doubtful
    entity is not suggested at all (``fits``); a storage never gets an entity of a car or a wallbox.
    """
    if hint is None:
        return None
    registry = er.async_get(hass)
    storage = kind == 'battery' and key is not None and key not in INVERTER_KEYS
    consumers = consumer_devices(hass) if storage else frozenset()
    best, best_rank = None, None
    for entity_id in pool:
        if entity_id in taken or entity_id.split('.', 1)[0] not in domains:
            continue
        entry = registry.async_get(entity_id)
        if entry is not None and entry.platform == DOMAIN:
            continue
        if storage and entry is not None and (entry.device_id in consumers or entry.platform in CAR_PLATFORMS
                                              or entry.platform in PHONE_PLATFORMS):
            continue
        if storage and key == 'soc' and entry is not None and entry.entity_category is not None:
            # The battery of a sensor or a plug is a diagnostic value of that device, no storage.
            continue
        attributes = _attributes(hass, entity_id, entry)
        text = _text(entity_id, attributes)
        score = _fit(hint, attributes, text) if key is None else fits(key, kind, hint, attributes, text)
        if score <= 0:
            continue
        mine = closeness(entity_id, entry, own)
        rank = (mine >= closeness(entity_id, entry, foreign), *mine, score)
        if best_rank is None or rank > best_rank:
            best, best_rank = entity_id, rank
    return best


def entity_values(values):
    """Entity ids among the values of a form or a device row."""
    return [value for value in values.values() if isinstance(value, str) and '.' in value]


def suggest_fields(hass, fields, values, pool, taken=(), own=(), foreign=(), platforms=(), kind=None):
    """Values for the empty entity fields ``fields``, each entity suggested once.

    ``own`` are the entities the device already uses (with those in ``values`` and the suggestions so far),
    ``foreign`` those of other devices and of the house, ``platforms`` the integrations of the plugin, ``kind``
    the kind of the device ('battery', 'inverter', 'wallbox').
    """
    chosen = [*own, *entity_values(values)]
    used = set(taken) | set(chosen)
    others = affinity(hass, foreign)
    found = {}
    for field in fields:
        if field.kind != 'entity' or values.get(field.key) not in (None, ''):
            continue
        entity_id = best_entity(hass, HINTS.get(field.key), field.domains, pool, used,
                                affinity(hass, chosen, platforms), others, field.key, kind)
        if entity_id is not None:
            found[field.key] = entity_id
            used.add(entity_id)
            chosen.append(entity_id)
    return found


def sibling(hass, anchor, domains, hint=None, taken=()):
    """An entity of ``domains`` on the device of ``anchor``: the best match of ``hint``, else the only one."""
    registry = er.async_get(hass)
    entry = registry.async_get(anchor) if anchor else None
    if entry is None or not entry.device_id:
        return None
    pool = sorted(row.entity_id for row in registry.entities.values()
                  if row.device_id == entry.device_id and row.entity_id.split('.', 1)[0] in domains
                  and row.entity_id not in taken)
    found = best_entity(hass, hint, domains, pool, taken) if hint is not None else None
    return found or (pool[0] if len(pool) == 1 else None)


def on_device(hass, device_id, domains=None):
    """Entity ids of an HA device, sorted."""
    if not device_id:
        return []
    return sorted(entry.entity_id for entry in er.async_get(hass).entities.values()
                  if entry.device_id == device_id and (domains is None or entry.entity_id.split('.', 1)[0] in domains))


# Words of the kinds of household appliances, for their power sensor and switch.
APPLIANCE_WORDS = {'dishwasher': ('spuel', 'geschirr', 'dishwasher', 'dish'), 'washer': ('wasch', 'washer', 'washing'),
                   'dryer': ('trockn', 'dryer'), 'water_heater': ('boiler', 'warmwasser', 'water_heater', 'heizstab'),
                   'pump': ('pump', 'pumpe'), 'other': ()}


def appliance_hint(kind, device_class=None):
    """What the power sensor or the switch of an appliance is called; None for a kind without words."""
    words = APPLIANCE_WORDS.get(kind) or ()
    return Hint(device_class, ('W', 'kW') if device_class == 'power' else (), words) if words else None


# Usual consumption and duration of one run per kind of appliance (Wh, minutes).
APPLIANCE_DEFAULTS = {'dishwasher': (1000, 120), 'washer': (800, 120), 'dryer': (2000, 120),
                      'water_heater': (2000, 60), 'pump': (500, 60), 'other': (1000, 60)}


MODE_WORDS = (
    # "Entladesperre" blocks discharging; checked before the words of discharging.
    ('block_discharge', ('block', 'sperr', 'hold', 'halten', 'no_discharge', 'standby', 'idle', 'pause', 'backup',
                         'reserve'), ()),
    ('grid_discharge', ('zwangsentlad', 'force_discharg', 'forced_discharg', 'grid_discharg', 'export', 'einspeis',
                        'discharg', 'entlad'), ()),
    ('grid_charge', ('zwangslad', 'force_charg', 'forced_charg', 'grid_charg', 'netzlad', 'charg', 'laden', 'lade',
                     'import'), DISCHARGE),
    ('limits', ('limit', 'grenz', 'begrenz', 'custom', 'manual', 'manuell', 'remote', 'extern'), ()),
    ('auto', ('auto', 'eigenverbrauch', 'self', 'normal', 'standard', 'maximal', 'max_self', 'default'), ()),
)


def suggest_mode_map(options):
    """The options of a mode selection for the five battery modes, by their words; unknown modes stay out."""
    result = {}
    for mode, words, avoid in MODE_WORDS:
        for option in options:
            low = str(option).lower().replace(' ', '_').replace('-', '_')
            if option in result.values() or any(word in low for word in avoid):
                continue
            if any(word in low for word in words):
                result[mode] = option
                break
    return result
