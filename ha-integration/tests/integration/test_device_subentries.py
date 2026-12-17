"""Storages, inverters and vehicles as subentries: forms built from the plugins, checks of the whole
configuration, the reconfigure menu, and what the energy core reads afterwards."""
import json
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.config_entries import ConfigSubentry

from custom_components.eos_energiezentrale.bridge.configuration import ENTRY_VERSION, entry_options
from custom_components.eos_energiezentrale.config_flow import ConfigFlow
from custom_components.eos_energiezentrale.const import DOMAIN
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from custom_components.eos_energiezentrale.flow.subentry_flows import InverterFlow, StorageFlow, VehicleFlow
from custom_components.eos_energiezentrale.flow.validation import validate_options
from helpers.common import ROOT
from helpers.forms import form_fields, suggested
from helpers.homeassistant import HomeAssistantCase
from helpers.plugins import generic_wallbox

FLOWS = {'storage': StorageFlow, 'inverter': InverterFlow, 'vehicle': VehicleFlow}
EOS_CONFIG = 'custom_components.eos_energiezentrale.energy.sdk.http.request'
GENERIC = {'soc': 'sensor.soc', 'charge_power': 'sensor.charge', 'discharge_power': 'sensor.discharge',
           'mode': 'input_select.battery', 'charge_limit': 'input_number.charge', 'discharge_limit': 'input_number.discharge'}


def fields(result, key):
    return next(value for name, value in result['data_schema'].schema.items() if str(name) == key)


class SubentryCase(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # Devices live in subentries from version 2; this entry starts without any device.
        self.hass.config_entries.async_update_entry(self.entry, version=ENTRY_VERSION, data={
            key: value for key, value in self.entry.data.items() if key not in ('devices', 'vehicles')})

    def add(self, kind, data, title=None):
        subentry = ConfigSubentry(data=MappingProxyType(data), subentry_type=kind, title=title or data.get('name', data['id']),
                                  unique_id=f"{kind}:{data['id']}")
        self.hass.config_entries.async_add_subentry(self.entry, subentry)
        return subentry

    def flow(self, kind, subentry=None, language='de'):
        flow = FLOWS[kind]()
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, kind)
        flow.context = {'source': 'reconfigure' if subentry else 'user', 'language': language,
                        **({'subentry_id': subentry.subentry_id} if subentry else {})}
        return flow

    def saved(self, kind, result):
        """Keep what a finished flow returns as Home Assistant would."""
        self.assertEqual(result['type'], 'create_entry', result.get('errors'))
        return self.add(kind, result['data'], result['title'])

    def options(self):
        return entry_options(self.entry)


class Storages(SubentryCase):
    async def test_the_integration_page_offers_each_kind_of_device(self):
        self.assertEqual(set(ConfigFlow.async_get_supported_subentry_types(self.entry)),
                         {'storage', 'inverter', 'vehicle', 'appliance'})

    async def test_a_storage_is_added_from_its_plugin_form_without_network_access(self):
        with patch('socket.create_connection') as connect:
            flow = self.flow('storage')
            form = await flow.async_step_user({'name': 'Keller', 'plugin': 'generic'})
            self.assertEqual(form['step_id'], 'device')
            self.assertIn('soc_scale', form_fields(form))
            result = await flow.async_step_device({'capacity_kwh': 10, **GENERIC, 'grid_source': False,
                                                   'charge_w': 5000, 'discharge_w': 4000})
            subentry = self.saved('storage', result)
            connect.assert_not_called()
        self.assertEqual((subentry.title, subentry.unique_id), ('Keller', 'storage:keller'))
        rows = json.loads(self.options()['devices'])
        self.assertEqual(rows, [{'id': 'keller', 'name': 'Keller', 'kind': 'battery', 'plugin': 'generic',
                                 'parameters': {**GENERIC, **{key: value for key, value in rows[0]['parameters'].items()
                                                              if key not in GENERIC}},
                                 'grid_source': False, 'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 4000}])
        validate_options(self.options())

    async def test_devices_are_chosen_by_plain_names_in_alphabetical_order(self):
        for kind, default, expected in (
                ('storage', 'generic', ['Anderer Speicher über Home Assistant', 'Deye (Modbus)',
                                        'Fronius GEN24 (Modbus)', 'Fronius GEN24 mit BYD (über Home Assistant)',
                                        'Huawei SUN2000/LUNA2000 (Modbus)', 'Victron GX (Home-Assistant-Integration)',
                                        'Victron GX (Modbus)', 'Victron GX (Venus MQTT, HACS)']),
                ('inverter', 'generic', ['Anderer Wechselrichter über Home Assistant', 'Deye (Modbus)', 'Fronius (Modbus)',
                                         'Huawei SUN2000 (Modbus)'])):
            with self.subTest(kind=kind):
                form = await self.flow(kind).async_step_user()
                self.assertEqual([row['label'] for row in fields(form, 'plugin').config['options']], expected)
                self.assertEqual(next(key for key in form['data_schema'].schema if str(key) == 'plugin').default(), default)
        options = fields(await self.flow('storage', language='en').async_step_user(), 'plugin').config['options']
        self.assertIn({'value': 'generic', 'label': 'Other storage through Home Assistant'}, options)
        self.assertEqual([row['label'] for row in options], sorted((row['label'] for row in options), key=str.casefold))

    async def test_a_storage_known_to_home_assistant_is_preselected(self):
        from homeassistant.helpers import entity_registry as er
        registry = er.async_get(self.hass)
        registry.async_get_or_create('sensor', 'fronius', 'inverter-power', suggested_object_id='fronius_power')
        preselected = lambda form: next(key for key in form['data_schema'].schema if str(key) == 'plugin').default()
        # A known integration with entities.
        self.assertEqual(preselected(await self.flow('storage').async_step_user()), 'fronius_modbus')
        # The battery of the energy dashboard decides over other integrations.
        soc = registry.async_get_or_create('sensor', 'huawei_solar', 'battery-soc', suggested_object_id='luna_soc')
        flow = self.flow('storage')
        flow.suggestions = {'battery_soc': soc.entity_id}
        self.assertEqual(preselected(await flow.async_step_user()), 'huawei_modbus')
        with patch('custom_components.eos_energiezentrale.flow.plugin_choice.async_suggestions',
                   new=AsyncMock(return_value={'battery_soc': soc.entity_id})):
            self.assertEqual(preselected(await self.flow('storage').async_step_user()), 'huawei_modbus')
        # An unknown battery falls back to the known integration, then to the generic storage.
        flow = self.flow('storage')
        flow.suggestions = {'battery_soc': 'sensor.unknown_soc'}
        registry.async_remove(soc.entity_id)
        self.assertEqual(preselected(await flow.async_step_user()), 'fronius_modbus')

    async def test_plugin_forms_need_only_what_the_plugin_reads(self):
        cases = {'fronius_modbus': ({'host'}, {'soc'}, {'host': 'inverter.local'}),
                 'deye_modbus': ({'host', 'remote_control'}, {'soc'}, {'host': 'gateway.local'}),
                 'victron_modbus': ({'host'}, {'soc'}, {'host': 'gx.local'}),
                 'victron_ha': ({'soc', 'charge_limit'}, set(), {'soc': 'sensor.victron_soc', 'battery_power': 'sensor.victron_power',
                                                                 'grid': 'sensor.victron_grid'}),
                 'victron_gx': ({'soc', 'charge_limit'}, set(), {'soc': 'sensor.victron_soc', 'battery_power': 'sensor.victron_power',
                                                                 'grid': 'sensor.victron_grid'})}
        for plugin, (present, absent, parameters) in cases.items():
            with self.subTest(plugin=plugin), patch('socket.create_connection') as connect:
                flow = self.flow('storage')
                form = await flow.async_step_user({'name': plugin, 'plugin': plugin})
                control = form_fields(form)
                self.assertTrue(present <= set(control), set(control))
                self.assertFalse(absent & set(control))
                if 'control_enabled' in control:
                    self.assertIs(suggested(control['control_enabled'][0]), False)
                if 'soc' in control:
                    self.assertEqual(control['soc'][1].config['domain'], ['sensor'])
                result = await flow.async_step_device({'capacity_kwh': 10, 'charge_w': 5000, 'discharge_w': 5000,
                                                       'grid_source': True, **parameters})
                self.assertEqual(result['type'], 'create_entry', result.get('errors'))
                subentry = self.saved('storage', result)
                values = self.options()
                self.hass.config_entries.async_remove_subentry(self.entry, subentry.subentry_id)
                validate_options(values)
                driver = Configuration(values, Mock(), self.directory).battery.batteries[0][1]
                self.assertEqual(driver.info.identifier, plugin)
                if plugin != 'fronius_modbus':
                    # Victron and Deye only charge from the grid once remote control is enabled.
                    self.assertFalse(driver.features.grid_charge)
                connect.assert_not_called()

    async def test_victron_parameter_errors_are_shown_on_the_field_and_save_nothing(self):
        for params, key in (({'port': 502.5}, 'port'), ({'host': 'http://private-host'}, 'host'),
                            ({'charge_efficiency': 95}, 'charge_efficiency'), ({'discharge_efficiency': 0}, 'discharge_efficiency'),
                            ({'control_enabled': True}, 'release_charge_current'),
                            ({'control_enabled': True, 'release_charge_current': -1}, 'release_discharge_power'),
                            ({'max_discharge_power': 4501}, 'max_discharge_power')):
            with self.subTest(params=params), patch('socket.create_connection') as connect:
                flow = self.flow('storage')
                await flow.async_step_user({'name': 'Victron', 'plugin': 'victron_modbus'})
                result = await flow.async_step_device({'capacity_kwh': 32, 'charge_w': 5000, 'discharge_w': 5000,
                                                       'grid_source': True, 'host': 'gx.test', **params})
                connect.assert_not_called()
                self.assertEqual((result['type'], result['errors']), ('form', {key: 'victron_' + key}))
        self.assertEqual(self.entry.subentries, {})

    async def test_a_second_device_gets_its_own_id_and_two_grid_meters_are_refused(self):
        self.add('storage', {'id': 'main', 'name': 'Main', 'kind': 'battery', 'plugin': 'fronius_modbus', 'grid_source': True,
                             'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000, 'parameters': {'host': 'main.local'}})
        flow = self.flow('inverter')
        await flow.async_step_user({'name': 'Main', 'plugin': 'generic'})
        self.assertEqual(flow.data['id'], 'main_2')
        result = await flow.async_step_device({'grid_source': True, 'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac',
                                               'grid': 'sensor.grid'})
        self.assertEqual(result['errors'], {'base': 'invalid_config'})
        result = await flow.async_step_device({'grid_source': False, 'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac'})
        self.saved('inverter', result)
        config = Configuration(self.options(), Mock(), self.directory)
        self.assertEqual(len(config.battery.devices), 2)

    async def test_reconfigure_opens_a_menu_and_changes_only_its_part(self):
        storage = self.add('storage', {'id': 'keller', 'name': 'Keller', 'kind': 'battery', 'plugin': 'generic',
                                       'grid_source': False, 'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000,
                                       'parameters': GENERIC})
        menu = await self.flow('storage', storage).async_step_reconfigure()
        self.assertEqual(menu['menu_options'], {'basics': 'Grunddaten', 'measurements': 'Messwerte', 'control': 'Steuerung'})
        flow = self.flow('storage', storage)
        await flow.async_step_reconfigure()
        form = await flow.async_step_control()
        self.assertEqual({str(key) for key in form['data_schema'].schema}, {'grid_source', 'charge_w', 'discharge_w'})
        with patch.object(flow, 'async_update_and_abort', wraps=flow.async_update_and_abort) as update:
            result = await flow.async_step_control({'grid_source': False, 'charge_w': 3000, 'discharge_w': 2500})
        self.assertEqual((result['type'], result['reason']), ('abort', 'reconfigure_successful'))
        data = update.call_args.kwargs['data']
        self.assertEqual((data['charge_w'], data['discharge_w'], data['parameters'], data['id']), (3000, 2500, GENERIC, 'keller'))

    async def test_another_plugin_asks_for_its_own_parameters(self):
        inverter = self.add('inverter', {'id': 'roof', 'name': 'Roof', 'kind': 'inverter', 'plugin': 'generic',
                                         'grid_source': False, 'parameters': {'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac'}})
        flow = self.flow('inverter', inverter)
        await flow.async_step_reconfigure()
        form = await flow.async_step_basics({'name': 'Roof', 'plugin': 'fronius_modbus'})
        self.assertEqual(form['step_id'], 'measurements')
        control = form_fields(form)
        self.assertIn('host', control)
        self.assertNotIn('solar', control)
        with patch('socket.create_connection') as connect:
            result = await flow.async_step_measurements({'host': 'roof.local'})
            connect.assert_not_called()
        self.assertEqual(result['reason'], 'reconfigure_successful')
        row = json.loads(self.options()['devices'])[0]
        self.assertEqual((row['plugin'], row['parameters']['host']), ('fronius_modbus', 'roof.local'))

    async def test_a_single_storage_of_an_older_version_becomes_a_listed_device_when_changed(self):
        params = {'host': 'primary.local', 'battery_capacity_wh': 10000, 'additional_inverters': json.dumps({
            'roof': {'host': 'pv.local'}, 'garage': {'host': 'battery.local', 'battery': True, 'capacity_wh': 20000}})}
        legacy = self.add('storage', {'id': 'primary', 'name': '', 'legacy': {
            'battery_type': 'fronius_modbus', 'battery_parameters': json.dumps(params)}}, 'Fronius GEN24 direct Modbus TCP')
        self.assertEqual(self.options()['devices'], 'null')
        flow = self.flow('storage', legacy)
        await flow.async_step_reconfigure()
        with patch('socket.create_connection') as connect:
            result = await flow.async_step_control({'grid_source': True, 'charge_w': 5000, 'discharge_w': 5000})
            connect.assert_not_called()
        self.assertEqual(result['reason'], 'reconfigure_successful')
        kinds = sorted((subentry.subentry_type, subentry.unique_id) for subentry in self.entry.subentries.values())
        self.assertEqual(kinds, [('inverter', 'inverter:roof'), ('storage', 'storage:garage'), ('storage', 'storage:primary')])
        # The device identifier of the primary storage stays <entry>_storage_primary.
        self.assertEqual(flow.data['id'], 'primary')

    async def test_stored_parameters_are_shown_in_their_own_fields(self):
        row = {'id': 'gx', 'name': 'GX', 'kind': 'battery', 'plugin': 'victron_modbus', 'grid_source': True,
               'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000,
               'parameters': {'host': 'gx.local', 'phases': '1', 'dc_pv_enabled': False, 'ac_pv_output_enabled': True}}
        flow = self.flow('storage', self.add('storage', row))
        await flow.async_step_reconfigure()
        form = form_fields(await flow.async_step_measurements())
        self.assertEqual({key: suggested(form[key][0]) for key in ('host', 'phases', 'dc_pv_enabled', 'ac_pv_output_enabled')},
                         {'host': 'gx.local', 'phases': '1', 'dc_pv_enabled': False, 'ac_pv_output_enabled': True})
        self.assertEqual(form['phases'][1].config['translation_key'], 'plugin_battery_victron_modbus_phases')

    async def test_plugin_labels_resolve_through_native_ha_translations_with_english_fallback(self):
        from homeassistant.helpers.translation import async_get_translations
        integration = SimpleNamespace(file_path=ROOT / 'custom_components' / DOMAIN, has_translations=True,
                                      name='EOS Energiezentrale')
        step = f'component.{DOMAIN}.config_subentries.storage.step.measurements'
        with patch('homeassistant.helpers.translation.async_get_integrations', new=AsyncMock(return_value={DOMAIN: integration})):
            for language, label, option in (('de', 'Phasen der Anlage', 'Dreiphasig'), ('en', 'System phases', 'Three phases'),
                                            ('fr', 'System phases', 'Three phases')):
                translated = await async_get_translations(self.hass, language, 'config_subentries', {DOMAIN})
                self.assertEqual(translated[f'{step}.data.phases'], label)
                self.assertTrue(translated[f'{step}.data_description.phases'])
                options = await async_get_translations(self.hass, language, 'selector', {DOMAIN})
                self.assertEqual(options[f'component.{DOMAIN}.selector.plugin_battery_victron_modbus_phases.options.3'], option)
            for language in ('de', 'en', 'es'):
                translated = await async_get_translations(self.hass, language, 'config_subentries', {DOMAIN})
                for kind in ('storage', 'inverter', 'vehicle', 'appliance'):
                    with self.subTest(language=language, kind=kind):
                        self.assertTrue(translated[f'component.{DOMAIN}.config_subentries.{kind}.initiate_flow.user'])
                        self.assertTrue(translated[f'component.{DOMAIN}.config_subentries.{kind}.step.reconfigure.menu_options.basics'])


class Vehicles(SubentryCase):
    async def test_a_vehicle_with_its_own_wallbox_gets_a_new_eos_resource(self):
        params, _ = generic_wallbox()
        with patch(EOS_CONFIG, side_effect=OSError('offline')):
            flow = self.flow('vehicle')
            form = await flow.async_step_user()
            choices = fields(form, 'wallbox_type').config['options']
            self.assertIn({'value': 'none', 'label': 'Keine eigene Wallbox'}, choices)
            self.assertEqual(next(row['label'] for row in choices if row['value'] == 'goe_http_v2'), 'go-e Charger')
            self.assertEqual(fields(form, 'wallbox_type').config['options'], choices)
            self.assertEqual(next(key for key in form['data_schema'].schema if str(key) == 'wallbox_type').default(), 'none')
            form = await flow.async_step_user({'name': 'Familienauto', 'wallbox_type': 'generic', 'capacity_kwh': 77})
            self.assertEqual(form['step_id'], 'measurements')
            form = await flow.async_step_measurements({'soc_entity': 'sensor.ev_soc', 'soc_scale': 'percent',
                                                       'range_entity': 'sensor.ev_range'})
            self.assertEqual(form['step_id'], 'control')
            wallbox = form_fields(form)
            self.assertIn('input_boolean', wallbox['enable'][1].config['domain'])
            self.assertEqual(fields(form, 'resource').config['options'], ['ev1'])
            result = await flow.async_step_control({**params, 'max_current_a': 16, 'max_phases': '1',
                                                    'resource': 'ev1'})
        self.saved('vehicle', result)
        rows = json.loads(self.options()['vehicles'])
        self.assertEqual([(row['id'], row['resource'], row['max_phases'], row['capacity_wh'], row['range_entity']) for row in rows],
                         [('familienauto', 'ev1', 1, 77000, 'sensor.ev_range')])
        validate_options(self.options())

    async def wallbox_form(self):
        flow = self.flow('vehicle')
        await flow.async_step_user({'name': 'Auto', 'wallbox_type': 'generic', 'capacity_kwh': 60})
        await flow.async_step_measurements({'soc_scale': 'percent'})
        return flow

    async def test_a_wrong_or_missing_wallbox_entity_is_named_on_its_field(self):
        params, _ = generic_wallbox()
        with patch(EOS_CONFIG, side_effect=OSError('offline')):
            flow = await self.wallbox_form()
            for change, errors in (({'status': 'select.wallbox_mode'}, {'status': 'pick_select_sensor'}),
                                   ({'plugged': '', 'status': ''}, {'status': 'pick_select_sensor'}),
                                   ({'enable': 'sensor.not_a_switch'}, {'enable': 'pick_switch'})):
                with self.subTest(change=change):
                    result = await flow.async_step_control({**params, **change, 'max_current_a': 16, 'max_phases': '3',
                                                            'resource': 'ev1'})
                    self.assertEqual((result['type'], result['errors']), ('form', errors))
                    # The form keeps what was entered.
                    shown = form_fields(result)
                    self.assertEqual(suggested(shown['power'][0]), params['power'])
        self.assertEqual(self.entry.subentries, {})
        german = json.loads((ROOT / 'custom_components' / DOMAIN / 'translations/de.json').read_text(encoding='utf-8'))
        self.assertEqual(german['config_subentries']['vehicle']['error']['pick_select_sensor'],
                         'Bitte einen Sensor oder eine Auswahlliste wählen.')

    async def test_mappings_are_prefilled_in_a_collapsed_section_and_checked(self):
        params, _ = generic_wallbox()
        with patch(EOS_CONFIG, side_effect=OSError('offline')):
            flow = await self.wallbox_form()
            form = await flow.async_step_control()
            advanced = fields(form, 'advanced')
            self.assertTrue(advanced.options['collapsed'])
            self.assertEqual(set(form_fields(form)) & {'status_map'}, {'status_map'})
            result = await flow.async_step_control({**params, 'advanced': {'status_map': '{"charging": 1}'},
                                                    'max_current_a': 16, 'max_phases': '3', 'resource': 'ev1'})
            self.assertEqual(result['errors'], {'base': 'advanced_invalid'})

    async def test_eos_resources_come_from_a_list_never_from_free_text(self):
        self.add('vehicle', {'id': 'first', 'name': 'First', 'resource': 'ev1', 'wallbox_type': 'nrgkick', 'wallbox_parameters': {}})
        eos = {'devices': {'electric_vehicles': {'ev1': {}, 'garage_ev': {}, 'bad/id': {}}}}
        with patch(EOS_CONFIG, return_value=eos) as request:
            flow = self.flow('vehicle')
            await flow.async_step_user({'name': 'Second', 'wallbox_type': 'goe_http_v2', 'capacity_kwh': 60})
            form = await flow.async_step_measurements({'soc_scale': 'percent'})
            # A new resource for this vehicle first, then those EOS has that no other vehicle uses.
            self.assertEqual(fields(form, 'resource').config['options'], ['ev2', 'garage_ev'])
            self.assertEqual(request.call_args.args[0], self.entry.data['eos_url'] + '/v1/config')
            for forged in ('ev1', 'battery1', 'typed-by-hand'):
                with self.subTest(resource=forged):
                    result = await flow.async_step_control({'url': 'http://charger.local',
                                                            'max_current_a': 16, 'max_phases': '3', 'resource': forged})
                    self.assertEqual(result['errors'], {'base': 'invalid_config'})
            result = await flow.async_step_control({'url': 'http://charger.local',
                                                    'max_current_a': 32, 'max_phases': '3', 'resource': 'garage_ev'})
        self.saved('vehicle', result)
        self.assertEqual([row['resource'] for row in json.loads(self.options()['vehicles'])], ['ev1', 'garage_ev'])

    async def test_a_vehicle_without_own_wallbox_has_no_eos_resource(self):
        self.add('vehicle', {'id': 'home', 'name': 'Home', 'resource': 'ev1', 'wallbox_type': 'nrgkick', 'wallbox_parameters': {}})
        flow = self.flow('vehicle')
        await flow.async_step_user({'name': 'Zoe', 'wallbox_type': 'none', 'capacity_kwh': 52})
        result = await flow.async_step_measurements({'soc_entity': 'sensor.soc_zoe', 'connected_entity': 'binary_sensor.zoe_plug',
                                                     'soc_scale': 'percent'})
        self.saved('vehicle', result)
        zoe = json.loads(self.options()['vehicles'])[1]
        self.assertEqual((zoe['wallbox_type'], zoe['connected_entity']), ('none', 'binary_sensor.zoe_plug'))
        self.assertNotIn('resource', zoe)

    async def test_wallbox_plugins_that_talk_to_the_charger_need_no_entities_and_no_network(self):
        for plugin, parameters, absent in (('nrgkick_local', {'url': 'http://nrgkick.local'}, 'power'),
                                           ('goe_http_v2', {'url': 'http://charger.local'}, 'power'),
                                           ('switched_socket', {'switch': 'switch.socket', 'power': 'sensor.socket_power',
                                                                'current': 16, 'phases': '1', 'plugged': '', 'soc': ''}, None)):
            with self.subTest(plugin=plugin), patch('urllib.request.OpenerDirector.open') as opened, \
                    patch('socket.create_connection') as connect, patch(EOS_CONFIG, side_effect=OSError('offline')):
                flow = self.flow('vehicle')
                await flow.async_step_user({'name': plugin, 'wallbox_type': plugin, 'capacity_kwh': 60})
                form = await flow.async_step_measurements({'soc_scale': 'percent'})
                if absent:
                    self.assertNotIn(absent, form_fields(form))
                result = await flow.async_step_control({**parameters, 'max_current_a': 16,
                                                        'max_phases': '1', 'resource': 'ev1'})
                self.assertEqual(result['type'], 'create_entry', result.get('errors'))
                self.assertEqual(result['data']['wallbox_type'], plugin)
                opened.assert_not_called()
                connect.assert_not_called()

    async def test_a_second_vehicle_turns_a_single_wallbox_into_a_vehicle_list(self):
        single = self.add('vehicle', {'id': 'vehicle1', 'single': True, 'name': 'E-Auto', 'resource': 'ev1',
                                      'wallbox_type': 'nrgkick', 'wallbox_parameters': {}, 'capacity_wh': 77000})
        self.assertEqual(self.options()['vehicles'], '[]')
        self.assertEqual(self.options()['vehicle_resource'], 'ev1')
        with patch(EOS_CONFIG, side_effect=OSError('offline')):
            flow = self.flow('vehicle')
            await flow.async_step_user({'name': 'Second', 'wallbox_type': 'generic', 'capacity_kwh': 60})
            await flow.async_step_measurements({'soc_scale': 'percent'})
            params, _ = generic_wallbox()
            result = await flow.async_step_control({**params, 'max_current_a': 16, 'max_phases': '3',
                                                    'resource': 'ev2'})
        self.saved('vehicle', result)
        self.assertNotIn('single', self.entry.subentries[single.subentry_id].data)
        self.assertEqual([(row['id'], row['wallbox_type']) for row in json.loads(self.options()['vehicles'])],
                         [('vehicle1', 'nrgkick'), ('second', 'generic')])

    async def test_a_renamed_vehicle_keeps_its_id_and_eos_resource(self):
        vehicle = self.add('vehicle', {'id': 'ev', 'name': 'E-Auto', 'resource': 'ev1', 'wallbox_type': 'nrgkick',
                                       'wallbox_parameters': {}, 'capacity_wh': 77000})
        flow = self.flow('vehicle', vehicle)
        await flow.async_step_reconfigure()
        with patch.object(flow, 'async_update_and_abort', wraps=flow.async_update_and_abort) as update:
            result = await flow.async_step_basics({'name': 'Familienauto', 'wallbox_type': 'nrgkick', 'capacity_kwh': 77})
        self.assertEqual(result['reason'], 'reconfigure_successful')
        self.assertEqual(update.call_args.kwargs['title'], 'Familienauto')
        data = update.call_args.kwargs['data']
        self.assertEqual((data['id'], data['resource'], data['name']), ('ev', 'ev1', 'Familienauto'))

    async def test_without_any_own_wallbox_the_remaining_vehicles_wait_and_nothing_fails(self):
        # Home Assistant deletes a subentry without asking the integration.
        self.add('vehicle', {'id': 'guest', 'name': 'Guest', 'wallbox_type': 'none', 'wallbox_parameters': {}})
        options = self.options()
        self.assertEqual((options['vehicles'], options['wallbox_type']), ('[]', 'none'))
        validate_options(options)

    async def test_an_unknown_wallbox_plugin_is_aborted(self):
        result = await self.flow('vehicle').async_step_user({'name': 'Forged', 'wallbox_type': 'forged', 'capacity_kwh': 60})
        self.assertEqual((result['type'], result['reason']), ('abort', 'invalid_plugin'))
        result = await self.flow('storage').async_step_user({'name': 'Forged', 'plugin': 'forged'})
        self.assertEqual((result['type'], result['reason']), ('abort', 'invalid_plugin'))


class RealFlowManager(SubentryCase):
    """Through Home Assistant's own subentry flow manager, schema validation included."""

    async def test_adding_and_reconfiguring_runs_through_home_assistant(self):
        manager = self.hass.config_entries.subentries
        with patch('homeassistant.config_entries._async_get_flow_handler', new=AsyncMock(return_value=ConfigFlow)), \
                patch('socket.create_connection') as connect:
            result = await manager.async_init((self.entry.entry_id, 'inverter'), context={'source': 'user'})
            result = await manager.async_configure(result['flow_id'], {'name': 'Dach', 'plugin': 'generic'})
            result = await manager.async_configure(result['flow_id'], {
                'grid_source': False, 'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac'})
            self.assertEqual(result['type'], 'create_entry')
            subentry = next(iter(self.entry.subentries.values()))
            self.assertEqual((subentry.subentry_type, subentry.title, subentry.unique_id), ('inverter', 'Dach', 'inverter:dach'))
            result = await manager.async_init((self.entry.entry_id, 'inverter'),
                                              context={'source': 'reconfigure', 'subentry_id': subentry.subentry_id})
            self.assertEqual(result['type'], 'menu')
            result = await manager.async_configure(result['flow_id'], {'next_step_id': 'measurements'})
            result = await manager.async_configure(result['flow_id'], {'solar': 'sensor.pv2', 'inverter_ac': 'sensor.ac'})
            self.assertEqual(result['reason'], 'reconfigure_successful')
            connect.assert_not_called()
        self.assertEqual(json.loads(self.options()['devices'])[0]['parameters']['solar'], 'sensor.pv2')

    async def test_optional_wallbox_entities_may_stay_empty_in_the_real_form(self):
        params, _ = generic_wallbox()
        manager = self.hass.config_entries.subentries
        with patch('homeassistant.config_entries._async_get_flow_handler', new=AsyncMock(return_value=ConfigFlow)), \
                patch(EOS_CONFIG, side_effect=OSError('offline')):
            result = await manager.async_init((self.entry.entry_id, 'vehicle'), context={'source': 'user'})
            result = await manager.async_configure(result['flow_id'], {'name': 'Auto', 'wallbox_type': 'generic',
                                                                       'capacity_kwh': 60})
            result = await manager.async_configure(result['flow_id'], {'soc_scale': 'percent'})
            self.assertEqual(result['step_id'], 'control')
            # Cleared by the browser ('') or not sent at all.
            result = await manager.async_configure(result['flow_id'], {**params, 'status': '', 'max_current_a': 16,
                                                                       'max_phases': '3', 'resource': 'ev1'})
        self.assertEqual(result['type'], 'create_entry', result.get('errors'))
        row = json.loads(self.options()['vehicles'])[0]['wallbox_parameters']
        self.assertEqual((row['status'], row['soc'], row['plugged']), ('', '', params['plugged']))
