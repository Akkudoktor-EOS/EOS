"""Settings and control changes are logged with their kind of source, never with personal values."""
from unittest.mock import Mock

from homeassistant.core import Context

from custom_components.eos_energiezentrale.coordinator import EnergyCoordinator
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from custom_components.eos_energiezentrale.switch import EnergySwitch
from helpers.common import DEFAULTS
from helpers.homeassistant import HomeAssistantCase, WebSocketClient

LOGGER = 'custom_components.eos_energiezentrale.coordinator'


class ChangeLogging(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        self.coordinator = EnergyCoordinator(self.hass, self.entry, self.app)
        self.entry.runtime_data = self.coordinator
        self.client = WebSocketClient(self.hass)

    async def test_a_charging_mode_switched_in_the_panel_names_mode_state_and_source(self):
        with self.assertLogs(LOGGER, 'INFO') as logs:
            answer = await self.client.request('settings', {'fast': True})
            self.assertTrue(answer['success'], answer)
            await self.client.request('settings', {'fast': False, 'pv': True})
        self.assertEqual([line.split(':', 2)[2] for line in logs.output if 'Charging mode changed' in line], [
            'Charging mode changed: mode=fast state=on scope=vehicle/1 source=panel',
            'Charging mode changed: mode=fast state=off scope=vehicle/1 source=panel',
            'Charging mode changed: mode=pv state=on scope=vehicle/1 source=panel'])

    async def test_an_unchanged_mode_is_not_logged_again(self):
        await self.client.request('settings', {'pv': True})
        with self.assertNoLogs(LOGGER, 'INFO'):
            await self.coordinator.async_change(settings={'pv': True})

    async def test_other_settings_are_logged_by_name_without_their_values(self):
        with self.assertLogs(LOGGER, 'INFO') as logs:
            answer = await self.client.request('settings', {'target_soc': 77, 'reserve_w': 321})
            self.assertTrue(answer['success'], answer)
        line = next(line for line in logs.output if 'Charging settings changed' in line)
        self.assertIn('keys=reserve_w,target_soc scope=vehicle/1 source=panel', line)
        self.assertNotIn('77', line)
        self.assertNotIn('321', line)

    async def test_an_entity_change_distinguishes_automations_people_and_the_system(self):
        switch = EnergySwitch(self.coordinator, 'fast')
        switch.hass = self.hass
        for context, source, state in ((Context(parent_id='automation-run'), 'entity:automation', True),
                                       (Context(user_id='person'), 'entity:user', False),
                                       (None, 'entity:system', True)):
            with self.subTest(source=source):
                switch.async_set_context(context) if context else setattr(switch, '_context', None)
                with self.assertLogs(LOGGER, 'INFO') as logs:
                    await (switch.async_turn_on() if state else switch.async_turn_off())
                text = '\n'.join(logs.output)
                self.assertIn(f'mode=fast state={"on" if state else "off"} scope=vehicle/1 source={source}', text)
                self.assertNotIn('person', text)
                self.assertNotIn('automation-run', text)

    async def test_taking_and_releasing_control_names_the_area_and_source(self):
        self.app.set_armed = Mock()
        self.app.set_control = Mock()
        with self.assertLogs(LOGGER, 'INFO') as logs:
            await self.client.request('control', {'enabled': True})
            await self.client.request('control', {'vehicle': False})
        text = '\n'.join(logs.output)
        self.assertIn('Control changed: area=all state=on source=panel', text)
        self.assertIn('Control changed: area=vehicle state=off source=panel', text)

    async def test_a_failed_change_is_not_logged_as_a_change(self):
        self.app.set_armed = Mock(side_effect=OSError('release unconfirmed'))
        with self.assertLogs(LOGGER, 'INFO') as logs:
            await self.client.request('control', {'enabled': False})
        self.assertFalse([line for line in logs.output if 'Control changed' in line])

    async def test_an_unknown_source_is_rejected(self):
        with self.assertRaises(ValueError):
            await self.coordinator.async_change(settings={'pv': True}, source='forged')
