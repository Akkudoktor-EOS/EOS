"""Household appliances as Home Assistant devices and entities, kept in the store of the panel."""
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock

from homeassistant.const import EntityCategory
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.eos_energiezentrale.bridge.adapter import HomeAssistantAdapter
from custom_components.eos_energiezentrale.bridge.configuration import ENTRY_VERSION
from custom_components.eos_energiezentrale.bridge.devices import DeviceSync
from custom_components.eos_energiezentrale.const import DOMAIN
from custom_components.eos_energiezentrale.sensor import APPLIANCE_STATES
from helpers.common import ROOT
from helpers.homeassistant import HomeAssistantCase, WebSocketClient

PLUG = 'input_boolean.dishwasher'
DISHWASHER = {'name': 'Dishwasher', 'kind': 'dishwasher', 'entity': PLUG, 'energy_wh': 1200, 'duration_min': 120,
              'auto': True}
KEYS = {'switch': ('auto',), 'sensor': ('state', 'next_start'), 'number': ('energy', 'duration')}


class ApplianceEntityCase(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.coordinator, self.app = self.controller()
        self.app.controllers = []
        self.app.ha = HomeAssistantAdapter(self.hass)
        self.app.plan = None
        self.app.config.eos = Mock()
        self.client = WebSocketClient(self.hass)
        self.hass.states.async_set(PLUG, 'off')
        self.hass.config_entries.async_update_entry(self.entry, version=ENTRY_VERSION)
        await self.poll(self.coordinator)
        # As at the integration's setup: subentries and devices first, then the platforms with their updates.
        devices, entries = DeviceSync(self.hass, self.coordinator), self.coordinator.appliance_entries

        def follow():
            entries.sync()
            devices.update()
        follow()
        self.coordinator.async_add_listener(follow)
        self.platforms = await self.add_platforms(*KEYS)

    async def send(self, **values):
        answer = await self.client.request('appliances', values)
        self.assertTrue(answer['success'], answer)
        return answer['result']['appliances']

    def unique_id(self, identity, key):
        return f'{self.entry.entry_id}_appliance_{identity}_{key}'

    def entity(self, platform, identity, key):
        entity_id = er.async_get(self.hass).async_get_entity_id(platform, DOMAIN, self.unique_id(identity, key))
        return self.platforms[platform].entities.get(entity_id)

    def device(self, identity):
        return next((device for device in dr.async_entries_for_config_entry(dr.async_get(self.hass), self.entry.entry_id)
                     if (DOMAIN, f'{self.entry.entry_id}_appliance_{identity}') in device.identifiers), None)

    def stored(self):
        return json.loads((self.directory / 'appliances.json').read_text(encoding='utf-8'))['appliances'][0]


class ApplianceEntities(ApplianceEntityCase):
    async def test_an_appliance_added_in_the_panel_gets_a_device_with_its_entities(self):
        (row,) = await self.send(save=DISHWASHER)
        await self.settle()
        hub = next(device for device in dr.async_entries_for_config_entry(dr.async_get(self.hass), self.entry.entry_id)
                   if (DOMAIN, self.entry.entry_id) in device.identifiers)
        device = self.device(row['id'])
        self.assertEqual((device.name, device.via_device_id), ('Dishwasher', hub.id))
        registry = er.async_get(self.hass)
        for platform, keys in KEYS.items():
            for key in keys:
                with self.subTest(key=key):
                    entry = registry.async_get(registry.async_get_entity_id(platform, DOMAIN, self.unique_id(row['id'], key)))
                    self.assertEqual(entry.device_id, device.id)
                    self.assertEqual(entry.entity_category,
                                     EntityCategory.CONFIG if key in ('energy', 'duration') else None)
        self.assertTrue(self.entity('switch', row['id'], 'auto').is_on)
        self.assertEqual(self.entity('number', row['id'], 'energy').native_value, 1.2)
        self.assertEqual(self.entity('number', row['id'], 'duration').native_value, 120)
        self.assertEqual(self.entity('sensor', row['id'], 'state').native_value, 'off')
        self.assertIsNone(self.entity('sensor', row['id'], 'next_start').native_value)

    async def test_every_appliance_entity_and_state_is_translated(self):
        (row,) = await self.send(save=DISHWASHER)
        await self.settle()
        folder = ROOT / 'custom_components' / 'eos_energiezentrale' / 'translations'
        for lang in ('de', 'en', 'es'):
            names = json.loads((folder / f'{lang}.json').read_text(encoding='utf-8'))['entity']
            for platform, keys in KEYS.items():
                for key in keys:
                    with self.subTest(lang=lang, key=key):
                        entity = self.entity(platform, row['id'], key)
                        self.assertTrue(names[platform][entity.translation_key]['name'])
            self.assertEqual(set(names['sensor']['appliance_state']['state']), set(APPLIANCE_STATES))

    async def test_the_switch_writes_the_stored_permission_and_keeps_the_planned_run(self):
        (row,) = await self.send(save=DISHWASHER)
        await self.send(schedule=row['id'])
        await self.settle()
        run = self.stored()['run']['id']
        switch = self.entity('switch', row['id'], 'auto')
        with self.assertLogs('custom_components.eos_energiezentrale', 'INFO') as logs:
            await switch.async_turn_off()
        self.assertEqual((self.stored()['config']['auto'], self.stored()['run']['id']), (False, run))
        self.assertFalse(switch.is_on)
        self.assertIn('Appliance settings changed: appliance=dishwasher keys=auto source=entity:system', logs.output[-1])
        await switch.async_turn_on()
        self.assertTrue(self.stored()['config']['auto'])
        # The panel shows the same store.
        self.assertTrue((await self.send())[0]['auto'])

    async def test_a_refused_permission_names_reason_and_field(self):
        (row,) = await self.send(save={**DISHWASHER, 'entity': '', 'auto': False})
        await self.settle()
        with self.assertRaises(ServiceValidationError) as error:
            await self.entity('switch', row['id'], 'auto').async_turn_on()
        self.assertEqual(error.exception.translation_placeholders, {'reason': 'entity_required', 'fields': 'entity'})
        self.assertFalse(self.stored()['config']['auto'])

    async def test_energy_and_duration_change_the_stored_appliance(self):
        (row,) = await self.send(save=DISHWASHER)
        await self.settle()
        await self.entity('number', row['id'], 'energy').async_set_native_value(2.5)
        await self.entity('number', row['id'], 'duration').async_set_native_value(90)
        self.assertEqual({key: self.stored()['config'][key] for key in ('energy_wh', 'duration_min', 'name', 'entity')},
                         {'energy_wh': 2500, 'duration_min': 90, 'name': 'Dishwasher', 'entity': PLUG})
        with self.assertRaises(ServiceValidationError) as error:
            await self.entity('number', row['id'], 'duration').async_set_native_value(20)
        self.assertEqual(error.exception.translation_placeholders, {'reason': 'out_of_range', 'fields': 'duration_min'})
        self.assertEqual(self.stored()['config']['duration_min'], 90)

    async def test_the_next_start_is_the_run_eos_plans(self):
        (row,) = await self.send(save=DISHWASHER)
        await self.send(schedule=row['id'])
        await self.settle()
        run = self.stored()['run']['id']
        self.app.plan = self.plan(run)
        await self.poll(self.coordinator)
        state = self.entity('sensor', row['id'], 'state')
        self.assertIn(state.native_value, ('planned', 'due'))
        start = self.entity('sensor', row['id'], 'next_start')
        self.assertEqual(start.native_value.isoformat(), self.coordinator.data['appliances'][0]['start'])
        self.assertEqual(start.extra_state_attributes, {'end': self.coordinator.data['appliances'][0]['end']})

    def plan(self, resource):
        """An EOS plan that starts the run in 30 minutes."""
        now = datetime.now(timezone.utc)
        return {'generated_at': now.isoformat(), 'valid_until': (now + timedelta(hours=24)).isoformat(), 'instructions': [
            {'type': 'DDBCInstruction', 'resource_id': resource, 'execution_time': (now + timedelta(minutes=at)).isoformat(),
             'operation_mode_id': mode, 'operation_mode_factor': 1} for at, mode in ((-1, 'OFF'), (30, 'RUN'), (150, 'OFF'))]}

    async def test_a_removed_appliance_loses_its_device_and_entities(self):
        (row,) = await self.send(save=DISHWASHER)
        await self.settle()
        entity_id = self.entity('switch', row['id'], 'auto').entity_id
        await self.send(remove=row['id'])
        await self.settle()
        self.assertIsNone(self.device(row['id']))
        self.assertIsNone(er.async_get(self.hass).async_get(entity_id))
        self.assertIsNone(self.hass.states.get(entity_id))
        # Added again, the appliance gets its entities back.
        (row,) = await self.send(save=DISHWASHER)
        await self.settle()
        self.assertIsNotNone(self.entity('switch', row['id'], 'auto'))


class ApplianceSubentry(ApplianceEntityCase):
    """The appliance device is shown in the card of its subentry, not as a device outside of any subentry."""

    def subentry(self, identity):
        return self.coordinator.appliance_entries.subentries().get(identity)

    async def test_the_device_and_entities_of_an_appliance_belong_to_its_subentry(self):
        (row,) = await self.send(save=DISHWASHER)
        await self.settle()
        subentry = self.subentry(row['id'])
        self.assertIsNotNone(subentry)
        self.assertEqual(self.device(row['id']).config_subentry_id, subentry.subentry_id)
        registry = er.async_get(self.hass)
        for platform, keys in KEYS.items():
            for key in keys:
                with self.subTest(key=key):
                    entry = registry.async_get(registry.async_get_entity_id(platform, DOMAIN, self.unique_id(row['id'], key)))
                    self.assertEqual(entry.config_subentry_id, subentry.subentry_id)

    async def test_a_running_appliance_deleted_on_the_integration_page_comes_back_with_its_entities(self):
        calls = []

        async def switch(call):
            calls.append(call.service)
            self.hass.states.async_set(call.data['entity_id'], 'on' if call.service == 'turn_on' else 'off')
        for service in ('turn_on', 'turn_off'):
            self.hass.services.async_register('input_boolean', service, switch)
        (row,) = await self.send(save=DISHWASHER)
        await self.send(schedule=row['id'])
        await self.settle()
        _, desired = self.app.config.eos.set_home_appliances.call_args.args
        (resource,) = desired
        now = datetime.now(timezone.utc)
        self.app.plan = {'generated_at': now.isoformat(), 'instructions': [
            {'type': 'DDBCInstruction', 'resource_id': resource, 'execution_time': (now + timedelta(minutes=at)).isoformat(),
             'operation_mode_id': mode, 'operation_mode_factor': 1} for at, mode in ((-1, 'RUN'), (119, 'OFF'))]}
        await self.poll(self.coordinator)
        await self.settle()
        self.assertEqual((self.coordinator.data['appliances'][0]['state'], calls), ('running', ['turn_on']))
        entity_id = self.entity('switch', row['id'], 'auto').entity_id
        # Home Assistant deletes the subentry with its device and entities; the running appliance is kept.
        self.hass.config_entries.async_remove_subentry(self.entry, self.subentry(row['id']).subentry_id)
        await self.coordinator.appliance_entries.async_entry_changed()
        await self.settle()
        self.assertEqual([item['id'] for item in self.coordinator.data['appliances']], [row['id']])
        await self.poll(self.coordinator)
        await self.settle()
        subentry = self.subentry(row['id'])
        self.assertIsNotNone(subentry)
        self.assertEqual(self.device(row['id']).config_subentry_id, subentry.subentry_id)
        entity = self.entity('switch', row['id'], 'auto')
        self.assertIsNotNone(entity)
        self.assertEqual(entity.entity_id, entity_id)
        self.assertEqual(er.async_get(self.hass).async_get(entity_id).config_subentry_id, subentry.subentry_id)


class UnreadableAppliances(HomeAssistantCase):
    async def test_an_unreadable_file_keeps_the_devices_of_the_appliances(self):
        # A device of an earlier start; the file of the appliances is damaged since.
        device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id, identifiers={(DOMAIN, f'{self.entry.entry_id}_appliance_dishwasher')},
            name='Dishwasher')
        coordinator, app = self.controller()
        app.controllers = []
        (self.directory / 'appliances.json').write_text('{', encoding='utf-8')
        await self.poll(coordinator)
        self.assertEqual(coordinator.data['appliances_status'], 'unreadable')
        DeviceSync(self.hass, coordinator).update()
        self.assertIsNotNone(dr.async_get(self.hass).async_get(device.id))
