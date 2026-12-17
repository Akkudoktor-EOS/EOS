"""Household appliances from the panel to Home Assistant's services and the EOS configuration."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from homeassistant.exceptions import HomeAssistantError

from custom_components.eos_energiezentrale.bridge.adapter import HomeAssistantAdapter
from custom_components.eos_energiezentrale.const import DEFAULTS
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from custom_components.eos_energiezentrale.energy.sdk.power_supply import PowerSupplyReading
from helpers.homeassistant import HomeAssistantCase, WebSocketClient

PLUG = 'input_boolean.dishwasher'
DISHWASHER = {'name': 'Dishwasher', 'kind': 'dishwasher', 'entity': PLUG, 'energy_wh': 1200, 'duration_min': 120, 'auto': True}


class ApplianceCase(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.coordinator, self.app = self.controller()
        self.app.ha = HomeAssistantAdapter(self.hass)
        self.app.plan = None
        self.eos = self.app.config.eos = Mock()
        self.client = WebSocketClient(self.hass)
        self.calls = []
        self.refuse = False

        async def switch(call):
            self.calls.append((call.service, call.data['entity_id']))
            if self.refuse:
                raise HomeAssistantError('private address 10.0.0.1')
            self.hass.states.async_set(call.data['entity_id'], 'on' if call.service == 'turn_on' else 'off')
        for service in ('turn_on', 'turn_off'):
            self.hass.services.async_register('input_boolean', service, switch)
        self.hass.states.async_set(PLUG, 'off', {'friendly_name': 'Kitchen plug'})
        self.hass.states.async_set('sensor.plug', '3', {'unit_of_measurement': 'W'})
        self.hass.states.async_set('sensor.temperature', '20', {'unit_of_measurement': '°C'})
        await self.poll(self.coordinator)

    async def send(self, **values):
        return await self.client.request('appliances', values)

    def plan(self, resource):
        now = datetime.now(timezone.utc)
        return {'generated_at': now.isoformat(), 'instructions': [
            {'type': 'DDBCInstruction', 'resource_id': resource, 'execution_time': (now + timedelta(minutes=at)).isoformat(),
             'operation_mode_id': mode, 'operation_mode_factor': 1} for at, mode in ((-1, 'RUN'), (119, 'OFF'))]}

    def written(self):
        return self.eos.set_home_appliances.call_args.args


class ApplianceTests(ApplianceCase):
    async def test_without_appliances_eos_is_never_asked(self):
        await self.poll(self.coordinator)
        await self.settle()
        self.assertEqual(self.coordinator.data['appliances'], [])
        self.eos.set_home_appliances.assert_not_called()

    async def test_the_panel_offers_switches_and_power_sensors_to_assign(self):
        choices = (await self.send())['result']['choices']
        self.assertEqual(choices, {'control': [{'entity': PLUG, 'name': 'Kitchen plug'}], 'power': [{'entity': 'sensor.plug', 'name': 'plug'}]})

    async def test_a_created_appliance_is_planned_started_and_reported_to_eos(self):
        created = (await self.send(save=DISHWASHER))['result']['appliances'][0]
        self.assertEqual((created['id'], created['state']), ('dishwasher', 'off'))
        scheduled = (await self.send(schedule='dishwasher'))['result']['appliances'][0]
        self.assertEqual((scheduled['state'], self.coordinator.data['appliances'][0]['state']), ('waiting', 'waiting'))
        await self.settle()
        owned, desired = self.written()
        (resource,) = desired
        self.assertIn(resource, owned)
        self.app.plan = self.plan(resource)
        row = (await self.poll(self.coordinator))['appliances'][0]
        self.assertEqual(row['state'], 'starting')
        await self.settle()
        self.assertEqual((self.coordinator.data['appliances'][0]['state'], self.calls), ('running', [('turn_on', PLUG)]))
        key, started, _ = self.eos.put_measurement.call_args.args
        self.assertEqual(key, resource + '.run_started_at')
        self.assertAlmostEqual(started, datetime.now(timezone.utc).timestamp(), delta=30)
        await self.send(finish='dishwasher')
        await self.settle()
        self.assertEqual(self.calls[-1], ('turn_off', PLUG))
        # EOS loses exactly this run; the id stays known in case EOS brings it back.
        self.assertEqual(self.written(), ({resource}, {}))

    async def test_a_refused_request_names_field_and_reason_without_the_value(self):
        for values, reason, field in (({'save': {**DISHWASHER, 'entity': 'light.secret_room'}}, 'invalid_entity', 'entity'),
                                      ({'remove': 'secret'}, 'appliance_missing', ''), ({'remove': 1}, 'invalid_type', ''),
                                      ({'save': DISHWASHER, 'remove': 'x'}, 'unknown_fields', '')):
            answer = await self.send(**values)
            self.assertEqual(answer['error']['translation_placeholders'], {'reason': reason, 'fields': field})
            self.assertNotIn('secret', str(answer))

    async def test_the_switch_of_a_wallbox_cannot_become_an_appliance(self):
        self.app.config.options['vehicles'] = '[{"parameters": {"enable": "' + PLUG + '"}}]'
        answer = await self.send(save=DISHWASHER)
        self.assertEqual(answer['error']['translation_placeholders']['reason'], 'entity_in_use')

    async def test_a_failing_switch_is_shown_and_leaves_the_rest_of_the_cycle_alone(self):
        await self.send(save=DISHWASHER)
        await self.send(schedule='dishwasher')
        await self.settle()
        self.app.plan, self.refuse = self.plan(next(iter(self.written()[1]))), True
        with self.assertLogs('custom_components.eos_energiezentrale', 'WARNING') as logs:
            await self.poll(self.coordinator)
            await self.settle()
        data = self.coordinator.data
        self.assertTrue(data['appliances'][0]['error'])
        self.assertTrue(any('appliance_command' in line for line in logs.output))
        self.assertEqual(data['errors'], {})
        self.assertNotIn('10.0.0.1', str(logs.output))

    async def test_eos_without_appliances_is_explained_and_retried_after_a_pause(self):
        self.eos.set_home_appliances.side_effect = BackendError('x', reason='appliances_unsupported')
        await self.send(save=DISHWASHER)
        await self.send(schedule='dishwasher')
        await self.settle()
        for _ in range(2):
            data = await self.poll(self.coordinator)
            await self.settle()
        self.assertEqual(data['appliances_status'], 'unsupported')
        self.assertEqual(self.eos.set_home_appliances.call_count, 1)

    async def test_switching_off_all_control_also_ends_automatic_starts(self):
        await self.send(save=DISHWASHER)
        await self.client.request('control', {'enabled': False})
        self.assertFalse((await self.poll(self.coordinator))['appliances'][0]['auto'])

    async def test_automatic_starts_end_even_if_the_release_of_a_device_fails(self):
        await self.send(save=DISHWASHER)
        self.app.set_armed.side_effect = TimeoutError
        await self.client.request('control', {'enabled': False})
        self.assertFalse(self.coordinator.data['appliances'][0]['auto'])

    async def test_a_changed_setting_keeps_the_appliances_in_the_snapshot(self):
        await self.send(save=DISHWASHER)
        await self.client.request('control', {'enabled': True})
        self.assertEqual([row['id'] for row in self.coordinator.data['appliances']], ['dishwasher'])

    async def test_a_hanging_plug_does_not_delay_the_control_cycle(self):
        hanging = asyncio.Event()

        async def hang(_):
            await hanging.wait()
        self.hass.services.async_register('input_boolean', 'turn_on', hang)
        await self.send(save=DISHWASHER)
        with patch('custom_components.eos_energiezentrale.bridge.appliances.COMMAND_TIMEOUT_S', .2):
            await self.send(start='dishwasher')
            async with asyncio.timeout(.15):
                data = await self.poll(self.coordinator)
            self.assertEqual(data['appliances'][0]['state'], 'starting')
            await self.settle()
        self.assertTrue(self.coordinator.data['appliances'][0]['error'])

    async def test_appliances_wait_for_the_grid_but_not_for_storage_and_wallbox(self):
        now = datetime.now(timezone.utc)
        for mode, latched, paused in (('backup', True, True), ('unknown', True, True), ('unknown', False, True),
                                      ('grid', True, False), ('grid', False, False), (None, False, False)):
            self.app.power_supply = PowerSupplyReading(mode, now) if mode else None
            self.app.backup_paused = latched
            self.assertEqual(self.coordinator.appliances.backup_operation(now), paused, (mode, latched))
        # A configured entity keeps its state without new reports; storage and wallbox may still be paused.
        self.app.config.options['backup_mode_entity'] = 'binary_sensor.island'
        self.app.power_supply, self.app.backup_paused = PowerSupplyReading('grid', now - timedelta(hours=1)), True
        for state, paused in (('off', False), ('on', True), ('unavailable', True)):
            self.hass.states.async_set('binary_sensor.island', state)
            supply = await self.hass.async_add_executor_job(self.coordinator.appliances.backup_operation, now)
            self.assertEqual(supply, paused, state)
        # Backup power that began after the controller's last reading counts at once.
        self.app.power_supply = PowerSupplyReading('grid', now)
        self.hass.states.async_set('binary_sensor.island', 'on')
        self.assertTrue(await self.hass.async_add_executor_job(self.coordinator.appliances.backup_operation, now))

    async def test_free_import_counts_fresh_readings_and_commands_under_way(self):
        now = datetime.now(timezone.utc)
        app = Controller(Mock(), Configuration({**DEFAULTS, 'grid_entity': 'sensor.grid', 'grid_limit_w': 10000}, Mock(), self.directory))
        self.coordinator.app = app
        free = self.coordinator.appliances.free_import
        self.assertEqual(free(now), 0)
        app.live = {'time': now.isoformat(), 'grid': 4000, 'car': 9000, 'battery_charge': 500}
        app.source_configuration['sources']['grid'] = {'source': {}, 'sample': now.isoformat()}
        app.wallbox_reading = SimpleNamespace(watts=0, sample=now)
        self.assertEqual(free(now), 6000)
        app.commanded_car_w, app.last_write = 3680, now
        app.storage_power.sending(BatteryCommand('grid_charge', 1500), now, now, 500, 0)
        self.assertEqual(free(now), 10000 - 4000 - 3680 - 1000)
        # The wallbox shows its power before the grid meter does: it still counts in full.
        app.wallbox_reading = SimpleNamespace(watts=3680, sample=now)
        self.assertEqual(free(now), 10000 - 4000 - 3680 - 1000)
        later = now + timedelta(seconds=15)
        app.source_configuration['sources']['grid']['sample'] = later.isoformat()
        self.assertEqual(free(later), 10000 - 4000 - 1000)
        # Discharge the storage no longer provides comes back as import.
        app.live['battery_discharge'] = 2000
        self.assertEqual(free(later), 10000 - 4000 - 1000 - 2000)
        app.live['battery_discharge'] = 0
        # An old reading is no basis for a start; without a grid meter no limit can be kept.
        self.assertEqual(free(now + timedelta(seconds=90)), 0)
        app.source_configuration['sources']['grid'] = {'source': None}
        self.assertIsNone(free(now))

    async def test_switches_of_the_integration_itself_are_neither_offered_nor_accepted(self):
        own = SimpleNamespace(entity_id=PLUG)
        with patch('custom_components.eos_energiezentrale.bridge.appliances.er', async_get=Mock(return_value=Mock(entities={})),
                   async_entries_for_config_entry=Mock(return_value=[own])):
            self.assertEqual((await self.send())['result']['choices']['control'], [])
            answer = await self.send(save=DISHWASHER)
        self.assertEqual(answer['error']['translation_placeholders']['reason'], 'entity_in_use')

    async def test_the_switch_of_every_further_wallbox_is_reserved(self):
        wallbox = SimpleNamespace(ids={'enable': PLUG})
        further = SimpleNamespace(config=SimpleNamespace(options={}, battery=None, wallbox=wallbox))
        with patch.object(self.coordinator, 'vehicle_controllers', return_value=(further,)):
            answer = await self.send(save=DISHWASHER)
        self.assertEqual(answer['error']['translation_placeholders']['reason'], 'entity_in_use')

    async def test_a_damaged_file_is_reported_and_storage_control_continues(self):
        coordinator, _ = self.controller()
        (self.directory / 'appliances.json').write_text('{', encoding='utf-8')
        with self.assertLogs('custom_components.eos_energiezentrale', 'WARNING') as logs:
            data = await self.poll(coordinator)
        self.assertEqual((data['appliances'], data['appliances_status'], data['errors']), ([], 'unreadable', {}))
        self.assertTrue(any('appliances_unreadable' in line for line in logs.output))
        self.assertEqual((await self.send(save=DISHWASHER))['error']['translation_placeholders']['reason'], 'appliances_unreadable')
        self.assertEqual((self.directory / 'appliances.json').read_text(encoding='utf-8'), '{')
