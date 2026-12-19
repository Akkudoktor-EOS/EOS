"""Characteristic maps of EOS devices for the settings page: read the profiles of batteries, vehicles, inverters
and heat pumps, fit the physical loss model to an efficiency curve, check the limit maps and the COP against physics, save
an edited map and remove an override of a packaged profile.

The browser never talks to EOS. This service reads and writes through the integration's EOS connection, under the
work lock like every other EOS request. Reading never changes anything. Saving changes only the device it was
asked for: a profile that another device uses, or that EOS ships, is copied under a new name that only this device
gets; saving under the name of a profile that other devices use needs the explicit confirmation of the person.
An efficiency curve that was edited applies exactly as drawn: the known efficiency of the device for that direction is
removed (``removed`` in the answer), because EOS would scale the measured points by it, or replace them with a constant.
EOS decides per direction, so the other direction and the document (``scale_efficiency_curves`` included) stay as they are.
Like the storage limits, a map can be saved in the read mode too; ``WRITE_NEEDS_CONTROL`` makes saving depend on the
integration controlling devices, in which case the page lets people try changes but does not store them.

The efficiency curves are one physical model per direction (``energy/eos/profile_loss``): the ``curve`` operation fits it to
what EOS uses for the device, to the five handles a person moved or to the three values a person typed, and answers with the
curve, the handles and the facts; the page only draws and sends. ``check`` finds what contradicts physics in the limit maps
and the COP of a heat pump; it changes nothing by itself.
"""
import asyncio
from functools import partial
from http.client import HTTPException
import json
import logging
from urllib.error import HTTPError

from ..energy.adapters.eos_profiles import ProfileAccess, eos_message
from ..energy.eos.profile_checks import check_cop, fix_limit_maps, limit_map_issues
from ..energy.eos.profile_estimate import SINGLE_VALUES, edited_efficiencies, keeps_value, valid_value
from ..energy.eos.profile_maps import (
    DEFAULT_PROFILES, DEVICE_ID, DEVICE_TYPES, NAME, OVERRIDES, Rejected, default_profile, device_rows, heat_pump_problems, operating_point_view,
    profile_entries, profile_peers, profile_users, revision, save_target, schema_problems, vehicle_standard)
from ..energy.eos.profile_view import curve_view, curve_views, standard_curves
from ..energy.sdk.issues import failure_details
from ..energy.sdk.values import number

_LOGGER = logging.getLogger(__name__)
# Whether saving a map needs the integration to control devices. It does not: EOS configuration, such as the
# storage limits, may be saved in the read mode as well, and Energiezentrale users often run in it.
WRITE_NEEDS_CONTROL = False
OPERATIONS = ('overview', 'document', 'curve', 'check', 'save', 'delete')
# Operations that change something in EOS.
WRITING = ('save', 'delete')
# A document of a profile is far smaller; this only stops absurd requests.
MAX_DOCUMENT_BYTES = 400_000
# The handles of a curve are five; a request may carry a few more, never a table.
MAX_POINTS = 64
# The three values of a loss model (watt, percent, watt) stay far below this; it only stops absurd requests.
MAX_LOSS_VALUE = 1e9
SHOWN_KEYS = frozenset({'idle', 'proportional', 'full'})
PROFILE_DEVICE_TYPES = ('battery', 'electric_vehicle', 'inverter')


def _text(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _known_values(device_type, values, nullable):
    """``values`` is a mapping of known efficiencies of this device type with valid fractions (None only if ``nullable``).

    They are entered by a person, so a direction without any loss (100 %) is not accepted.
    """
    if not isinstance(values, dict) or set(values) - set(SINGLE_VALUES.get(device_type, ())):
        return False
    return all((value is None and nullable) or valid_value(key, value, entered=True) for key, value in values.items())


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and number(value) is not None


def _points(points):
    """The handles: a short list of ``[load, efficiency]`` pairs of finite numbers."""
    return (isinstance(points, list) and len(points) <= MAX_POINTS
            and all(isinstance(item, list) and len(item) == 2 and all(_finite(entry) for entry in item) for item in points))


def _shown(shown):
    """The three values of the loss model a person typed: finite and never negative."""
    return isinstance(shown, dict) and set(shown) == SHOWN_KEYS and all(_finite(item) and 0 <= item <= MAX_LOSS_VALUE for item in shown.values())


def _grid(grid):
    """A COP table: outdoor temperatures down, delivery temperatures across, a COP or null in each cell."""
    if not isinstance(grid, dict) or set(grid) != {'rows', 'cols', 'values'}:
        return False
    rows, cols, cells = grid['rows'], grid['cols'], grid['values']
    return (isinstance(rows, list) and isinstance(cols, list) and isinstance(cells, list) and 0 < len(rows) <= MAX_POINTS
            and 0 < len(cols) <= MAX_POINTS and all(_finite(item) for item in rows + cols) and len(cells) == len(rows)
            and all(isinstance(line, list) and len(line) == len(cols) and all(item is None or _finite(item) for item in line) for line in cells))


def validated(values):
    """The request of the panel in a fixed shape; anything else is a malformed request (ValueError)."""
    if not isinstance(values, dict) or values.get('op') not in OPERATIONS:
        raise ValueError('Invalid profile request')
    operation = values['op']
    allowed = {'op'} | {'overview': set(), 'document': {'device_type', 'device_id', 'profile'},
                        'curve': {'device_type', 'device_id', 'key', 'document', 'value', 'cleared', 'points', 'shown'},
                        'check': {'device_type', 'device_id', 'document', 'grid'},
                        'save': {'device_type', 'device_id', 'document', 'preset', 'profile', 'base', 'name', 'overwrite', 'clear', 'set'},
                        'delete': {'device_type', 'device_id', 'profile', 'confirm', 'clear'}}[operation]
    if set(values) - allowed:
        raise ValueError('Invalid profile request')
    if operation == 'overview':
        return {'op': operation}
    device_type, identity = values.get('device_type'), values.get('device_id')
    if device_type not in DEVICE_TYPES or not _text(identity, DEVICE_ID):
        raise ValueError('Invalid profile request')
    if operation == 'document':
        profile = values.get('profile')
        if not (profile is None or (_text(profile, NAME) and device_type != 'heat_pump')):
            raise ValueError('Invalid profile request')
        return {'op': operation, 'device_type': device_type, 'device_id': identity, 'profile': profile}
    if operation == 'check':
        document, grid = values.get('document'), values.get('grid')
        if device_type == 'heat_pump':
            valid = document is None and _grid(grid)
        else:
            valid = device_type in PROFILE_DEVICE_TYPES and grid is None and isinstance(document, dict)
        if not valid or (document is not None and len(json.dumps(document, allow_nan=False)) > MAX_DOCUMENT_BYTES):
            raise ValueError('Invalid profile request')
        return {'op': operation, 'device_type': device_type, 'device_id': identity, 'document': document, 'grid': grid}
    clear = values.get('clear', [])
    if not isinstance(clear, list) or set(clear) - set(OVERRIDES.get(device_type, ())):
        raise ValueError('Invalid profile request')
    if operation == 'curve':
        key, document, value = values.get('key'), values.get('document'), values.get('value')
        cleared, points, shown = values.get('cleared', []), values.get('points'), values.get('shown')
        if (device_type not in PROFILE_DEVICE_TYPES or key not in SINGLE_VALUES[device_type] or not isinstance(document, dict)
                or not (value is None or valid_value(key, value)) or not isinstance(cleared, list) or set(cleared) - set(OVERRIDES[device_type])
                or (points is not None and shown is not None) or not (points is None or _points(points)) or not (shown is None or _shown(shown))
                or len(json.dumps(document, allow_nan=False)) > MAX_DOCUMENT_BYTES):
            raise ValueError('Invalid profile request')
        return {'op': operation, 'device_type': device_type, 'device_id': identity, 'key': key, 'document': document, 'value': value,
                'cleared': list(cleared), 'points': [tuple(item) for item in points] if points is not None else None, 'shown': shown}
    if operation == 'delete':
        if device_type not in PROFILE_DEVICE_TYPES or not _text(values.get('profile'), NAME) or values.get('confirm') is not True:
            raise ValueError('Invalid profile request')
        return {'op': operation, 'device_type': device_type, 'device_id': identity, 'profile': values['profile'], 'clear': list(clear)}
    document, preset, profile = values.get('document'), values.get('preset'), values.get('profile')
    base = values.get('base') if isinstance(values.get('base'), dict) else {}
    known = values.get('set', {})
    name = values.get('name')
    if (set(base) - {'profile', 'revision'} or any(base.get(key) is not None and not isinstance(base.get(key), str) for key in base)
            or not (name is None or isinstance(name, str)) or type(values.get('overwrite', False)) is not bool
            or not _known_values(device_type, known, False) or set(known) & set(clear)
            or not (document is None or isinstance(document, dict)) or not (preset is None or _text(preset, NAME))
            or not (profile is None or _text(profile, NAME))):
        raise ValueError('Invalid profile request')
    if document is not None and len(json.dumps(document, allow_nan=False)) > MAX_DOCUMENT_BYTES:
        raise ValueError('Invalid profile request')
    if device_type == 'heat_pump':
        if (document is None) == (preset is None) or profile is not None or clear or known:
            raise ValueError('Invalid profile request')
    elif (document is None) == (profile is None) or preset is not None:
        raise ValueError('Invalid profile request')
    return {'op': operation, 'device_type': device_type, 'device_id': identity, 'document': document, 'preset': preset,
            'profile': profile, 'base': {'profile': base.get('profile'), 'revision': base.get('revision')}, 'name': name or None,
            'overwrite': values.get('overwrite', False), 'clear': list(clear), 'set': dict(known)}


# --- the work in the executor (blocking requests) --------------------------------------------------------------------

def read_overview(access):
    """The devices with a map, the profiles of the store with their users and the heat pump presets."""
    kinds = access.kinds()
    devices = access.devices()
    rows = device_rows(devices)
    users = profile_users(rows)
    profiles, standard = {}, None
    for kind in kinds or ():
        if kind in DEFAULT_PROFILES:
            entries = profile_entries(access.entries(kind))
            profiles[kind] = [{'name': name, **entry, 'users': users[kind].get(name, [])} for name, entry in sorted(entries.items())]
            if kind == 'battery':
                standard = vehicle_standard(entries)
    presets = ()
    if any(row['type'] == 'heat_pump' for row in rows):
        try:
            presets = access.heat_pump_presets()
        except (OSError, ValueError, HTTPException) as error:
            _LOGGER.debug('EOS heat pump presets unavailable: %s', type(error).__name__)
    status = 'available' if kinds is not None else 'unsupported'
    return {'status': status, 'devices': rows, 'profiles': profiles, 'vehicle_standard': standard, 'heat_pump_presets': list(presets)}


def _device(access, device_type, identity):
    devices = access.devices()
    row = next((row for row in device_rows(devices) if row['type'] == device_type and row['id'] == identity), None)
    if row is None:
        raise Rejected('device_missing')
    return devices, row


def read_document(access, values):
    """The profile a device uses (or, with ``profile``, another one of the store to look at) with its origin, and
    the packaged profile to compare it with."""
    devices, row = _device(access, values['device_type'], values['device_id'])
    if row['type'] == 'heat_pump':
        configuration = devices['heat_sources'][row['id']]['heat_pump']
        profile = configuration.get('custom_profile') if isinstance(configuration.get('custom_profile'), dict) else None
        return {'status': 'available', 'device': row, 'profile': None, 'entry': None, 'document': profile,
                'preset': row['preset'], 'revision': revision(profile if profile is not None else row['preset']), 'reference': None,
                'operating_view': operating_point_view(profile)}
    kind = DEVICE_TYPES[row['type']][1]
    entries = profile_entries(access.entries(kind))
    name = values.get('profile') or row['profile']
    entry = entries.get(name)
    if entry is None:
        raise Rejected('profile_unknown')
    document = access.document(kind, name)
    rows = device_rows(devices)
    users = profile_users(rows)[kind].get(name, [])
    peers = profile_peers(rows, row)
    # The packaged profile of the same name, else the packaged default of the kind. A user profile that
    # replaces a packaged one of its name hides the original: EOS has no endpoint for it.
    reference_name = next((candidate for candidate in (row['profile'], default_profile(row['type'], entries))
                           if entries.get(candidate, {}).get('source') == 'package'), None)
    reference = None
    if reference_name is not None:
        template = document if reference_name == name else access.document(kind, reference_name)
        # The curves the device would use with the standard assigned, and the standard itself as the model draws it.
        reference = {'name': reference_name, 'document': template, 'curves': curve_views(row['type'], template, row, peers=peers),
                     'standard': standard_curves(row['type'], template, row, peers=peers)}
    return {'status': 'available', 'device': row, 'profile': name, 'entry': {**entry, 'users': users},
            'document': document, 'revision': revision(document), 'reference': reference, 'curves': curve_views(row['type'], document, row, peers=peers)}


def read_curve(access, values):
    """One direction of a device as the editor shows it, for the draft document the person is editing (``op == 'curve'``).

    The fit is arithmetic on what the page sent, but the axis of a battery curve ends at the highest C-rate of the devices that
    use the profile, so the devices are read from EOS (under the work lock, like any other EOS request); nothing is written.
    """
    devices, row = _device(access, values['device_type'], values['device_id'])
    peers = profile_peers(device_rows(devices), row)
    view = curve_view(row['type'], values['key'], values['document'], row, values['value'], values['cleared'], values['points'], values['shown'], peers)
    return {'status': 'available', **view}


def run_check(values):
    """What contradicts physics in the limit maps of a document, or in a COP table; pure, nothing is written (``op == 'check'``).

    For a document the answer holds ``issues`` and, where there are any, ``fixed``: the document with the limit maps made
    consistent, to apply on one click. For a COP table it holds ``issues``, ``clamped`` (the table limited to the Carnot COP)
    and ``clamped_cells``.
    """
    grid = values['grid']
    if grid is not None:
        return {'status': 'available', **check_cop(grid['rows'], grid['cols'], grid['values'])}
    issues = limit_map_issues(values['document'])
    return {'status': 'available', 'issues': issues, 'fixed': fix_limit_maps(values['document']) if issues else None}


def save(access, values):
    """Store an edited map for one device; the work of ``async_request`` for ``op == 'save'``."""
    with access.lock():
        devices, row = _device(access, values['device_type'], values['device_id'])
        if row['type'] == 'heat_pump':
            return _save_heat_pump(access, devices, row, values)
        return _save_profile(access, devices, row, values)


def _refusal(error):
    """What EOS answered to a request it refused, as the refusal the panel shows (with the message of EOS)."""
    message = eos_message(error)
    return Rejected('eos_rejected', **({'detail': message} if message else {}))


def _holds(stored, value):
    stored = number(stored)
    return stored is not None and abs(stored - value) < 1e-9


def _adjust_device(access, device_type, identity, profile_key, target, current, clear, known):
    """Point the device at ``target``, remove the constant values in ``clear`` and set those in ``known``.

    Returns:
        None if EOS confirmed the result; else what to tell the person: the profile is stored, the device does not use
        it (yet), with the message of EOS where it gave one.
    """
    try:
        if target != current:
            access.set_device_value(device_type, identity, profile_key, target)
        for field in clear:
            access.set_device_value(device_type, identity, 'profile_adjustment/' + field, None)
        for field, value in known.items():
            access.set_device_value(device_type, identity, 'profile_adjustment/' + field, value)
        confirmed = next((item for item in device_rows(access.devices()) if item['type'] == device_type and item['id'] == identity), None)
        if (confirmed is None or confirmed['profile'] != target or any(field in confirmed['overrides'] for field in clear)
                or not all(_holds(confirmed['overrides'].get(field), value) for field, value in known.items())):
            raise ValueError('EOS did not confirm the device')
    except HTTPError as error:
        message = eos_message(error)
        return {'detail': message} if message else {}
    except (OSError, ValueError, HTTPException):
        return {}
    return None


def _save_profile(access, devices, row, values):
    device_type, identity = row['type'], row['id']
    kind, profile_key = DEVICE_TYPES[device_type][1:]
    if values['base']['profile'] != row['profile']:
        raise Rejected('device_changed')
    entries = profile_entries(access.entries(kind))
    users = profile_users(device_rows(devices))[kind]
    document, created = values['document'], False
    clear, known, removed = list(values['clear']), dict(values['set']), []
    if values['profile'] is not None:
        # Back to a profile of the store (the standard, or the profile the person picked): nothing is written to the store.
        target = values['profile']
        if target not in entries:
            raise Rejected('profile_unknown')
    else:
        # A curve that was edited applies exactly as drawn: EOS scales a direction only where the device has a known
        # efficiency for it (or replaces the curve by it where the profile does not scale), so that value goes. The other
        # direction and the document stay as they are.
        for field in edited_efficiencies(device_type, access.document(kind, row['profile']), document):
            if keeps_value(field, known.get(field, row['overrides'].get(field))):
                continue
            known.pop(field, None)
            if field in row['overrides'] and field not in clear:
                clear.append(field)
                removed.append(field)
        problems = schema_problems(access.schema(kind), document)
        if problems:
            raise Rejected('invalid_document', problems=problems)
        target, created = save_target({'type': device_type, 'id': identity}, row['profile'], entries, users, values['name'], values['overwrite'])
        if not created and values['base']['revision'] != revision(access.document(kind, target)):
            raise Rejected('profile_changed')
        try:
            stored = access.save_document(kind, target, document)
        except HTTPError as error:
            if error.code in (400, 422):
                raise _refusal(error) from error
            raise
        if access.document(kind, target) != stored:
            raise ValueError('EOS did not confirm the profile')
    problem = _adjust_device(access, device_type, identity, profile_key, target, row['profile'], clear, known)
    gone = {'removed': removed} if removed else {}
    if problem is not None:
        return {'status': 'partial', 'profile': target, 'created': created, **gone, **problem}
    return _persisted(access, {'profile': target, 'created': created, **gone})


def delete(access, values):
    """Remove the override a user file makes of a packaged profile; the work of ``async_request`` for ``op == 'delete'``.

    The packaged profile of that name applies again, for every device that uses the name: the panel asks the
    person first and sends ``confirm``. Only the profile of the device itself, and only an override of a packaged
    one, can be removed here. ``clear`` removes the constant values of the device in the same step.
    """
    with access.lock():
        devices, row = _device(access, values['device_type'], values['device_id'])
        kind, profile_key = DEVICE_TYPES[row['type']][1:]
        name = values['profile']
        if name != row['profile']:
            raise Rejected('device_changed')
        entry = profile_entries(access.entries(kind)).get(name)
        if entry is None or entry['source'] != 'user' or not entry['packaged']:
            raise Rejected('delete_refused')
        try:
            access.delete_document(kind, name)
        except HTTPError as error:
            if error.code in (400, 404, 409, 422):
                raise _refusal(error) from error
            raise
        after = profile_entries(access.entries(kind)).get(name)
        if after is None or after['source'] != 'package':
            raise ValueError('EOS did not confirm the deletion')
        if not values['clear']:
            return {'status': 'saved', 'profile': name, 'created': False}
        problem = _adjust_device(access, row['type'], row['id'], profile_key, name, name, values['clear'], {})
        if problem is not None:
            return {'status': 'partial', 'profile': name, 'created': False, **problem}
        return _persisted(access, {'profile': name, 'created': False})


def _save_heat_pump(access, devices, row, values):
    identity = row['id']
    if values['base']['revision'] != revision(devices['heat_sources'][identity]['heat_pump'].get('custom_profile')
                                              if row['source'] == 'custom' else row['preset']):
        raise Rejected('profile_changed')
    document, preset = values['document'], values['preset']
    if preset is not None:
        known = access.heat_pump_presets()
        if known and preset not in known:
            raise Rejected('profile_unknown')
    else:
        problems = heat_pump_problems(document)
        if problems:
            raise Rejected('invalid_document', problems=problems)
    configuration = access.heat_pump(identity)
    if not isinstance(configuration, dict):
        raise ValueError('Invalid EOS heat pump')
    try:
        access.set_device_value('heat_pump', identity, 'heat_pump', {**configuration, 'preset': preset, 'custom_profile': document})
    except HTTPError as error:
        if error.code in (400, 422):
            raise _refusal(error) from error
        raise
    stored = access.heat_pump(identity)
    if (not isinstance(stored, dict) or stored.get('preset') != preset
            or (document is None) != (stored.get('custom_profile') is None)
            or (document is not None and _cop(stored['custom_profile']) != _cop(document))):
        raise ValueError('EOS did not confirm the heat pump')
    return _persisted(access, {'profile': None, 'created': False})


def _cop(profile):
    return sorted((point['outdoor_temperature_c'], point['delivery_temperature_c'], point['cop']) for point in profile.get('cop_points', ()))


def _persisted(access, result):
    """The change is active in EOS; keeping it in the configuration file can fail on its own."""
    try:
        access.persist()
    except (OSError, ValueError, HTTPException) as error:
        _LOGGER.warning('EOS profile change is not saved to the configuration file: exception=%s', type(error).__name__)
        return {'status': 'saved_unpersisted', **result}
    return {'status': 'saved', **result}


# --- the service -------------------------------------------------------------------------------------------------------

class ProfileService:
    def __init__(self, coordinator):
        self.coordinator = coordinator

    @property
    def writable(self):
        """Saving is possible; with ``WRITE_NEEDS_CONTROL`` only while the integration controls devices."""
        return not WRITE_NEEDS_CONTROL or bool(getattr(self.coordinator.app, 'armed', False))

    async def async_request(self, values):
        """The answer of ``overview``, ``document``, ``curve``, ``check``, ``save`` and ``delete``; a refusal is
        ``status: rejected`` with a fixed reason (and, for a refusal by EOS, its message in ``detail``)."""
        request = validated(values)
        coordinator = self.coordinator
        if coordinator.closing:
            raise ValueError('Integration is stopping')
        operation = request['op']
        if operation == 'check':
            # Pure arithmetic on what the page sent: no EOS request, so it does not wait for the work lock. A large limit map
            # takes a moment to check, so it runs in the executor and never blocks the event loop.
            return await coordinator.hass.async_add_executor_job(partial(run_check, request))
        if operation in WRITING and not self.writable:
            return {'status': 'rejected', 'reason': 'read_mode'}
        work = {'overview': read_overview, 'document': partial(read_document, values=request), 'curve': partial(read_curve, values=request),
                'save': partial(save, values=request), 'delete': partial(delete, values=request)}[operation]
        async with coordinator.work_lock:
            if coordinator.closing:
                raise ValueError('Integration is stopping')
            access = ProfileAccess(coordinator.app.config.eos)
            try:
                result = await coordinator.hass.async_add_executor_job(partial(work, access))
            except Rejected as refusal:
                return {'status': 'rejected', 'reason': refusal.reason, **refusal.details}
            except (OSError, ValueError, HTTPException) as error:
                coordinator.report_notice('profiles', 'profiles', failure_details(error))
                reason = 'eos_unreachable' if isinstance(error, OSError) and not isinstance(error, HTTPError) else 'eos_error'
                message = eos_message(error) if isinstance(error, HTTPError) and operation in WRITING else None
                return {'status': 'failed' if operation in WRITING else 'unavailable', 'reason': reason, **({'detail': message} if message else {})}
        coordinator.report_success('profiles')
        if operation == 'save':
            _LOGGER.info('EOS map saved: device_type=%s device=%s profile=%s status=%s', request['device_type'], request['device_id'],
                         result.get('profile'), result['status'])
        if operation == 'delete':
            _LOGGER.info('EOS profile override removed: device_type=%s device=%s profile=%s status=%s', request['device_type'],
                         request['device_id'], result.get('profile'), result['status'])
        if operation == 'overview':
            result = {**result, 'writable': self.writable, 'write_block': None if self.writable else 'read_mode'}
        return result
