"""Characteristic maps of EOS devices on the settings page: nothing is written while reading, a standard or shared
profile is copied for the one device that edits it, and the read mode saves like the storage limits do."""
import asyncio
from copy import deepcopy
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from custom_components.eos_energiezentrale.bridge import profiles as module
from custom_components.eos_energiezentrale.bridge.profiles import ProfileService, validated

CURVE = {'c_rate': [0.1, 0.5, 1.0], 'efficiency': [0.97, 0.96, 0.94]}
LFP = {'battery_model': 'Generic LFP', 'charge_efficiency': {**CURVE, 'description': 'kept'}, 'discharge_efficiency': CURVE,
       'axes': {'temperature_degC': [0, 25], 'soc_percent': [0, 100]}, 'hard_cutoffs': {'charge_allowed_below_degC': 0.0}}
HYBRID = {'inverter_model': 'Generic hybrid', 'dc_to_ac_efficiency': {'load_fraction': [0.1, 1], 'efficiency': [0.9, 0.95]},
          'ac_to_dc_efficiency': {'load_fraction': [0.1, 1], 'efficiency': [0.9, 0.95]}}
# The shape of the vehicle standard of newer EOS versions: AC chain including the on-board charger, a fixed reference
# capacity for the efficiency curves, no discharging.
EV = {'battery_model': 'Test AC vehicle', 'efficiency_reference_capacity_wh': 50000,
      'charge_efficiency': {'c_rate': [0.028, 0.046, 0.082, 0.22], 'efficiency': [0.8, 0.858, 0.906, 0.931]},
      'discharge_efficiency': {'c_rate': [0.0, 1.0], 'efficiency': [1.0, 1.0]},
      'axes': {'temperature_degC': [-50, 100], 'soc_percent': [0, 100]}, 'hard_cutoffs': {'charge_allowed_below_degC': -50.0}}
SCHEMAS = {'battery': {'type': 'object', 'additionalProperties': False, 'required': ['battery_model', 'charge_efficiency'], 'properties': {
    'battery_model': {'type': 'string', 'minLength': 1}, 'charge_efficiency': {'type': 'object'}, 'discharge_efficiency': {'type': 'object'},
    'axes': {'type': 'object'}, 'hard_cutoffs': {'type': 'object'}}},
    'inverter': {'type': 'object', 'additionalProperties': False, 'required': ['inverter_model'], 'properties': {
        'inverter_model': {'type': 'string'}, 'dc_to_ac_efficiency': {'type': 'object'}, 'ac_to_dc_efficiency': {'type': 'object'}}}}
COP = [{'outdoor_temperature_c': o, 'delivery_temperature_c': d, 'cop': c} for o, d, c in ((-7, 35, 2.6), (7, 35, 4.1), (7, 45, 3.5))]
HEAT_PUMP = {'preset': None, 'delivery_temperature_c': 35.0, 'defrost': {'mode': 'off'}, 'custom_profile': {
    'profile_id': 'mine', 'heat_pump_type': 'air_to_water', 'cop_points': COP, 'provenance': {'source': 'me', 'quality': 'user_supplied'},
    'thermal_max_points': [{'outdoor_temperature_c': 7, 'delivery_temperature_c': 35, 'thermal_power_w': 6000}]}}


def http_error(code, detail=None):
    """An HTTP error of EOS; with ``detail`` its problem document carries that message."""
    body = io.BytesIO(json.dumps({'title': 'Refused', 'detail': detail}).encode()) if detail is not None else None
    return HTTPError('http://eos-test/private', code, 'private body', {}, body)


FIXTURES = Path(__file__).parents[1] / 'fixtures' / 'eos_profiles'


def packaged(kind, name):
    """A profile document as EOS main ships it (an unchanged copy, tests/fixtures/eos_profiles)."""
    return json.loads((FIXTURES / kind / f'{name}.json').read_text(encoding='utf-8'))


class FakeEOS:
    """The profile store and the device configuration of an EOS 0.4.1, in memory."""

    def __init__(self):
        self.profiles = {'battery': {'generic-lfp': (deepcopy(LFP), 'package')}, 'inverter': {'generic-hybrid': (deepcopy(HYBRID), 'package')}}
        self.devices = {
            'batteries': {'bat_a': {'device_id': 'bat_a', 'battery_profile': 'generic-lfp', 'min_soc_percentage': 10,
                                    'profile_adjustment': {'nominal_capacity_wh': 10000, 'charge_efficiency': None, 'discharge_efficiency': None}},
                          'bat_b': {'device_id': 'bat_b', 'battery_profile': 'generic-lfp',
                                    'profile_adjustment': {'nominal_capacity_wh': 5000, 'charge_efficiency': 0.92, 'discharge_efficiency': 0.9}}},
            'electric_vehicles': {}, 'inverters': {'inv1': {'device_id': 'inv1', 'inverter_profile': 'generic-hybrid', 'battery_id': 'bat_a',
                                                            'profile_adjustment': {'nominal_power_w': 8000, 'dc_to_ac_efficiency': None}}},
            'heat_sources': {'hp1': {'device_id': 'hp1', 'kind': 'heat_pump', 'enabled': False, 'heat_pump': deepcopy(HEAT_PUMP)},
                             'hp2': {'device_id': 'hp2', 'kind': 'heat_pump', 'enabled': False,
                                     'heat_pump': {'preset': 'stiebel_07_2', 'custom_profile': None, 'defrost': {'mode': 'off'}}}}}
        self.calls, self.fail = [], {}
        self.persisted = 0
        self.schemas = deepcopy(SCHEMAS)
        # What a deleted user profile of a packaged name falls back to.
        self.package_documents = {kind: {name: deepcopy(document) for name, (document, source) in store.items() if source == 'package'}
                                  for kind, store in self.profiles.items()}

    def ship_vehicle_standard(self):
        """Make this EOS one that ships ``generic-ev`` (from PR 1750 on): the profile, its schema field, the vehicle on it."""
        self.profiles['battery']['generic-ev'] = (deepcopy(EV), 'package')
        self.package_documents['battery']['generic-ev'] = deepcopy(EV)
        self.schemas['battery']['properties']['efficiency_reference_capacity_wh'] = {
            'anyOf': [{'type': 'integer', 'exclusiveMinimum': 0}, {'type': 'null'}]}
        self.devices['electric_vehicles']['ev1'] = {'device_id': 'ev1', 'battery_profile': 'generic-ev', 'profile_adjustment': {}}

    def writes(self):
        return [call for call in self.calls if call[0] == 'PUT']

    def request(self, url, *, method='GET', payload=None, **_):
        path = url.split('eos-test:8503', 1)[1]
        self.calls.append((method, path, deepcopy(payload)))
        if (method, path) in self.fail:
            raise self.fail[method, path]
        parts = path.strip('/').split('/')
        if parts[:2] == ['v1', 'profile']:
            return self.profile(method, parts[2:], payload)
        if path == '/openapi.json':
            return {'components': {'schemas': {'HeatPumpConfiguration': {'properties': {'preset': {'anyOf': [{'type': 'string', 'enum': ['stiebel_07_2', 'aira_6']}, {'type': 'null'}]}}}}}}
        if method == 'PUT' and path == '/v1/config/file':
            self.persisted += 1
            return {}
        if parts[:3] == ['v1', 'config', 'devices']:
            return self.config(method, parts[3:], payload)
        raise AssertionError(f'unexpected request {method} {path}')

    def profile(self, method, parts, payload):
        if not parts:
            return ['battery', 'inverter']
        kind, rest = parts[0], parts[1:]
        store = self.profiles[kind]
        if not rest:
            return [{'name': name, 'source': source, 'packaged': source == 'package' or name in self.packaged(kind)}
                    for name, (_, source) in sorted(store.items())]
        if rest == ['schema']:
            return deepcopy(self.schemas[kind])
        name = rest[0]
        if method == 'PUT':
            if payload.get('battery_model') == 'EOS refuses this':
                raise http_error(422)
            if payload.get('battery_model') == 'EOS explains this':
                raise http_error(422, 'efficiency values must be in the range (0, 1]\n' + 'x' * 900 + '\x00')
            store[name] = (deepcopy(payload), 'user')
        if method == 'DELETE':
            if store[name][1] == 'package':
                raise http_error(409, 'packaged')
            if name in self.package_documents[kind]:
                store[name] = (deepcopy(self.package_documents[kind][name]), 'package')
            else:
                del store[name]
            return {'name': name, 'source': 'package', 'packaged': True} if name in store else None
        return deepcopy(store[name][0])

    def packaged(self, kind):
        return {'generic-lfp', 'generic-hybrid', 'generic-ev'}

    def config(self, method, parts, payload):
        if not parts:
            devices = deepcopy(self.devices)
            return devices
        collection, device, *field = parts
        if method == 'GET':
            node = deepcopy(self.devices[collection][device])
            for key in field:
                node = node[key]
            return node
        node = self.devices[collection][device]
        for key in field[:-1]:
            node = node[key]
        node[field[-1]] = deepcopy(payload)
        return {}


class FakeCoordinator:
    def __init__(self, eos, armed=True):
        self.closing = False
        self.work_lock = asyncio.Lock()
        self.app = SimpleNamespace(armed=armed, config=SimpleNamespace(eos=SimpleNamespace(url='http://eos-test:8503')))
        self.hass = SimpleNamespace(async_add_executor_job=self.executor)
        self.notices, self.successes = [], []
        self.jobs = []

    async def executor(self, function, *arguments):
        self.jobs.append(function)
        return function(*arguments)

    def report_notice(self, area, code, details=None):
        self.notices.append((area, code, details))

    def report_success(self, area):
        self.successes.append(area)


class ProfileServiceCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.eos = FakeEOS()
        patcher = patch('custom_components.eos_energiezentrale.energy.adapters.eos_profiles.request', self.eos.request)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The lock of this EOS is shared in the process; nothing else holds it here.
        self.coordinator = FakeCoordinator(self.eos)
        self.service = ProfileService(self.coordinator)

    async def ask(self, **values):
        return await self.service.async_request(values)

    async def document(self, device_type, device_id):
        return await self.ask(op='document', device_type=device_type, device_id=device_id)

    def save_values(self, document=None, **values):
        return {'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a', 'document': document or deepcopy(LFP),
                'base': {'profile': 'generic-lfp', 'revision': None}, **values}

    async def save(self, document=None, **values):
        return await self.service.async_request(self.save_values(document, **values))


class ReadingTests(ProfileServiceCase):
    async def test_the_overview_lists_devices_profiles_with_their_users_and_the_presets_and_writes_nothing(self):
        answer = await self.ask(op='overview')
        self.assertEqual(answer['status'], 'available')
        self.assertEqual([(row['type'], row['id']) for row in answer['devices']],
                         [('battery', 'bat_a'), ('battery', 'bat_b'), ('inverter', 'inv1'), ('heat_pump', 'hp1'), ('heat_pump', 'hp2')])
        lfp = next(row for row in answer['profiles']['battery'] if row['name'] == 'generic-lfp')
        self.assertEqual((lfp['source'], lfp['packaged']), ('package', True))
        self.assertEqual([user['id'] for user in lfp['users']], ['bat_a', 'bat_b'])
        self.assertEqual(answer['heat_pump_presets'], ['aira_6', 'stiebel_07_2'])
        self.assertEqual((answer['writable'], answer['write_block']), (True, None))
        self.assertEqual(self.eos.writes(), [])
        self.assertEqual(self.coordinator.successes, ['profiles'])

    async def test_an_eos_without_the_profile_store_is_unsupported(self):
        self.eos.fail['GET', '/v1/profile'] = http_error(404)
        answer = await self.ask(op='overview')
        self.assertEqual((answer['status'], answer['profiles']), ('unsupported', {}))

    async def test_a_constant_efficiency_of_the_device_is_shown_as_the_effective_one(self):
        answer = await self.document('battery', 'bat_b')
        self.assertEqual(answer['device']['overrides'], {'charge_efficiency': 0.92, 'discharge_efficiency': 0.9})

    async def test_the_standard_is_its_own_reference_and_a_user_profile_is_compared_with_the_standard(self):
        standard = await self.document('battery', 'bat_a')
        self.assertEqual((standard['reference']['name'], standard['reference']['document']), ('generic-lfp', LFP))
        self.assertEqual((standard['entry']['source'], standard['entry']['packaged']), ('package', True))
        self.assertEqual([user['id'] for user in standard['entry']['users']], ['bat_a', 'bat_b'])
        self.eos.devices['batteries']['bat_a']['battery_profile'] = 'mine'
        self.eos.profiles['battery']['mine'] = ({**LFP, 'battery_model': 'Mine'}, 'user')
        own = await self.document('battery', 'bat_a')
        self.assertEqual((own['profile'], own['entry']['source'], own['reference']['name']), ('mine', 'user', 'generic-lfp'))

    async def test_a_device_naming_a_profile_that_does_not_exist_is_reported(self):
        self.eos.devices['batteries']['bat_a']['battery_profile'] = 'gone'
        self.assertEqual(await self.document('battery', 'bat_a'), {'status': 'rejected', 'reason': 'profile_unknown'})
        self.assertEqual(await self.document('battery', 'nobody'), {'status': 'rejected', 'reason': 'device_missing'})

    async def test_a_heat_pump_shows_its_own_map_or_its_preset(self):
        own = await self.document('heat_pump', 'hp1')
        self.assertEqual(own['document']['cop_points'], COP)
        self.assertIsNone(own['preset'])
        preset = await self.document('heat_pump', 'hp2')
        self.assertEqual((preset['document'], preset['preset']), (None, 'stiebel_07_2'))
        self.assertNotEqual(own['revision'], preset['revision'])

    async def test_a_heat_pump_with_operating_points_delivers_them_as_series_for_the_chart(self):
        profile = self.eos.devices['heat_sources']['hp1']['heat_pump']['custom_profile']
        profile['operating_points'] = [
            {'outdoor_temperature_c': 7, 'delivery_temperature_c': 35, 'thermal_power_w': 3000, 'electric_power_w': 1000},
            {'outdoor_temperature_c': -7, 'delivery_temperature_c': 35, 'thermal_power_w': 2000, 'electric_power_w': 0}]
        own = await self.document('heat_pump', 'hp1')
        view = own['operating_view']
        self.assertEqual((view['count'], view['skipped'], [entry['outdoor_c'] for entry in view['series']]), (1, 1, [7]))
        self.assertIsNone((await self.document('heat_pump', 'hp2'))['operating_view'])

    async def test_an_unreachable_eos_is_a_notice_without_the_address(self):
        self.eos.fail['GET', '/v1/config/devices'] = URLError(OSError('http://eos-test:8503/private'))
        answer = await self.ask(op='overview')
        self.assertEqual(answer, {'status': 'unavailable', 'reason': 'eos_unreachable'})
        (area, code, details), = self.coordinator.notices
        self.assertEqual((area, code, details['exception']), ('profiles', 'profiles', 'URLError'))
        self.assertNotIn('private', str(self.coordinator.notices) + str(answer))
        self.assertEqual(self.coordinator.successes, [])


class SavingTests(ProfileServiceCase):
    def edited(self):
        document = deepcopy(LFP)
        document['charge_efficiency']['efficiency'] = [0.9, 0.9, 0.9]
        return document

    async def test_the_read_mode_saves_like_the_storage_limits(self):
        self.coordinator.app.armed = False
        overview = await self.ask(op='overview')
        self.assertEqual((overview['writable'], overview['write_block']), (True, None))
        answer = await self.save(self.edited(), name='bat_a-lfp')
        self.assertEqual(answer, {'status': 'saved', 'profile': 'bat_a-lfp', 'created': True})
        self.assertEqual(self.eos.devices['batteries']['bat_a']['battery_profile'], 'bat_a-lfp')

    async def test_the_switch_can_bind_saving_to_the_control_of_devices(self):
        self.coordinator.app.armed = False
        with patch.object(module, 'WRITE_NEEDS_CONTROL', True):
            overview = await self.ask(op='overview')
            self.assertEqual((overview['writable'], overview['write_block']), (False, 'read_mode'))
            answer = await self.save(self.edited(), name='bat_a-lfp')
            self.assertEqual(answer, {'status': 'rejected', 'reason': 'read_mode'})
            self.assertEqual(self.eos.writes(), [])
            self.coordinator.app.armed = True
            self.assertEqual((await self.save(self.edited(), name='bat_a-lfp'))['status'], 'saved')

    async def test_a_standard_profile_is_copied_for_the_one_device_that_edits_it(self):
        answer = await self.save(self.edited(), name='bat_a-lfp')
        self.assertEqual(answer, {'status': 'saved', 'profile': 'bat_a-lfp', 'created': True})
        self.assertEqual(self.eos.profiles['battery']['bat_a-lfp'][0]['charge_efficiency']['efficiency'], [0.9, 0.9, 0.9])
        self.assertEqual(self.eos.profiles['battery']['bat_a-lfp'][1], 'user')
        self.assertEqual(self.eos.profiles['battery']['generic-lfp'], (LFP, 'package'))
        batteries = self.eos.devices['batteries']
        self.assertEqual((batteries['bat_a']['battery_profile'], batteries['bat_b']['battery_profile']), ('bat_a-lfp', 'generic-lfp'))
        self.assertEqual(self.eos.persisted, 1)

    async def test_everything_else_of_the_device_and_the_document_is_kept(self):
        document = self.edited()
        await self.save(document, name='bat_a-lfp')
        stored = self.eos.profiles['battery']['bat_a-lfp'][0]
        self.assertEqual((stored['charge_efficiency']['description'], stored['axes'], stored['hard_cutoffs']),
                         ('kept', LFP['axes'], LFP['hard_cutoffs']))
        device = self.eos.devices['batteries']['bat_a']
        self.assertEqual((device['min_soc_percentage'], device['profile_adjustment']['nominal_capacity_wh']), (10, 10000))
        self.assertEqual({call[1] for call in self.eos.writes()},
                         {'/v1/profile/battery/bat_a-lfp', '/v1/config/devices/batteries/bat_a/battery_profile', '/v1/config/file'})

    async def test_the_own_user_profile_is_updated_in_place_and_the_device_stays_assigned(self):
        await self.save(self.edited(), name='bat_a-lfp')
        before = await self.document('battery', 'bat_a')
        document = deepcopy(before['document'])
        document['charge_efficiency']['efficiency'] = [0.8, 0.8, 0.8]
        values = {'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a', 'document': document,
                  'base': {'profile': 'bat_a-lfp', 'revision': before['revision']}}
        answer = await self.service.async_request(values)
        self.assertEqual(answer, {'status': 'saved', 'profile': 'bat_a-lfp', 'created': False})
        self.assertEqual(self.eos.profiles['battery']['bat_a-lfp'][0]['charge_efficiency']['efficiency'], [0.8, 0.8, 0.8])

    async def test_a_profile_changed_by_someone_else_in_the_meantime_is_not_overwritten(self):
        await self.save(self.edited(), name='bat_a-lfp')
        stale = (await self.document('battery', 'bat_a'))['revision']
        self.eos.profiles['battery']['bat_a-lfp'] = ({**LFP, 'battery_model': 'Edited elsewhere'}, 'user')
        answer = await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a', 'document': LFP,
                                                    'base': {'profile': 'bat_a-lfp', 'revision': stale}})
        self.assertEqual(answer, {'status': 'rejected', 'reason': 'profile_changed'})
        self.assertEqual(self.eos.profiles['battery']['bat_a-lfp'][0]['battery_model'], 'Edited elsewhere')

    async def test_a_device_that_uses_another_profile_than_the_page_showed_is_not_changed(self):
        self.eos.devices['batteries']['bat_a']['battery_profile'] = 'other'
        answer = await self.save(self.edited(), name='bat_a-lfp')
        self.assertEqual(answer, {'status': 'rejected', 'reason': 'device_changed'})
        self.assertEqual(self.eos.writes(), [])

    async def test_names_of_the_standard_or_of_another_devices_profile_are_refused_before_anything_is_written(self):
        self.eos.profiles['battery']['bat_b-lfp'] = (deepcopy(LFP), 'user')
        self.eos.devices['batteries']['bat_b']['battery_profile'] = 'bat_b-lfp'
        for name, reason in ((None, 'name_missing'), ('schema', 'name_invalid'), ('generic-lfp', 'name_packaged'), ('bat_b-lfp', 'name_in_use')):
            with self.subTest(name=name):
                answer = await self.save(self.edited(), name=name, overwrite=True)
                self.assertEqual(answer, {'status': 'rejected', 'reason': reason})
        self.assertEqual(self.eos.writes(), [])

    async def test_an_existing_user_profile_is_replaced_only_when_asked(self):
        self.eos.profiles['battery']['spare'] = (deepcopy(LFP), 'user')
        self.assertEqual((await self.save(self.edited(), name='spare'))['reason'], 'name_exists')
        self.assertEqual((await self.save(self.edited(), name='spare', overwrite=True))['status'], 'saved')

    async def test_a_document_that_does_not_fit_the_schema_is_refused_without_echoing_it(self):
        document = {**self.edited(), 'battery_model': 'private-name'}
        document['unknown'] = 1
        del document['charge_efficiency']
        answer = await self.save(document, name='bat_a-lfp')
        self.assertEqual(answer['reason'], 'invalid_document')
        self.assertIn({'path': 'charge_efficiency', 'code': 'required'}, answer['problems'])
        self.assertIn({'path': '', 'code': 'unknown_field'}, answer['problems'])
        self.assertNotIn('private-name', str(answer))
        self.assertEqual(self.eos.writes(), [])

    async def test_a_document_eos_refuses_is_reported_and_the_device_stays_as_it_was(self):
        answer = await self.save({**self.edited(), 'battery_model': 'EOS refuses this'}, name='bat_a-lfp')
        self.assertEqual(answer, {'status': 'rejected', 'reason': 'eos_rejected'})
        self.assertEqual(self.eos.devices['batteries']['bat_a']['battery_profile'], 'generic-lfp')

    async def test_a_constant_efficiency_is_removed_only_when_asked_and_only_that_one(self):
        await self.save(self.edited(), device_id='bat_b', name='bat_b-lfp', clear=['charge_efficiency'])
        adjustment = self.eos.devices['batteries']['bat_b']['profile_adjustment']
        self.assertEqual((adjustment['charge_efficiency'], adjustment['discharge_efficiency'], adjustment['nominal_capacity_wh']), (None, 0.9, 5000))

    async def test_an_untouched_constant_efficiency_stays_when_a_map_is_saved(self):
        # The discharge curve is drawn; the known efficiency for charging is of the other direction and stays.
        document = deepcopy(LFP)
        document['discharge_efficiency'] = {**CURVE, 'efficiency': [0.9, 0.9, 0.9]}
        answer = await self.save(document, device_id='bat_b', name='bat_b-lfp')
        self.assertEqual(answer['removed'], ['discharge_efficiency'])
        adjustment = self.eos.devices['batteries']['bat_b']['profile_adjustment']
        self.assertEqual((adjustment['charge_efficiency'], adjustment['discharge_efficiency']), (0.92, None))

    async def test_going_back_to_the_standard_assigns_it_and_writes_no_profile(self):
        await self.save(self.edited(), name='bat_a-lfp')
        answer = await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a', 'profile': 'generic-lfp',
                                                    'base': {'profile': 'bat_a-lfp', 'revision': None}})
        self.assertEqual(answer, {'status': 'saved', 'profile': 'generic-lfp', 'created': False})
        self.assertEqual(self.eos.devices['batteries']['bat_a']['battery_profile'], 'generic-lfp')
        self.assertIn('bat_a-lfp', self.eos.profiles['battery'])
        missing = await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a', 'profile': 'nope',
                                                     'base': {'profile': 'generic-lfp', 'revision': None}})
        self.assertEqual(missing, {'status': 'rejected', 'reason': 'profile_unknown'})

    async def test_an_inverter_profile_is_copied_the_same_way(self):
        document = deepcopy(HYBRID)
        document['ac_to_dc_efficiency']['efficiency'] = [0.8, 0.85]
        answer = await self.service.async_request({'op': 'save', 'device_type': 'inverter', 'device_id': 'inv1', 'document': document,
                                                    'base': {'profile': 'generic-hybrid', 'revision': None}, 'name': 'inv1-hybrid'})
        self.assertEqual(answer['status'], 'saved')
        self.assertEqual(self.eos.devices['inverters']['inv1']['inverter_profile'], 'inv1-hybrid')
        self.assertEqual(self.eos.profiles['inverter']['generic-hybrid'], (HYBRID, 'package'))

    async def test_a_profile_that_is_stored_but_not_assigned_is_reported_as_partial(self):
        self.eos.fail['PUT', '/v1/config/devices/batteries/bat_a/battery_profile'] = URLError(OSError('private'))
        answer = await self.save(self.edited(), name='bat_a-lfp')
        self.assertEqual(answer, {'status': 'partial', 'profile': 'bat_a-lfp', 'created': True})
        self.assertEqual(self.eos.devices['batteries']['bat_a']['battery_profile'], 'generic-lfp')
        self.assertEqual(self.eos.persisted, 0)

    async def test_a_change_that_could_not_be_written_to_the_file_is_active_but_not_kept(self):
        self.eos.fail['PUT', '/v1/config/file'] = http_error(409)
        answer = await self.save(self.edited(), name='bat_a-lfp')
        self.assertEqual(answer, {'status': 'saved_unpersisted', 'profile': 'bat_a-lfp', 'created': True})
        self.assertEqual(self.eos.devices['batteries']['bat_a']['battery_profile'], 'bat_a-lfp')

    async def test_an_unreachable_eos_fails_without_details(self):
        self.eos.fail['PUT', '/v1/profile/battery/bat_a-lfp'] = URLError(OSError('http://private-host'))
        answer = await self.save(self.edited(), name='bat_a-lfp')
        self.assertEqual(answer, {'status': 'failed', 'reason': 'eos_unreachable'})
        self.assertNotIn('private', str(self.coordinator.notices) + str(answer))


class HeatPumpTests(ProfileServiceCase):
    async def values(self, identity='hp1', **values):
        current = await self.document('heat_pump', identity)
        return {'op': 'save', 'device_type': 'heat_pump', 'device_id': identity, 'base': {'profile': None, 'revision': current['revision']}, **values}

    def edited(self):
        profile = deepcopy(HEAT_PUMP['custom_profile'])
        profile['cop_points'][0]['cop'] = 2.9
        return profile

    async def test_an_edited_map_is_written_to_the_heat_pump_of_the_device_and_the_rest_of_it_is_kept(self):
        answer = await self.service.async_request(await self.values(document=self.edited()))
        self.assertEqual(answer, {'status': 'saved', 'profile': None, 'created': False})
        stored = self.eos.devices['heat_sources']['hp1']['heat_pump']
        self.assertEqual(stored['custom_profile']['cop_points'][0]['cop'], 2.9)
        self.assertEqual((stored['delivery_temperature_c'], stored['defrost'], stored['preset']), (35.0, {'mode': 'off'}, None))
        self.assertEqual([call[1] for call in self.eos.writes()], ['/v1/config/devices/heat_sources/hp1/heat_pump', '/v1/config/file'])
        self.assertEqual(self.eos.devices['heat_sources']['hp2']['heat_pump']['preset'], 'stiebel_07_2')

    async def test_a_catalog_preset_replaces_the_own_map_and_the_other_way_round(self):
        await self.service.async_request(await self.values(preset='aira_6'))
        stored = self.eos.devices['heat_sources']['hp1']['heat_pump']
        self.assertEqual((stored['preset'], stored['custom_profile']), ('aira_6', None))
        await self.service.async_request(await self.values(document=self.edited()))
        self.assertEqual(self.eos.devices['heat_sources']['hp1']['heat_pump']['preset'], None)

    async def test_an_unknown_preset_and_a_broken_map_are_refused_before_anything_is_written(self):
        self.assertEqual((await self.service.async_request(await self.values(preset='nope')))['reason'], 'profile_unknown')
        broken = self.edited()
        broken['cop_points'][0]['cop'] = -1
        answer = await self.service.async_request(await self.values(document=broken))
        self.assertEqual((answer['reason'], answer['problems']), ('invalid_document', [{'path': 'cop_points[0].cop', 'code': 'range'}]))
        self.assertEqual(self.eos.writes(), [])

    async def test_a_map_changed_by_someone_else_in_the_meantime_is_not_overwritten(self):
        values = await self.values(document=self.edited())
        self.eos.devices['heat_sources']['hp1']['heat_pump']['custom_profile']['cop_points'][1]['cop'] = 9.9
        self.assertEqual(await self.service.async_request(values), {'status': 'rejected', 'reason': 'profile_changed'})
        self.assertEqual(self.eos.writes(), [])

    async def test_the_read_mode_saves_a_heat_pump_map_too_unless_the_switch_binds_it_to_control(self):
        values = await self.values(document=self.edited())
        self.coordinator.app.armed = False
        with patch.object(module, 'WRITE_NEEDS_CONTROL', True):
            self.assertEqual(await self.service.async_request(values), {'status': 'rejected', 'reason': 'read_mode'})
            self.assertEqual(self.eos.writes(), [])
        self.assertEqual((await self.service.async_request(values))['status'], 'saved')


class VehicleStandardTests(ProfileServiceCase):
    """The vehicle standard profile ``generic-ev`` exists only in newer EOS versions; EOS 0.4.1 puts a vehicle on the battery profile."""

    async def test_an_eos_without_the_vehicle_standard_shows_the_battery_profile_it_really_uses(self):
        self.eos.devices['electric_vehicles']['ev1'] = {'device_id': 'ev1', 'battery_profile': 'generic-lfp', 'profile_adjustment': {}}
        overview = await self.ask(op='overview')
        self.assertIsNone(overview['vehicle_standard'])
        answer = await self.document('electric_vehicle', 'ev1')
        self.assertEqual((answer['profile'], answer['reference']['name']), ('generic-lfp', 'generic-lfp'))
        self.assertEqual(self.eos.writes(), [])

    async def test_a_newer_eos_names_the_vehicle_standard_and_compares_a_vehicle_profile_with_it(self):
        self.eos.ship_vehicle_standard()
        overview = await self.ask(op='overview')
        self.assertEqual(overview['vehicle_standard'], 'generic-ev')
        standard = await self.document('electric_vehicle', 'ev1')
        self.assertEqual((standard['profile'], standard['reference']['name']), ('generic-ev', 'generic-ev'))
        self.assertEqual(standard['reference']['document']['efficiency_reference_capacity_wh'], 50000)
        self.eos.profiles['battery']['ev1-mine'] = ({**EV, 'battery_model': 'Mine'}, 'user')
        self.eos.devices['electric_vehicles']['ev1']['battery_profile'] = 'ev1-mine'
        own = await self.document('electric_vehicle', 'ev1')
        self.assertEqual((own['entry']['source'], own['reference']['name']), ('user', 'generic-ev'))
        # A house battery keeps comparing with its own standard.
        battery = await self.document('battery', 'bat_a')
        self.assertEqual(battery['reference']['name'], 'generic-lfp')
        self.assertEqual(self.eos.writes(), [])

    async def test_an_edited_vehicle_standard_is_copied_with_its_reference_capacity_and_nothing_else_changes(self):
        self.eos.ship_vehicle_standard()
        edited = deepcopy(EV)
        edited['charge_efficiency']['efficiency'] = [0.8, 0.86, 0.906, 0.931]
        answer = await self.service.async_request({
            'op': 'save', 'device_type': 'electric_vehicle', 'device_id': 'ev1', 'document': edited, 'name': 'ev1-generic-ev',
            'base': {'profile': 'generic-ev', 'revision': None}})
        self.assertEqual(answer, {'status': 'saved', 'profile': 'ev1-generic-ev', 'created': True})
        stored, source = self.eos.profiles['battery']['ev1-generic-ev']
        self.assertEqual(source, 'user')
        self.assertEqual(stored['efficiency_reference_capacity_wh'], 50000)
        self.assertEqual(stored, edited)
        # The packaged standard is not touched, the vehicle uses the copy, the house batteries stay on theirs.
        self.assertEqual(self.eos.profiles['battery']['generic-ev'][0], EV)
        self.assertEqual(self.eos.devices['electric_vehicles']['ev1']['battery_profile'], 'ev1-generic-ev')
        self.assertEqual([self.eos.devices['batteries'][key]['battery_profile'] for key in ('bat_a', 'bat_b')], ['generic-lfp', 'generic-lfp'])

    async def test_a_reference_capacity_that_is_not_positive_is_refused_before_anything_is_written(self):
        self.eos.ship_vehicle_standard()
        broken = {**deepcopy(EV), 'efficiency_reference_capacity_wh': 0}
        answer = await self.service.async_request({
            'op': 'save', 'device_type': 'electric_vehicle', 'device_id': 'ev1', 'document': broken, 'name': 'ev1-generic-ev',
            'base': {'profile': 'generic-ev', 'revision': None}})
        self.assertEqual(answer['reason'], 'invalid_document')
        self.assertIn({'path': 'efficiency_reference_capacity_wh', 'code': 'range'}, answer['problems'])
        self.assertEqual(self.eos.writes(), [])

    async def test_going_back_assigns_the_vehicle_standard_and_writes_no_profile(self):
        self.eos.ship_vehicle_standard()
        self.eos.profiles['battery']['ev1-mine'] = ({**deepcopy(EV), 'battery_model': 'Mine'}, 'user')
        self.eos.devices['electric_vehicles']['ev1']['battery_profile'] = 'ev1-mine'
        answer = await self.service.async_request({'op': 'save', 'device_type': 'electric_vehicle', 'device_id': 'ev1', 'profile': 'generic-ev',
                                                   'base': {'profile': 'ev1-mine', 'revision': None}})
        self.assertEqual(answer, {'status': 'saved', 'profile': 'generic-ev', 'created': False})
        self.assertEqual(self.eos.devices['electric_vehicles']['ev1']['battery_profile'], 'generic-ev')
        self.assertEqual([call[1] for call in self.eos.writes() if call[1].startswith('/v1/profile')], [])


class CurveTests(ProfileServiceCase):
    """The curve of a device as one physical model, with the packaged vehicle profile of EOS main and two vehicles."""

    def setUp(self):
        super().setUp()
        self.eos.profiles['battery']['generic-ev'] = (packaged('battery', 'generic-ev'), 'package')
        self.eos.package_documents['battery']['generic-ev'] = packaged('battery', 'generic-ev')
        self.eos.devices['electric_vehicles'] = {
            'ev1': {'device_id': 'ev1', 'battery_profile': 'generic-ev', 'effective_nominal_capacity_wh': 60000.0,
                    'effective_max_charge_power_w': 11000.0, 'effective_max_discharge_power_w': 0.0, 'profile_adjustment': {'charge_efficiency': 0.94}},
            'ev2': {'device_id': 'ev2', 'battery_profile': 'generic-ev', 'effective_nominal_capacity_wh': 40000.0,
                    'effective_max_charge_power_w': 7400.0, 'effective_max_discharge_power_w': 0.0, 'profile_adjustment': {}}}

    async def curve(self, device_id, key='charge_efficiency', value=None, **more):
        document = (await self.document('electric_vehicle', device_id))['document']
        return await self.ask(op='curve', device_type='electric_vehicle', device_id=device_id, key=key, document=document, value=value, **more)

    async def test_the_document_answer_carries_the_curves_the_device_uses_and_the_standard_as_the_model_draws_it(self):
        answer = await self.document('electric_vehicle', 'ev1')
        charge = answer['curves']['charge_efficiency']
        self.assertEqual((charge['mode'], charge['source'], charge['known']), ('fitted', 'scaled', 'scaled'))
        # The vehicle cannot discharge: no curve to edit.
        self.assertEqual(answer['curves']['discharge_efficiency'], {'key': 'discharge_efficiency', 'mode': 'unused'})
        self.assertEqual(answer['reference']['name'], 'generic-ev')
        self.assertEqual(list(answer['reference']['standard']), ['charge_efficiency'])
        # The dots are what EOS uses with the known efficiency applied: 94 % at 11 kW scales 85.8 % at 2.3 kW to 87.65 %.
        dots = {dot['x']: dot['y'] for dot in charge['dots']}
        self.assertAlmostEqual(dots[0.046] * 100, 87.65, places=2)
        # The standard itself is not scaled: it stays at the model of the unscaled curve.
        plain = self.eos.profiles['battery']['generic-ev'][0]['charge_efficiency']
        self.assertAlmostEqual(answer['reference']['curves']['charge_efficiency']['dots'][1]['y'], 0.8765, places=3)
        self.assertEqual(plain['efficiency'][1], 0.858)
        self.assertEqual(self.eos.writes(), [])

    async def test_a_known_efficiency_in_force_shows_in_the_view_and_a_second_vehicle_without_one_keeps_the_profile_value(self):
        first = await self.curve('ev1', value=0.94)
        second = await self.curve('ev2')
        self.assertEqual((first['source'], second['source']), ('scaled', 'stored'))
        self.assertLess(second['dots'][1]['y'], first['dots'][1]['y'])
        self.assertEqual(second['dots'][1]['y'], 0.858)
        self.assertEqual(self.eos.devices['electric_vehicles']['ev2']['profile_adjustment'], {})
        self.assertEqual(self.eos.writes(), [])

    async def test_the_handles_of_a_vehicle_are_at_fixed_shares_of_its_highest_c_rate(self):
        answer = await self.curve('ev2')
        self.assertEqual([handle['x'] for handle in answer['handles']], [0.011, 0.022, 0.055, 0.11, 0.22])
        # 50 kWh reference capacity: the highest point is 11 kW.
        self.assertEqual(answer['scale_w'], 50000)
        self.assertAlmostEqual(answer['facts']['full']['x'] * answer['scale_w'], 11000)

    async def test_the_axis_of_a_battery_ends_at_the_highest_c_rate_of_the_devices_that_share_its_curve(self):
        # Two batteries use the flat standard (1000 C in the document): 10 kWh with 5 kW and 5 kWh with 5 kW, so 0.5 and 1 C.
        self.eos.profiles['battery']['flat'] = ({**deepcopy(LFP), 'charge_efficiency': {'c_rate': [0.1, 500.0, 1000.0], 'efficiency': [0.9, 0.92, 0.95]}}, 'package')
        for identity, capacity in (('bat_a', 10000.0), ('bat_b', 5000.0)):
            device = self.eos.devices['batteries'][identity]
            device.update({'battery_profile': 'flat', 'effective_nominal_capacity_wh': capacity, 'effective_max_charge_power_w': 5000.0,
                           'effective_max_discharge_power_w': 5000.0})
        document = (await self.document('battery', 'bat_a'))['document']
        answer = await self.ask(op='curve', device_type='battery', device_id='bat_a', key='charge_efficiency', document=document, value=None)
        self.assertEqual((answer['mode'], answer['last']), ('fitted', 1.0))
        self.assertEqual([handle['x'] for handle in answer['handles']], [0.05, 0.1, 0.25, 0.5, 1.0])
        shown = (await self.document('battery', 'bat_a'))['curves']['charge_efficiency']
        self.assertEqual(shown['last'], 1.0)
        self.assertEqual(self.eos.writes(), [])

    async def test_a_flat_standard_starts_from_its_own_efficiency_and_the_standard_line_is_the_packaged_curve(self):
        self.eos.profiles['battery']['flat'] = ({**deepcopy(LFP), 'charge_efficiency': {'c_rate': [0.0, 1000.0], 'efficiency': [0.88, 0.88]}}, 'package')
        self.eos.devices['batteries']['bat_a'].update({'battery_profile': 'flat', 'effective_nominal_capacity_wh': 10000.0,
                                                       'effective_max_charge_power_w': 5000.0})
        view = (await self.document('battery', 'bat_a'))['curves']['charge_efficiency']
        self.assertEqual(view['mode'], 'few')
        self.assertAlmostEqual(view['start']['proportional'], 100 * (1 / 0.88 - 1))
        self.assertEqual((view['start']['idle'], view['start']['full']), (0, 0))
        again = await self.ask(op='curve', device_type='battery', device_id='bat_a', key='charge_efficiency',
                               document=(await self.document('battery', 'bat_a'))['document'], value=None,
                               shown={key: view['start'][key] for key in ('idle', 'proportional', 'full')})
        self.assertEqual(again['mode'], 'fitted')
        self.assertTrue(all(abs(handle['y'] - 0.88) < 1e-6 for handle in again['handles']))

    async def test_a_curve_without_any_loss_is_refused_with_a_start_to_begin_from(self):
        answer = await self.curve('ev2', shown={'idle': 0.0, 'proportional': 0.0, 'full': 0.0})
        self.assertEqual(answer['mode'], 'lossless')
        self.assertNotIn('curve', answer)
        self.assertGreater(answer['start']['proportional'], 0)
        flat = await self.curve('ev2', points=[[x, 1.0] for x in (0.011, 0.022, 0.055, 0.11, 0.22)])
        self.assertEqual(flat['mode'], 'lossless')

    async def test_dragged_handles_are_fitted_and_the_deviation_is_reported(self):
        handles = [[0.011, 0.7], [0.022, 0.85], [0.055, 0.95], [0.11, 0.8], [0.22, 0.93]]
        answer = await self.curve('ev2', points=handles)
        self.assertEqual((answer['mode'], answer['source']), ('fitted', 'handles'))
        self.assertGreater(answer['deviation_pp'], 1.0)
        self.assertIn(answer['worst_x'], [item[0] for item in handles])
        self.assertEqual(len(answer['handles']), 5)
        self.assertEqual(self.eos.writes(), [])

    async def test_three_typed_values_are_exactly_that_model_in_the_units_of_the_device(self):
        answer = await self.curve('ev2', shown={'idle': 40.0, 'proportional': 2.0, 'full': 600.0})
        self.assertEqual(answer['source'], 'typed')
        self.assertAlmostEqual(answer['loss']['a'] * 50000, 40.0)
        self.assertAlmostEqual(answer['loss']['b'], 0.02)
        self.assertAlmostEqual(answer['loss']['c'] * 0.22 ** 2 * 50000, 600.0)
        self.assertEqual(answer['shown']['unit'], 'w')
        self.assertIsNone(answer['deviation_pp'])

    async def test_fewer_than_three_distinct_loads_are_no_curve(self):
        answer = await self.curve('ev2', points=[[0.1, 0.9], [0.2, 0.93]])
        self.assertEqual(answer['mode'], 'few')
        self.assertNotIn('curve', answer)

    async def test_the_view_follows_the_curve_the_person_is_editing_not_the_stored_one(self):
        document = (await self.document('electric_vehicle', 'ev1'))['document']
        document['charge_efficiency']['efficiency'] = [0.7, 0.8, 0.85, 0.9]
        answer = await self.ask(op='curve', device_type='electric_vehicle', device_id='ev1', key='charge_efficiency', document=document, value=0.94)
        dots = {dot['x']: dot['y'] for dot in answer['dots']}
        self.assertAlmostEqual(dots[0.22], 0.94)

    async def test_a_device_that_is_gone_or_a_wrong_request_is_refused(self):
        document = (await self.document('electric_vehicle', 'ev1'))['document']
        self.assertEqual(await self.ask(op='curve', device_type='electric_vehicle', device_id='nobody', key='charge_efficiency', document=document, value=None),
                         {'status': 'rejected', 'reason': 'device_missing'})
        base = {'op': 'curve', 'device_type': 'electric_vehicle', 'device_id': 'ev1', 'key': 'charge_efficiency', 'document': document}
        for extra in ({'value': 1.5}, {'value': 0}, {'value': True}, {'key': 'dc_to_ac_efficiency'}, {'key': 'x'}, {'cleared': ['x']},
                      {'points': [[0.1]]}, {'points': [[0.1, float('nan')]]}, {'points': 'x'}, {'points': [[0.1, 0.9]] * 65},
                      {'shown': {'idle': 1, 'proportional': 1}}, {'shown': {'idle': -1, 'proportional': 1, 'full': 1}},
                      {'shown': {'idle': 1, 'proportional': 1, 'full': 1}, 'points': [[0.1, 0.9]]}, {'document': []}, {'extra': 1}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                await self.ask(**{**base, **extra})
        with self.assertRaises(ValueError):
            await self.ask(**{**base, 'device_type': 'heat_pump'})


class InverterCurveTests(ProfileServiceCase):
    def setUp(self):
        super().setUp()
        self.eos.profiles['inverter']['generic-hybrid'] = (packaged('inverter', 'generic-hybrid'), 'package')
        self.eos.devices['inverters']['inv1']['effective_nominal_power_w'] = 8000.0

    async def test_an_inverter_is_drawn_in_watt_with_the_handles_at_five_to_one_hundred_percent_of_its_rated_power(self):
        answer = (await self.document('inverter', 'inv1'))['curves']['dc_to_ac_efficiency']
        self.assertEqual((answer['mode'], answer['scale_w']), ('fitted', 8000.0))
        self.assertEqual([handle['x'] for handle in answer['handles']], [0.05, 0.1, 0.25, 0.5, 1.0])
        self.assertLess(answer['deviation_pp'], 0.2)
        self.assertEqual(answer['curve']['x'][0], 0.01)
        self.assertEqual(answer['curve']['x'][-1], 1.0)
        self.assertGreaterEqual(len(answer['curve']['x']), 30)
        self.assertLessEqual(len(answer['curve']['x']), 42)

    async def test_ac_charging_switched_off_has_no_curve_and_a_device_curve_takes_precedence_on_dc_to_ac(self):
        self.eos.devices['inverters']['inv1']['profile_adjustment']['ac_to_dc_efficiency'] = 0
        views = (await self.document('inverter', 'inv1'))['curves']
        self.assertEqual(views['ac_to_dc_efficiency'], {'key': 'ac_to_dc_efficiency', 'mode': 'off'})
        self.eos.devices['inverters']['inv1']['profile_adjustment']['dc_to_ac_efficiency_curve'] = [[0.1, 0.9], [0.5, 0.95], [1.0, 0.93]]
        view = (await self.document('inverter', 'inv1'))['curves']['dc_to_ac_efficiency']
        self.assertEqual((view['source'], view['known']), ('device', 'replaced'))
        self.assertEqual([dot['y'] for dot in view['dots']], [0.9, 0.95, 0.93])
        # Removed with the next save: the profile curve applies again.
        document = (await self.document('inverter', 'inv1'))['document']
        again = await self.ask(op='curve', device_type='inverter', device_id='inv1', key='dc_to_ac_efficiency', document=document, value=None,
                               cleared=['dc_to_ac_efficiency_curve'])
        self.assertEqual(again['source'], 'stored')


class CheckTests(ProfileServiceCase):
    """What contradicts physics in a limit map or a COP table; nothing is written and no EOS request is made."""

    async def test_a_consistent_document_has_no_issue_and_a_broken_one_comes_with_a_fix_that_changes_nothing_itself(self):
        document = packaged('battery', 'generic-lfp')
        answer = await self.ask(op='check', device_type='battery', device_id='bat_a', document=document)
        self.assertEqual(answer, {'status': 'available', 'issues': [], 'fixed': None})
        document['charge_limit_crate']['values'][12][3] = 2.0
        answer = await self.ask(op='check', device_type='battery', device_id='bat_a', document=document)
        self.assertIn({'map': 'charge_limit_crate', 'code': 'charge_rises_when_full'}, answer['issues'])
        self.assertEqual(answer['fixed']['charge_limit_crate']['values'][12][3], 1.0)
        self.assertEqual(document['charge_limit_crate']['values'][12][3], 2.0)
        self.assertEqual(self.eos.calls, [])

    async def test_the_check_runs_in_the_executor_and_not_in_the_event_loop(self):
        await self.ask(op='check', device_type='battery', device_id='bat_a', document=packaged('battery', 'generic-lfp'))
        await self.ask(op='check', device_type='heat_pump', device_id='hp1', grid={'rows': [7], 'cols': [35], 'values': [[4.1]]})
        self.assertEqual([getattr(job, 'func', job) for job in self.coordinator.jobs], [module.run_check, module.run_check])

    async def test_a_cop_above_the_carnot_limit_is_clamped_and_named(self):
        grid = {'rows': [-7, 7], 'cols': [35, 45], 'values': [[9.0, 2.2], [4.1, 3.3]]}
        answer = await self.ask(op='check', device_type='heat_pump', device_id='hp1', grid=grid)
        self.assertEqual(answer['clamped_cells'], 1)
        self.assertEqual(answer['clamped'][0][0], 7.33)
        self.assertEqual(answer['issues'][0], {'code': 'above_carnot', 'row': 0, 'col': 0})
        self.assertEqual(self.eos.calls, [])

    async def test_a_check_needs_the_right_input_for_the_device(self):
        grid = {'rows': [7], 'cols': [35], 'values': [[4.0]]}
        for values in ({'device_type': 'battery', 'grid': grid}, {'device_type': 'battery'}, {'device_type': 'heat_pump', 'document': {}},
                       {'device_type': 'heat_pump'}, {'device_type': 'heat_pump', 'grid': {'rows': [7], 'cols': [35], 'values': [[4.0, 1.0]]}},
                       {'device_type': 'heat_pump', 'grid': {'rows': [7], 'cols': [35], 'values': [['x']]}}, {'device_type': 'heat_pump', 'grid': {**grid, 'x': 1}}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                await self.ask(op='check', device_id='x', **values)


class SingleValueTests(ProfileServiceCase):
    """A known efficiency lives in ``profile_adjustment``; removing it brings the curve of the profile back."""

    def adjustment(self, device_id='bat_a'):
        return self.eos.devices['batteries'][device_id]['profile_adjustment']

    async def single(self, **values):
        return await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a', 'profile': 'generic-lfp',
                                                  'base': {'profile': 'generic-lfp', 'revision': None}, **values})

    async def test_a_single_value_alone_is_stored_in_the_adjustment_and_no_profile_is_written(self):
        answer = await self.single(**{'set': {'charge_efficiency': 0.94}})
        self.assertEqual(answer, {'status': 'saved', 'profile': 'generic-lfp', 'created': False})
        self.assertEqual(self.adjustment()['charge_efficiency'], 0.94)
        self.assertEqual([call[1] for call in self.eos.writes()], ['/v1/config/devices/batteries/bat_a/profile_adjustment/charge_efficiency', '/v1/config/file'])
        self.assertEqual(self.adjustment('bat_b')['charge_efficiency'], 0.92)

    async def test_removing_the_single_value_brings_the_curve_back(self):
        answer = await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': 'bat_b', 'profile': 'generic-lfp',
                                                    'base': {'profile': 'generic-lfp', 'revision': None}, 'clear': ['charge_efficiency']})
        self.assertEqual(answer['status'], 'saved')
        self.assertEqual((self.adjustment('bat_b')['charge_efficiency'], self.adjustment('bat_b')['discharge_efficiency']), (None, 0.9))

    async def test_values_and_a_removal_can_be_saved_together_but_not_for_the_same_field(self):
        answer = await self.single(**{'set': {'discharge_efficiency': 0.93}, 'clear': ['charge_efficiency']})
        self.assertEqual(answer['status'], 'saved')
        self.assertEqual((self.adjustment()['charge_efficiency'], self.adjustment()['discharge_efficiency']), (None, 0.93))
        with self.assertRaises(ValueError):
            await self.single(**{'set': {'charge_efficiency': 0.9}, 'clear': ['charge_efficiency']})

    async def test_an_entered_efficiency_stays_below_100_percent_while_a_stored_one_of_that_size_is_read(self):
        with self.assertRaises(ValueError):
            await self.single(**{'set': {'charge_efficiency': 1.0}})
        with self.assertRaises(ValueError):
            await self.single(**{'set': {'charge_efficiency': 0.9995}})
        self.assertEqual((await self.single(**{'set': {'charge_efficiency': 0.999}}))['status'], 'saved')
        # An adopted inverter has 1.0 stored (EOS 0.4.1): the view of it is asked for with that value and answers.
        document = (await self.document('battery', 'bat_a'))['document']
        answer = await self.ask(op='curve', device_type='battery', device_id='bat_a', key='charge_efficiency', document=document, value=1.0)
        self.assertIn(answer['mode'], ('lossless', 'fitted'))

    async def test_ac_charging_of_an_inverter_is_switched_off_with_zero_and_nothing_else_accepts_zero(self):
        base = {'op': 'save', 'device_type': 'inverter', 'device_id': 'inv1', 'profile': 'generic-hybrid', 'base': {'profile': 'generic-hybrid', 'revision': None}}
        answer = await self.service.async_request({**base, 'set': {'ac_to_dc_efficiency': 0}})
        self.assertEqual(answer['status'], 'saved')
        self.assertEqual(self.eos.devices['inverters']['inv1']['profile_adjustment']['ac_to_dc_efficiency'], 0)
        with self.assertRaises(ValueError):
            await self.service.async_request({**base, 'set': {'dc_to_ac_efficiency': 0}})
        # Removing the zero brings the curve, and AC charging, back.
        answer = await self.service.async_request({**base, 'clear': ['ac_to_dc_efficiency']})
        self.assertEqual((answer['status'], self.eos.devices['inverters']['inv1']['profile_adjustment']['ac_to_dc_efficiency']), ('saved', None))

    async def test_a_value_of_the_other_direction_saved_with_an_edited_curve_goes_with_the_copy_of_the_profile(self):
        document = deepcopy(LFP)
        document['charge_efficiency']['efficiency'] = [0.9, 0.9, 0.9]
        answer = await self.save(document, name='bat_a-lfp', **{'set': {'discharge_efficiency': 0.95}})
        self.assertEqual(answer, {'status': 'saved', 'profile': 'bat_a-lfp', 'created': True})
        self.assertEqual((self.eos.devices['batteries']['bat_a']['battery_profile'], self.adjustment()['discharge_efficiency']), ('bat_a-lfp', 0.95))

    async def test_a_value_eos_refuses_is_reported_with_its_message_and_the_profile_stays_stored(self):
        original = self.eos.request

        def request(url, *, method='GET', payload=None, **more):
            if method == 'PUT' and url.endswith('/profile_adjustment/discharge_efficiency'):
                raise http_error(422, 'discharge_efficiency must be greater than 0')
            return original(url, method=method, payload=payload, **more)
        with patch('custom_components.eos_energiezentrale.energy.adapters.eos_profiles.request', request):
            document = deepcopy(LFP)
            document['charge_efficiency']['efficiency'] = [0.9, 0.9, 0.9]
            answer = await self.save(document, name='bat_a-lfp', **{'set': {'discharge_efficiency': 0.95}})
        self.assertEqual(answer, {'status': 'partial', 'profile': 'bat_a-lfp', 'created': True, 'detail': 'discharge_efficiency must be greater than 0'})
        self.assertIn('bat_a-lfp', self.eos.profiles['battery'])
        self.assertEqual(self.eos.persisted, 0)

    async def test_an_eos_message_with_a_refused_curve_is_cleaned_and_cut(self):
        answer = await self.save({**self.edited_for_message(), 'battery_model': 'EOS explains this'}, name='bat_a-lfp')
        self.assertEqual((answer['status'], answer['reason']), ('rejected', 'eos_rejected'))
        self.assertTrue(answer['detail'].startswith('efficiency values must be in the range (0, 1] xxx'))
        self.assertLessEqual(len(answer['detail']), 600)
        self.assertNotIn('\x00', answer['detail'])
        self.assertNotIn('\n', answer['detail'])
        self.assertEqual(self.eos.devices['batteries']['bat_a']['battery_profile'], 'generic-lfp')

    def edited_for_message(self):
        document = deepcopy(LFP)
        document['charge_efficiency']['efficiency'] = [0.9, 0.9, 0.9]
        return document

    async def test_a_refusal_without_a_message_carries_no_detail(self):
        answer = await self.save({**self.edited_for_message(), 'battery_model': 'EOS refuses this'}, name='bat_a-lfp')
        self.assertEqual(answer, {'status': 'rejected', 'reason': 'eos_rejected'})

    async def test_a_copy_can_be_saved_reloaded_and_reset_to_the_package_version(self):
        document = self.edited_for_message()
        await self.save(document, name='bat_a-lfp', **{'set': {'discharge_efficiency': 0.95}})
        reloaded = await self.document('battery', 'bat_a')
        self.assertEqual((reloaded['profile'], reloaded['entry']['source'], reloaded['document']['charge_efficiency']['efficiency']), ('bat_a-lfp', 'user', [0.9, 0.9, 0.9]))
        self.assertEqual(reloaded['device']['overrides'], {'discharge_efficiency': 0.95})
        reset = await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a', 'profile': 'generic-lfp',
                                                  'base': {'profile': 'bat_a-lfp', 'revision': reloaded['revision']}, 'clear': ['discharge_efficiency']})
        self.assertEqual(reset, {'status': 'saved', 'profile': 'generic-lfp', 'created': False})
        self.assertEqual((self.eos.devices['batteries']['bat_a']['battery_profile'], self.adjustment()['discharge_efficiency']), ('generic-lfp', None))
        self.assertEqual(self.eos.profiles['battery']['generic-lfp'], (LFP, 'package'))

    async def test_another_profile_of_the_store_can_be_looked_at_before_it_is_chosen(self):
        self.eos.profiles['battery']['legacy-flat'] = ({'battery_model': 'Flat', 'charge_efficiency': {'c_rate': [0, 1000], 'efficiency': [0.95, 0.95]}}, 'package')
        shown = await self.ask(op='document', device_type='battery', device_id='bat_a', profile='legacy-flat')
        self.assertEqual((shown['profile'], shown['document']['battery_model'], shown['device']['profile']), ('legacy-flat', 'Flat', 'generic-lfp'))
        self.assertEqual(await self.ask(op='document', device_type='battery', device_id='bat_a', profile='gone'), {'status': 'rejected', 'reason': 'profile_unknown'})
        self.assertEqual(self.eos.writes(), [])


class MeasuredCurveTests(ProfileServiceCase):
    """A curve the person drew applies exactly as drawn: the profile stops scaling it and the device has no known
    efficiency for that direction (it would scale the points a second time, or replace them)."""

    def setUp(self):
        super().setUp()
        self.eos.schemas['battery']['properties']['scale_efficiency_curves'] = {'type': 'boolean'}
        self.eos.schemas['inverter']['properties']['scale_efficiency_curves'] = {'type': 'boolean'}
        self.eos.schemas['inverter']['properties']['standby_power_w'] = {'type': 'number', 'minimum': 0}
        self.eos.profiles['battery']['generic-lfp'] = ({**LFP, 'scale_efficiency_curves': True}, 'package')
        self.eos.profiles['inverter']['generic-hybrid'] = ({**HYBRID, 'scale_efficiency_curves': True, 'standby_power_w': 13.0}, 'package')

    def adjustment(self, device_id='bat_b'):
        return self.eos.devices['batteries'][device_id]['profile_adjustment']

    def drawn(self, key='charge_efficiency', values=(0.9, 0.9, 0.9)):
        document = deepcopy(self.eos.profiles['battery']['generic-lfp'][0])
        document[key] = {**document[key], 'efficiency': list(values)}
        return document

    async def save_battery(self, document, device_id='bat_b', **values):
        return await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': device_id, 'document': document,
                                                  'base': {'profile': 'generic-lfp', 'revision': None}, 'name': f'{device_id}-lfp', **values})

    @staticmethod
    def with_flag(document, flag):
        return {**document, 'scale_efficiency_curves': flag}

    async def test_a_drawn_curve_is_saved_as_drawn_with_the_flag_of_the_profile_and_the_package_profile_stays_as_it_is(self):
        for flag in (True, False):
            with self.subTest(flag=flag):
                self.eos.profiles['battery']['generic-lfp'] = (self.with_flag(LFP, flag), 'package')
                self.eos.devices['batteries']['bat_a']['battery_profile'] = 'generic-lfp'
                answer = await self.save_battery(self.with_flag(self.drawn(), flag), 'bat_a', name=f'bat_a-{flag}')
                self.assertEqual((answer['status'], answer['created']), ('saved', True))
                stored = self.eos.profiles['battery'][f'bat_a-{flag}'][0]
                self.assertEqual((stored['scale_efficiency_curves'], stored['charge_efficiency']['efficiency']), (flag, [0.9, 0.9, 0.9]))
                self.assertIs(self.eos.profiles['battery']['generic-lfp'][0]['scale_efficiency_curves'], flag)
                self.assertEqual(self.eos.profiles['battery']['generic-lfp'][0]['charge_efficiency']['efficiency'], CURVE['efficiency'])

    async def test_the_known_value_of_the_drawn_direction_goes_and_the_other_direction_is_untouched_with_either_flag(self):
        for flag in (True, False):
            with self.subTest(flag=flag):
                self.eos.profiles['battery']['generic-lfp'] = (self.with_flag(LFP, flag), 'package')
                self.eos.devices['batteries']['bat_b']['profile_adjustment'].update({'charge_efficiency': 0.92, 'discharge_efficiency': 0.9})
                self.eos.devices['batteries']['bat_b']['battery_profile'] = 'generic-lfp'
                self.eos.calls.clear()
                # bat_b has 92 % for charging and 90 % for discharging; the charge curve is drawn.
                answer = await self.save_battery(self.with_flag(self.drawn(), flag), name=f'bat_b-{flag}')
                self.assertEqual(answer, {'status': 'saved', 'profile': f'bat_b-{flag}', 'created': True, 'removed': ['charge_efficiency']})
                self.assertEqual((self.adjustment()['charge_efficiency'], self.adjustment()['discharge_efficiency']), (None, 0.9))
                self.assertEqual([call[1] for call in self.eos.writes() if '/profile_adjustment/' in call[1]],
                                 ['/v1/config/devices/batteries/bat_b/profile_adjustment/charge_efficiency'])
                self.assertEqual(self.eos.devices['batteries']['bat_b']['battery_profile'], f'bat_b-{flag}')
                # The document keeps the flag of the profile: the other direction scales (or stays constant) as before.
                self.assertIs(self.eos.profiles['battery'][f'bat_b-{flag}'][0]['scale_efficiency_curves'], flag)

    async def test_drawing_the_discharge_curve_removes_only_the_discharge_value(self):
        answer = await self.save_battery(self.drawn('discharge_efficiency', (0.9, 0.89, 0.88)))
        self.assertEqual(answer['removed'], ['discharge_efficiency'])
        self.assertEqual((self.adjustment()['charge_efficiency'], self.adjustment()['discharge_efficiency']), (0.92, None))

    async def test_both_directions_drawn_remove_both_values(self):
        document = self.drawn()
        document['discharge_efficiency'] = {**document['discharge_efficiency'], 'efficiency': [0.9, 0.9, 0.9]}
        answer = await self.save_battery(document)
        self.assertEqual(answer['removed'], ['charge_efficiency', 'discharge_efficiency'])
        self.assertEqual((self.adjustment()['charge_efficiency'], self.adjustment()['discharge_efficiency']), (None, None))

    async def test_a_value_sent_for_a_drawn_direction_is_not_stored_but_the_one_for_the_other_is(self):
        answer = await self.save_battery(self.drawn(), 'bat_a', **{'set': {'charge_efficiency': 0.95, 'discharge_efficiency': 0.93}})
        self.assertEqual(answer, {'status': 'saved', 'profile': 'bat_a-lfp', 'created': True})
        self.assertEqual((self.adjustment('bat_a')['charge_efficiency'], self.adjustment('bat_a')['discharge_efficiency']), (None, 0.93))

    async def test_a_profile_that_only_one_device_owns_changes_in_place_and_keeps_its_flag(self):
        self.eos.profiles['battery']['own'] = ({**LFP, 'scale_efficiency_curves': True}, 'user')
        self.eos.devices['batteries']['bat_b']['battery_profile'] = 'own'
        self.eos.devices['batteries']['bat_a']['battery_profile'] = 'generic-lfp'
        document = deepcopy(self.eos.profiles['battery']['own'][0])
        document['charge_efficiency']['efficiency'] = [0.9, 0.9, 0.9]
        revision = (await self.document('battery', 'bat_b'))['revision']
        answer = await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': 'bat_b', 'document': document,
                                                    'base': {'profile': 'own', 'revision': revision}})
        self.assertEqual(answer, {'status': 'saved', 'profile': 'own', 'created': False, 'removed': ['charge_efficiency']})
        self.assertIs(self.eos.profiles['battery']['own'][0]['scale_efficiency_curves'], True)

    async def test_without_a_drawn_curve_the_scaling_and_the_known_value_stay(self):
        # Only the name of the profile changes; the curves are those of the package.
        document = {**self.eos.profiles['battery']['generic-lfp'][0], 'battery_model': 'Renamed'}
        answer = await self.save_battery(document, **{'set': {'charge_efficiency': 0.94}})
        self.assertEqual(answer, {'status': 'saved', 'profile': 'bat_b-lfp', 'created': True})
        self.assertIs(self.eos.profiles['battery']['bat_b-lfp'][0]['scale_efficiency_curves'], True)
        self.assertEqual((self.adjustment()['charge_efficiency'], self.adjustment()['discharge_efficiency']), (0.94, 0.9))

    async def test_a_profile_without_the_scale_field_stays_without_it_and_still_loses_the_value(self):
        # EOS 0.4.1 and the legacy profile know no such field; a value there replaces the curve as a constant.
        self.eos.profiles['battery']['generic-lfp'] = (deepcopy(LFP), 'package')
        document = deepcopy(LFP)
        document['charge_efficiency']['efficiency'] = [0.9, 0.9, 0.9]
        answer = await self.save_battery(document)
        self.assertEqual((answer['status'], answer['removed']), ('saved', ['charge_efficiency']))
        self.assertNotIn('scale_efficiency_curves', self.eos.profiles['battery']['bat_b-lfp'][0])

    async def test_inverter_curves_follow_the_same_rule_and_ac_charging_stays_switched_off(self):
        adjustment = self.eos.devices['inverters']['inv1']['profile_adjustment']
        adjustment.update({'dc_to_ac_efficiency': 0.96, 'ac_to_dc_efficiency': 0})
        document = deepcopy(self.eos.profiles['inverter']['generic-hybrid'][0])
        document['dc_to_ac_efficiency']['efficiency'] = [0.92, 0.93]
        document['ac_to_dc_efficiency']['efficiency'] = [0.91, 0.92]
        answer = await self.service.async_request({'op': 'save', 'device_type': 'inverter', 'device_id': 'inv1', 'document': document, 'name': 'inv1-hybrid',
                                                    'base': {'profile': 'generic-hybrid', 'revision': None}})
        # The 0 for the AC to DC direction is the switch for AC charging, not an efficiency: it stays.
        self.assertEqual((answer['status'], answer['removed']), ('saved', ['dc_to_ac_efficiency']))
        self.assertEqual((adjustment['dc_to_ac_efficiency'], adjustment['ac_to_dc_efficiency']), (None, 0))
        self.assertIs(self.eos.profiles['inverter']['inv1-hybrid'][0]['scale_efficiency_curves'], True)

    async def test_the_standby_power_of_an_own_inverter_profile_may_be_zero_but_not_negative(self):
        document = {**self.eos.profiles['inverter']['generic-hybrid'][0], 'standby_power_w': 0}
        base = {'op': 'save', 'device_type': 'inverter', 'device_id': 'inv1', 'name': 'inv1-hybrid', 'base': {'profile': 'generic-hybrid', 'revision': None}}
        refused = await self.service.async_request({**base, 'document': {**document, 'standby_power_w': -1}})
        self.assertEqual((refused['status'], refused['reason']), ('rejected', 'invalid_document'))
        self.assertEqual(self.eos.writes(), [])
        answer = await self.service.async_request({**base, 'document': document})
        self.assertEqual((answer['status'], answer['created']), ('saved', True))
        stored = self.eos.profiles['inverter']['inv1-hybrid'][0]
        # Only the standby power changed, so the curves keep their scaling.
        self.assertEqual((stored['standby_power_w'], stored['scale_efficiency_curves']), (0, True))


class SameNameTests(ProfileServiceCase):
    """Saving a profile under its own name changes it for every device that uses the name: only after confirmation."""

    def setUp(self):
        super().setUp()
        self.eos.profiles['battery']['shared'] = ({**LFP, 'battery_model': 'Shared'}, 'user')
        for device in self.eos.devices['batteries'].values():
            device['battery_profile'] = 'shared'

    def edited(self):
        document = deepcopy(self.eos.profiles['battery']['shared'][0])
        document['charge_efficiency']['efficiency'] = [0.8, 0.8, 0.8]
        return document

    async def revision(self):
        return (await self.document('battery', 'bat_a'))['revision']

    async def same_name(self, **values):
        return await self.service.async_request({'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a', 'document': self.edited(), 'name': 'shared',
                                                  'base': {'profile': 'shared', 'revision': await self.revision()}, **values})

    async def test_a_profile_other_devices_use_is_not_changed_without_confirmation(self):
        answer = await self.same_name()
        self.assertEqual(answer, {'status': 'rejected', 'reason': 'shared_unconfirmed'})
        self.assertEqual(self.eos.writes(), [])

    async def test_with_confirmation_it_changes_in_place_for_every_device_that_uses_it(self):
        answer = await self.same_name(overwrite=True)
        self.assertEqual(answer, {'status': 'saved', 'profile': 'shared', 'created': False})
        self.assertEqual(self.eos.profiles['battery']['shared'][0]['charge_efficiency']['efficiency'], [0.8, 0.8, 0.8])
        self.assertEqual({device['battery_profile'] for device in self.eos.devices['batteries'].values()}, {'shared'})

    async def test_the_user_profile_that_hides_a_packaged_one_is_confirmed_too_and_a_packaged_profile_alone_is_never_replaced(self):
        self.eos.profiles['inverter']['generic-hybrid'] = ({**HYBRID, 'inverter_model': 'Mine'}, 'user')
        base = {'op': 'save', 'device_type': 'inverter', 'device_id': 'inv1', 'document': {**HYBRID, 'inverter_model': 'Mine, edited'}, 'name': 'generic-hybrid',
                'base': {'profile': 'generic-hybrid', 'revision': (await self.document('inverter', 'inv1'))['revision']}}
        self.assertEqual(await self.service.async_request(base), {'status': 'rejected', 'reason': 'shared_unconfirmed'})
        self.assertEqual((await self.service.async_request({**base, 'overwrite': True}))['status'], 'saved')
        self.assertEqual(self.eos.profiles['inverter']['generic-hybrid'][0]['inverter_model'], 'Mine, edited')
        # A profile EOS only ships cannot be replaced under its name.
        self.assertEqual(await self.save(name='generic-lfp', overwrite=True, base={'profile': 'shared', 'revision': await self.revision()}),
                         {'status': 'rejected', 'reason': 'name_packaged'})


class DeleteTests(ProfileServiceCase):
    """The user file that replaces a packaged profile is removed only after confirmation; the package version applies again."""

    def setUp(self):
        super().setUp()
        self.eos.profiles['inverter']['generic-hybrid'] = ({**HYBRID, 'inverter_model': 'Mine'}, 'user')
        self.eos.devices['inverters']['inv1']['profile_adjustment']['ac_to_dc_efficiency'] = 0.9

    async def delete(self, **values):
        return await self.service.async_request({'op': 'delete', 'device_type': 'inverter', 'device_id': 'inv1', 'profile': 'generic-hybrid', 'confirm': True, **values})

    def deletions(self):
        return [call for call in self.eos.calls if call[0] == 'DELETE']

    async def test_an_override_is_deleted_after_confirmation_and_the_package_version_is_back(self):
        answer = await self.delete()
        self.assertEqual(answer, {'status': 'saved', 'profile': 'generic-hybrid', 'created': False})
        self.assertEqual(self.deletions(), [('DELETE', '/v1/profile/inverter/generic-hybrid', None)])
        self.assertEqual(self.eos.profiles['inverter']['generic-hybrid'], (HYBRID, 'package'))
        shown = await self.document('inverter', 'inv1')
        self.assertEqual((shown['entry']['source'], shown['document']['inverter_model']), ('package', 'Generic hybrid'))
        # The single values of the device are not touched unless asked for.
        self.assertEqual(self.eos.devices['inverters']['inv1']['profile_adjustment']['ac_to_dc_efficiency'], 0.9)

    async def test_without_the_confirmation_nothing_is_deleted(self):
        for values in ({'confirm': False}, {'confirm': 'yes'}, {'confirm': None}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                await self.delete(**values)
        with self.assertRaises(ValueError):
            await self.service.async_request({'op': 'delete', 'device_type': 'inverter', 'device_id': 'inv1', 'profile': 'generic-hybrid'})
        self.assertEqual(self.deletions(), [])

    async def test_the_single_values_can_be_removed_in_the_same_step_to_reset_the_device(self):
        answer = await self.delete(clear=['ac_to_dc_efficiency'])
        self.assertEqual(answer['status'], 'saved')
        self.assertIsNone(self.eos.devices['inverters']['inv1']['profile_adjustment']['ac_to_dc_efficiency'])
        self.assertEqual(self.eos.persisted, 1)

    async def test_only_the_override_of_a_packaged_profile_of_the_device_itself_can_be_deleted(self):
        self.eos.profiles['inverter']['only-mine'] = ({**HYBRID}, 'user')
        self.eos.devices['inverters']['inv1']['inverter_profile'] = 'only-mine'
        self.assertEqual(await self.delete(profile='only-mine'), {'status': 'rejected', 'reason': 'delete_refused'})
        self.eos.devices['inverters']['inv1']['inverter_profile'] = 'generic-hybrid'
        self.eos.profiles['inverter']['generic-hybrid'] = (HYBRID, 'package')
        self.assertEqual(await self.delete(), {'status': 'rejected', 'reason': 'delete_refused'})
        self.assertEqual(await self.delete(profile='only-mine'), {'status': 'rejected', 'reason': 'device_changed'})
        self.assertEqual(self.deletions(), [])

    async def test_an_eos_that_refuses_the_deletion_is_reported_with_its_message(self):
        self.eos.fail['DELETE', '/v1/profile/inverter/generic-hybrid'] = http_error(409, 'Profile in use')
        answer = await self.delete()
        self.assertEqual(answer, {'status': 'rejected', 'reason': 'eos_rejected', 'detail': 'Profile in use'})
        self.assertEqual(self.eos.profiles['inverter']['generic-hybrid'][1], 'user')

    async def test_a_deletion_is_a_write_and_follows_the_switch_for_the_read_mode(self):
        self.coordinator.app.armed = False
        with patch.object(module, 'WRITE_NEEDS_CONTROL', True):
            self.assertEqual(await self.delete(), {'status': 'rejected', 'reason': 'read_mode'})
        self.assertEqual(self.deletions(), [])


class RequestShapeTests(unittest.TestCase):
    def test_only_known_operations_and_keys_are_accepted(self):
        for values in ({}, {'op': 'remove'}, {'op': 'overview', 'device_id': 'x'}, {'op': 'document', 'device_type': 'toaster', 'device_id': 'x'},
                       {'op': 'document', 'device_type': 'battery', 'device_id': '../x'}, 'overview', None):
            with self.subTest(values=values), self.assertRaises(ValueError):
                validated(values)

    def test_a_save_names_exactly_one_thing_to_store(self):
        base = {'op': 'save', 'device_type': 'battery', 'device_id': 'bat_a'}
        for extra in ({}, {'document': {}, 'profile': 'a'}, {'document': {}, 'preset': 'a'}, {'document': []}, {'profile': '../a'},
                      {'document': {}, 'clear': ['nominal_capacity_wh']}, {'document': {}, 'name': 5}, {'document': {}, 'overwrite': 1},
                      {'document': {}, 'base': {'other': 'x'}}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validated({**base, **extra})
        self.assertEqual(validated({**base, 'document': {}})['clear'], [])
        heat = {'op': 'save', 'device_type': 'heat_pump', 'device_id': 'hp1'}
        for extra in ({}, {'document': {}, 'preset': 'a'}, {'profile': 'a'}, {'document': {}, 'clear': ['charge_efficiency']}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validated({**heat, **extra})
        self.assertEqual(validated({**heat, 'preset': 'aira_6'})['preset'], 'aira_6')

    def test_a_huge_document_is_refused(self):
        with self.assertRaises(ValueError):
            validated({'op': 'save', 'device_type': 'battery', 'device_id': 'a', 'document': {'x': 'y' * module.MAX_DOCUMENT_BYTES}})
