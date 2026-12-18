"""Characteristic maps of EOS devices for the settings page: read the profiles of batteries, vehicles, inverters
and heat pumps, and save an edited map.

The browser never talks to EOS. This service reads and writes through the integration's EOS connection, under the
work lock like every other EOS request. Reading never changes anything. Saving changes only the device it was
asked for: a profile that another device uses, or that EOS ships, is copied under a new name that only this device
gets. Like the storage limits, a map can be saved in the read mode too; ``WRITE_NEEDS_CONTROL`` makes saving depend
on the integration controlling devices, in which case the page lets people try changes but does not store them.
"""
import asyncio
from functools import partial
from http.client import HTTPException
import json
import logging
from urllib.error import HTTPError

from ..energy.adapters.eos_profiles import ProfileAccess
from ..energy.eos.profile_maps import (
    DEFAULT_PROFILES, DEVICE_ID, DEVICE_TYPES, NAME, OVERRIDES, Rejected, default_profile, device_rows, heat_pump_problems, profile_entries,
    profile_users, revision, save_target, schema_problems, vehicle_standard)
from ..energy.sdk.issues import failure_details

_LOGGER = logging.getLogger(__name__)
# Whether saving a map needs the integration to control devices. It does not: EOS configuration, such as the
# storage limits, may be saved in the read mode as well, and Energiezentrale users often run in it.
WRITE_NEEDS_CONTROL = False
OPERATIONS = ('overview', 'document', 'save')
# A document of a profile is far smaller; this only stops absurd requests.
MAX_DOCUMENT_BYTES = 400_000


def _text(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def validated(values):
    """The request of the panel in a fixed shape; anything else is a malformed request (ValueError)."""
    if not isinstance(values, dict) or values.get('op') not in OPERATIONS:
        raise ValueError('Invalid profile request')
    operation = values['op']
    allowed = {'op'} | {'overview': set(), 'document': {'device_type', 'device_id'},
                        'save': {'device_type', 'device_id', 'document', 'preset', 'profile', 'base', 'name', 'overwrite', 'clear'}}[operation]
    if set(values) - allowed:
        raise ValueError('Invalid profile request')
    if operation == 'overview':
        return {'op': operation}
    device_type, identity = values.get('device_type'), values.get('device_id')
    if device_type not in DEVICE_TYPES or not _text(identity, DEVICE_ID):
        raise ValueError('Invalid profile request')
    if operation == 'document':
        return {'op': operation, 'device_type': device_type, 'device_id': identity}
    document, preset, profile = values.get('document'), values.get('preset'), values.get('profile')
    base = values.get('base') if isinstance(values.get('base'), dict) else {}
    clear = values.get('clear', [])
    name = values.get('name')
    if (set(base) - {'profile', 'revision'} or any(base.get(key) is not None and not isinstance(base.get(key), str) for key in base)
            or not isinstance(clear, list) or set(clear) - set(OVERRIDES.get(device_type, ()))
            or not (name is None or isinstance(name, str)) or type(values.get('overwrite', False)) is not bool
            or not (document is None or isinstance(document, dict)) or not (preset is None or _text(preset, NAME))
            or not (profile is None or _text(profile, NAME))):
        raise ValueError('Invalid profile request')
    if document is not None and len(json.dumps(document, allow_nan=False)) > MAX_DOCUMENT_BYTES:
        raise ValueError('Invalid profile request')
    if device_type == 'heat_pump':
        if (document is None) == (preset is None) or profile is not None or clear:
            raise ValueError('Invalid profile request')
    elif (document is None) == (profile is None) or preset is not None:
        raise ValueError('Invalid profile request')
    return {'op': operation, 'device_type': device_type, 'device_id': identity, 'document': document, 'preset': preset,
            'profile': profile, 'base': {'profile': base.get('profile'), 'revision': base.get('revision')}, 'name': name or None,
            'overwrite': values.get('overwrite', False), 'clear': list(clear)}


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
    """The profile a device uses with its origin, and the packaged profile to compare it with."""
    devices, row = _device(access, values['device_type'], values['device_id'])
    if row['type'] == 'heat_pump':
        configuration = devices['heat_sources'][row['id']]['heat_pump']
        profile = configuration.get('custom_profile') if isinstance(configuration.get('custom_profile'), dict) else None
        return {'status': 'available', 'device': row, 'profile': None, 'entry': None, 'document': profile,
                'preset': row['preset'], 'revision': revision(profile if profile is not None else row['preset']), 'reference': None}
    kind = DEVICE_TYPES[row['type']][1]
    entries = profile_entries(access.entries(kind))
    entry = entries.get(row['profile'])
    if entry is None:
        raise Rejected('profile_unknown')
    document = access.document(kind, row['profile'])
    users = profile_users(device_rows(devices))[kind].get(row['profile'], [])
    # The packaged profile of the same name, else the packaged default of the kind. A user profile that
    # replaces a packaged one of its name hides the original: EOS has no endpoint for it.
    reference_name = next((name for name in (row['profile'], default_profile(row['type'], entries))
                           if entries.get(name, {}).get('source') == 'package'), None)
    reference = None
    if reference_name is not None:
        reference = {'name': reference_name, 'document': document if reference_name == row['profile'] else access.document(kind, reference_name)}
    return {'status': 'available', 'device': row, 'profile': row['profile'], 'entry': {**entry, 'users': users},
            'document': document, 'revision': revision(document), 'reference': reference}


def save(access, values):
    """Store an edited map for one device; the work of ``async_request`` for ``op == 'save'``."""
    with access.lock():
        devices, row = _device(access, values['device_type'], values['device_id'])
        if row['type'] == 'heat_pump':
            return _save_heat_pump(access, devices, row, values)
        return _save_profile(access, devices, row, values)


def _save_profile(access, devices, row, values):
    device_type, identity = row['type'], row['id']
    kind, profile_key = DEVICE_TYPES[device_type][1:]
    if values['base']['profile'] != row['profile']:
        raise Rejected('device_changed')
    entries = profile_entries(access.entries(kind))
    users = profile_users(device_rows(devices))[kind]
    document, created = values['document'], False
    if values['profile'] is not None:
        # Back to a profile of the store (the standard): nothing is written to the profile store.
        target = values['profile']
        if target not in entries:
            raise Rejected('profile_unknown')
    else:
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
                raise Rejected('eos_rejected') from error
            raise
        if access.document(kind, target) != stored:
            raise ValueError('EOS did not confirm the profile')
    try:
        if target != row['profile']:
            access.set_device_value(device_type, identity, profile_key, target)
        for field in values['clear']:
            access.set_device_value(device_type, identity, 'profile_adjustment/' + field, None)
        confirmed = next((item for item in device_rows(access.devices()) if item['type'] == device_type and item['id'] == identity), None)
        if confirmed is None or confirmed['profile'] != target or any(field in confirmed['overrides'] for field in values['clear']):
            raise ValueError('EOS did not confirm the device')
    except (OSError, ValueError, HTTPException):
        # The profile is stored, the device does not use it (yet).
        return {'status': 'partial', 'profile': target, 'created': created}
    return _persisted(access, {'profile': target, 'created': created})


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
            raise Rejected('eos_rejected') from error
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
        """The answer of ``overview``, ``document`` and ``save``; a refusal is ``status: rejected`` with a fixed reason."""
        request = validated(values)
        coordinator = self.coordinator
        if coordinator.closing:
            raise ValueError('Integration is stopping')
        operation = request['op']
        if operation == 'save' and not self.writable:
            return {'status': 'rejected', 'reason': 'read_mode'}
        work = {'overview': read_overview, 'document': partial(read_document, values=request), 'save': partial(save, values=request)}[operation]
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
                return {'status': 'unavailable' if operation != 'save' else 'failed', 'reason': reason}
        coordinator.report_success('profiles')
        if operation == 'save':
            _LOGGER.info('EOS map saved: device_type=%s device=%s profile=%s status=%s', request['device_type'], request['device_id'],
                         result.get('profile'), result['status'])
        if operation == 'overview':
            result = {**result, 'writable': self.writable, 'write_block': None if self.writable else 'read_mode'}
        return result
