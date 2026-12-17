"""Devices as config subentries: migration of version 1 entries and the options the energy core reads."""
import asyncio
import json
from types import MappingProxyType
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.eos_energiezentrale import async_migrate_entry, async_setup_entry, async_unload_entry
from custom_components.eos_energiezentrale.bridge.configuration import ENTRY_VERSION, entry_options
from custom_components.eos_energiezentrale.const import DOMAIN
from helpers.common import DEFAULTS
from helpers.forms import form_fields, suggested
from helpers.homeassistant import HomeAssistantCase

DEVICES = [{'id': 'garage', 'name': 'Garage', 'kind': 'battery', 'plugin': 'generic', 'capacity_wh': 10000,
            'charge_w': 5000, 'discharge_w': 5000, 'grid_source': False,
            'parameters': {'soc': 'sensor.garage_soc', 'charge_power': 'sensor.garage_charge',
                           'discharge_power': 'sensor.garage_discharge', 'mode': 'select.garage_mode',
                           'charge_limit': 'number.garage_charge', 'discharge_limit': 'number.garage_discharge'}},
           {'id': 'roof', 'name': 'Roof', 'kind': 'inverter', 'plugin': 'generic',
            'parameters': {'solar': 'sensor.roof_solar', 'inverter_ac': 'sensor.roof_ac'}, 'grid_source': False}]
VEHICLES = [{'id': 'ev1', 'name': 'Leaf', 'resource': 'ev1', 'wallbox_type': 'nrgkick', 'wallbox_parameters': {},
             'capacity_wh': 40000},
            {'id': 'guest', 'name': 'Guest', 'wallbox_type': 'none', 'wallbox_parameters': {}}]


class Migration(HomeAssistantCase):
    async def old_entry(self, **options):
        entry = ConfigEntry(domain=DOMAIN, data=dict(DEFAULTS), options=options, version=1, minor_version=1,
                            source='user', title='Energy', unique_id=DOMAIN + '-old',
                            discovery_keys=MappingProxyType({}), subentries_data=[])
        with patch.object(self.hass.config_entries, 'async_setup', new_callable=AsyncMock):
            await self.hass.config_entries.async_add(entry)
        return entry

    def subentries(self, entry):
        return [(subentry.subentry_type, subentry.title, subentry.unique_id) for subentry in entry.subentries.values()]

    async def test_device_and_vehicle_lists_become_subentries_and_read_back_unchanged(self):
        entry = await self.old_entry(devices=json.dumps(DEVICES), vehicles=json.dumps(VEHICLES), grid_limit_w=9000)
        before = {**DEFAULTS, **entry.data, **entry.options}
        self.assertTrue(await async_migrate_entry(self.hass, entry))
        self.assertEqual(entry.version, ENTRY_VERSION)
        self.assertEqual(self.subentries(entry), [('storage', 'Garage', 'storage:garage'), ('inverter', 'Roof', 'inverter:roof'),
                                                  ('vehicle', 'Leaf', 'vehicle:ev1'), ('vehicle', 'Guest', 'vehicle:guest')])
        self.assertNotIn('devices', {**entry.data, **entry.options})
        after = entry_options(entry)
        self.assertEqual(json.loads(after['devices']), DEVICES)
        self.assertEqual(json.loads(after['vehicles']), VEHICLES)
        self.assertEqual({key: value for key, value in after.items() if key not in ('devices', 'vehicles')},
                         {key: value for key, value in before.items() if key not in ('devices', 'vehicles')})

    async def test_a_single_storage_and_wallbox_keep_their_flat_options(self):
        entry = await self.old_entry(battery_type='fronius', wallbox_type='nrgkick', vehicle_name='Familienauto',
                                     vehicle_resource='ev7', capacity_wh=60000, devices='null', vehicles='[]')
        before = {**DEFAULTS, **entry.data, **entry.options}
        await async_migrate_entry(self.hass, entry)
        self.assertEqual(self.subentries(entry), [('storage', 'Fronius GEN24 / BYD', 'storage:primary'),
                                                  ('vehicle', 'Familienauto', 'vehicle:vehicle1')])
        # Same controller as before: no device list, no vehicle list.
        self.assertEqual(entry_options(entry), before)

    async def test_without_storage_and_wallbox_there_are_no_subentries(self):
        entry = await self.old_entry(battery_type='none', wallbox_type='none', devices='null', vehicles='[]')
        await async_migrate_entry(self.hass, entry)
        self.assertEqual(self.subentries(entry), [])
        self.assertEqual(entry_options(entry)['wallbox_type'], 'none')

    async def test_an_entry_of_a_newer_release_is_not_set_up(self):
        entry = await self.old_entry()
        self.hass.config_entries.async_update_entry(entry, version=ENTRY_VERSION + 1)
        self.assertFalse(await async_migrate_entry(self.hass, entry))
        self.assertEqual(self.subentries(entry), [])

    async def test_devices_and_entity_ids_survive_the_migration_and_the_next_setup(self):
        entry = await self.old_entry(devices=json.dumps(DEVICES[:1]), wallbox_type='nrgkick', vehicles='[]')
        devices, entities = dr.async_get(self.hass), er.async_get(self.hass)
        hub = devices.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, entry.entry_id)})
        storage = devices.async_get_or_create(config_entry_id=entry.entry_id,
                                              identifiers={(DOMAIN, f'{entry.entry_id}_storage_garage')}, via_device_id=hub.id)
        vehicle = devices.async_get_or_create(config_entry_id=entry.entry_id,
                                              identifiers={(DOMAIN, f'{entry.entry_id}_vehicle')}, via_device_id=hub.id)
        soc = entities.async_get_or_create('sensor', DOMAIN, f'{entry.entry_id}_battery_soc', config_entry=entry,
                                           device_id=storage.id, suggested_object_id='old_soc').entity_id
        target = entities.async_get_or_create('number', DOMAIN, f'{entry.entry_id}_target_soc', config_entry=entry,
                                              device_id=vehicle.id, suggested_object_id='old_target').entity_id
        await async_migrate_entry(self.hass, entry)
        entry._async_set_state(self.hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
        with (patch('custom_components.eos_energiezentrale.energy.adapters.eos_api.request', side_effect=OSError('offline')),
              patch.object(self.hass.config_entries, 'async_forward_entry_setups', new_callable=AsyncMock),
              patch('custom_components.eos_energiezentrale.async_register_frontend', new_callable=AsyncMock)):
            self.assertTrue(await async_setup_entry(self.hass, entry))
            await asyncio.gather(*entry.runtime_data.eos_sync.poll_tasks.values())
        identifiers = {value for device in dr.async_entries_for_config_entry(devices, entry.entry_id)
                       for _, value in device.identifiers}
        self.assertEqual(identifiers, {entry.entry_id, f'{entry.entry_id}_storage_garage', f'{entry.entry_id}_vehicle'})
        self.assertIn(storage.id, {device.id for device in dr.async_entries_for_config_entry(devices, entry.entry_id)})
        self.assertEqual(entities.async_get_entity_id('sensor', DOMAIN, f'{entry.entry_id}_battery_soc'), soc)
        self.assertEqual(entities.async_get_entity_id('number', DOMAIN, f'{entry.entry_id}_target_soc'), target)
        with (patch.object(self.hass.config_entries, 'async_unload_platforms', new_callable=AsyncMock, return_value=True),
              patch('custom_components.eos_energiezentrale.async_remove_panel')):
            self.assertTrue(await async_unload_entry(self.hass, entry))
        await entry._async_process_on_unload(self.hass)


class ApplianceSubentries(HomeAssistantCase):
    """Appliances are listed on the integration page and stay stored in the panel file."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from unittest.mock import Mock
        from custom_components.eos_energiezentrale.bridge.adapter import HomeAssistantAdapter
        self.hass.config_entries.async_update_entry(self.entry, version=ENTRY_VERSION)
        self.coordinator, self.app = self.controller()
        self.app.controllers = []
        self.app.ha = HomeAssistantAdapter(self.hass)
        self.app.plan = None
        self.app.config.eos = Mock()
        self.hass.states.async_set('input_boolean.dishwasher', 'off')
        await self.poll(self.coordinator)
        self.entries = self.coordinator.appliance_entries
        self.coordinator.async_add_listener(self.entries.sync)
        self.entries.sync()

    def flow(self, subentry=None):
        from custom_components.eos_energiezentrale.flow.subentry_flows import ApplianceFlow
        flow = ApplianceFlow()
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, 'appliance')
        flow.context = {'source': 'reconfigure' if subentry else 'user', 'language': 'de',
                        **({'subentry_id': subentry.subentry_id} if subentry else {})}
        return flow

    def appliances(self):
        return [(subentry.title, dict(subentry.data)) for subentry in self.entry.subentries.values()
                if subentry.subentry_type == 'appliance']

    def stored(self):
        return self.coordinator.data['appliances']

    async def add(self, **values):
        """Device, consumption, time window and switching, one page after the other."""
        flow = self.flow()
        pages = ((flow.async_step_user, 'measurements', ('kind', 'name')),
                 (flow.async_step_measurements, 'window', ('power_entity', 'energy_kwh', 'duration_min')),
                 (flow.async_step_window, 'control', ('window_start', 'window_end', 'repeat')),
                 (flow.async_step_control, None, ('entity', 'auto')))
        given = {'name': 'Spülmaschine', 'kind': 'dishwasher', 'energy_kwh': 1.2, 'duration_min': 120,
                 'entity': 'input_boolean.dishwasher', 'window_start': '08:00:00', 'window_end': '20:00:00',
                 'repeat': 'request', 'auto': False, **values}
        self.assertEqual((await flow.async_step_user())['step_id'], 'user')
        for step, following, keys in pages:
            result = await step({key: given[key] for key in keys if key in given})
            if following is not None:
                self.assertEqual(result['step_id'], following, result.get('errors'))
        return result

    async def test_the_pages_suggest_a_power_sensor_and_the_switch_of_its_device(self):
        device = dr.async_get(self.hass).async_get_or_create(config_entry_id=self.entry.entry_id,
                                                              identifiers={('test', 'dishwasher')})
        entities = er.async_get(self.hass)
        power = entities.async_get_or_create('sensor', 'test', 'dw-power', device_id=device.id,
                                             suggested_object_id='geschirrspueler_leistung', original_device_class='power',
                                             unit_of_measurement='W')
        switch = entities.async_get_or_create('switch', 'test', 'dw-switch', device_id=device.id,
                                              suggested_object_id='steckdose_kueche')
        entities.async_get_or_create('sensor', 'test', 'tv-power', suggested_object_id='fernseher_leistung',
                                     original_device_class='power', unit_of_measurement='W')
        flow = self.flow()
        await flow.async_step_user()
        form = await flow.async_step_user({'kind': 'dishwasher'})
        self.assertEqual(suggested(form_fields(form)['power_entity'][0]), power.entity_id)
        await flow.async_step_measurements({'power_entity': power.entity_id, 'energy_kwh': 1, 'duration_min': 120})
        form = await flow.async_step_window({'window_start': '00:00:00', 'window_end': '00:00:00', 'repeat': 'request'})
        self.assertEqual(form['step_id'], 'control')
        self.assertEqual(suggested(form_fields(form)['entity'][0]), switch.entity_id)
        # Without a name the appliance is named after its kind.
        self.assertEqual(flow.config['name'], 'Geschirrspüler')

    async def test_a_power_sensor_another_appliance_uses_is_not_suggested_again(self):
        entities = er.async_get(self.hass)
        power = entities.async_get_or_create('sensor', 'test', 'dw-power', suggested_object_id='geschirrspueler_leistung',
                                             original_device_class='power', unit_of_measurement='W')
        self.assertEqual((await self.add(power_entity=power.entity_id))['type'], 'create_entry')
        await self.settle()
        flow = self.flow()
        await flow.async_step_user()
        form = await flow.async_step_user({'kind': 'dishwasher', 'name': 'Zweite'})
        self.assertIsNone(suggested(form_fields(form)['power_entity'][0]))

    async def test_an_appliance_added_on_the_integration_page_is_stored_in_the_panel_file(self):
        result = await self.add()
        self.assertEqual(result['type'], 'create_entry', result.get('errors'))
        (row,) = self.stored()
        self.assertEqual((row['name'], row['energy_wh'], row['window_start'], row['window_end']),
                         ('Spülmaschine', 1200, '08:00', '20:00'))
        self.assertEqual((result['data'], result['unique_id']), ({'appliance_id': row['id']}, f"appliance:{row['id']}"))

    async def test_errors_of_the_store_are_shown_in_the_form_and_store_nothing(self):
        result = await self.add(auto=True, entity='')
        self.assertEqual((result['type'], result['errors']), ('form', {'base': 'entity_required'}))
        result = await self.add(window_start='08:00:00', window_end='09:00:00')
        self.assertEqual(result['errors'], {'base': 'window_too_short'})
        self.assertEqual(self.stored(), [])

    async def test_panel_changes_are_followed_and_reconfigure_edits_the_stored_appliance(self):
        await self.coordinator.appliances.async_request({'save': {
            'name': 'Waschmaschine', 'kind': 'washer', 'energy_wh': 900, 'duration_min': 90}})
        await self.settle()
        ((title, data),) = self.appliances()
        identity = data['appliance_id']
        self.assertEqual(title, 'Waschmaschine')
        subentry = next(iter(self.entry.subentries.values()))
        flow = self.flow(subentry)
        menu = await flow.async_step_reconfigure()
        self.assertEqual(menu['menu_options'], {'basics': 'Gerät', 'measurements': 'Verbrauch', 'window': 'Zeitfenster',
                                                'control': 'Schalten'})
        form = await flow.async_step_measurements()
        self.assertEqual({str(key) for key in form['data_schema'].schema}, {'power_entity', 'energy_kwh', 'duration_min'})
        result = await flow.async_step_measurements({'energy_kwh': 1.5, 'duration_min': 105})
        self.assertEqual(result['reason'], 'reconfigure_successful')
        (row,) = self.stored()
        self.assertEqual((row['id'], row['energy_wh'], row['duration_min'], row['name']), (identity, 1500, 105, 'Waschmaschine'))
        # Renamed in the panel.
        await self.coordinator.appliances.async_request({'save': {**{key: row[key] for key in
            ('id', 'kind', 'energy_wh', 'duration_min')}, 'name': 'Wäsche'}})
        await self.settle()
        self.assertEqual([title for title, _ in self.appliances()], ['Wäsche'])
        # Removed in the panel.
        await self.coordinator.appliances.async_request({'remove': identity})
        await self.settle()
        self.assertEqual(self.appliances(), [])

    async def test_deleting_the_subentry_removes_the_appliance(self):
        from homeassistant.config_entries import ConfigSubentry
        result = await self.add()
        # Home Assistant adds the subentry when the flow is finished.
        self.hass.config_entries.async_add_subentry(self.entry, ConfigSubentry(
            data=MappingProxyType(result['data']), subentry_type='appliance', title=result['title'],
            unique_id=result['unique_id']))
        await self.entries.async_entry_changed()
        self.entries.sync()
        self.assertEqual(len(self.appliances()), 1)
        subentry = next(iter(self.entry.subentries.values()))
        self.hass.config_entries.async_remove_subentry(self.entry, subentry.subentry_id)
        await self.entries.async_entry_changed()
        self.assertEqual(self.stored(), [])
        self.entries.sync()
        self.assertEqual(self.appliances(), [])

    async def test_an_appliance_of_the_first_setup_is_stored_once_the_integration_runs(self):
        from homeassistant.config_entries import ConfigSubentry
        pending = {'name': 'Trockner', 'kind': 'dryer', 'entity': '', 'power_entity': '', 'energy_wh': 2000,
                   'duration_min': 90, 'window_start': '00:00', 'window_end': '00:00', 'repeat': 'request', 'auto': False}
        self.hass.config_entries.async_add_subentry(self.entry, ConfigSubentry(
            data=MappingProxyType({'pending': pending}), subentry_type='appliance', title='Trockner', unique_id=None))
        self.assertEqual(len(self.entries.pending()), 1)
        await self.entries.async_entry_changed()
        (row,) = self.stored()
        self.assertEqual((row['name'], row['energy_wh']), ('Trockner', 2000))
        self.assertEqual(self.appliances(), [('Trockner', {'appliance_id': row['id']})])
        self.assertEqual(self.entries.pending(), [])

    async def test_without_a_running_integration_appliances_cannot_be_added(self):
        self.entry.runtime_data = None
        self.assertEqual((await self.flow().async_step_user())['reason'], 'not_loaded')


class GlobalOptions(HomeAssistantCase):
    async def test_the_options_change_global_settings_only_and_keep_the_devices(self):
        from homeassistant.config_entries import ConfigSubentry
        from custom_components.eos_energiezentrale.config_flow import OptionsFlow
        self.hass.config_entries.async_update_entry(self.entry, version=ENTRY_VERSION, data={
            key: value for key, value in self.entry.data.items() if key not in ('devices', 'vehicles')})
        self.hass.config_entries.async_add_subentry(self.entry, ConfigSubentry(
            data=MappingProxyType(DEVICES[0]), subentry_type='storage', title='Garage', unique_id='storage:garage'))
        flow = OptionsFlow()
        flow.hass, flow.handler = self.hass, self.entry.entry_id
        flow.context = {'entry_id': self.entry.entry_id, 'language': 'de'}
        menu = await flow.async_step_init()
        self.assertNotIn('devices', menu['menu_options'])
        self.assertNotIn('hardware', menu['menu_options'])
        form = await flow.async_step_grid_limits()
        self.assertFalse({'capacity_wh', 'max_current_a', 'max_phases'} & {str(key) for key in form['data_schema'].schema})
        result = await flow.async_step_grid_limits({'grid_limit_w': 11000})
        self.assertEqual(result['type'], 'create_entry')
        self.assertFalse({'devices', 'vehicles', 'battery_type', 'wallbox_type'} & set(result['data']))
        self.hass.config_entries.async_update_entry(self.entry, options=result['data'])
        options = entry_options(self.entry)
        self.assertEqual((options['grid_limit_w'], json.loads(options['devices'])), (11000, DEVICES[:1]))

    async def test_one_short_step_per_topic_and_the_storage_is_picked_from_eos(self):
        from custom_components.eos_energiezentrale.config_flow import OptionsFlow
        flow = OptionsFlow()
        flow.hass, flow.handler = self.hass, self.entry.entry_id
        flow.context = {'entry_id': self.entry.entry_id, 'language': 'de'}
        menu = await flow.async_step_init()
        self.assertEqual(menu['menu_options'], {
            'connection': 'Verbindung', 'house_sensors': 'Messwerte des Hauses', 'grid_limits': 'Netz & Grenzen',
            'regulation': 'Regelung (Experte)', 'history': 'Verlauf (InfluxDB)',
            'language_timeout': 'Sprache & Wartezeit (Experte)', 'rerun_setup': 'Einrichtung erneut ausführen'})
        eos = {'devices': {'batteries': {'battery1': {}, 'keller': {}, 'bad id': {}}}}
        with patch('custom_components.eos_energiezentrale.config_flow.request', return_value=eos):
            form = await flow.async_step_connection()
        fields = {str(key): value for key, value in form['data_schema'].schema.items()}
        self.assertEqual(set(fields), {'eos_url', 'battery_resource'})
        self.assertEqual(fields['battery_resource'].config['options'], ['battery1', 'keller'])
        with patch('custom_components.eos_energiezentrale.config_flow.request', side_effect=OSError('offline')):
            form = await flow.async_step_connection()
        fields = {str(key): value for key, value in form['data_schema'].schema.items()}
        self.assertEqual(fields['battery_resource'].config['options'], [DEFAULTS['battery_resource']])
        form = await flow.async_step_language_timeout()
        self.assertEqual({str(key) for key in form['data_schema'].schema}, {'language', 'eos_timeout_s'})
