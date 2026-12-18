"""Characteristic maps of EOS devices for the settings page: read the profiles of batteries, vehicles, inverters
and heat pumps, estimate the curve a known efficiency leads to, save an edited map and remove an override of a
packaged profile.

The browser never talks to EOS. This service reads and writes through the integration's EOS connection, under the
work lock like every other EOS request. Reading never changes anything. Saving changes only the device it was
asked for: a profile that another device uses, or that EOS ships, is copied under a new name that only this device
gets; saving under the name of a profile that other devices use needs the explicit confirmation of the person.
An efficiency curve that was edited applies exactly as drawn: the known efficiency of the device for that direction is
removed (``removed`` in the answer), because EOS would scale the measured points by it, or replace them with a constant.
EOS decides per direction, so the other direction and the document (``scale_efficiency_curves`` included) stay as they are. Like the storage limits, a map can be saved in the read mode too; ``WRITE_NEEDS_CONTROL`` makes
saving depend on the integration controlling devices, in which case the page lets people try changes but does not store
them.
"""
import asyncio
from functools import partial
from http.client import HTTPException
import json
import logging
from urllib.error import HTTPError

from ..energy.adapters.eos_profiles import ProfileAccess, eos_message
from ..energy.eos.profile_estimate import SINGLE_VALUES, edited_efficiencies, estimate, keeps_value, valid_value
from ..energy.eos.profile_maps import (
    DEFAULT_PROFILES, DEVICE_ID, DEVICE_TYPES, NAME, OVERRIDES, Rejected, default_profile, device_rows, heat_pump_problems, profile_entries,
    profile_users, revision, save_target, schema_problems, vehicle_standard)
from ..energy.sdk.issues import failure_details
from ..energy.sdk.values import number

_LOGGER = logging.getLogger(__name__)
# Whether saving a map needs the integration to control devices. It does not: EOS configuration, such as the
# storage limits, may be saved in the read mode as well, and Energiezentrale users often run in it.
WRITE_NEEDS_CONTROL = False
OPERATIONS = ('overview', 'document', 'estimate', 'save', 'delete')
# Operations that change something in EOS.
WRITING = ('save', 'delete')
# A document of a profile is far smaller; this only stops absurd requests.
MAX_DOCUMENT_BYTES = 400_000
PROFILE_DEVICE_TYPES = ('battery', 'electric_vehicle', 'inverter')


def _text(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _known_values(device_type, values, nullable):
    """``values`` is a mapping of known efficiencies of this device type with valid fractions (None only if ``nullable``)."""
    if not isinstance(values, dict) or set(values) - set(SINGLE_VALUES.get(device_type, ())):
        return False
    return all((value is None and nullable) or valid_value(key, value) for key, value in values.items())


def validated(values):
    """The request of the panel in a fixed shape; anything else is a malformed request (ValueError)."""
    if not isinstance(values, dict) or values.get('op') not in OPERATIONS:
        raise ValueError('Invalid profile request')
    operation = values['op']
    allowed = {'op'} | {'overview': set(), 'document': {'device_type', 'device_id', 'profile'},
                        'estimate': {'device_type', 'device_id', 'document', 'values', 'cleared'},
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
    clear = values.get('clear', [])
    if not isinstance(clear, list) or set(clear) - set(OVERRIDES.get(device_type, ())):
        raise ValueError('Invalid profile request')
    if operation == 'estimate':
        document, known, cleared = values.get('document'), values.get('values'), values.get('cleared', [])
        if (device_type not in PROFILE_DEVICE_TYPES or not isinstance(document, dict) or not _known_values(device_type, known, True)
                or not isinstance(cleared, list) or set(cleared) - set(OVERRIDES[device_type])
                or len(json.dumps(document, allow_nan=False)) > MAX_DOCUMENT_BYTES):
            raise ValueError('Invalid profile request')
        return {'op': operation, 'device_type': device_type, 'device_id': identity, 'document': document, 'values': known, 'cleared': list(cleared)}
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
                'preset': row['preset'], 'revision': revision(profile if profile is not None else row['preset']), 'reference': None}
    kind = DEVICE_TYPES[row['type']][1]
    entries = profile_entries(access.entries(kind))
    name = values.get('profile') or row['profile']
    entry = entries.get(name)
    if entry is None:
        raise Rejected('profile_unknown')
    document = access.document(kind, name)
    users = profile_users(device_rows(devices))[kind].get(name, [])
    # The packaged profile of the same name, else the packaged default of the kind. A user profile that
    # replaces a packaged one of its name hides the original: EOS has no endpoint for it.
    reference_name = next((candidate for candidate in (row['profile'], default_profile(row['type'], entries))
                           if entries.get(candidate, {}).get('source') == 'package'), None)
    reference = None
    if reference_name is not None:
        reference = {'name': reference_name, 'document': document if reference_name == name else access.document(kind, reference_name)}
    return {'status': 'available', 'device': row, 'profile': name, 'entry': {**entry, 'users': users},
            'document': document, 'revision': revision(document), 'reference': reference}


def read_estimate(access, values):
    """The curves the known efficiencies of a device lead to, with the document the person is editing."""
    _, row = _device(access, values['device_type'], values['device_id'])
    return {'status': 'available', 'estimates': estimate(row['type'], row, values['document'], values['values'], values['cleared'])}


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
        """The answer of ``overview``, ``document``, ``estimate``, ``save`` and ``delete``; a refusal is ``status: rejected``
        with a fixed reason (and, for a refusal by EOS, its message in ``detail``)."""
        request = validated(values)
        coordinator = self.coordinator
        if coordinator.closing:
            raise ValueError('Integration is stopping')
        operation = request['op']
        if operation in WRITING and not self.writable:
            return {'status': 'rejected', 'reason': 'read_mode'}
        work = {'overview': read_overview, 'document': partial(read_document, values=request), 'estimate': partial(read_estimate, values=request),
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
