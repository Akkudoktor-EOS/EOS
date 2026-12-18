"""Panel API through HA's real websocket dispatcher: schema, admin check, answers and error codes."""
import re
from unittest.mock import AsyncMock

import voluptuous as vol

from custom_components.eos_energiezentrale.energy.sdk import PluginParameterError
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from custom_components.eos_energiezentrale.panel.frontend import websocket_request
from helpers.common import ROOT
from helpers.homeassistant import HomeAssistantCase, WebSocketClient


def schema_actions():
    action = next(value for key, value in websocket_request._ws_schema.schema.items() if str(key) == 'action')
    assert isinstance(action, vol.In)
    return set(action.container)


def panel_actions():
    """Actions the Vue panel sends (``request('<action>'``), without its tests."""
    found = set()
    for path in (ROOT / 'frontend' / 'src').rglob('*.ts'):
        if '__tests__' not in path.parts and 'test' not in path.parts:
            found |= set(re.findall(r"request(?:<[^>]*>)?\(\s*'([a-z_]+)'", path.read_text(encoding='utf-8')))
    for path in (ROOT / 'frontend' / 'src').rglob('*.vue'):
        found |= set(re.findall(r"request(?:<[^>]*>)?\(\s*'([a-z_]+)'", path.read_text(encoding='utf-8')))
    return found


def test_the_panel_only_sends_actions_the_backend_accepts():
    # client_event stays accepted so cached panels of older releases stop resending their reports.
    assert panel_actions() == schema_actions() - {'client_event'}


class PanelApi(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.client = WebSocketClient(self.hass)

    async def test_requests_outside_the_schema_are_rejected_before_the_controller_is_used(self):
        coordinator, app = self.controller()
        for message in ({'action': 'shutdown'}, {'action': 'settings', 'values': ['not', 'a', 'mapping']},
                        {'values': {}}, {'action': 'snapshot', 'unexpected': True}):
            with self.subTest(message=message):
                answer = await self.client.request(**message)
                self.assertFalse(answer['success'])
                self.assertEqual(answer['error']['code'], 'invalid_format')
        app.set_armed.assert_not_called()
        app.config.update.assert_not_called()

    async def test_a_non_admin_user_is_refused_for_every_action(self):
        coordinator, app = self.controller()
        client = WebSocketClient(self.hass, admin=False)
        for action in sorted(schema_actions()):
            with self.subTest(action=action):
                answer = await client.request(action, {'enabled': True})
                self.assertEqual(answer['error']['code'], 'unauthorized')
        app.set_armed.assert_not_called()

    async def test_without_a_loaded_or_while_stopping_integration_requests_are_not_ready(self):
        answer = await self.client.request('snapshot')
        self.assertEqual(answer['error']['code'], 'not_ready')
        coordinator, _ = self.controller()
        coordinator.closing = True
        answer = await self.client.request('snapshot')
        self.assertEqual(answer['error']['code'], 'not_ready')
        # Reports of old panels are acknowledged even then, without being inspected.
        self.assertEqual((await self.client.request('client_event', {'private': 'value'}))['result'], {'ok': True})

    async def test_the_snapshot_is_the_published_coordinator_state(self):
        coordinator, app = self.controller()
        app.armed = True
        await self.poll(coordinator)
        answer = await self.client.request('snapshot')
        self.assertTrue(answer['success'])
        self.assertIs(answer['result']['armed'], True)
        self.assertEqual(answer['result']['control_status'], coordinator.data['control_status'])

    async def test_control_switches_only_on_an_explicit_boolean(self):
        coordinator, app = self.controller()
        for values in ({'enabled': 1}, {'enabled': 'true'}, {'enabled': True, 'battery': True}, {'heat': True}, {}):
            with self.subTest(values=values):
                answer = await self.client.request('control', values)
                self.assertEqual(answer['error']['code'], 'invalid_settings')
        app.set_armed.assert_not_called()
        app.set_control.assert_not_called()
        answer = await self.client.request('control', {'enabled': True})
        self.assertEqual(answer['result'], {'ok': True})
        app.set_armed.assert_called_once_with(True)
        answer = await self.client.request('control', {'battery': False})
        self.assertEqual(answer['result'], {'ok': True})
        app.set_control.assert_called_once_with(battery=False)

    async def test_rejected_input_names_reason_and_fields_but_never_the_submitted_values(self):
        coordinator, _ = self.controller()
        coordinator.async_change = AsyncMock(side_effect=BackendError(
            'private-value 4711', reason='out_of_range', fields=('battery_min_soc',)))
        answer = await self.client.request('settings', {'battery_min_soc': 'private-value 4711'})
        self.assertEqual(answer['error']['code'], 'invalid_settings')
        self.assertEqual(answer['error']['translation_placeholders'], {'reason': 'out_of_range', 'fields': 'battery_min_soc'})
        self.assertNotIn('4711', str(answer))
        notice = next(item for item in coordinator.issue_log.diagnostics()['active'] if item['scope'] == 'api/settings')
        self.assertEqual((notice['code'], notice['details']['reason']), ('invalid_settings', 'out_of_range'))

    async def test_reasons_and_fields_outside_the_allow_lists_are_not_echoed(self):
        coordinator, _ = self.controller()
        coordinator.async_accounting = AsyncMock(side_effect=BackendError(
            'rejected', reason='private reason', fields=('private_field',)))
        answer = await self.client.request('accounting', {'period': 'day'})
        self.assertEqual(answer['error']['code'], 'invalid_report')
        self.assertEqual(answer['error']['translation_placeholders'], {'reason': 'invalid_type', 'fields': ''})
        self.assertNotIn('private', str(answer))

    async def test_backend_failures_map_to_fixed_codes_without_internal_details(self):
        coordinator, _ = self.controller()
        cases = (('accounting', OSError('disk /private/path'), 'report_unavailable'),
                 ('history', TimeoutError('http://private-host'), 'history_unavailable'),
                 ('overview', PluginParameterError('private parameter'), 'invalid_settings'),
                 ('weather_forecast', RuntimeError('private trace'), 'internal_error'),
                 ('forecast_overview', RuntimeError('private trace'), 'internal_error'),
                 ('profiles', RuntimeError('private trace'), 'internal_error'))
        for action, error, code in cases:
            with self.subTest(action=action):
                method = {'accounting': 'async_accounting', 'history': 'async_history',
                          'overview': 'async_overview', 'weather_forecast': 'async_weather_forecast',
                          'forecast_overview': 'async_forecast_overview', 'profiles': 'async_profiles'}[action]
                setattr(coordinator, method, AsyncMock(side_effect=error))
                answer = await self.client.request(action, {})
                self.assertEqual(answer['error']['code'], code)
                self.assertNotIn('private', str(answer))
                self.assertIn('api/' + action, {item['scope'] for item in coordinator.issue_log.diagnostics()['active']})

    async def test_a_successful_request_resolves_its_earlier_notice(self):
        coordinator, _ = self.controller()
        coordinator.async_history = AsyncMock(side_effect=OSError('offline'))
        await self.client.request('history')
        coordinator.async_history = AsyncMock(return_value={'local': [], 'status': 'local_history'})
        answer = await self.client.request('history')
        self.assertEqual(answer['result']['status'], 'local_history')
        self.assertNotIn('api/history', {item['scope'] for item in coordinator.issue_log.diagnostics()['active']})
