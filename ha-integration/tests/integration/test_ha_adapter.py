"""Driver commands reach HA only as known, well-formed service calls; failures reach the driver."""
import asyncio
from unittest.mock import patch

from homeassistant.exceptions import HomeAssistantError, ServiceNotFound

from custom_components.eos_energiezentrale.bridge.adapter import HomeAssistantAdapter
from helpers.homeassistant import HomeAssistantCase

TIMEOUT = 'custom_components.eos_energiezentrale.bridge.adapter.CALL_TIMEOUT_S'


class Adapter(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.adapter = HomeAssistantAdapter(self.hass)
        self.calls = []

    def register(self, domain, service, handler=None):
        async def record(call):
            self.calls.append((domain, service, dict(call.data)))
            if handler:
                await handler(call)
        self.hass.services.async_register(domain, service, record)

    async def send(self, entity, value):
        return await self.hass.async_add_executor_job(self.adapter.set, entity, value)

    async def test_commands_become_the_matching_service_call(self):
        for domain, service in (('switch', 'turn_on'), ('switch', 'turn_off'), ('number', 'set_value'),
                                ('select', 'select_option')):
            self.register(domain, service)
        await self.send('switch.wallbox', True)
        await self.send('switch.wallbox', False)
        await self.send('number.current', 16)
        await self.send('select.mode', 'pv')
        self.assertEqual(self.calls, [
            ('switch', 'turn_on', {'entity_id': 'switch.wallbox'}),
            ('switch', 'turn_off', {'entity_id': 'switch.wallbox'}),
            ('number', 'set_value', {'entity_id': 'number.current', 'value': 16}),
            ('select', 'select_option', {'entity_id': 'select.mode', 'option': 'pv'})])

    async def test_malformed_or_unsupported_commands_never_reach_home_assistant(self):
        for domain, service in (('switch', 'turn_on'), ('number', 'set_value'), ('light', 'turn_on')):
            self.register(domain, service)
        for entity, value in (('switch.wallbox; rm', True), ('', True), (None, True), ('switch.wallbox', 'on'),
                              ('switch.wallbox', 1), ('number.current', True), ('number.current', float('nan')),
                              ('light.garage', True), ('sensor.power', 1)):
            with self.subTest(entity=entity, value=value):
                with self.assertRaises(ValueError):
                    await self.send(entity, value)
        self.assertEqual(self.calls, [])

    async def test_a_missing_or_failing_service_is_reported_to_the_driver(self):
        with self.assertRaises(ServiceNotFound):
            await self.send('switch.wallbox', True)

        async def refuse(call):
            raise HomeAssistantError('device refused')
        self.register('switch', 'turn_on', refuse)
        with self.assertRaises(HomeAssistantError):
            await self.send('switch.wallbox', True)

    async def test_a_hanging_service_call_times_out_and_is_cancelled(self):
        cancelled = asyncio.Event()

        async def hang(call):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise
        self.register('switch', 'turn_on', hang)
        with patch(TIMEOUT, .2), self.assertRaises(TimeoutError):
            await self.send('switch.wallbox', True)
        await asyncio.wait_for(cancelled.wait(), 2)

    async def test_reading_a_missing_entity_gives_an_empty_state(self):
        self.hass.states.async_set('sensor.power', '1200', {'unit_of_measurement': 'W'})
        self.assertEqual(await self.hass.async_add_executor_job(self.adapter.state, 'sensor.missing'), {})
        state = await self.hass.async_add_executor_job(self.adapter.state, 'sensor.power')
        self.assertEqual((state['state'], state['attributes']), ('1200', {'unit_of_measurement': 'W'}))
