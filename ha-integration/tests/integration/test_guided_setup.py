"""Guided first setup against a fake EOS: address, measurements, site, PV, tariff, devices, plan check."""
from contextlib import ExitStack
from ipaddress import ip_address
import json
from unittest.mock import AsyncMock, patch

import probatio as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import InvalidData
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from custom_components.eos_energiezentrale.bridge.configuration import ENTRY_VERSION, entry_options
from custom_components.eos_energiezentrale.bridge.discovery import async_announced, async_follow_announcements
from custom_components.eos_energiezentrale.config_flow import ConfigFlow, URL_CANDIDATES
from custom_components.eos_energiezentrale.const import DOMAIN
from custom_components.eos_energiezentrale.energy.eos import guided
from custom_components.eos_energiezentrale.flow.device_pages import MODES
from custom_components.eos_energiezentrale.flow.energy_prefs import suggestions
from helpers.common import ROOT as PROJECT
from helpers.eos_setup import Backend
from helpers.forms import form_fields, suggested
from helpers.homeassistant import HomeAssistantCase

ROOT = 'custom_components.eos_energiezentrale.'
ROOT_DIR = PROJECT / 'custom_components/eos_energiezentrale/translations'
REQUESTS = ('energy.eos.setup.request', 'energy.eos.guided.request', 'config_flow.request', 'bridge.discovery.request',
            'energy.sdk.http.request')
MANIFEST = json.loads((PROJECT / 'custom_components/eos_energiezentrale/manifest.json').read_text(encoding='utf-8'))
DASHBOARD = {'energy_sources': [
    {'type': 'grid', 'stat_energy_from': 'sensor.grid_import_kwh', 'stat_rate': 'sensor.grid_power',
     'number_energy_price_export': 0.082},
    {'type': 'solar', 'stat_energy_from': 'sensor.pv_kwh', 'stat_rate': 'sensor.pv_power'},
    {'type': 'battery', 'stat_energy_from': 'sensor.bat_out', 'stat_energy_to': 'sensor.bat_in',
     'stat_rate': 'sensor.battery_power', 'stat_soc': 'sensor.battery_soc', 'capacity': 10.2},
    {'type': 'home', 'stat_energy_to': 'sensor.home_kwh', 'stat_rate': 'sensor.home_power'},
    {'type': 'solar', 'stat_energy_from': 'external:solar', 'stat_rate': 'external:rate'}],
    'device_consumption': []}
EOS_ID = '5f0c2a9e-3b7d-4c1e-9a62-0d8f4e7b1c35'
GENERIC = {'soc': 'sensor.battery_soc', 'charge_power': 'sensor.charge', 'discharge_power': 'sensor.discharge',
           'mode': 'input_select.battery', 'charge_limit': 'input_number.charge', 'discharge_limit': 'input_number.discharge',
           'soc_scale': 'percent'}


class GuidedSetup(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.hass.config.latitude, self.hass.config.longitude = 48.1, 11.6
        self.hass.config.time_zone = 'Europe/Berlin'
        for entity, value in (('sensor.grid_power', 300), ('sensor.pv_power', 2000), ('sensor.home_power', 900),
                              ('sensor.battery_power', 0), ('sensor.battery_soc', 55)):
            self.hass.states.async_set(entity, value, {'unit_of_measurement': '%' if 'soc' in entity else 'W'})
        self.backend = Backend()
        stack = ExitStack()
        for target in REQUESTS:
            stack.enter_context(patch(ROOT + target, side_effect=self.backend.request))
        stack.enter_context(patch(ROOT + 'flow.energy_prefs.async_preferences', new=AsyncMock(return_value=DASHBOARD)))
        stack.enter_context(patch('homeassistant.config_entries._async_get_flow_handler', new=AsyncMock(return_value=ConfigFlow)))
        # As the manifest says; the test does not load the integration through the loader.
        stack.enter_context(patch('homeassistant.config_entries._support_single_config_entry_only',
                                  new=AsyncMock(return_value=MANIFEST.get('single_config_entry', False))))
        stack.enter_context(patch.object(self.hass.config_entries, 'async_setup', new=AsyncMock(return_value=True)))
        self.addCleanup(stack.close)
        self.manager = self.hass.config_entries.flow

    async def without_entry(self):
        """A Home Assistant without an entry yet: the entry of the test case would end the first setup."""
        if self.hass.config_entries.async_get_entry(self.entry.entry_id):
            # The integration's own clean-up of a removed entry is not part of these tests.
            with patch.object(type(self.entry), 'async_remove', new=AsyncMock()):
                await self.hass.config_entries.async_remove(self.entry.entry_id)

    async def start(self):
        await self.without_entry()
        return await self.manager.async_init(DOMAIN, context={'source': 'user', 'language': 'de'})

    async def discover(self, *addresses, port=8503, name='EOS (keller)', **properties):
        """EOS announced via mDNS as Home Assistant reports it (``server/mdns.py`` of EOS)."""
        addresses = [ip_address(address) for address in addresses or ('192.0.2.20',)]
        properties = {'version': '0.4.0', 'path': '/v1', 'eosdash_port': '8504', 'id': EOS_ID, **properties}
        info = ZeroconfServiceInfo(ip_address=addresses[0], ip_addresses=addresses, port=port,
                                   hostname='eos-5f0c2a9e.local.', type='_akkudoktor-eos._tcp.local.',
                                   name=name + '._akkudoktor-eos._tcp.local.',
                                   properties={key: value for key, value in properties.items() if value is not None})
        return await self.manager.async_init(DOMAIN, context={'source': 'zeroconf', 'language': 'de'}, data=info)

    async def step(self, result, values=None):
        return await self.manager.async_configure(result['flow_id'], values)

    async def until_house(self):
        result = await self.start()
        return await self.step(result, {'eos_url': 'http://eos:8503'})

    async def through_pv(self, result):
        """From the house page: location, "Hast du eine PV-Anlage?" yes and two roof areas."""
        result = await self.step(result, {'pv_entity': 'sensor.pv_power', 'grid_entity': 'sensor.grid_power',
                                          'house_entity': 'sensor.home_power'})
        self.assertEqual(result['step_id'], 'site')
        result = await self.step(result, {'location': {'latitude': 48.1, 'longitude': 11.6}, 'annual_kwh': 4500})
        self.assertEqual((result['type'], result['step_id']), ('menu', 'has_pv'))
        result = await self.step(result, {'next_step_id': 'has_pv_yes'})
        self.assertEqual(result['step_id'], 'pv')
        result = await self.step(result, {'kwp': 8.5, 'direction': 'south', 'tilt': 35, 'more': True})
        self.assertEqual((result['step_id'], result['description_placeholders']['planes']), ('pv', '8.5 kWp 180°'))
        return await self.step(result, {'kwp': 4, 'direction': 'west', 'tilt': 20, 'more': False})

    async def through_devices(self, result, *kinds):
        """The questions for storage, vehicle and appliances; ``kinds`` are added once, the others answered no."""
        adders = {'storage': self.add_storage, 'vehicle': self.add_vehicle, 'appliance': self.add_appliance}
        for kind in ('storage', 'vehicle', 'appliance'):
            self.assertEqual((result['type'], result['step_id']), ('menu', f'has_{kind}'))
            if kind in kinds:
                result = await adders[kind](result)
                self.assertEqual((result['type'], result['step_id']), ('menu', f'more_{kind}'))
                result = await self.step(result, {'next_step_id': f'more_{kind}_no'})
            else:
                result = await self.step(result, {'next_step_id': f'has_{kind}_no'})
        return result

    async def through_tariff(self, result, kind='fixed', devices=()):
        """From the house page to the summary: PV, the devices (``devices``), price, §14a and feed-in."""
        result = await self.through_devices(await self.through_pv(result), *devices)
        self.assertEqual((result['type'], result['step_id']), ('menu', 'tariff'))
        result = await self.step(result, {'next_step_id': 'tariff_' + kind})
        if kind == 'fixed':
            result = await self.step(result, {'price_ct': 32.5})
        else:
            result = await self.step(result, {'bidding_zone': 'DE-LU', 'fee_ct': 18, 'vat_percent': 19})
        self.assertEqual((result['type'], result['step_id']), ('menu', 'grid_fee'))
        result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        self.assertEqual((result['type'], result['step_id']), ('menu', 'feedin'))
        result = await self.step(result, {'next_step_id': 'feedin_fixed'})
        # The feed-in tariff of the energy dashboard is offered.
        self.assertEqual(next(key for key in result['data_schema'].schema if str(key) == 'price_ct').default(), 8.2)
        result = await self.step(result, {'price_ct': 8.2})
        self.assertEqual(result['step_id'], 'summary')
        return result

    async def add_storage(self, result, topology='separate'):
        result = await self.step(result, {'next_step_id': 'storage_user'})
        self.assertEqual((result['type'], result['step_id']), ('menu', 'storage_topology'))
        result = await self.step(result, {'next_step_id': f'storage_topology_{topology}'})
        self.assertEqual(result['step_id'], 'storage_user')
        # The dashboard battery belongs to no known integration: the storage through Home Assistant.
        self.assertEqual(next(key for key in result['data_schema'].schema if str(key) == 'plugin').default(), 'generic')
        result = await self.step(result, {'plugin': 'generic'})
        self.assertEqual(result['step_id'], 'storage_basics')
        fields = form_fields(result)
        # Battery of the energy dashboard; the name is offered.
        self.assertEqual(suggested(fields['capacity_kwh'][0]), 10.2)
        self.assertEqual(suggested(fields['name'][0]), 'Hausspeicher')
        result = await self.step(result, {'name': 'Keller', 'capacity_kwh': 10.2, 'charge_kw': 5, 'discharge_kw': 5})
        self.assertEqual(result['step_id'], 'storage_measurements')
        shown = form_fields(result)
        self.assertEqual(suggested(shown['soc'][0]), 'sensor.battery_soc')
        # Only the battery at the top; PV and grid come from the house page, the storage inverter's are collapsed.
        # A hybrid inverter's PV and AC power belong to the storage.
        self.assertEqual({str(key) for key in result['data_schema'].schema},
                         {'soc', 'charge_power', 'discharge_power', 'advanced', 'inverter_values',
                          *(('solar', 'inverter_ac') if topology == 'hybrid' else ())})
        self.assertEqual({key: suggested(shown[key][0]) for key in ('solar', 'inverter_ac', 'grid')},
                         dict.fromkeys(('solar', 'inverter_ac', 'grid')))
        result = await self.step(result, {key: GENERIC[key] for key in ('soc', 'charge_power', 'discharge_power')}
                                 | {'inverter_values': {'grid_source': False}})
        # The generic battery has one way of control: its page follows without a menu.
        self.assertEqual(result['step_id'], 'storage_control_modes')
        result = await self.step(result, {key: GENERIC[key] for key in ('mode', 'charge_limit', 'discharge_limit')}
                                 | {'grid_charge_supported': True, 'grid_discharge_supported': False})
        self.assertEqual(result['step_id'], 'storage_mode_map')
        return await self.step(result, {mode: mode for mode in MODES})

    async def add_vehicle(self, result):
        result = await self.step(result, {'next_step_id': 'vehicle_user'})
        result = await self.step(result, {'name': 'E-Auto', 'capacity_kwh': 60})
        self.assertEqual(result['step_id'], 'vehicle_measurements')
        result = await self.step(result, {'soc_scale': 'percent'})
        self.assertEqual(result['step_id'], 'vehicle_wallbox')
        result = await self.step(result, {'wallbox_type': 'goe_http_v2'})
        self.assertEqual(result['step_id'], 'vehicle_control')
        resource = next(value for key, value in result['data_schema'].schema.items() if str(key) == 'resource')
        self.assertEqual(resource.config['options'], ['ev1'])
        return await self.step(result, {'url': 'http://charger.local', 'max_current_a': 16,
                                        'max_phases': '3', 'resource': 'ev1'})

    async def add_appliance(self, result):
        result = await self.step(result, {'next_step_id': 'appliance_user'})
        for step, values in (('appliance_user', {'kind': 'dishwasher', 'name': 'Spülmaschine'}),
                             ('appliance_measurements', {'energy_kwh': 1.2, 'duration_min': 120}),
                             ('appliance_window', {'window_start': '08:00:00', 'window_end': '20:00:00', 'repeat': 'request'}),
                             ('appliance_control', {'entity': 'input_boolean.dishwasher', 'auto': False})):
            self.assertEqual(result['step_id'], step)
            result = await self.step(result, values)
        return result

    async def apply(self, result):
        self.assertEqual(result['step_id'], 'summary')
        result = await self.step(result, {})
        self.assertEqual((result['type'], result['progress_action']), ('progress', 'apply'))
        await self.hass.async_block_till_done()
        # Home Assistant moves on by itself once the task is done; the next call shows the result.
        self.assertEqual(self.manager.async_get(result['flow_id'])['step_id'], 'result')
        return await self.step(result)

    def dump(self, name):
        """The EOS configuration of a walk, for checking it against EOS's own ``SettingsEOS`` (EOS_CONFIG_DUMP)."""
        import os
        folder = os.environ.get('EOS_CONFIG_DUMP')
        if folder:
            with open(os.path.join(folder, f'{name}.json'), 'w', encoding='utf-8') as handle:
                json.dump(self.backend.current, handle)

    async def site(self):
        result = await self.step(await self.until_house(), {'pv_entity': 'sensor.pv_power', 'grid_entity': 'sensor.grid_power',
                                                            'house_entity': 'sensor.home_power'})
        return await self.step(result, {'location': {'latitude': 48.1, 'longitude': 11.6}, 'annual_kwh': 4500})

    async def prices(self, result, feedin=True):
        self.assertEqual(result['step_id'], 'tariff')
        result = await self.step(await self.step(result, {'next_step_id': 'tariff_fixed'}), {'price_ct': 32.5})
        result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        if feedin:
            self.assertEqual(result['step_id'], 'feedin')
            result = await self.step(await self.step(result, {'next_step_id': 'feedin_fixed'}), {'price_ct': 8.2})
        self.assertEqual(result['step_id'], 'summary')
        return result

    async def finished(self, result, name):
        result = await self.apply(result)
        self.assertEqual(result['step_id'], 'result', result.get('description_placeholders'))
        self.assertEqual((await self.step(result, {}))['type'], 'create_entry')
        self.dump(name)
        return self.backend.current

    def created_entry(self, unique_id=DOMAIN):
        return next(entry for entry in self.hass.config_entries.async_entries(DOMAIN) if entry.unique_id == unique_id)


class Address(GuidedSetup):
    async def test_the_first_step_asks_only_the_address_and_finds_eos(self):
        self.backend.hosts = {'localhost'}
        result = await self.start()
        self.assertEqual(result['step_id'], 'user')
        fields = {str(key): key for key in result['data_schema'].schema}
        self.assertEqual(set(fields), {'eos_url'})
        self.assertEqual(fields['eos_url'].description, {'suggested_value': 'http://localhost:8503'})
        probed = {path for method, path, _ in self.backend.calls}
        self.assertEqual(probed, {'/v1/health'})
        self.assertEqual(len(self.backend.calls), len(URL_CANDIDATES))

    async def test_without_an_answering_eos_the_address_stays_empty_and_errors_are_plain(self):
        self.backend.hosts = set()
        result = await self.start()
        fields = {str(key): key for key in result['data_schema'].schema}
        # An address where nothing answers would look like a found EOS.
        self.assertFalse(fields['eos_url'].description)
        self.assertIs(fields['eos_url'].default, vol.UNDEFINED)
        result = await self.step(result, {'eos_url': 'http://192.0.2.10:8503'})
        self.assertEqual(result['errors'], {'base': 'cannot_connect'})
        self.backend.hosts = None
        with patch(ROOT + 'bridge.discovery.request', return_value={'title': 'Some other server'}):
            result = await self.step(result, {'eos_url': 'http://192.0.2.10:8503'})
        self.assertEqual(result['errors'], {'base': 'not_eos'})

    async def test_measurements_are_suggested_from_the_energy_dashboard(self):
        found = suggestions(self.hass, DASHBOARD)
        self.assertEqual(found, {'grid_entity': 'sensor.grid_power', 'feedin_ct': 8.2, 'pv_entity': 'sensor.pv_power',
                                 'battery_power': 'sensor.battery_power', 'battery_soc': 'sensor.battery_soc',
                                 'battery_capacity_kwh': 10.2, 'house_entity': 'sensor.home_power',
                                 'house_entities': ['sensor.battery_power', 'sensor.battery_soc', 'sensor.grid_power',
                                                    'sensor.home_power', 'sensor.pv_power']})
        result = await self.until_house()
        self.assertEqual(result['step_id'], 'house')
        fields = {str(key): key for key in result['data_schema'].schema}
        self.assertEqual({key: fields[key].description['suggested_value'] for key in fields},
                         {'pv_entity': 'sensor.pv_power', 'grid_entity': 'sensor.grid_power', 'house_entity': 'sensor.home_power'})
        self.assertEqual(suggestions(self.hass, None), {})


class StorageCapacity(GuidedSetup):
    """The size of the storage: suggested only from what Home Assistant knows of the battery."""

    def battery(self, **fields):
        source = {'type': 'battery', 'stat_energy_from': 'sensor.bat_out', 'stat_energy_to': 'sensor.bat_in',
                  'stat_rate': 'sensor.battery_power', 'stat_soc': 'sensor.battery_soc', **fields}
        return {'energy_sources': [source]}

    def test_every_sensor_of_a_dashboard_source_belongs_to_the_house(self):
        self.hass.states.async_set('sensor.bat_rate', '-300', {'unit_of_measurement': 'W'})
        found = suggestions(self.hass, self.battery(stat_rate=None, power_config={'stat_rate_inverted': 'sensor.bat_rate'}))
        self.assertEqual(found['house_entities'], ['sensor.bat_rate', 'sensor.battery_soc'])

    def test_the_capacity_is_the_one_the_energy_dashboard_names(self):
        self.hass.states.async_set('sensor.bat_capacity', '10240', {'unit_of_measurement': 'Wh'})
        self.hass.states.async_set('sensor.bat_capacity_kwh', '9.6', {'unit_of_measurement': 'kWh'})
        for fields, expected in (({'capacity': 10.2}, 10.2), ({'entity_capacity': 'sensor.bat_capacity'}, 10.24),
                                 ({'entity_capacity': 'sensor.bat_capacity_kwh'}, 9.6)):
            with self.subTest(fields=fields):
                self.assertEqual(suggestions(self.hass, self.battery(**fields)).get('battery_capacity_kwh'), expected)

    def test_an_implausible_or_unknown_capacity_is_not_suggested(self):
        self.hass.states.async_set('sensor.bat_unknown', 'unknown', {'unit_of_measurement': 'kWh'})
        self.hass.states.async_set('sensor.bat_percent', '77', {'unit_of_measurement': '%'})
        self.hass.states.async_set('sensor.bat_no_unit', '77', {})
        for fields in ({}, {'capacity': 10000}, {'capacity': 0.05}, {'capacity': '10'}, {'entity_capacity': 'sensor.bat_unknown'},
                       {'entity_capacity': 'sensor.bat_percent'}, {'entity_capacity': 'sensor.bat_no_unit'},
                       {'entity_capacity': 'sensor.missing'}):
            with self.subTest(fields=fields):
                self.assertNotIn('battery_capacity_kwh', suggestions(self.hass, self.battery(**fields)))

    async def test_without_a_known_capacity_the_field_is_empty_and_must_be_filled(self):
        with patch(ROOT + 'flow.energy_prefs.async_preferences', new=AsyncMock(return_value=self.battery())):
            result = await self.through_pv(await self.until_house())
            result = await self.step(result, {'next_step_id': 'storage_user'})
            result = await self.step(result, {'next_step_id': 'storage_topology_separate'})
            result = await self.step(result, {'plugin': 'generic'})
        self.assertEqual(result['step_id'], 'storage_basics')
        marker, _ = form_fields(result)['capacity_kwh']
        self.assertIsInstance(marker, vol.Required)
        self.assertIsNone(suggested(marker))
        with self.assertRaises(InvalidData) as raised:
            await self.step(result, {'name': 'Keller', 'charge_kw': 5, 'discharge_kw': 5})
        self.assertEqual(set(raised.exception.schema_errors), {'capacity_kwh'})
        for language in ('de', 'en', 'es'):
            strings = json.loads((ROOT_DIR / f'{language}.json').read_text(encoding='utf-8'))
            with self.subTest(language=language):
                for step in (strings['config']['step']['storage_basics'],
                             strings['config_subentries']['storage']['step']['basics']):
                    self.assertIn('10 kWh', step['data_description']['capacity_kwh'])


class Discovery(GuidedSetup):
    """EOS found via zeroconf: one card, the address filled in, a known EOS kept up to date."""

    async def test_a_discovered_eos_is_offered_with_its_name_and_leads_into_the_setup(self):
        await self.without_entry()
        result = await self.discover()
        self.assertEqual((result['type'], result['step_id']), ('form', 'zeroconf_confirm'))
        self.assertEqual(result['description_placeholders'],
                         {'name': 'EOS (keller)', 'version': '0.4.0', 'url': 'http://192.0.2.20:8503'})
        progress = self.manager.async_get(result['flow_id'])
        self.assertEqual(progress['context']['title_placeholders'], {'name': 'EOS (keller)'})
        self.assertEqual(progress['context']['unique_id'], EOS_ID)
        self.assertEqual(self.backend.calls, [('GET', '/v1/health', None)])
        # Confirmed: the address step is skipped, the setup goes on with the measurements.
        result = await self.step(result, {})
        self.assertEqual(result['step_id'], 'house')
        result = await self.through_tariff(result)
        result = await self.step(await self.apply(result), {})
        self.assertEqual(result['type'], 'create_entry')
        entry = self.created_entry(EOS_ID)
        self.assertEqual(entry_options(entry)['eos_url'], 'http://192.0.2.20:8503')
        # Found again after the setup: nothing new to offer, and no second entry by hand ("Add hub" is hidden).
        self.assertEqual((await self.discover())['reason'], 'single_instance_allowed')
        self.assertEqual(len(self.hass.config_entries.async_entries(DOMAIN)), 1)
        self.assertEqual((await self.manager.async_init(DOMAIN, context={'source': 'user'}))['reason'],
                         'single_instance_allowed')

    async def test_announced_texts_cannot_bring_markdown_into_the_card(self):
        await self.without_entry()
        result = await self.discover(name='EOS [keller](http://192.0.2.99) *x*',
                                     version='0.4.0 [update](http://192.0.2.99)')
        self.assertEqual(result['description_placeholders']['version'], '?')
        self.assertEqual(result['description_placeholders']['name'], 'EOS keller(http192.0.2.99) x')

    async def test_the_address_prefers_ipv4_and_brackets_ipv6(self):
        await self.without_entry()
        result = await self.discover('2001:db8::20', '192.0.2.20', port=9000)
        self.assertEqual(result['description_placeholders']['url'], 'http://192.0.2.20:9000')
        self.manager.async_abort(result['flow_id'])
        result = await self.discover('2001:db8::20')
        self.assertEqual(result['description_placeholders']['url'], 'http://[2001:db8::20]:8503')

    async def test_an_eos_that_does_not_answer_or_has_no_id_is_not_offered(self):
        await self.without_entry()
        self.backend.hosts = {'192.0.2.99'}
        self.assertEqual((await self.discover())['reason'], 'cannot_connect')
        self.backend.hosts = None
        with patch(ROOT + 'bridge.discovery.request', return_value={'title': 'Some other server'}):
            self.assertEqual((await self.discover())['reason'], 'not_eos')
        for missing in (None, '', 'id with [a link](http://192.0.2.99)'):
            with self.subTest(id=missing):
                self.assertEqual((await self.discover(id=missing))['reason'], 'missing_id')
        self.assertEqual(self.manager.async_progress_by_handler(DOMAIN), [])

    async def test_an_ignored_eos_stays_hidden(self):
        await self.without_entry()
        result = await self.manager.async_init(DOMAIN, context={'source': 'ignore'},
                                               data={'unique_id': EOS_ID, 'title': 'EOS (keller)'})
        self.assertEqual(result['type'], 'create_entry')
        self.assertEqual((await self.discover())['reason'], 'single_instance_allowed')
        # Hidden is not set up: the manual setup still works.
        self.assertEqual((await self.start())['step_id'], 'user')

    async def test_the_manual_setup_takes_the_address_of_a_discovered_eos(self):
        await self.without_entry()
        discovered = await self.discover()
        calls = len(self.backend.calls)
        result = await self.start()
        fields = {str(key): key for key in result['data_schema'].schema}
        self.assertEqual(fields['eos_url'].description, {'suggested_value': 'http://192.0.2.20:8503'})
        # Known from the discovery: no search of the usual addresses.
        self.assertEqual(len(self.backend.calls), calls)
        result = await self.step(result, {'eos_url': 'http://192.0.2.20:8503'})
        self.assertEqual(result['step_id'], 'house')
        result = await self.through_tariff(result)
        result = await self.step(await self.apply(result), {})
        self.assertEqual(result['type'], 'create_entry')
        self.assertEqual(self.created_entry(EOS_ID).data['eos_url'], 'http://192.0.2.20:8503')
        # The card of the discovery is gone.
        self.assertIsNone(next((flow for flow in self.manager.async_progress_by_handler(DOMAIN)
                                if flow['flow_id'] == discovered['flow_id']), None))


class RunningEntry(GuidedSetup):
    """One entry only: Home Assistant hides "Add hub" and runs no discovery flow; the entry follows its EOS."""

    def info(self, *addresses, port=8503, **properties):
        addresses = [ip_address(address) for address in addresses or ('192.0.2.20',)]
        return ZeroconfServiceInfo(ip_address=addresses[0], ip_addresses=addresses, port=port,
                                   hostname='eos-5f0c2a9e.local.', type='_akkudoktor-eos._tcp.local.',
                                   name='EOS (keller)._akkudoktor-eos._tcp.local.',
                                   properties={'version': '0.4.0', 'id': EOS_ID, **properties})

    def place(self, url, unique_id=EOS_ID, options=None):
        self.hass.config_entries.async_update_entry(self.entry, unique_id=unique_id,
                                                    data={**self.entry.data, 'eos_url': url},
                                                    options={'eos_url': url} if options is None else options)

    def test_the_manifest_allows_one_entry(self):
        # Home Assistant hides the add button of the integration page with this flag.
        self.assertIs(MANIFEST['single_config_entry'], True)

    async def test_with_an_entry_home_assistant_starts_no_discovery_flow(self):
        self.place('http://192.0.2.10:8503')
        self.assertEqual((await self.discover('192.0.2.20'))['reason'], 'single_instance_allowed')
        self.assertEqual(self.backend.calls, [])

    async def test_a_known_eos_on_a_new_address_updates_the_entry(self):
        self.place('http://192.0.2.10:8503')
        self.assertEqual(await async_announced(self.hass, self.entry, self.info('192.0.2.20')), 'moved')
        self.assertEqual((self.entry.data['eos_url'], self.entry.options['eos_url']),
                         ('http://192.0.2.20:8503', 'http://192.0.2.20:8503'))
        self.assertEqual(await async_announced(self.hass, self.entry, self.info('192.0.2.20')), 'unchanged')
        # A name such as homeassistant.local keeps working on a new address: it stays.
        self.place('http://eos.local:8503', options={})
        self.assertEqual(await async_announced(self.hass, self.entry, self.info('192.0.2.30')), 'unchanged')
        self.assertEqual(self.entry.data['eos_url'], 'http://eos.local:8503')
        # A new address where nothing answers, or another server, is not taken over.
        self.place('http://192.0.2.20:8503', options={})
        self.backend.hosts = set()
        self.assertEqual(await async_announced(self.hass, self.entry, self.info('192.0.2.30')), 'unreachable')
        self.backend.hosts = None
        with patch(ROOT + 'bridge.discovery.request', return_value={'title': 'Some other server'}):
            self.assertEqual(await async_announced(self.hass, self.entry, self.info('192.0.2.30')), 'unreachable')
        self.assertEqual(self.entry.data['eos_url'], 'http://192.0.2.20:8503')

    async def test_a_manually_set_up_eos_on_the_same_address_is_recognized(self):
        self.place('http://192.0.2.20:8503/', unique_id=DOMAIN, options={})
        self.assertEqual(await async_announced(self.hass, self.entry, self.info('192.0.2.20')), 'recognized')
        self.assertEqual((self.entry.unique_id, self.entry.data['eos_url']), (EOS_ID, 'http://192.0.2.20:8503/'))
        # Later address changes are followed.
        self.assertEqual(await async_announced(self.hass, self.entry, self.info('192.0.2.21')), 'moved')
        self.assertEqual(self.entry.data['eos_url'], 'http://192.0.2.21:8503')

    async def test_another_eos_or_an_announcement_without_id_changes_nothing(self):
        self.place('http://192.0.2.10:8503', unique_id=DOMAIN, options={})
        for info in (self.info('192.0.2.20'), self.info('192.0.2.20', id='other-eos'),
                     self.info('192.0.2.10', id='id with [a link](http://192.0.2.99)'), self.info('fe80::1')):
            with self.subTest(info=info.ip_addresses):
                self.assertIn(await async_announced(self.hass, self.entry, info), ('other', 'ignored'))
        self.assertEqual((self.entry.unique_id, self.entry.data['eos_url']), (DOMAIN, 'http://192.0.2.10:8503'))
        self.assertEqual(self.backend.calls, [])

    async def test_the_running_entry_browses_for_its_eos_and_stops_on_unload(self):
        from zeroconf import ServiceStateChange
        self.place('http://192.0.2.10:8503')
        browsers = []

        class Browser:
            def __init__(self, zc, service_type, handlers):
                self.service_type, self.handlers, self.cancelled = service_type, handlers, False
                browsers.append(self)

            async def async_cancel(self):
                self.cancelled = True

        class Service:
            def __init__(self, service_type, name):
                self.name = name

            async def async_request(self, zc, timeout):
                return True

        shared = AsyncMock(return_value=type('Shared', (), {'zeroconf': object()})())
        with patch('homeassistant.components.zeroconf.async_get_async_instance', new=shared), \
                patch('zeroconf.asyncio.AsyncServiceBrowser', Browser), patch('zeroconf.asyncio.AsyncServiceInfo', Service), \
                patch('homeassistant.components.zeroconf.discovery.info_from_service',
                      side_effect=lambda service: self.info('192.0.2.20')):
            # Without the zeroconf integration of Home Assistant nothing is browsed.
            await async_follow_announcements(self.hass, self.entry)
            self.assertEqual(browsers, [])
            self.hass.config.components.add('zeroconf')
            await async_follow_announcements(self.hass, self.entry)
            self.assertEqual(browsers[0].service_type, '_akkudoktor-eos._tcp.local.')
            browsers[0].handlers[0](zeroconf=None, service_type='_akkudoktor-eos._tcp.local.',
                                    name='EOS (keller)._akkudoktor-eos._tcp.local.', state_change=ServiceStateChange.Added)
            await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(self.entry.data['eos_url'], 'http://192.0.2.20:8503')
        await self.entry._async_process_on_unload(self.hass)
        await self.hass.async_block_till_done()
        self.assertTrue(browsers[0].cancelled)


class Plan(GuidedSetup):
    async def test_a_new_site_ends_with_a_valid_plan_for_every_device(self):
        result = await self.through_pv(await self.until_house())
        self.assertEqual(set(result['menu_options']), {'storage_user', 'has_storage_no'})
        result = await self.add_storage(result)
        self.assertEqual((result['step_id'], result['description_placeholders']['devices']), ('more_storage', 'Keller'))
        result = await self.step(result, {'next_step_id': 'more_storage_no'})
        result = await self.add_vehicle(result)
        result = await self.step(result, {'next_step_id': 'more_vehicle_no'})
        result = await self.add_appliance(result)
        result = await self.step(result, {'next_step_id': 'more_appliance_no'})
        self.assertEqual(result['step_id'], 'tariff')
        result = await self.step(result, {'next_step_id': 'tariff_fixed'})
        result = await self.step(result, {'price_ct': 32.5})
        result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        result = await self.step(await self.step(result, {'next_step_id': 'feedin_fixed'}), {'price_ct': 8.2})
        self.assertEqual(result['description_placeholders']['devices'], 'Keller, E-Auto, Spülmaschine')
        self.assertEqual((result['description_placeholders']['tariff'], result['description_placeholders']['feedin']),
                         ('Fester Preis, 32.5 ct/kWh', 'Feste Vergütung, 8.2 ct/kWh'))
        self.assertEqual(result['description_placeholders']['topology'], 'getrennt')
        result = await self.apply(result)
        self.assertEqual((result['type'], result['step_id']), ('form', 'result'))
        result = await self.step(result, {})
        self.assertEqual(result['type'], 'create_entry')
        # What EOS got: location, two planes, fixed price, feed-in, consumption, storage and vehicle.
        config = self.backend.current
        self.assertEqual((config['general']['latitude'], config['general']['longitude']), (48.1, 11.6))
        self.assertEqual([(row['peakpower'], row['surface_azimuth'], row['surface_tilt']) for row in config['pvforecast']['planes']],
                         [(8.5, 180, 35), (4, 270, 20)])
        self.assertEqual(config['elecprice']['provider'], 'ElecPriceFixed')
        self.assertEqual(config['load']['loadakkudoktor']['loadakkudoktor_year_energy_kwh'], 4500)
        self.assertEqual(set(config['devices']['batteries']), {'battery1'})
        self.assertEqual(set(config['devices']['electric_vehicles']), {'ev1'})
        self.assertTrue(config['devices']['inverters'])
        self.assertTrue(self.backend.saved)
        self.assertIn(('POST', '/v1/energy-management/run', {}), self.backend.calls)
        # The entry: global settings, devices as subentries, the appliance stored once it runs.
        entry = self.created_entry()
        self.assertEqual(entry.version, ENTRY_VERSION)
        self.assertEqual(sorted((s.subentry_type, s.title) for s in entry.subentries.values()),
                         [('appliance', 'Spülmaschine'), ('storage', 'Keller'), ('vehicle', 'E-Auto')])
        self.assertNotIn('devices', entry.data)
        options = entry_options(entry)
        self.assertEqual((options['eos_url'], options['pv_entity'], options['language'], options['eos_timeout_s']),
                         ('http://eos:8503', 'sensor.pv_power', 'auto', 10))
        self.assertEqual(json.loads(options['vehicles'])[0]['resource'], 'ev1')
        appliance = next(s for s in entry.subentries.values() if s.subentry_type == 'appliance')
        self.assertEqual(appliance.data['pending']['energy_wh'], 1200)

    async def test_a_dynamic_tariff_uses_the_exchange_price_with_surcharges(self):
        result = await self.through_tariff(await self.until_house(), 'dynamic')
        result = await self.apply(result)
        self.assertEqual(result['step_id'], 'result')
        config = self.backend.current
        self.assertEqual((config['elecprice']['provider'], config['elecprice']['energycharts']['bidding_zone']),
                         ('ElecPriceEnergyCharts', 'DE-LU'))
        self.assertEqual(config['elecfee']['elecfeefixed']['consumption_amt_kwh']['windows'][0]['value'], 0.18)
        # The integration reads the price from EOS: the setup sets no price sensor.
        result = await self.step(result, {})
        self.assertEqual(result['type'], 'create_entry')
        self.assertEqual(entry_options(self.created_entry())['price_entity'], '')

    async def failed(self, prepare):
        result = await self.through_tariff(await self.until_house(), devices=('storage',))
        prepare()
        return await self.apply(result)

    async def test_a_failed_planning_says_what_is_missing_and_how_to_go_on(self):
        def planning_fails():
            self.backend.run_failure = 422
            self.backend.run_detail = 'No pvforecast data for the location.'
        result = await self.failed(planning_fails)
        self.assertEqual((result['type'], result['step_id']), ('menu', 'result_failed'))
        reasons = result['description_placeholders']['reasons']
        self.assertIn('EOS konnte nicht planen.', reasons)
        self.assertIn('Die PV-Anlage fehlt', reasons)
        self.assertIn('Der Standort fehlt', reasons)
        self.assertIn('EOS: No pvforecast data for the location.', reasons)
        self.assertEqual(set(result['menu_options']), {'has_storage', 'site', 'has_pv', 'tariff', 'summary', 'finish'})
        # Fixed, then tried again.
        self.backend.run_failure = None
        result = await self.step(result, {'next_step_id': 'summary'})
        result = await self.apply(result)
        self.assertEqual(result['step_id'], 'result')

    async def test_a_device_without_instructions_is_named(self):
        result = await self.failed(lambda: setattr(self.backend, 'run_failure', 'skip:battery1'))
        self.assertIn('keine Anweisungen: battery', result['description_placeholders']['reasons'])
        result = await self.step(result, {'next_step_id': 'finish'})
        self.assertEqual(result['type'], 'create_entry')

    async def test_unreachable_eos_and_an_eos_without_plan_are_explained(self):
        for prepare, text in ((lambda: setattr(self.backend, 'hosts', set()), 'EOS antwortet nicht'),
                              (lambda: setattr(self.backend, 'run_failure', 503), 'Ist die Optimierung in EOS eingeschaltet?')):
            with self.subTest(text=text):
                self.backend.hosts = None
                self.backend.run_failure = None
                result = await self.failed(prepare)
                self.assertIn(text, result['description_placeholders']['reasons'])
                self.hass.config_entries.flow.async_abort(result['flow_id'])


class Buttons(GuidedSetup):
    """Home Assistant labels a form "Weiter" with ``last_step=False`` and "Absenden" only on the last one."""

    async def test_only_the_summary_and_the_result_finish_the_setup(self):
        shown = []
        step = self.step

        async def recorded(result, values=None):
            following = await step(result, values)
            if following['type'] == 'form':
                shown.append((following['step_id'], following['last_step']))
            return following
        self.step = recorded
        result = await self.start()
        shown.append((result['step_id'], result['last_step']))
        result = await self.through_tariff(await self.step(result, {'eos_url': 'http://eos:8503'}),
                                           devices=('storage', 'vehicle', 'appliance'))
        result = await self.apply(result)
        self.assertEqual(result['step_id'], 'result')
        finishing = {step_id for step_id, last in shown if last is not False}
        self.assertEqual(finishing, {'summary', 'result'}, shown)
        self.assertTrue(all(last is True for step_id, last in shown if step_id in finishing))
        self.assertGreaterEqual(len({step_id for step_id, _ in shown}), 18)


class Questions(GuidedSetup):
    """The first setup asks one question after the other instead of a menu of devices."""

    async def test_without_pv_there_are_no_planes_no_hybrid_question_and_no_feed_in(self):
        result = await self.step(await self.site(), {'next_step_id': 'has_pv_no'})
        self.assertEqual((result['type'], result['step_id']), ('menu', 'has_storage'))
        # Without PV the storage cannot share a device with it: the plugin is asked right away.
        result = await self.step(result, {'next_step_id': 'storage_user'})
        self.assertEqual((result['type'], result['step_id']), ('form', 'storage_user'))
        result = await self.step(result, {'plugin': 'generic'})
        result = await self.step(result, {'name': 'Keller', 'capacity_kwh': 10.2, 'charge_kw': 5, 'discharge_kw': 5})
        result = await self.step(result, {key: GENERIC[key] for key in ('soc', 'charge_power', 'discharge_power')})
        result = await self.step(result, {key: GENERIC[key] for key in ('mode', 'charge_limit', 'discharge_limit')}
                                 | {'grid_charge_supported': True, 'grid_discharge_supported': False})
        result = await self.step(result, {mode: mode for mode in MODES})
        self.assertEqual(result['step_id'], 'more_storage')
        for step in ('more_storage_no', 'has_vehicle_no', 'has_appliance_no'):
            result = await self.step(result, {'next_step_id': step})
        result = await self.prices(result, feedin=False)
        self.assertEqual((result['description_placeholders']['pv'], result['description_placeholders']['feedin'],
                          result['description_placeholders']['topology']), ('–', 'Keine Vergütung', 'getrennt'))
        config = await self.finished(result, 'no_pv')
        self.assertEqual(config['pvforecast'].get('planes') or [], [])
        self.assertEqual(config['feedintariff']['provider'], 'FeedInTariffFixed')
        self.assertEqual(window_values(config['feedintariff']['feedintarifffixed']['feed_in_tariff_amt_kwh']),
                         [('00:00', 'P1D', 0.0)])
        self.assertEqual(set(config['devices']['batteries']), {'battery1'})

    async def test_pv_without_storage_asks_the_feed_in(self):
        result = await self.through_pv(await self.until_house())
        result = await self.through_devices(result)
        config = await self.finished(await self.prices(result), 'pv_only')
        self.assertEqual([row['peakpower'] for row in config['pvforecast']['planes']], [8.5, 4])
        self.assertEqual(window_values(config['feedintariff']['feedintarifffixed']['feed_in_tariff_amt_kwh']),
                         [('00:00', 'P1D', 0.082)])

    async def test_pv_with_a_hybrid_storage_a_car_and_an_appliance(self):
        result = await self.through_pv(await self.until_house())
        result = await self.add_storage(result, 'hybrid')
        self.assertEqual(result['step_id'], 'more_storage')
        result = await self.step(result, {'next_step_id': 'more_storage_no'})
        result = await self.step(await self.add_vehicle(result), {'next_step_id': 'more_vehicle_no'})
        result = await self.step(await self.add_appliance(result), {'next_step_id': 'more_appliance_no'})
        result = await self.prices(result)
        placeholders = result['description_placeholders']
        self.assertEqual((placeholders['devices'], placeholders['topology']),
                         ('Keller, E-Auto, Spülmaschine', 'ein Gerät (Hybrid)'))
        config = await self.finished(result, 'hybrid_ev_appliance')
        self.assertEqual((set(config['devices']['batteries']), set(config['devices']['electric_vehicles'])),
                         ({'battery1'}, {'ev1'}))
        entry = self.created_entry()
        self.assertEqual([subentry.data.get('topology') for subentry in entry.subentries.values()
                          if subentry.subentry_type == 'storage'], ['hybrid'])


class FoundDevices(GuidedSetup):
    """"Gefunden – welche sollen dazu?": devices Home Assistant knows instead of the question."""

    def ticked(self, result):
        devices = next(key for key in result['data_schema'].schema if str(key) == 'devices')
        options = result['data_schema'].schema[devices].config['options']
        return {row['label'] for row in options}, devices.default()

    async def test_a_huawei_hybrid_a_vw_with_go_e_and_two_appliances_are_offered_and_filled_in(self):
        from helpers.found_devices import add_house
        ids = await add_house(self.hass)
        result = await self.through_pv(await self.until_house())
        self.assertEqual((result['type'], result['step_id']), ('form', 'found_storage'))
        self.assertEqual(self.ticked(result), ({'Huawei LUNA2000 (Speicher)', 'Anderen von Hand hinzufügen'},
                                               [f"storage:{ids['luna']}"]))
        result = await self.step(result, {'devices': [f"storage:{ids['luna']}"]})
        result = await self.step(result, {'next_step_id': 'storage_topology_hybrid'})
        # The plugin of the found device needs no choosing; its name is filled in.
        self.assertEqual(result['step_id'], 'storage_basics')
        self.assertEqual(form_fields(result)['name'][0].default(), 'Huawei LUNA2000')
        result = await self.step(result, {'name': 'Luna', 'capacity_kwh': 10, 'charge_kw': 5, 'discharge_kw': 5})
        self.assertEqual(result['step_id'], 'storage_measurements')
        with patch('socket.create_connection'):
            result = await self.step(result, {'host': 'inverter.local', 'inverter_values': {'grid_source': False}})
            result = await self.step(result, {'next_step_id': 'storage_control_observe'})
            result = await self.step(result, {})
        self.assertEqual((result['type'], result['step_id']), ('menu', 'more_storage'))
        # The Huawei storage is added: "Noch einen?" does not offer it again.
        more = await self.step(result, {'next_step_id': 'storage_user'})
        self.assertEqual((more['type'], more['step_id']), ('menu', 'storage_topology'))
        more = await self.step(more, {'next_step_id': 'storage_topology_separate'})
        self.assertEqual(more['step_id'], 'storage_user')
        self.assertIn('plugin', form_fields(more))
        result = await self.step(more, {'plugin': 'generic'})
        result = await self.step(result, {'name': 'Zweiter', 'capacity_kwh': 5, 'charge_kw': 2, 'discharge_kw': 2})
        result = await self.step(result, {key: GENERIC[key] for key in ('soc', 'charge_power', 'discharge_power')})
        result = await self.step(result, {key: GENERIC[key] for key in ('mode', 'charge_limit', 'discharge_limit')}
                                 | {'grid_charge_supported': True, 'grid_discharge_supported': False})
        result = await self.step(result, {mode: mode for mode in MODES})
        self.assertEqual(result['step_id'], 'more_storage')
        result = await self.step(result, {'next_step_id': 'more_storage_no'})

        self.assertEqual(self.ticked(result), ({'Volkswagen ID.3 (E-Auto)', 'Anderen von Hand hinzufügen'},
                                               [f"vehicle:{ids['id3']}"]))
        result = await self.step(result, {'devices': [f"vehicle:{ids['id3']}"]})
        self.assertEqual(result['step_id'], 'vehicle_user')
        result = await self.step(result, {'name': 'ID.3', 'capacity_kwh': 58})
        shown = {key: suggested(value[0]) for key, value in form_fields(result).items() if key != 'soc_scale'}
        self.assertEqual(shown, {'soc_entity': 'sensor.id3_battery_level', 'range_entity': 'sensor.id3_range',
                                 'connected_entity': 'binary_sensor.id3_plug'})
        result = await self.step(result, {**shown, 'soc_scale': 'percent'})
        self.assertEqual(form_fields(result)['wallbox_type'][0].default(), 'goe_http_v2')
        result = await self.step(result, {'wallbox_type': 'goe_http_v2'})
        result = await self.step(result, {'url': 'http://charger.local', 'max_current_a': 16, 'max_phases': '3',
                                          'resource': 'ev1'})
        self.assertEqual(result['step_id'], 'more_vehicle')
        result = await self.step(result, {'next_step_id': 'more_vehicle_no'})

        labels, ticked = self.ticked(result)
        # The lamp's names say nothing about an appliance.
        self.assertEqual(labels, {'Bosch SMV6ZCX42E (Gerät)', 'Shelly Plug S (Gerät)', 'Anderen von Hand hinzufügen'})
        self.assertEqual(sorted(ticked), sorted([f"appliance:{ids['dish']}", f"appliance:{ids['plug']}"]))
        result = await self.step(result, {'devices': ticked})
        kinds = []
        for _ in ticked:
            self.assertEqual(result['step_id'], 'appliance_user')
            kinds.append(form_fields(result)['kind'][0].default())
            result = await self.step(result, {'kind': kinds[-1]})
            result = await self.step(result, {'energy_kwh': 1, 'duration_min': 90})
            result = await self.step(result, {'window_start': '08:00:00', 'window_end': '20:00:00', 'repeat': 'request'})
            switch = suggested(form_fields(result)['entity'][0])
            result = await self.step(result, {'entity': switch, 'auto': False})
        self.assertEqual(sorted(kinds), ['dishwasher', 'washer'])
        self.assertEqual(result['step_id'], 'more_appliance')
        result = await self.step(result, {'next_step_id': 'more_appliance_no'})
        result = await self.prices(result)
        self.assertEqual(result['description_placeholders']['devices'], 'Luna, Zweiter, ID.3, Geschirrspüler, Waschmaschine')
        config = await self.finished(result, 'found')
        self.assertEqual(set(config['devices']['electric_vehicles']), {'ev1'})

    async def test_nothing_ticked_means_no_such_device_and_by_hand_opens_the_empty_pages(self):
        from helpers.found_devices import HOUSE, add_house
        await add_house(self.hass, {key: HOUSE[key] for key in ('luna', 'dish')})
        result = await self.through_pv(await self.until_house())
        result = await self.step(result, {'devices': []})
        # No car found: the question.
        self.assertEqual((result['type'], result['step_id']), ('menu', 'has_vehicle'))
        result = await self.step(result, {'next_step_id': 'has_vehicle_no'})
        self.assertEqual(result['step_id'], 'found_appliance')
        result = await self.step(result, {'devices': ['manual']})
        self.assertEqual(result['step_id'], 'appliance_user')
        self.assertEqual(form_fields(result)['kind'][0].default(), 'dishwasher')
        self.assertIsNone(suggested(form_fields(result)['name'][0]) or None)


class PlanCheck(GuidedSetup):
    def test_plan_check_and_reasons_are_plain_codes(self):
        hardware = [{'kind': 'batteries', 'resource': 'battery1', 'name': 'Keller'},
                    {'kind': 'electric_vehicles', 'resource': 'ev1', 'name': 'E-Auto'}]
        plan = {'instructions': [{'resource_id': 'battery1'}]}
        self.assertEqual(guided.check_plan(plan, hardware)['missing'], ['E-Auto'])
        self.assertTrue(guided.check_plan({'instructions': [{'resource_id': 'battery1'}, {'resource_id': 'ev1'}]}, hardware)['valid'])
        self.assertEqual(guided.check_plan(None, hardware)['reasons'], ['no_plan'])
        self.assertEqual(guided.topics('latitude must be set; no elecprice'), ['location', 'prices'])

    def test_an_older_eos_without_the_run_endpoint_waits_for_its_next_plan(self):
        from urllib.error import HTTPError
        plans = iter([HTTPError('u', 404, 'x', {}, None), {'generated_at': '2026-12-17T10:00:00+00:00', 'instructions': []}])
        def answer(url, method='GET', payload=None, timeout=None):
            if url.endswith('/run'):
                raise HTTPError(url, 405, 'x', {}, None)
            value = next(plans)
            if isinstance(value, Exception):
                raise value
            return value
        clock = iter(range(0, 1000, 10))
        with patch(ROOT + 'energy.eos.guided.request', side_effect=answer):
            plan = guided.optimize('http://eos:8503', clock=lambda: next(clock), wait=lambda seconds: None)
        self.assertEqual(plan['generated_at'], '2026-12-17T10:00:00+00:00')


class Rerun(GuidedSetup):
    async def test_the_options_run_the_setup_again_with_control_off(self):
        from custom_components.eos_energiezentrale.config_flow import OptionsFlow
        from custom_components.eos_energiezentrale.coordinator import EnergyCoordinator
        from custom_components.eos_energiezentrale.energy.control.controller import Controller
        from custom_components.eos_energiezentrale.energy.control.settings import Configuration
        from unittest.mock import Mock
        from helpers.common import DEFAULTS
        app = Controller(Mock(), Configuration({**DEFAULTS, 'eos_url': 'http://eos:8503', 'wallbox_type': 'none'},
                                               Mock(), self.directory))
        self.entry.runtime_data = EnergyCoordinator(self.hass, self.entry, app)
        flow = OptionsFlow()
        flow.hass, flow.handler = self.hass, self.entry.entry_id
        flow.context = {'entry_id': self.entry.entry_id, 'language': 'de'}
        app.armed = True
        self.assertEqual((await flow.async_step_rerun_setup())['reason'], 'control_active')
        app.armed = False
        result = await flow.async_step_rerun_setup()
        self.assertEqual(result['step_id'], 'site')
        await flow.async_step_site({'location': {'latitude': 50.0, 'longitude': 8.0}, 'annual_kwh': 3000})
        await flow.async_step_pv({'kwp': 6, 'direction': 'east', 'tilt': 30, 'more': False})
        result = await flow.async_step_tariff()
        self.assertEqual(result['type'], 'menu')
        result = await flow.async_step_tariff_fixed({'price_ct': 28})
        self.assertEqual(result['step_id'], 'grid_fee')
        result = await flow.async_step_grid_fee_none()
        self.assertEqual(result['step_id'], 'feedin')
        result = await flow.async_step_feedin_fixed({'price_ct': 7})
        self.assertEqual(result['step_id'], 'summary')
        result = await flow.async_step_summary({})
        await flow.apply_task
        result = await flow.async_step_apply()
        result = await flow.async_step_result()
        self.assertEqual(result['step_id'], 'result')
        self.assertEqual(self.backend.current['general']['latitude'], 50.0)
        result = await flow.async_step_result({})
        # Only the tariff answers are added, to show them again; the control is not reloaded for them.
        self.assertEqual((result['type'], result['data']), ('create_entry', {
            **self.entry.options, 'guided_tariff': {'tariff': {'kind': 'fixed', 'price_ct': 28.0},
                                                    'feedin': {'kind': 'fixed', 'price_ct': 7.0},
                                                    'grid_fee': {'module': 'none'}}}))
        self.assertIs(self.entry.state, ConfigEntryState.NOT_LOADED)


# Each kind of tariff and feed-in, as the setup answers it, and the EOS settings it must produce.
PRICES = {
    'fixed': ({'kind': 'fixed', 'price_ct': 31.0}, {'provider': 'ElecPriceFixed'}),
    'dynamic': ({'kind': 'dynamic', 'bidding_zone': 'AT', 'fee_ct': 16.0, 'vat_percent': 20.0},
                {'provider': 'ElecPriceEnergyCharts', 'energycharts': {'bidding_zone': 'AT'}}),
    'tibber': ({'kind': 'tibber', 'home_id': ''}, {'provider': 'ElecPriceTibber'}),
    'timed': ({'kind': 'timed', 'default_ct': 30.0, 'windows': [{'start': '22:00', 'end': '05:00', 'price_ct': 18.0},
                                                               {'start': '17:00', 'end': '20:00', 'price_ct': 40.0}]},
              {'provider': 'ElecPriceFixed'}),
}
FEEDINS = {
    'fixed': ({'kind': 'fixed', 'price_ct': 7.9}, {'provider': 'FeedInTariffFixed', 'direct_marketing_enabled': False}),
    'market': ({'kind': 'market', 'source': 'energycharts', 'bidding_zone': 'DE-LU', 'fee_ct': 0.5},
               {'provider': 'FeedInTariffEnergyCharts', 'energycharts': {'bidding_zone': 'DE-LU'},
                'direct_marketing_enabled': True}),
    'smard': ({'kind': 'market', 'source': 'smard', 'fee_ct': 0},
              {'provider': 'FeedInTariffSMARD', 'direct_marketing_enabled': True}),
    'none': ({'kind': 'none'}, {'provider': 'FeedInTariffFixed', 'direct_marketing_enabled': False}),
}


def written(backend):
    return next(payload for method, path, payload in backend.calls if method == 'PUT' and path == '/v1/config')


def window_values(sequence):
    return [(row['start_time'][:5], row['duration'], round(row['value'], 6)) for row in sequence['windows']]


class Tariffs(GuidedSetup):
    def configure(self, answers, token=''):
        from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
        from custom_components.eos_energiezentrale.energy.eos.setup import EOSSetup
        self.backend.current['feedintariff']['direct_marketing_enabled'] = False
        setup = EOSSetup(EOS('http://eos:8503'))
        location = {'latitude': 48.1, 'longitude': 11.6, 'timezone': 'Europe/Berlin'}
        full = {'latitude': 48.1, 'longitude': 11.6, 'planes': [guided.plane('PV 1', 8, 180, 30)], 'annual_kwh': 4000,
                'tibber_token': token, **answers}
        return guided.configure(setup, [], location, full)

    def test_every_tariff_and_feed_in_writes_the_documented_eos_settings(self):
        for price, (tariff, price_settings) in PRICES.items():
            for name, (feedin, feedin_settings) in FEEDINS.items():
                with self.subTest(price=price, feedin=name):
                    self.backend.calls.clear()
                    # The schema check against the EOS API (fixture from EOS 0.4.1) runs in preview.
                    self.assertTrue(self.configure({'tariff': tariff, 'feedin': feedin})['ok'])
                    patch_ = written(self.backend)
                    self.assertEqual({key: patch_['elecprice'][key] for key in price_settings}, price_settings)
                    self.assertNotIn('tibber', patch_['elecprice'])  # The token EOS holds stays.
                    self.assertEqual({key: patch_['feedintariff'][key] for key in feedin_settings}, feedin_settings)
                    fees = patch_['elecfee']['elecfeefixed']
                    self.assertEqual(patch_['elecfee']['provider'], 'ElecFeeFixed')
                    consumption, vat = fees['consumption_amt_kwh']['windows'][0]['value'], fees['consumption_percent_amt']['windows'][0]['value']
                    # Fixed, time-variable and Tibber prices are gross: no fees on top.
                    self.assertEqual((consumption, vat), (0.16, 20.0) if price == 'dynamic' else (0, 0))
                    marketer = feedin.get('fee_ct', 0) / 100
                    self.assertEqual(window_values(fees['feedin_amt_kwh']), [('00:00', 'P1D', marketer)])
                    self.assertEqual(window_values(fees['feedin_percent_amt']), [('00:00', 'P1D', 0)])
                    if name in ('fixed', 'none'):
                        expected = 0.079 if name == 'fixed' else 0
                        self.assertEqual(patch_['feedintariff']['feedintarifffixed']['feed_in_tariff_amt_kwh']['windows'][0]['value'], expected)
                    if price == 'timed':
                        self.assertEqual(window_values(patch_['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']), [
                            ('00:00', 'PT5H', 0.18), ('05:00', 'PT12H', 0.3), ('17:00', 'PT3H', 0.4),
                            ('20:00', 'PT2H', 0.3), ('22:00', 'PT2H', 0.18)])

    def test_a_new_tibber_token_reaches_eos_only(self):
        self.backend.current['elecprice'] = {'provider': 'ElecPriceFixed'}
        from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
        from custom_components.eos_energiezentrale.energy.eos.setup import EOSSetup
        answers = {'latitude': 48.1, 'longitude': 11.6, 'planes': [guided.plane('PV 1', 8, 180, 30)], 'annual_kwh': 4000,
                   'tariff': PRICES['tibber'][0], 'feedin': FEEDINS['fixed'][0], 'tibber_token': 'tibber_pat_abcdef123'}
        with self.assertLogs('custom_components.eos_energiezentrale', level='DEBUG') as logs:
            result = guided.run(EOSSetup(EOS('http://eos:8503')), 'http://eos:8503', [],
                                {'latitude': 48.1, 'longitude': 11.6, 'timezone': 'Europe/Berlin'}, answers)
        self.assertTrue(result['valid'])
        self.assertEqual(written(self.backend)['elecprice']['tibber'], {'access_token': 'tibber_pat_abcdef123'})
        self.assertNotIn('tibber_pat', '\n'.join(logs.output))

    def test_the_saved_tariff_is_shown_again(self):
        from custom_components.eos_energiezentrale.flow.guided_setup import answers_from
        location = {'latitude': 1.0, 'longitude': 2.0}
        for price, (tariff, _) in PRICES.items():
            for name, (feedin, _) in FEEDINS.items():
                with self.subTest(price=price, feedin=name):
                    self.configure({'tariff': tariff, 'feedin': feedin})
                    from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
                    from custom_components.eos_energiezentrale.energy.eos.setup import EOSSetup
                    loaded = EOSSetup(EOS('http://eos:8503')).load([], {**location, 'timezone': 'Europe/Berlin'})
                    shown = answers_from(loaded, location)
                    expected = {**tariff, 'home_id': ''} if price == 'tibber' else tariff
                    self.assertEqual(shown['tariff']['kind'], expected['kind'])
                    if price != 'tibber':
                        self.assertEqual({key: shown['tariff'][key] for key in expected if key != 'windows'},
                                         {key: value for key, value in expected.items() if key != 'windows'})
                    expected_feedin = {**feedin, 'bidding_zone': 'DE-LU'} if feedin['kind'] == 'market' else feedin
                    self.assertEqual(shown['feedin'], expected_feedin)

    async def until_tariff(self):
        result = await self.until_house()
        result = await self.step(result, {'pv_entity': 'sensor.pv_power'})
        result = await self.step(result, {'location': {'latitude': 48.1, 'longitude': 11.6}, 'annual_kwh': 4500})
        result = await self.step(result, {'next_step_id': 'has_pv_yes'})
        result = await self.step(result, {'kwp': 8.5, 'direction': 'south', 'tilt': 35, 'more': False})
        result = await self.through_devices(result)
        self.assertEqual(set(result['menu_options']), {'tariff_fixed', 'tariff_dynamic', 'tariff_tibber', 'tariff_timed'})
        return result

    async def test_tibber_asks_for_the_token_in_a_password_field_and_never_stores_it(self):
        from homeassistant.helpers import selector
        self.backend.current['elecprice'] = {'provider': 'ElecPriceFixed'}
        result = await self.step(await self.until_tariff(), {'next_step_id': 'tariff_tibber'})
        fields = form_fields(result)
        self.assertEqual(fields['tibber_token'][1].config['type'], selector.TextSelectorType.PASSWORD)
        self.assertEqual(result['description_placeholders']['token'], 'Trag deinen Token ein.')
        result = await self.step(result, {})
        self.assertEqual(result['errors'], {'tibber_token': 'tibber_token_missing'})
        result = await self.step(result, {'tibber_token': 'has a space'})
        self.assertEqual(result['errors'], {'tibber_token': 'tibber_token_invalid'})
        result = await self.step(result, {'tibber_token': 'tibber_pat_abcdef123'})
        result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        result = await self.step(result, {'next_step_id': 'feedin_none'})
        self.assertEqual(result['description_placeholders']['feedin'], 'Keine Vergütung')
        result = await self.apply(result)
        self.assertEqual(self.backend.current['elecprice']['tibber']['access_token'], 'tibber_pat_abcdef123')
        result = await self.step(result, {})
        entry = self.created_entry()
        self.assertNotIn('tibber_pat', json.dumps({**entry.data, **entry.options}))
        self.assertEqual(entry.data['guided_tariff']['tariff'], {'kind': 'tibber', 'home_id': ''})
        # The control reads no tariff answers.
        self.assertNotIn('guided_tariff', entry_options(entry))

    async def test_own_time_windows_are_checked_on_the_page(self):
        result = await self.step(await self.until_tariff(), {'next_step_id': 'tariff_timed'})
        self.assertEqual(set(result['menu_options']), {'tariff_timed_custom', 'tariff_timed_later'})
        result = await self.step(result, {'next_step_id': 'tariff_timed_custom'})
        self.assertEqual(result['step_id'], 'tariff_windows')
        normal = {'normal': {'default_ct': 30}}
        self.assertEqual({str(key) for key in result['data_schema'].schema}, {'normal', 'cheap', 'expensive'})
        result = await self.step(result, normal)
        self.assertEqual(result['errors'], {'base': 'no_windows'})
        result = await self.step(result, {**normal, 'cheap': {'cheap_ct': 20}})
        self.assertEqual(result['errors'], {'cheap': 'times_missing'})
        result = await self.step(result, {**normal, 'cheap': {'cheap_ct': 20, 'cheap_times': 'nachts'}})
        self.assertEqual(result['errors'], {'cheap': 'times_format'})
        result = await self.step(result, {**normal, 'cheap': {'cheap_ct': 20, 'cheap_times': '0-6, 5-7'}})
        self.assertEqual(result['errors'], {'cheap': 'window_overlap'})
        result = await self.step(result, {**normal, 'cheap': {'cheap_ct': 20, 'cheap_times': '0-6'},
                                          'expensive': {'expensive_ct': 40, 'expensive_times': '5-7'}})
        self.assertEqual(result['errors'], {'expensive': 'band_overlap'})
        result = await self.step(result, {**normal, 'cheap': {'cheap_ct': 20, 'cheap_times': '23–5'}})
        self.assertEqual(result['step_id'], 'grid_fee')
        result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        self.assertEqual(result['step_id'], 'feedin')
        result = await self.step(result, {'next_step_id': 'feedin_market'})
        result = await self.step(result, {'source': 'energycharts', 'bidding_zone': 'DE-LU', 'fee_ct': 0.4})
        placeholders = result['description_placeholders']
        self.assertEqual(placeholders['tariff'], 'Zeitvariabel: 30 ct/kWh, 23:00–05:00 Uhr 20 ct/kWh')
        self.assertEqual(placeholders['feedin'],
                         'Direktvermarktung zum Börsenpreis DE-LU (Energy-Charts), abzüglich 0.4 ct/kWh Gebühr')

    async def test_a_time_variable_tariff_set_up_later_uses_marked_example_values(self):
        result = await self.step(await self.until_tariff(), {'next_step_id': 'tariff_timed'})
        result = await self.step(result, {'next_step_id': 'tariff_timed_later'})
        options = fields_of(result, 'example')
        self.assertEqual([row for row in options.config['options']], ['night', 'heat'])
        result = await self.step(result, {'example': 'heat', 'normal_ct': 32})
        result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        result = await self.step(result, {'next_step_id': 'feedin_none'})
        self.assertEqual(result['description_placeholders']['tariff'],
                         'Zeitvariabel: 32 ct/kWh, 02:00–06:00 Uhr 22 ct/kWh, 12:00–16:00 Uhr 22 ct/kWh, '
                         '17:00–21:00 Uhr 42 ct/kWh (Beispielwerte, bitte später an deinen Vertrag anpassen)')
        await self.apply(result)
        windows = self.backend.current['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']['windows']
        self.assertEqual([(row['start_time'][:5], row['value']) for row in windows],
                         [('00:00', .32), ('02:00', .22), ('06:00', .32), ('12:00', .22), ('16:00', .32), ('17:00', .42), ('21:00', .32)])

    def test_example_values_of_a_cheap_night_follow_the_normal_price(self):
        from custom_components.eos_energiezentrale.flow.guided_setup import tariff_text
        tariff = {'kind': 'timed', 'example': 'night', 'default_ct': 30.0,
                  'windows': [{'start': '00:00', 'end': '05:00', 'price_ct': 20.0}]}
        self.assertEqual(guided.timed_zones(tariff), [{'start': '00:00', 'price_ct': 20.0}, {'start': '05:00', 'price_ct': 30.0}])
        self.assertIn('example values', tariff_text('en', {'tariff': tariff, 'feedin': {'kind': 'none'}})['tariff'])


def fields_of(result, name):
    return next(value for key, value in result['data_schema'].schema.items() if str(key) == name)


MODUL3 = {'module': 'modul3', 'st_ct': 8.0, 'ht_ct': 12.0, 'nt_ct': 2.0,
          'ht_windows': [{'start': '17:00', 'end': '21:00'}], 'nt_windows': [{'start': '00:00', 'end': '06:00'}]}


class GridFee(Tariffs):
    def test_module_3_adds_only_the_difference_to_the_standard_grid_fee(self):
        # Fixed price: folded into the gross price, the net difference with 19 % VAT.
        answers = {'tariff': PRICES['fixed'][0], 'grid_fee': MODUL3}
        self.assertEqual(guided.grid_fee_patch(answers)['price_zones'], [
            {'start': '00:00', 'price_ct': 23.86}, {'start': '06:00', 'price_ct': 31.0},
            {'start': '17:00', 'price_ct': 35.76}, {'start': '21:00', 'price_ct': 31.0}])
        # Dynamic price: fee zones on top of the surcharge, net; EOS adds the VAT.
        answers = {'tariff': PRICES['dynamic'][0], 'grid_fee': MODUL3}
        self.assertEqual(guided.grid_fee_patch(answers)['fee_zones'], [
            {'start': '00:00', 'fee_ct': 10.0}, {'start': '06:00', 'fee_ct': 16.0},
            {'start': '17:00', 'fee_ct': 20.0}, {'start': '21:00', 'fee_ct': 16.0}])
        # Tibber's price is used as it is; set up later changes nothing either.
        self.assertEqual(guided.grid_fee_patch({'tariff': PRICES['tibber'][0], 'grid_fee': MODUL3}), {})
        self.assertEqual(guided.grid_fee_patch({'tariff': PRICES['fixed'][0], 'grid_fee': {'module': 'modul3', 'later': True}}), {})
        for module in ('none', 'modul1', 'modul2'):
            self.assertEqual(guided.grid_fee_patch({'tariff': PRICES['fixed'][0], 'grid_fee': {'module': module}}), {})
        # EOS takes no negative values.
        with self.assertRaisesRegex(ValueError, 'grid_fee_below_zero'):
            guided.grid_fee_patch({'tariff': {'kind': 'dynamic', 'bidding_zone': 'DE-LU', 'fee_ct': 3.0, 'vat_percent': 19},
                                   'grid_fee': MODUL3})

    def test_every_tariff_with_module_3_writes_valid_eos_windows(self):
        for price, (tariff, _) in PRICES.items():
            with self.subTest(price=price):
                self.backend.calls.clear()
                self.assertTrue(self.configure({'tariff': tariff, 'feedin': FEEDINS['fixed'][0], 'grid_fee': MODUL3})['ok'])
                patch_ = written(self.backend)
                fees = patch_['elecfee']['elecfeefixed']['consumption_amt_kwh']
                if price == 'dynamic':
                    self.assertEqual(window_values(fees), [('00:00', 'PT6H', 0.1), ('06:00', 'PT11H', 0.16),
                                                           ('17:00', 'PT4H', 0.2), ('21:00', 'PT3H', 0.16)])
                else:
                    self.assertEqual(window_values(fees), [('00:00', 'P1D', 0)])
                if price == 'timed':
                    # 22-05 at 18 ct, 17-20 at 40 ct; NT 00-06 and HT 17-21 on top with VAT.
                    self.assertEqual(window_values(patch_['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']), [
                        ('00:00', 'PT5H', 0.1086), ('05:00', 'PT1H', 0.2286), ('06:00', 'PT11H', 0.3),
                        ('17:00', 'PT3H', 0.4476), ('20:00', 'PT1H', 0.3476), ('21:00', 'PT1H', 0.3),
                        ('22:00', 'PT2H', 0.18)])

    def test_a_second_run_shows_the_price_without_the_grid_fee(self):
        from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
        from custom_components.eos_energiezentrale.energy.eos.setup import EOSSetup
        from custom_components.eos_energiezentrale.flow.guided_setup import answers_from
        answers = {'tariff': PRICES['fixed'][0], 'feedin': FEEDINS['fixed'][0], 'grid_fee': MODUL3}
        self.configure(answers)
        location = {'latitude': 1.0, 'longitude': 2.0}
        loaded = EOSSetup(EOS('http://eos:8503')).load([], {**location, 'timezone': 'Europe/Berlin'})
        # Without the stored answers EOS shows the zones it has.
        self.assertEqual(answers_from(loaded, location)['tariff']['kind'], 'timed')
        shown = answers_from(loaded, location, answers)
        self.assertEqual((shown['tariff'], shown['grid_fee']), (PRICES['fixed'][0], MODUL3))
        # A dynamic price keeps its fee zones when the panel applies the draft unchanged.
        self.configure({**answers, 'tariff': PRICES['dynamic'][0]})
        draft = EOSSetup(EOS('http://eos:8503')).load([], {**location, 'timezone': 'Europe/Berlin'})['draft']
        self.assertEqual(draft['fee_zones'][0], {'start': '00:00', 'fee_ct': 10.0})
        # Another tariff without module 3 removes them again.
        self.backend.calls.clear()
        self.configure({'tariff': PRICES['dynamic'][0], 'feedin': FEEDINS['fixed'][0], 'grid_fee': {'module': 'none'}})
        self.assertEqual(window_values(written(self.backend)['elecfee']['elecfeefixed']['consumption_amt_kwh']),
                         [('00:00', 'P1D', 0.16)])

    async def until_grid_fee(self, kind='fixed'):
        result = await self.step(await self.until_tariff(), {'next_step_id': 'tariff_' + kind})
        if kind == 'fixed':
            result = await self.step(result, {'price_ct': 31})
        else:
            result = await self.step(result, {'tibber_token': 'tibber_pat_abcdef123'})
        self.assertEqual(set(result['menu_options']), {'grid_fee_none', 'grid_fee_modul1', 'grid_fee_modul2', 'grid_fee_modul3'})
        self.assertEqual(result['description_placeholders']['current'], 'Nein')
        return result

    async def summary(self, result):
        return await self.step(result, {'next_step_id': 'feedin_none'})

    async def test_module_2_is_kept_with_an_honest_note(self):
        result = await self.step(await self.until_grid_fee(), {'next_step_id': 'grid_fee_modul2'})
        self.assertEqual((result['type'], result['step_id']), ('form', 'grid_fee_modul2'))
        result = await self.summary(await self.step(result, {}))
        self.assertEqual(result['description_placeholders']['grid_fee'],
                         'Modul 2 (eigener Zähler; EOS rechnet noch mit einem Preis für das ganze Haus)')
        await self.apply(result)
        self.assertEqual(window_values(self.backend.current['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']),
                         [('00:00', 'P1D', 0.31)])

    async def test_module_3_set_up_later_is_reminded_on_the_summary(self):
        result = await self.step(await self.until_grid_fee(), {'next_step_id': 'grid_fee_modul3'})
        self.assertEqual(set(result['menu_options']), {'grid_fee_modul3_windows', 'grid_fee_modul3_later'})
        result = await self.summary(await self.step(result, {'next_step_id': 'grid_fee_modul3_later'}))
        self.assertIn('noch nicht eingerichtet', result['description_placeholders']['grid_fee'])

    def test_windows_of_the_former_time_pickers_open_as_cheap_and_expensive_times(self):
        from custom_components.eos_energiezentrale.flow.guided_setup import tariff_bands
        from custom_components.eos_energiezentrale.energy.eos.guided import EXAMPLES, times_text
        windows = [{'start': start, 'end': end, 'price_ct': 30 + offset} for start, end, offset in EXAMPLES['heat']]
        shown = {band: (price, times_text(rows)) for band, (price, rows) in tariff_bands(windows, 30).items()}
        self.assertEqual(shown, {'cheap': (20, '2-6, 12-16'), 'expensive': (40, '17-21')})

    async def test_module_3_windows_are_checked_on_the_page(self):
        result = await self.step(await self.until_grid_fee(), {'next_step_id': 'grid_fee_modul3'})
        result = await self.step(result, {'next_step_id': 'grid_fee_modul3_windows'})
        self.assertEqual(result['step_id'], 'grid_fee_windows')
        self.assertEqual([str(key) for key in result['data_schema'].schema], ['st', 'nt', 'ht'])
        st = {'st': {'st_ct': 8}}
        result = await self.step(result, st)
        self.assertEqual(result['errors'], {'base': 'no_windows'})
        result = await self.step(result, {**st, 'ht': {'ht_times': '17-21'}})
        self.assertEqual(result['errors'], {'ht': 'price_missing'})
        result = await self.step(result, {**st, 'ht': {'ht_ct': 12, 'ht_times': '17:00-21:00'},
                                          'nt': {'nt_ct': 2, 'nt_times': '20-6'}})
        self.assertEqual(result['errors'], {'ht': 'band_overlap'})
        result = await self.step(result, {'st': {'st_ct': 40}, 'nt': {'nt_ct': 0, 'nt_times': '0-6'}})
        self.assertEqual(result['errors'], {'base': 'grid_fee_below_zero'})
        result = await self.step(result, {**st, 'ht': {'ht_ct': 12, 'ht_times': '17-21'}, 'nt': {'nt_ct': 2, 'nt_times': '0-6'}})
        result = await self.summary(result)
        self.assertEqual(result['description_placeholders']['grid_fee'], 'Modul 3: HT 12 / ST 8 / NT 2 ct/kWh netto')
        await self.apply(result)
        windows = self.backend.current['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']['windows']
        self.assertEqual([(row['start_time'][:5], row['value']) for row in windows],
                         [('00:00', .2386), ('06:00', .31), ('17:00', .3576), ('21:00', .31)])

    async def test_with_tibber_module_3_says_it_is_not_added(self):
        self.backend.current['elecprice'] = {'provider': 'ElecPriceFixed'}
        result = await self.step(await self.until_grid_fee('tibber'), {'next_step_id': 'grid_fee_modul3'})
        self.assertIn('Preis von Tibber', result['description_placeholders']['note'])
