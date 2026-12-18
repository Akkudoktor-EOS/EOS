"""Guided first setup against a fake EOS: address, site, PV, devices, tariff, plan check."""
from contextlib import ExitStack
from ipaddress import ip_address
import json
from unittest.mock import AsyncMock, patch

import probatio as vol
from homeassistant.config_entries import ConfigEntryState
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
from helpers.forms import browser_invented, browser_missing, browser_start, browser_view, form_fields, suggested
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

    async def until_site(self, house=False):
        """The address; the measurements of the house come from the energy dashboard without a page.

        ``house``: the dashboard names none, the page with the sensors found by name is left as it is."""
        result = await self.start()
        result = await self.step(result, {'eos_url': 'http://eos:8503'})
        if house:
            self.assertEqual(result['step_id'], 'house')
            result = await self.step(result, {})
        self.assertEqual(result['step_id'], 'site')
        return result

    async def through_pv(self, result):
        """From the site page: location and two roof areas."""
        result = await self.step(result, {'location': {'latitude': 48.1, 'longitude': 11.6}, 'annual_kwh': 4500})
        self.assertEqual(result['step_id'], 'pv')
        result = await self.step(result, {'kwp': 8.5, 'direction': 'south', 'tilt': 35, 'more': True})
        self.assertEqual((result['step_id'], result['description_placeholders']['planes']),
                         ('pv', 'Schon eingetragen: 8,5 kWp nach Süd.'))
        return await self.step(result, {'kwp': 4, 'direction': 'west', 'tilt': 20, 'more': False})

    async def through_devices(self, result, *kinds):
        """The list of devices: ``kinds`` are entered by hand, one page each; nothing else is ticked."""
        self.assertEqual((result['type'], result['step_id']), ('form', 'devices'))
        result = await self.step(result, {'devices': [f'manual_{kind}' for kind in kinds]})
        adders = {'storage': self.add_storage, 'vehicle': self.add_vehicle, 'appliance': self.add_appliance}
        for kind in ('storage', 'vehicle', 'appliance'):
            if kind in kinds:
                result = await adders[kind](result)
        return result

    async def through_tariff(self, result, kind='fixed', devices=()):
        """From the site page to the summary: PV, the devices (``devices``), price, §14a and feed-in."""
        result = await self.through_devices(await self.through_pv(result), *devices)
        self.assertEqual((result['type'], result['step_id']), ('form', 'tariff'))
        if kind == 'fixed':
            result = await self.step(result, {'kind': 'fixed', 'price_ct': 32.5})
        else:
            result = await self.step(result, {'kind': 'dynamic'})
            self.assertEqual(result['step_id'], 'tariff_dynamic')
            result = await self.step(result, {'fee_ct': 18, 'advanced': {'bidding_zone': 'DE-LU', 'vat_percent': 19}})
        if {'storage', 'vehicle'} & set(devices):
            # §14a is about a storage, a wallbox or a heat pump: asked only with one of them.
            self.assertEqual((result['type'], result['step_id']), ('menu', 'grid_fee'))
            result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        self.assertEqual((result['type'], result['step_id']), ('form', 'feedin'))
        # The feed-in tariff of the energy dashboard is offered.
        self.assertEqual(suggested(form_fields(result)['price_ct'][0]), 8.2)
        result = await self.step(result, {'kind': 'fixed', 'price_ct': 8.2})
        self.assertEqual(result['step_id'], 'summary')
        return result

    async def add_storage(self, result, topology='separate', control='observe'):
        """One page for a storage of another maker; ``control`` 'control' adds the pages of its controls."""
        self.assertEqual(result['step_id'], 'storage_user')
        # The dashboard battery belongs to no known integration: the storage through Home Assistant.
        self.assertEqual(form_fields(result)['maker'][0].default(), 'other')
        result = await self.step(result, {'maker': 'other'})
        if topology is not None:
            self.assertEqual((result['type'], result['step_id']), ('menu', 'storage_topology'))
            result = await self.step(result, {'next_step_id': f'storage_topology_{topology}'})
        self.assertEqual(result['step_id'], 'storage_quick')
        fields = form_fields(result)
        # Battery of the energy dashboard; the name is offered.
        self.assertEqual((suggested(fields['capacity_kwh'][0]), fields['name'][0].default()), (10.2, 'Hausspeicher'))
        self.assertEqual((suggested(fields['soc'][0]), suggested(fields['battery_power'][0])),
                         ('sensor.battery_soc', 'sensor.battery_power'))
        # Nothing is controlled unless it is asked for.
        self.assertEqual(fields['control'][0].default(), 'observe')
        result = await self.step(result, {'name': 'Keller', 'capacity_kwh': 10.2, 'soc': 'sensor.battery_soc',
                                          'battery_power': 'sensor.battery_power', 'control': control})
        if control == 'control':
            self.assertEqual(result['step_id'], 'storage_control_modes')
            result = await self.step(result, {key: GENERIC[key] for key in ('mode', 'charge_limit', 'discharge_limit')}
                                     | {'grid_charge_supported': True, 'grid_discharge_supported': False})
            self.assertEqual(result['step_id'], 'storage_mode_map')
            result = await self.step(result, {mode: mode for mode in MODES if mode != 'grid_discharge'})
        return result

    async def add_vehicle(self, result):
        self.assertEqual(result['step_id'], 'vehicle_quick')
        # The size of the battery of a car is not made up.
        self.assertIsNone(suggested(form_fields(result)['capacity_kwh'][0]))
        result = await self.step(result, {'name': 'E-Auto', 'capacity_kwh': 60, 'wallbox_type': 'goe_http_v2'})
        self.assertEqual(result['step_id'], 'vehicle_control')
        # EOS has no vehicles yet: the resource is new and not asked for.
        self.assertNotIn('resource', form_fields(result))
        return await self.step(result, {'url': 'http://charger.local', 'max_current_a': 16, 'max_phases': '3'})

    async def add_appliance(self, result):
        self.assertEqual(result['step_id'], 'appliance_quick')
        return await self.step(result, {'kind': 'dishwasher', 'name': 'Spülmaschine', 'entity': 'input_boolean.dishwasher'})

    async def apply(self, result):
        self.assertEqual(result['step_id'], 'summary')
        result = await self.step(result, {})
        self.assertEqual((result['type'], result.get('progress_action')), ('progress', 'apply'), result)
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
        return await self.step(await self.until_site(), {'location': {'latitude': 48.1, 'longitude': 11.6}, 'annual_kwh': 4500})

    async def prices(self, result, feedin=True, grid_fee=False):
        self.assertEqual(result['step_id'], 'tariff')
        result = await self.step(result, {'kind': 'fixed', 'price_ct': 32.5})
        if grid_fee:
            result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        if feedin:
            self.assertEqual(result['step_id'], 'feedin')
            result = await self.step(result, {'kind': 'fixed', 'price_ct': 8.2})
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
        # What the dashboard names is taken without a page and said on the summary.
        result = await self.until_site()
        values = self.manager._progress[result['flow_id']].values
        self.assertEqual({key: values[key] for key in ('pv_entity', 'grid_entity', 'house_entity')},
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
            result = await self.through_pv(await self.until_site(house=True))
            result = await self.step(result, {'devices': ['manual_storage']})
            result = await self.step(result, {'maker': 'other'})
            result = await self.step(result, {'next_step_id': 'storage_topology_separate'})
        self.assertEqual(result['step_id'], 'storage_quick')
        marker, _ = form_fields(result)['capacity_kwh']
        # Optional, so that the browser shows it empty and not as the minimum; the page still asks for it.
        self.assertIsInstance(marker, vol.Optional)
        self.assertIsNone(suggested(marker))
        self.assertEqual(browser_invented(browser_view(result)), [])
        result = await self.step(result, {'name': 'Keller', 'soc': 'sensor.battery_soc', 'control': 'observe'})
        self.assertEqual((result['step_id'], result['errors']), ('storage_quick', {'capacity_kwh': 'capacity_missing'}))
        for language, example in (('de', 'Z. B. 10.'), ('en', 'E.g. 10.'), ('es', 'P. ej. 10.')):
            strings = json.loads((ROOT_DIR / f'{language}.json').read_text(encoding='utf-8'))
            with self.subTest(language=language):
                for step in (strings['config']['step']['storage_quick'], strings['config']['step']['storage_basics'],
                             strings['config_subentries']['storage']['step']['basics']):
                    self.assertIn(example, step['data_description']['capacity_kwh'])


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
        # Confirmed: the address step is skipped, the setup goes on with the home.
        result = await self.step(result, {})
        self.assertEqual(result['step_id'], 'site')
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
        self.assertEqual(result['step_id'], 'site')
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
    async def test_a_new_site_ends_with_a_valid_plan_and_says_which_device_is_in_it(self):
        result = await self.through_tariff(await self.until_site(), devices=('storage', 'vehicle', 'appliance'))
        self.assertEqual(result['description_placeholders']['summary'].split('\n'), [
            '- Zuhause: 4500 kWh im Jahr, Standort: wie in Home Assistant eingestellt',
            '- Solaranlage: 8,5 kWp nach Süd, 4 kWp nach West',
            '- Speicher Keller: 10,2 kWh, nur anzeigen',
            '- E-Auto: 60 kWh, mit Wallbox',
            '- Haushaltsgerät Spülmaschine',
            '- Strompreis: Festpreis, 32,5 ct/kWh',
            '- Netzentgelt nach §14a: Nein',
            '- Einspeisung: Feste Vergütung, 8,2 ct/kWh',
            '- Messwerte des Hauses aus dem Energie-Dashboard: Solaranlage „pv power“, Stromzähler „grid power“, '
            'Hausverbrauch „home power“'])
        result = await self.apply(result)
        self.assertEqual((result['type'], result['step_id']), ('form', 'result'))
        # Per device what EOS did with it; the appliance is planned by the running integration.
        self.assertEqual(result['description_placeholders']['devices'].split('\n'), [
            '- Keller: im Plan', '- E-Auto: im Plan',
            '- Spülmaschine: EOS sucht die beste Startzeit, sobald die Energiezentrale läuft'])
        # No price forecast with a fixed price: nothing to wait for.
        self.assertEqual(result['description_placeholders']['price_note'], '')
        result = await self.step(result, {})
        self.assertEqual(result['type'], 'create_entry')
        # What EOS got: location, two planes, fixed price, feed-in, consumption, storage and vehicle.
        config = self.backend.current
        self.dump('all_devices')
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
        # The storage is measured, not controlled: one signed sensor, no control entity; half its size per hour.
        storage = next(s for s in entry.subentries.values() if s.subentry_type == 'storage')
        parameters = storage.data['parameters']
        self.assertEqual({key: value for key, value in parameters.items() if value not in ('', False)}, {
            'soc': 'sensor.battery_soc', 'soc_scale': 'percent', 'battery_power': 'sensor.battery_power',
            # The energy dashboard counts discharging as positive.
            'battery_power_sign': 'discharging_positive', 'grid_charge_supported': True, 'mode_map': parameters['mode_map']})
        self.assertEqual([parameters[key] for key in ('mode', 'charge_limit', 'discharge_limit')], ['', '', ''])
        self.assertEqual((storage.data['capacity_wh'], storage.data['charge_w'], storage.data['discharge_w']), (10200, 5100, 5100))
        # The usual consumption and duration of a dishwasher; EOS only suggests the start.
        appliance = next(s for s in entry.subentries.values() if s.subentry_type == 'appliance')
        self.assertEqual((appliance.data['pending']['energy_wh'], appliance.data['pending']['duration_min'],
                          appliance.data['pending']['auto']), (1000, 120, False))

    async def test_a_storage_eos_may_control_asks_for_its_controls_and_what_they_mean(self):
        result = await self.through_pv(await self.until_site())
        result = await self.step(result, {'devices': ['manual_storage']})
        result = await self.add_storage(result, control='control')
        self.assertEqual(result['step_id'], 'tariff')
        storage = next(iter(self.manager._progress[result['flow_id']].pending.values()))
        self.assertEqual(storage.data['parameters']['mode_map'], {mode: mode for mode in MODES if mode != 'grid_discharge'})
        self.assertEqual(storage.data['parameters']['mode'], 'input_select.battery')

    async def test_a_vehicle_is_not_given_a_new_resource_while_eos_does_not_answer(self):
        """Without the vehicles EOS has, the control page would not know an existing one: it says so and waits."""
        result = await self.through_pv(await self.until_site())
        result = await self.step(result, {'devices': ['manual_vehicle']})
        self.backend.hosts = set()
        result = await self.step(result, {'name': 'E-Auto', 'capacity_kwh': 60, 'wallbox_type': 'goe_http_v2'})
        self.assertEqual((result['type'], result['step_id']), ('menu', 'vehicle_control_unreadable'))
        self.assertEqual(list(result['menu_options']), ['vehicle_control_retry', 'vehicle_control_cancel'])
        self.backend.hosts = None
        result = await self.step(result, {'next_step_id': 'vehicle_control_retry'})
        self.assertEqual(result['step_id'], 'vehicle_control')
        # EOS has no vehicles yet: the resource is new and not asked for.
        self.assertNotIn('resource', form_fields(result))

    async def test_a_car_without_a_wallbox_is_shown_as_not_planned(self):
        result = await self.through_pv(await self.until_site())
        result = await self.step(result, {'devices': ['manual_vehicle']})
        # "Später" is never preselected: without a wallbox EOS does not plan the car.
        self.assertIs(form_fields(result)['wallbox_type'][0].default, vol.UNDEFINED)
        result = await self.step(result, {'name': 'Zoe', 'capacity_kwh': 52, 'wallbox_type': 'none'})
        result = await self.prices(result, grid_fee=True)
        self.assertIn('- E-Auto Zoe: 52 kWh, ohne Wallbox (wird nur angezeigt)', result['description_placeholders']['summary'])
        result = await self.apply(result)
        self.assertEqual(result['description_placeholders']['devices'],
                         '- Zoe: wird nicht gesteuert, nur angezeigt (keine Wallbox eingetragen)')
        self.assertEqual(self.backend.current['devices'].get('electric_vehicles') or {}, {})

    async def test_without_devices_the_result_says_that_eos_plans_the_house(self):
        result = await self.through_tariff(await self.until_site())
        result = await self.apply(result)
        self.assertEqual(result['description_placeholders']['devices'],
                         '- Keine Geräte eingerichtet: EOS plant den Strom für dein Haus.')
        texts = json.loads((ROOT_DIR / 'de.json').read_text(encoding='utf-8'))['config']['step']['result']['description']
        # The next step: the entry is created with the last button, the plan is in the sidebar, nothing is switched.
        for words in ('**OK**', 'Seitenleiste unter **EOS Energiezentrale**', 'Keine Sorge: Es passiert noch nichts.'):
            self.assertIn(words, texts)

    async def test_a_setup_that_is_done_at_once_still_shows_its_result(self):
        result = await self.through_tariff(await self.until_site())

        async def done_at_once(flow):
            return {'valid': True, 'reasons': [], 'missing': []}
        # Home Assistant hands the answer of a page on to the step after a progress that is done already: the
        # result page would finish the setup without being shown.
        with patch.object(ConfigFlow, 'setup_job', done_at_once):
            result = await self.apply(result)
        self.assertEqual((result['type'], result['step_id']), ('form', 'result'))

    async def test_a_dynamic_tariff_uses_the_exchange_price_with_surcharges(self):
        result = await self.through_tariff(await self.until_site(), 'dynamic')
        # In DE-LU EOS gets the price forecast of the coming days: said in the summary.
        self.assertIn('- Strompreis: Börsenpreis DE-LU mit Preisprognose bis 5 Tage, plus 18 ct/kWh und 19 % Mehrwertsteuer',
                      result['description_placeholders']['summary'].split('\n'))
        result = await self.apply(result)
        self.assertEqual(result['step_id'], 'result')
        # A fresh EOS learns the forecast first (weather data): the result page says nobody has to do anything.
        self.assertIn('Zur Preisprognose', result['description_placeholders']['price_note'])
        self.assertIn('Du musst nichts tun', result['description_placeholders']['price_note'])
        config = self.backend.current
        self.assertEqual((config['elecprice']['provider'], config['elecprice']['energycharts']['bidding_zone']),
                         ('ElecPriceResidualLoad', 'DE-LU'))
        self.assertEqual(config['elecfee']['elecfeefixed']['consumption_amt_kwh']['windows'][0]['value'], 0.18)
        # The integration reads the price from EOS: the setup sets no price sensor.
        result = await self.step(result, {})
        self.assertEqual(result['type'], 'create_entry')
        self.assertEqual(entry_options(self.created_entry())['price_entity'], '')

    async def failed(self, prepare):
        result = await self.through_tariff(await self.until_site(), devices=('storage',))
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
        self.assertIn('Die Solaranlage fehlt', reasons)
        self.assertIn('Der Standort fehlt', reasons)
        self.assertIn('EOS: No pvforecast data for the location.', reasons)
        self.assertEqual(result['menu_options'], {'retry': 'Noch einmal versuchen', 'change': 'Angaben ändern',
                                                  'finish': 'Trotzdem fertigstellen'})
        # Fixed in EOS, then tried again with the same answers.
        self.backend.run_failure = None
        result = await self.step(result, {'next_step_id': 'retry'})
        self.assertEqual((result['type'], result['progress_action']), ('progress', 'apply'))
        await self.hass.async_block_till_done()
        result = await self.step(result)
        self.assertEqual(result['step_id'], 'result')

    async def test_a_device_without_instructions_is_named_as_the_user_named_it_and_can_be_removed(self):
        result = await self.failed(lambda: setattr(self.backend, 'run_failure', 'skip:battery1'))
        self.assertIn('EOS hat für Keller nichts geplant. Stimmen Größe und Leistung?',
                      result['description_placeholders']['reasons'])
        result = await self.step(result, {'next_step_id': 'change'})
        self.assertEqual((result['type'], result['step_id']), ('menu', 'change'))
        self.assertEqual(result['menu_options'], {
            'site': 'Zuhause', 'pv': 'Solaranlage', 'devices': 'Geräte hinzufügen',
            'remove_devices': 'Geräte entfernen oder neu eintragen', 'tariff': 'Strompreis und Einspeisung',
            'result_failed': 'Zurück'})
        result = await self.step(result, {'next_step_id': 'remove_devices'})
        options = form_fields(result)['devices'][1].config['options']
        self.assertEqual([row['label'] for row in options], ['Keller'])
        result = await self.step(result, {'devices': [options[0]['value']]})
        # Nothing left to remove; the storage can be entered again.
        self.assertEqual(set(result['menu_options']), {'site', 'pv', 'devices', 'tariff', 'result_failed'})
        result = await self.step(result, {'next_step_id': 'devices'})
        self.assertEqual(result['step_id'], 'devices')
        self.backend.run_failure = None
        result = await self.step(result, {'devices': []})
        result = await self.step(result, {'kind': 'fixed', 'price_ct': 32.5})
        # Without a storage or a car §14a is not asked again.
        self.assertEqual(result['step_id'], 'feedin')
        result = await self.apply(await self.step(result, {'kind': 'fixed', 'price_ct': 8.2}))
        self.assertEqual(result['step_id'], 'result')
        self.assertEqual((await self.step(result, {}))['type'], 'create_entry')
        self.assertEqual(list(self.created_entry().subentries.values()), [])

    async def test_a_setup_can_be_finished_although_eos_has_no_plan(self):
        result = await self.failed(lambda: setattr(self.backend, 'run_failure', 'skip:battery1'))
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
    """Home Assistant labels a form "Weiter" with ``last_step=False`` and its closing button ("OK" in German) only on the last one."""

    async def walk(self, devices):
        shown = []
        step = self.step

        async def recorded(result, values=None):
            following = await step(result, values)
            if following['type'] in ('form', 'menu'):
                shown.append((following['step_id'], following.get('last_step')))
            return following
        self.step = recorded
        result = await self.start()
        shown.append((result['step_id'], result['last_step']))
        result = await self.through_tariff(await self.step(result, {'eos_url': 'http://eos:8503'}), devices=devices)
        result = await self.apply(result)
        self.assertEqual(result['step_id'], 'result')
        return shown

    async def test_the_browser_can_send_every_page_with_a_collapsed_section_as_it_is_shown(self):
        """Home Assistant's form refuses a page whose collapsed section holds an empty required field.

        The user cannot see that field. A section key with a default starts the section empty in the browser."""
        forms = {}
        step = self.step

        async def recorded(result, values=None):
            following = await step(result, values)
            if following['type'] == 'form' and following.get('data_schema') is not None:
                forms.setdefault(following['step_id'], following)
            return following
        self.step = recorded
        await self.through_tariff(await self.until_site(), kind='dynamic', devices=('storage', 'vehicle', 'appliance'))
        hidden = {}
        for step_id, form in forms.items():
            fields = browser_view(form)
            inside = [name for name in browser_missing(fields, browser_start(fields)) if '.' in name]
            if inside:
                hidden[step_id] = inside
        self.assertEqual(hidden, {})
        # Without a known value a number field is empty, not the minimum the browser would put in.
        self.assertEqual({step_id: browser_invented(browser_view(form)) for step_id, form in forms.items()
                          if browser_invented(browser_view(form))}, {})
        self.assertLessEqual({'storage_quick', 'vehicle_quick', 'appliance_quick', 'tariff_dynamic', 'feedin'},
                             set(forms))
        storage = browser_view(forms['storage_quick'])
        self.assertEqual(browser_missing(storage, browser_start(storage)), [])
        # With the signed power sensor no second pair of sensors rides along in the collapsed section.
        sent = browser_start(storage)
        self.assertEqual(sent['battery_power'], 'sensor.battery_power')
        self.assertFalse({'charge_power', 'discharge_power'} & set(sent.get('advanced', {})))

    async def test_only_the_summary_and_the_result_finish_the_setup(self):
        shown = await self.walk(('storage', 'vehicle', 'appliance'))
        finishing = {step_id for step_id, last in shown if last is not False and last is not None}
        self.assertEqual(finishing, {'summary', 'result'}, shown)

    async def test_a_home_with_pv_and_nothing_else_needs_eight_pages(self):
        shown = await self.walk(())
        self.assertEqual([step_id for step_id, _ in shown],
                         ['user', 'site', 'pv', 'pv', 'devices', 'tariff', 'feedin', 'summary', 'result'])

    async def test_every_device_adds_one_page_and_a_storage_of_another_maker_one_question(self):
        shown = [step_id for step_id, _ in await self.walk(('storage', 'vehicle', 'appliance'))]
        self.assertEqual(shown[shown.index('devices') + 1:shown.index('tariff')],
                         ['storage_user', 'storage_topology', 'storage_quick', 'vehicle_quick', 'vehicle_control',
                          'appliance_quick'])


class Questions(GuidedSetup):
    """Only what cannot be derived is asked."""

    async def test_without_pv_there_are_no_planes_no_hybrid_question_and_no_feed_in(self):
        result = await self.step(await self.site(), {'direction': 'south', 'tilt': 30, 'more': False})
        self.assertEqual((result['type'], result['step_id']), ('form', 'devices'))
        result = await self.step(result, {'devices': ['manual_storage']})
        # Without PV the storage cannot share a device with it: no question.
        result = await self.add_storage(result, topology=None)
        result = await self.prices(result, feedin=False, grid_fee=True)
        summary = result['description_placeholders']['summary']
        self.assertIn('- Keine Solaranlage', summary)
        self.assertNotIn('Einspeisung', summary)
        config = await self.finished(result, 'no_pv')
        self.assertEqual(config['pvforecast'].get('planes') or [], [])
        self.assertEqual(config['feedintariff']['provider'], 'FeedInTariffFixed')
        self.assertEqual(window_values(config['feedintariff']['feedintarifffixed']['feed_in_tariff_amt_kwh']),
                         [('00:00', 'P1D', 0.0)])
        self.assertEqual(set(config['devices']['batteries']), {'battery1'})

    async def test_a_solar_system_of_no_size_does_not_pass(self):
        site = await self.site()
        for values in ({'kwp': 0}, {'more': True}):
            with self.subTest(values=values):
                result = await self.step(site, {'direction': 'south', 'tilt': 30, 'more': False, **values})
                self.assertEqual((result['step_id'], result['errors']), ('pv', {'kwp': 'kwp_missing'}))
        texts = json.loads((ROOT_DIR / 'de.json').read_text(encoding='utf-8'))['config']
        self.assertIn('z. B. 9,8', texts['error']['kwp_missing'])
        self.assertIn('lass das Feld leer', texts['step']['pv']['description'])

    async def test_pv_without_storage_asks_the_feed_in_but_not_for_the_grid_fee(self):
        result = await self.through_pv(await self.until_site())
        result = await self.through_devices(result)
        config = await self.finished(await self.prices(result), 'pv_only')
        self.assertEqual([row['peakpower'] for row in config['pvforecast']['planes']], [8.5, 4])
        self.assertEqual(window_values(config['feedintariff']['feedintarifffixed']['feed_in_tariff_amt_kwh']),
                         [('00:00', 'P1D', 0.082)])

    async def test_pv_with_a_hybrid_storage_a_car_and_an_appliance(self):
        result = await self.through_pv(await self.until_site())
        result = await self.step(result, {'devices': ['manual_storage', 'manual_vehicle', 'manual_appliance']})
        result = await self.add_appliance(await self.add_vehicle(await self.add_storage(result, 'hybrid')))
        result = await self.prices(result, grid_fee=True)
        config = await self.finished(result, 'hybrid_ev_appliance')
        self.assertEqual((set(config['devices']['batteries']), set(config['devices']['electric_vehicles'])),
                         ({'battery1'}, {'ev1'}))
        # No power was asked for: EOS plans with half the size per hour (10.2 kWh), not with a made-up 4.76 kW.
        adjusted = config['devices']['batteries']['battery1']['profile_adjustment']
        self.assertEqual((adjusted['nominal_capacity_wh'], adjusted['max_charge_power_w'], adjusted['max_discharge_power_w']),
                         (10200, 5100, 5100))
        entry = self.created_entry()
        self.assertEqual((entry.data['battery_charge_w'], entry.data['battery_discharge_w']), (5100, 5100))
        self.assertEqual([subentry.data.get('topology') for subentry in entry.subentries.values()
                          if subentry.subentry_type == 'storage'], ['hybrid'])

    async def test_the_first_setup_names_nothing_as_set_and_invents_no_price(self):
        result = await self.through_devices(await self.through_pv(await self.until_site()))
        self.assertEqual((result['step_id'], result['description_placeholders']['current']), ('tariff', ''))
        self.assertIsNone(suggested(form_fields(result)['price_ct'][0]))
        # A fixed price without a price does not pass.
        result = await self.step(result, {'kind': 'fixed'})
        self.assertEqual(result['errors'], {'price_ct': 'price_needed'})
        result = await self.step(result, {'kind': 'dynamic'})
        self.assertIsNone(suggested(form_fields(result)['fee_ct'][0]))

    def test_what_eos_would_only_start_with_is_not_shown_as_an_answer(self):
        """A fresh EOS has no price source: its draft (exchange price, 30 ct, 8.2 ct, 5000 kWh, 10 kW) is nobody's choice."""
        from custom_components.eos_energiezentrale.flow.guided_setup import answers_from
        location = {'latitude': 48.1, 'longitude': 11.6}
        draft = {'price_provider': 'ElecPriceEnergyCharts', 'price_zones': [{'start': '00:00', 'price_ct': 30}],
                 'feedin_ct': 8.2, 'annual_kwh': 5000, 'inverter_power_w': 10000}
        fresh = answers_from({'draft': draft, 'current_providers': {}}, location)
        self.assertEqual((fresh['tariff'], fresh['feedin'], fresh['annual_kwh'], fresh.get('inverter_kw')),
                         ({'kind': 'fixed'}, {'kind': 'fixed'}, 4000, None))
        chosen = answers_from({'draft': {**draft, 'price_provider': 'keep'}, 'inverter_power_w': 8000, 'current_providers': {
            'elecprice': 'ElecPriceEnergyCharts', 'load': 'LoadAkkudoktor', 'feedintariff': 'FeedInTariffFixed'}}, location)
        self.assertEqual((chosen['tariff']['kind'], chosen['feedin'], chosen['annual_kwh'], chosen['inverter_kw']),
                         ('dynamic', {'kind': 'fixed', 'price_ct': 8.2}, 5000, 8))

    def test_the_rated_power_of_the_inverter_is_a_number_and_else_the_size_of_the_solar_system(self):
        planes = [guided.plane('PV 1', 6, 90, 30), guided.plane('PV 2', 3.8, 270, 30)]
        answers = {'latitude': 48.1, 'longitude': 11.6, 'planes': planes, 'tariff': {'kind': 'fixed', 'price_ct': 30},
                   'feedin': {'kind': 'none'}, 'grid_fee': {'module': 'none'}}
        loaded = {'draft': {'inverter_power_w': 10000}, 'providers': {}}
        self.assertEqual(guided.fill_draft(loaded, {**answers, 'inverter_kw': 8})['inverter_power_w'], 8000)
        self.assertEqual(guided.fill_draft(loaded, answers)['inverter_power_w'], 9800)
        # An inverter EOS already has keeps its power when nothing is entered; without PV nothing is derived.
        self.assertEqual(guided.fill_draft({**loaded, 'inverter_power_w': 10000}, answers)['inverter_power_w'], 10000)
        self.assertEqual(guided.fill_draft(loaded, {**answers, 'planes': []})['inverter_power_w'], 10000)

    async def test_the_solar_page_asks_the_rated_power_once_and_the_summary_names_it(self):
        result = await self.step(await self.until_site(), {'location': {'latitude': 48.1, 'longitude': 11.6},
                                                           'annual_kwh': 4500})
        self.assertEqual(result['step_id'], 'pv')
        self.assertIsNone(suggested(form_fields(result)['inverter_kw'][0]))
        result = await self.step(result, {'kwp': 8.5, 'direction': 'south', 'tilt': 35, 'inverter_kw': 8, 'more': True})
        self.assertNotIn('inverter_kw', form_fields(result))
        result = await self.step(result, {'kwp': 4, 'direction': 'west', 'tilt': 20, 'more': False})
        flow = self.manager._progress[result['flow_id']]
        self.assertEqual(flow.answers['inverter_kw'], 8)
        self.assertIn('- Solaranlage: 8,5 kWp nach Süd, 4 kWp nach West, Wechselrichter 8 kW',
                      (await flow.summary_placeholders())['summary'].split('\n'))

    async def test_price_zone_and_vat_follow_the_country_of_home_assistant(self):
        for country, expected in (('AT', ('AT', 20)), ('DE', ('DE-LU', 19)), (None, ('DE-LU', 19))):
            with self.subTest(country=country):
                self.hass.config.country = country
                result = await self.through_devices(await self.through_pv(await self.until_site()))
                result = await self.step(result, {'kind': 'dynamic'})
                # Asked is the surcharge; zone and tax are collapsed with the values of the country.
                self.assertEqual([str(key) for key in result['data_schema'].schema], ['fee_ct', 'advanced'])
                fields = form_fields(result)
                self.assertEqual((fields['bidding_zone'][0].default(), fields['vat_percent'][0].default()), expected)
                result = await self.step(result, {'fee_ct': 14})
                self.assertEqual(result['step_id'], 'feedin')
                tariff = self.manager._progress[result['flow_id']].answers['tariff']
                self.assertEqual((tariff['bidding_zone'], tariff['vat_percent']), expected)
                self.manager.async_abort(result['flow_id'])


class House(GuidedSetup):
    """The measurements of the house: from the energy dashboard without a page, else looked for, else none."""

    async def without_dashboard(self):
        patcher = patch(ROOT + 'flow.energy_prefs.async_preferences', new=AsyncMock(return_value=None))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_sensors_that_look_like_the_house_are_offered_with_an_explanation(self):
        await self.without_dashboard()
        result = await self.step(await self.start(), {'eos_url': 'http://eos:8503'})
        self.assertEqual(result['step_id'], 'house')
        shown = {key: suggested(value[0]) for key, value in form_fields(result).items()}
        self.assertEqual(shown, {'pv_entity': 'sensor.pv_power', 'grid_entity': 'sensor.grid_power',
                                 'house_entity': 'sensor.home_power'})
        texts = json.loads((ROOT_DIR / 'de.json').read_text(encoding='utf-8'))['config']['step']['house']
        self.assertEqual(set(texts['data_description']), set(shown))
        self.assertIn('lässt du einfach leer', texts['description'])
        # Left empty: EOS works with the yearly consumption.
        result = await self.step(result, {})
        self.assertEqual(result['step_id'], 'site')
        result = await self.through_tariff(result)
        self.assertIn('- Messwerte des Hauses: keine; EOS rechnet mit dem Jahresverbrauch.',
                      result['description_placeholders']['summary'])

    async def test_without_any_such_sensor_the_page_is_not_shown(self):
        await self.without_dashboard()
        for entity in ('sensor.grid_power', 'sensor.pv_power', 'sensor.home_power', 'sensor.battery_power'):
            self.hass.states.async_remove(entity)
        result = await self.step(await self.start(), {'eos_url': 'http://eos:8503'})
        self.assertEqual(result['step_id'], 'site')


class FoundDevices(GuidedSetup):
    """One list of what Home Assistant knows, of every kind; one page for each ticked device."""

    def listed(self, result):
        marker, field = form_fields(result)['devices']
        return [row['label'] for row in field.config['options']], marker.default()

    async def test_a_huawei_hybrid_a_vw_with_go_e_and_two_appliances_are_offered_and_filled_in(self):
        from helpers.found_devices import add_house
        ids = await add_house(self.hass)
        result = await self.through_pv(await self.until_site())
        self.assertEqual((result['type'], result['step_id']), ('form', 'devices'))
        labels, ticked = self.listed(result)
        # The name the device has in Home Assistant first, maker and model in brackets; the lamp is no appliance.
        self.assertEqual(labels, [
            'Speicher: Huawei LUNA2000', 'E-Auto: Volkswagen ID.3', 'Haushaltsgerät: Geschirrspüler (Bosch SMV6ZCX42E)',
            'Haushaltsgerät: Steckdose Waschmaschine (Shelly Plug S)', 'Speicher von Hand eintragen',
            'E-Auto von Hand eintragen', 'Haushaltsgerät von Hand eintragen (z. B. Spülmaschine)'])
        self.assertEqual(ticked, [f"storage:{ids['luna']}", f"vehicle:{ids['id3']}", f"appliance:{ids['dish']}",
                                  f"appliance:{ids['plug']}"])
        result = await self.step(result, {'devices': ticked})
        # A Huawei is a hybrid inverter: no question. Asked is what Home Assistant cannot know.
        self.assertEqual(result['step_id'], 'storage_quick')
        self.assertEqual([str(key) for key in result['data_schema'].schema], ['name', 'capacity_kwh', 'host', 'control', 'advanced'])
        fields = form_fields(result)
        self.assertEqual((fields['name'][0].default(), fields['control'][0].default()), ('Huawei LUNA2000', 'observe'))
        answer = {'name': 'Luna', 'capacity_kwh': 10, 'host': 'inverter.local', 'control': 'observe'}
        with patch('socket.create_connection', side_effect=OSError('refused')):
            # The inverter does not answer: said on the page; sent again, the address is taken.
            failed = await self.step(result, answer)
            self.assertEqual((failed['step_id'], failed['errors']), ('storage_quick', {'host': 'device_unreachable'}))
            result = await self.step(failed, answer)
        self.assertEqual(result['step_id'], 'vehicle_quick')
        shown = {key: suggested(value[0]) for key, value in form_fields(result).items()}
        self.assertEqual(shown, {'name': 'Volkswagen ID.3', 'capacity_kwh': None, 'soc_entity': 'sensor.id3_battery_level',
                                 'wallbox_type': 'goe_http_v2', 'soc_scale': 'percent', 'range_entity': 'sensor.id3_range',
                                 'connected_entity': 'binary_sensor.id3_plug'})
        result = await self.step(result, {'name': 'ID.3', 'capacity_kwh': 58, 'soc_entity': 'sensor.id3_battery_level',
                                          'wallbox_type': 'goe_http_v2'})
        # The wallbox has an address of its own: asked, never taken from a default.
        self.assertEqual(result['step_id'], 'vehicle_control')
        result = await self.step(result, {'url': 'http://charger.local', 'max_current_a': 16, 'max_phases': '3'})
        kinds = []
        for _ in range(2):
            self.assertEqual(result['step_id'], 'appliance_quick')
            fields = form_fields(result)
            kinds.append(fields['kind'][0].default())
            result = await self.step(result, {'kind': kinds[-1], 'entity': suggested(fields['entity'][0])})
        self.assertEqual(kinds, ['dishwasher', 'washer'])
        result = await self.prices(result, grid_fee=True)
        self.assertEqual(result['description_placeholders']['summary'].split('\n')[2:7], [
            '- Speicher Luna: 10 kWh, nur anzeigen', '- E-Auto ID.3: 58 kWh, mit Wallbox',
            '- Haushaltsgerät Geschirrspüler', '- Haushaltsgerät Waschmaschine', '- Strompreis: Festpreis, 32,5 ct/kWh'])
        config = await self.finished(result, 'found')
        self.assertEqual(set(config['devices']['electric_vehicles']), {'ev1'})
        storage = next(s for s in self.created_entry().subentries.values() if s.subentry_type == 'storage')
        self.assertEqual((storage.data['plugin'], storage.data['topology'], storage.data['parameters']['remote_control']),
                         ('huawei_modbus', 'hybrid', False))

    async def test_a_device_that_answers_at_its_address_passes(self):
        from helpers.found_devices import HOUSE, add_house
        ids = await add_house(self.hass, {'luna': HOUSE['luna']})
        result = await self.through_pv(await self.until_site())
        result = await self.step(result, {'devices': [f"storage:{ids['luna']}"]})
        with patch('socket.create_connection') as connection:
            result = await self.step(result, {'name': 'Luna', 'capacity_kwh': 10, 'host': 'inverter.local', 'control': 'observe'})
        self.assertEqual(result['step_id'], 'tariff')
        self.assertEqual(connection.call_args.args[0], ('inverter.local', 502))

    async def test_the_name_given_in_home_assistant_comes_first(self):
        from homeassistant.helpers import device_registry as dr
        from helpers.found_devices import HOUSE, add_house
        ids = await add_house(self.hass, {'luna': HOUSE['luna']})
        dr.async_get(self.hass).async_update_device(ids['luna'], name_by_user='Akku im Keller')
        result = await self.through_pv(await self.until_site())
        self.assertEqual(self.listed(result)[0][0], 'Speicher: Akku im Keller (Huawei LUNA2000)')
        result = await self.step(result, {'devices': [f"storage:{ids['luna']}"]})
        self.assertEqual(form_fields(result)['name'][0].default(), 'Akku im Keller')

    async def test_nothing_ticked_means_no_device_and_what_was_offered_is_not_ticked_again(self):
        from helpers.found_devices import HOUSE, add_house
        ids = await add_house(self.hass, {key: HOUSE[key] for key in ('luna', 'dish')})
        result = await self.through_pv(await self.until_site())
        self.assertEqual(len(self.listed(result)[1]), 2)
        result = await self.step(result, {'devices': []})
        self.assertEqual(result['step_id'], 'tariff')
        flow = self.manager._progress[result['flow_id']]
        result = await flow.async_step_devices()
        self.assertEqual(self.listed(result)[1], [])
        result = await flow.async_step_devices({'devices': ['manual_appliance']})
        self.assertEqual(result['step_id'], 'appliance_quick')
        self.assertEqual(form_fields(result)['kind'][0].default(), 'dishwasher')
        self.assertIsNone(suggested(form_fields(result)['name'][0]))
        self.assertTrue(ids)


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
        # Run again, the page says what is set; in the first setup there is nothing to say.
        self.assertEqual((result['type'], result['description_placeholders']['current']),
                         ('form', 'Zurzeit: Tibber.'))
        result = await flow.async_step_tariff({'kind': 'fixed', 'price_ct': 28})
        # The house has a heat pump: §14a is asked.
        self.assertEqual(result['step_id'], 'grid_fee')
        result = await flow.async_step_grid_fee_none()
        self.assertEqual(result['step_id'], 'feedin')
        result = await flow.async_step_feedin({'kind': 'fixed', 'price_ct': 7})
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


def summary_line(result, topic):
    """What the summary says about a topic ("Strompreis")."""
    start = f'- {topic}: '
    return next(line[len(start):] for line in result['description_placeholders']['summary'].split('\n')
                if line.startswith(start))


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
        # §14a is asked with a storage, a wallbox or a heat pump; these tests are about the prices.
        asked = patch.object(ConfigFlow, 'asks_grid_fee', return_value=True)
        asked.start()
        self.addCleanup(asked.stop)
        result = await self.site()
        result = await self.step(result, {'kwp': 8.5, 'direction': 'south', 'tilt': 35, 'more': False})
        result = await self.through_devices(result)
        self.assertEqual(form_fields(result)['kind'][1].config['options'], ['fixed', 'dynamic', 'tibber', 'timed'])
        return result

    async def test_tibber_asks_for_the_token_in_a_password_field_and_never_stores_it(self):
        from homeassistant.helpers import selector
        self.backend.current['elecprice'] = {'provider': 'ElecPriceFixed'}
        result = await self.step(await self.until_tariff(), {'kind': 'tibber'})
        fields = form_fields(result)
        self.assertEqual(fields['tibber_token'][1].config['type'], selector.TextSelectorType.PASSWORD)
        self.assertEqual(result['description_placeholders']['token'], 'Trag deinen Token ein.')
        result = await self.step(result, {})
        self.assertEqual(result['errors'], {'tibber_token': 'tibber_token_missing'})
        result = await self.step(result, {'tibber_token': 'has a space'})
        self.assertEqual(result['errors'], {'tibber_token': 'tibber_token_invalid'})
        result = await self.step(result, {'tibber_token': 'tibber_pat_abcdef123'})
        result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        result = await self.step(result, {'kind': 'none'})
        self.assertEqual(summary_line(result, 'Einspeisung'), 'Keine Vergütung')
        result = await self.apply(result)
        self.assertEqual(self.backend.current['elecprice']['tibber']['access_token'], 'tibber_pat_abcdef123')
        result = await self.step(result, {})
        entry = self.created_entry()
        self.assertNotIn('tibber_pat', json.dumps({**entry.data, **entry.options}))
        self.assertEqual(entry.data['guided_tariff']['tariff'], {'kind': 'tibber', 'home_id': ''})
        # The control reads no tariff answers.
        self.assertNotIn('guided_tariff', entry_options(entry))

    async def test_own_time_windows_are_checked_on_the_page(self):
        result = await self.step(await self.until_tariff(), {'kind': 'timed'})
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
        result = await self.step(result, {'kind': 'market', 'market': {'source': 'energycharts', 'bidding_zone': 'DE-LU',
                                                                         'fee_ct': 0.4}})
        self.assertEqual(summary_line(result, 'Strompreis'), 'Zeitvariabel: 30 ct/kWh, 23:00–05:00 Uhr 20 ct/kWh')
        self.assertEqual(summary_line(result, 'Einspeisung'),
                         'Direktvermarktung zum Börsenpreis DE-LU (Energy-Charts), abzüglich 0,4 ct/kWh Gebühr')

    async def test_a_time_variable_tariff_set_up_later_uses_marked_example_values(self):
        result = await self.step(await self.until_tariff(), {'kind': 'timed'})
        result = await self.step(result, {'next_step_id': 'tariff_timed_later'})
        options = fields_of(result, 'example')
        self.assertEqual([row for row in options.config['options']], ['night', 'heat'])
        result = await self.step(result, {'example': 'heat', 'normal_ct': 32})
        result = await self.step(result, {'next_step_id': 'grid_fee_none'})
        result = await self.step(result, {'kind': 'none'})
        self.assertEqual(summary_line(result, 'Strompreis'),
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
        result = await self.step(await self.until_tariff(), {'kind': kind, **({'price_ct': 31} if kind == 'fixed' else {})})
        if kind != 'fixed':
            result = await self.step(result, {'tibber_token': 'tibber_pat_abcdef123'})
        self.assertEqual(set(result['menu_options']), {'grid_fee_none', 'grid_fee_modul1', 'grid_fee_modul2', 'grid_fee_modul3'})
        # Nothing was chosen yet: the first setup names nothing as set.
        self.assertEqual(result['description_placeholders']['current'], '')
        return result

    async def summary(self, result):
        return await self.step(result, {'kind': 'none'})

    async def test_module_2_is_kept_with_an_honest_note(self):
        result = await self.step(await self.until_grid_fee(), {'next_step_id': 'grid_fee_modul2'})
        # No page that only informs: what module 2 means stands below the entry of the menu.
        self.assertEqual((result['type'], result['step_id']), ('form', 'feedin'))
        texts = json.loads((ROOT_DIR / 'de.json').read_text(encoding='utf-8'))['config']['step']['grid_fee']
        self.assertIn('nur einen Strompreis für das ganze Haus', texts['menu_option_descriptions']['grid_fee_modul2'])
        result = await self.summary(result)
        self.assertEqual(summary_line(result, 'Netzentgelt nach §14a'),
                         'Modul 2 (eigener Zähler; EOS rechnet noch mit einem Preis für das ganze Haus)')
        await self.apply(result)
        self.assertEqual(window_values(self.backend.current['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']),
                         [('00:00', 'P1D', 0.31)])

    async def test_module_3_set_up_later_is_reminded_on_the_summary(self):
        result = await self.step(await self.until_grid_fee(), {'next_step_id': 'grid_fee_modul3'})
        self.assertEqual(set(result['menu_options']), {'grid_fee_modul3_windows', 'grid_fee_modul3_later'})
        result = await self.summary(await self.step(result, {'next_step_id': 'grid_fee_modul3_later'}))
        self.assertIn('noch nicht eingerichtet', summary_line(result, 'Netzentgelt nach §14a'))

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
        # The standard fee starts empty (the browser would show a required number as 0) and is asked for.
        self.assertEqual(browser_invented(browser_view(result)), [])
        missing = await self.step(result, {'st': {}, 'ht': {'ht_ct': 12, 'ht_times': '17-21'}})
        self.assertEqual(missing['errors'], {'base': 'st_needed'})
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
        self.assertEqual(summary_line(result, 'Netzentgelt nach §14a'), 'Modul 3: HT 12 / ST 8 / NT 2 ct/kWh netto')
        await self.apply(result)
        windows = self.backend.current['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']['windows']
        self.assertEqual([(row['start_time'][:5], row['value']) for row in windows],
                         [('00:00', .2386), ('06:00', .31), ('17:00', .3576), ('21:00', .31)])

    async def test_with_tibber_module_3_says_it_is_not_added(self):
        self.backend.current['elecprice'] = {'provider': 'ElecPriceFixed'}
        result = await self.step(await self.until_grid_fee('tibber'), {'next_step_id': 'grid_fee_modul3'})
        self.assertIn('Preis von Tibber', result['description_placeholders']['note'])
