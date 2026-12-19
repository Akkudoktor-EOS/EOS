"""Characteristic maps of EOS devices for the panel editor: who uses which profile, which constant values
replace a curve, whether a document fits the EOS schema and where an edited profile is saved.

Pure functions without network access. The EOS profile store holds battery and inverter profiles
(``/v1/profile/{kind}``); heat pumps carry their COP map in the device configuration. A battery profile is
also used by electric vehicles. A device only names its profile; several devices may share one, so a profile
is edited in place only when it belongs to nobody else.
"""
from hashlib import sha256
import json
import re

from ..sdk.values import number

# Device types of the editor: (EOS collection of devices.*, profile kind of the store or None, key naming the profile).
DEVICE_TYPES = {
    'battery': ('batteries', 'battery', 'battery_profile'),
    'electric_vehicle': ('electric_vehicles', 'battery', 'battery_profile'),
    'inverter': ('inverters', 'inverter', 'inverter_profile'),
    'heat_pump': ('heat_sources', None, None),
}
PROFILE_KINDS = ('battery', 'inverter')
# Constant values (profile_adjustment) that replace a curve of the profile as long as they are set.
OVERRIDES = {
    'battery': ('charge_efficiency', 'discharge_efficiency'),
    'electric_vehicle': ('charge_efficiency', 'discharge_efficiency'),
    'inverter': ('ac_to_dc_efficiency', 'dc_to_ac_efficiency', 'dc_to_ac_efficiency_curve'),
}
# Values EOS computed for a device (effective_*), by device type: the maps are drawn next to them.
EFFECTIVE = {
    'battery': ('nominal_capacity_wh', 'max_charge_power_w', 'max_discharge_power_w', 'charging_efficiency', 'discharging_efficiency'),
    'inverter': ('nominal_power_w', 'max_power_w', 'max_ac_charge_power_w', 'dc_to_ac_efficiency', 'ac_to_dc_efficiency'),
}
EFFECTIVE['electric_vehicle'] = EFFECTIVE['battery']
# Installation limits of an inverter (profile_adjustment) that the efficiency fit of EOS depends on; see profile_estimate.
ADJUSTMENTS = {'inverter': ('nominal_power_w', 'max_power_w', 'max_ac_charge_power_w')}

# The packaged profile every device falls back to, by kind. A vehicle gets its own packaged profile from the EOS
# version that ships it (the AC charging chain including the on-board charger); an older EOS uses the battery one.
DEFAULT_PROFILES = {'battery': 'generic-lfp', 'inverter': 'generic-hybrid'}
VEHICLE_PROFILE = 'generic-ev'

NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z')
DEVICE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
# "schema" is the path of the JSON schema below /v1/profile/{kind}/.
RESERVED_NAMES = frozenset({'schema'})
HEAT_PUMP_TYPES = ('air_to_water', 'air_to_air', 'brine_to_water', 'water_to_water', 'brine_to_air', 'water_to_air')


class Rejected(Exception):
    """A request the editor refuses for a fixed reason; the panel shows a text for it, never the values."""

    def __init__(self, reason, **details):
        super().__init__(reason)
        self.reason, self.details = reason, details


def revision(document):
    """A short fingerprint of a document, to notice that someone else changed it meanwhile."""
    return sha256(json.dumps(document, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:16]


def device_rows(devices):
    """The devices of EOS (``GET /v1/config/devices``) that have a characteristic map, in a fixed order.

    Each row names the profile and the constant values that replace a curve; "effective" holds what EOS
    resolved for the device (profile and adjustment together).
    """
    rows = []
    for kind, (collection, _, profile_key) in DEVICE_TYPES.items():
        group = devices.get(collection) if isinstance(devices, dict) else None
        for identity, device in (group.items() if isinstance(group, dict) else ()):
            if not isinstance(device, dict) or not isinstance(identity, str) or not DEVICE_ID.fullmatch(identity):
                continue
            if kind == 'heat_pump':
                row = _heat_pump_row(identity, device)
            else:
                profile = device.get(profile_key)
                if not isinstance(profile, str):
                    continue
                adjustment = device.get('profile_adjustment') if isinstance(device.get('profile_adjustment'), dict) else {}
                row = {'type': kind, 'id': identity, 'profile': profile,
                       'overrides': {key: adjustment[key] for key in OVERRIDES[kind] if adjustment.get(key) is not None},
                       'effective': {key: number(device.get('effective_' + key)) for key in EFFECTIVE[kind]}}
                if kind == 'inverter':
                    row['battery_id'] = device.get('battery_id') if isinstance(device.get('battery_id'), str) else None
                    row['adjustment'] = {key: number(adjustment.get(key)) for key in ADJUSTMENTS[kind]}
            if row is not None:
                rows.append(row)
    return rows


def _heat_pump_row(identity, device):
    configuration = device.get('heat_pump')
    if device.get('kind') != 'heat_pump' or not isinstance(configuration, dict):
        return None
    profile = configuration.get('custom_profile')
    preset = configuration.get('preset')
    return {'type': 'heat_pump', 'id': identity, 'source': 'custom' if isinstance(profile, dict) else 'preset',
            'preset': preset if isinstance(preset, str) else None,
            'profile_id': profile.get('profile_id') if isinstance(profile, dict) and isinstance(profile.get('profile_id'), str) else None,
            'heat_pump_type': profile.get('heat_pump_type') if isinstance(profile, dict) and isinstance(profile.get('heat_pump_type'), str) else None,
            # With paired operating points EOS ignores the COP points of the profile.
            'operating_points': bool(isinstance(profile, dict) and profile.get('operating_points')),
            'enabled': device.get('enabled') is True}


def operating_point_view(profile):
    """The paired operating points of a heat pump profile as series for a chart, or None without a valid point.

    A series holds the points of one pair of outdoor and delivery temperature, sorted by heat output; the series are
    sorted by outdoor, then delivery temperature. ``cop`` is the heat output divided by the electric power. A point that
    is not finite, takes no electric power or gives negative heat is left out and counted in ``skipped``.

    Args:
        profile: The custom heat pump profile of the device configuration (or None).

    Returns:
        ``{'series': [{'outdoor_c', 'delivery_c', 'points': [{'heat_w', 'electric_w', 'cop'}]}], 'delivery_varies',
        'count', 'skipped', 'heat_max_w', 'cop_min', 'cop_max'}``, or None if no point is usable.
    """
    points = profile.get('operating_points') if isinstance(profile, dict) else None
    grouped, skipped = {}, 0
    for point in points if isinstance(points, list) else ():
        values = [number(point.get(key)) if isinstance(point, dict) else None
                  for key in ('outdoor_temperature_c', 'delivery_temperature_c', 'thermal_power_w', 'electric_power_w')]
        if any(value is None for value in values) or values[3] <= 0 or values[2] < 0:
            skipped += 1
            continue
        outdoor, delivery, heat, electric = values
        grouped.setdefault((outdoor, delivery), []).append({'heat_w': heat, 'electric_w': electric, 'cop': heat / electric})
    if not grouped:
        return None
    series = [{'outdoor_c': outdoor, 'delivery_c': delivery, 'points': sorted(items, key=lambda item: (item['heat_w'], item['electric_w']))}
              for (outdoor, delivery), items in sorted(grouped.items())]
    every = [item for entry in series for item in entry['points']]
    return {'series': series, 'delivery_varies': len({entry['delivery_c'] for entry in series}) > 1, 'count': len(every), 'skipped': skipped,
            'heat_max_w': max(item['heat_w'] for item in every), 'cop_min': min(item['cop'] for item in every),
            'cop_max': max(item['cop'] for item in every)}


def profile_users(rows):
    """Devices by profile kind and name: ``{kind: {name: [{'type': ..., 'id': ...}, ...]}}``."""
    users = {kind: {} for kind in PROFILE_KINDS}
    for row in rows:
        kind = DEVICE_TYPES[row['type']][1]
        if kind is not None:
            users[kind].setdefault(row['profile'], []).append({'type': row['type'], 'id': row['id']})
    return users


def profile_peers(rows, row):
    """The devices that use the same profile as ``row``, ``row`` itself included: they share its curves."""
    kind = DEVICE_TYPES[row['type']][1]
    return [other for other in rows if DEVICE_TYPES[other['type']][1] == kind and other.get('profile') == row.get('profile')]


def profile_entries(entries):
    """The profile list of EOS as ``{name: {'source': ..., 'packaged': ...}}``; malformed rows are skipped."""
    result = {}
    for entry in entries if isinstance(entries, list) else ():
        if (isinstance(entry, dict) and isinstance(entry.get('name'), str) and entry.get('source') in ('user', 'package')
                and isinstance(entry.get('packaged'), bool)):
            result[entry['name']] = {'source': entry['source'], 'packaged': entry['packaged']}
    return result


def vehicle_standard(entries):
    """The packaged standard profile for electric vehicles of this EOS, or None for an EOS that has none."""
    entry = entries.get(VEHICLE_PROFILE)
    return VEHICLE_PROFILE if entry is not None and entry['source'] == 'package' else None


def default_profile(device_type, entries):
    """The packaged profile EOS gives a device of this type when nothing else is chosen.

    A vehicle uses ``generic-ev`` where EOS ships it and the house battery profile otherwise, which is what an
    EOS without it really applies to a vehicle.
    """
    kind = DEVICE_TYPES[device_type][1]
    if device_type == 'electric_vehicle':
        return vehicle_standard(entries) or DEFAULT_PROFILES['battery']
    return DEFAULT_PROFILES[kind]


def save_target(device, current, entries, users, name, overwrite):
    """Where the edited profile of one device goes: ``(name, create)``.

    The device's own user profile is updated in place. A packaged profile, a user profile that overrides a
    packaged one, and a profile another device uses are copied under a new name that only this device gets,
    so no other device changes without being asked. The one way to change such a profile in place is to
    save it under its own name with ``overwrite``: that changes it for every device that uses the name, so the
    person has to confirm it. A packaged profile itself is never replaced. ``device`` is
    ``{'type': ..., 'id': ...}``.

    Raises:
        Rejected: The name is missing, invalid, taken by a packaged profile or by another device's profile,
            or exists and may not be overwritten; ``shared_unconfirmed`` if the profile of the device would
            change for others without the confirmation.
    """
    entry = entries.get(current)
    others = [user for user in users.get(current, []) if user != device]
    user_file = entry is not None and entry['source'] == 'user'
    own = user_file and not entry['packaged'] and not others
    if own and name in (None, '', current):
        return current, False
    if user_file and name == current:
        if not overwrite:
            raise Rejected('shared_unconfirmed')
        return current, False
    if not name:
        raise Rejected('name_missing')
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in RESERVED_NAMES:
        raise Rejected('name_invalid')
    existing = entries.get(name)
    if existing is not None:
        if existing['packaged']:
            raise Rejected('name_packaged')
        if any(user != device for user in users.get(name, [])):
            raise Rejected('name_in_use')
        if not overwrite:
            raise Rejected('name_exists')
    return name, True


# --- JSON schema (the subset pydantic writes for the profile documents) -------------------------------------------

def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and number(value) is not None


def schema_problems(schema, document, limit=20):
    """Violations of ``document`` against the JSON schema of a profile kind: ``[{'path': ..., 'code': ...}]``.

    Paths consist of property names of the schema and list indices, never of submitted keys or values.
    Checked: type, required and unknown properties, enum, list length, numeric bounds. Rules that only EOS
    knows (strictly increasing axes, shapes of grids) are left to EOS; it rejects them when the document is saved.
    """
    definitions = schema.get('$defs', {}) if isinstance(schema, dict) else {}

    def resolve(node):
        for _ in range(8):
            if not (isinstance(node, dict) and isinstance(node.get('$ref'), str)):
                break
            node = definitions.get(node['$ref'].rsplit('/', 1)[-1], {})
        return node if isinstance(node, dict) else {}

    def violations(node, value, path):
        node = resolve(node)
        options = node.get('anyOf')
        if isinstance(options, list):
            if value is None and any(isinstance(option, dict) and option.get('type') == 'null' for option in options):
                return []
            trials = [violations(option, value, path) for option in options
                      if isinstance(option, dict) and option.get('type') != 'null']
            return [] if not trials or any(not trial for trial in trials) else trials[0]
        kind = node.get('type')
        found = []
        if kind == 'object' or 'properties' in node:
            if not isinstance(value, dict):
                return [(path, 'type')]
            properties = node.get('properties', {})
            found += [(path + [key], 'required') for key in node.get('required', []) if key not in value]
            if node.get('additionalProperties') is False and any(key not in properties for key in value):
                found.append((path, 'unknown_field'))
            for key, item in value.items():
                if key in properties:
                    found += violations(properties[key], item, path + [key])
        elif kind == 'array':
            if not isinstance(value, list):
                return [(path, 'type')]
            if not node.get('minItems', 0) <= len(value) <= node.get('maxItems', len(value)):
                found.append((path, 'length'))
            for index, item in enumerate(value):
                found += violations(node.get('items', {}), item, path + [index])
        elif kind in ('number', 'integer'):
            if not _is_number(value) or (kind == 'integer' and float(value) != int(value)):
                return [(path, 'type')]
            bounds = (('minimum', value < node.get('minimum', value)), ('maximum', value > node.get('maximum', value)),
                      ('exclusiveMinimum', value <= node.get('exclusiveMinimum', value - 1)),
                      ('exclusiveMaximum', value >= node.get('exclusiveMaximum', value + 1)))
            found += [(path, 'range') for _, failed in bounds if failed]
        elif kind == 'string':
            if not isinstance(value, str):
                return [(path, 'type')]
            if len(value) < node.get('minLength', 0):
                found.append((path, 'length'))
        elif kind == 'boolean' and not isinstance(value, bool):
            return [(path, 'type')]
        elif kind == 'null' and value is not None:
            return [(path, 'type')]
        if 'enum' in node and value not in node['enum']:
            found.append((path, 'enum'))
        return found

    return [{'path': _dotted(path), 'code': code} for path, code in violations(schema, document, [])[:limit]]


def _dotted(path):
    text = ''
    for part in path:
        text += f'[{part}]' if isinstance(part, int) else ('.' if text else '') + str(part)
    return text


def heat_pump_problems(profile, limit=20):
    """Violations of a custom heat pump profile that EOS would refuse: ``[{'path': ..., 'code': ...}]``.

    The profile is part of the device configuration, so EOS validates it when it is written; this finds the
    obvious mistakes first (structure, positive COP, finite numbers, one point per coordinate pair).
    """
    problems = []

    def add(path, code):
        if len(problems) < limit:
            problems.append({'path': path, 'code': code})

    if not isinstance(profile, dict):
        return [{'path': '', 'code': 'type'}]
    if not isinstance(profile.get('profile_id'), str) or not profile['profile_id'].strip():
        add('profile_id', 'length')
    if profile.get('heat_pump_type') not in HEAT_PUMP_TYPES:
        add('heat_pump_type', 'enum')
    provenance = profile.get('provenance')
    if not isinstance(provenance, dict) or not isinstance(provenance.get('source'), str) or not provenance['source'].strip():
        add('provenance.source', 'length')
    for key, minimum in (('cop_points', 0), ('thermal_max_points', 1)):
        points = profile.get(key, [])
        if not isinstance(points, list) or len(points) < minimum or len(points) > 2048:
            add(key, 'length')
            continue
        seen = set()
        for index, point in enumerate(points):
            value = 'cop' if key == 'cop_points' else 'thermal_power_w'
            fields = ('outdoor_temperature_c', 'delivery_temperature_c', value)
            if not isinstance(point, dict) or any(not _is_number(point.get(field)) for field in fields):
                add(f'{key}[{index}]', 'type')
                continue
            if point[value] <= 0 if key == 'cop_points' else point[value] < 0:
                add(f'{key}[{index}].{value}', 'range')
            coordinates = (point['outdoor_temperature_c'], point['delivery_temperature_c'])
            if coordinates in seen:
                add(f'{key}[{index}]', 'duplicate')
            seen.add(coordinates)
    if not profile.get('cop_points') and not profile.get('operating_points'):
        add('cop_points', 'length')
    return problems
