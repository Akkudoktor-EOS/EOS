"""EOS commissioning from the panel: review first, only with control off, no plan of the old configuration."""
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock, patch

from custom_components.eos_energiezentrale.coordinator import EnergyCoordinator
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from helpers.common import DEFAULTS, instruction
from helpers.eos_setup import Backend
from helpers.homeassistant import HomeAssistantCase, WebSocketClient

SETUP_REQUEST = 'custom_components.eos_energiezentrale.energy.eos.setup.request'


class Commissioning(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        self.coordinator = EnergyCoordinator(self.hass, self.entry, self.app)
        self.entry.runtime_data = self.coordinator
        self.client = WebSocketClient(self.hass)
        self.backend = Backend()
        patcher = patch(SETUP_REQUEST, side_effect=self.backend.request)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def review(self):
        loaded = await self.client.request('eos_setup', {'operation': 'load'})
        draft = {**loaded['result']['draft'], 'latitude': 48.1, 'longitude': 11.5}
        return await self.client.request('eos_setup', {'operation': 'preview', 'draft': draft})

    def writes(self):
        return [path for method, path, _ in self.backend.calls if method == 'PUT']

    def accept_plan(self, generated_at):
        now = datetime.now(timezone.utc)
        self.app.apply_eos_plan({'generated_at': generated_at.isoformat(),
                                 'instructions': [instruction(now, 'NON_EXPORT')]}, now)

    async def test_loading_and_reviewing_never_write_to_eos_and_hide_its_credentials(self):
        preview = await self.review()
        self.assertTrue(preview['success'])
        self.assertTrue(preview['result']['token'])
        self.assertEqual(self.writes(), [])
        self.assertNotIn('secret', json.dumps(preview))

    async def test_an_applied_configuration_discards_every_eos_state_of_the_previous_one(self):
        before = datetime.now(timezone.utc) - timedelta(seconds=5)
        self.accept_plan(before)
        self.app.battery_limits_confirmed = (20, 100, 4760, 4760)
        self.app.goal_at = before
        revision = self.app.goal_sync_revision
        self.assertTrue(self.app.resource_plans)
        token = (await self.review())['result']['token']
        answer = await self.client.request('eos_setup', {'operation': 'apply', 'token': token, 'confirm': True})
        self.assertTrue(answer['success'], answer)
        self.assertEqual(self.writes(), ['/v1/config', '/v1/config/file'])
        self.assertEqual(self.app.resource_plans, {})
        self.assertIsNone(self.app.battery_limits_confirmed)
        self.assertIsNone(self.app.goal_at)
        self.assertEqual(self.app.goal_sync_revision, revision + 1)
        # A plan EOS computed before the new configuration is never used, also after a restart.
        self.accept_plan(before)
        self.assertEqual(self.app.resource_plans, {})
        self.assertEqual(self.app.error_details['eos']['reason'], 'setup_plan_pending')
        restarted = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        now = datetime.now(timezone.utc)
        restarted.apply_eos_plan({'generated_at': before.isoformat(), 'instructions': [instruction(now)]}, now)
        self.assertEqual(restarted.resource_plans, {})
        self.accept_plan(datetime.now(timezone.utc))
        self.assertTrue(self.app.resource_plans)

    def configure(self, **options):
        self.coordinator.app = self.app = Controller(
            Mock(), Configuration({**DEFAULTS, **options}, Mock(), self.directory))

    async def loaded_devices(self):
        return (await self.client.request('eos_setup', {'operation': 'load'}))['result']['draft']['devices']

    async def test_the_wizard_describes_the_storage_of_the_device_list(self):
        battery = {'id': 'one', 'name': 'One', 'kind': 'battery', 'plugin': 'fronius',
                   'parameters': {}, 'capacity_wh': 19000, 'charge_w': 2100, 'discharge_w': 2700}
        self.configure(devices=json.dumps([battery]), battery_charge_w=1500, battery_discharge_w=0)
        storage = (await self.loaded_devices())[0]
        self.assertEqual(storage['capacity_wh'], 19000)
        self.assertEqual(storage['locked'], ['capacity_wh', 'charge_w', 'discharge_w'])
        # The power is the common limit: control multiplies the EOS factors with it, and the
        # running synchronisation sends the same values. No substitute for a switched-off direction.
        self.assertEqual((storage['charge_w'], storage['discharge_w']), (1500, 0))
        self.assertEqual(self.app.battery_limits_request()[3:] or (1500, 0), (1500, 0))

    async def test_a_device_list_without_storage_configures_no_eos_battery(self):
        inverter = {'id': 'roof', 'name': 'Roof', 'kind': 'inverter', 'plugin': 'generic',
                    'parameters': {'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac'}, 'grid_source': False}
        for devices in ([], [inverter]):
            with self.subTest(devices=len(devices)):
                self.configure(devices=json.dumps(devices), wallbox_type='none')
                self.assertEqual([row['kind'] for row in await self.loaded_devices()], [])

    async def test_eos_may_charge_a_new_vehicle_at_a_charger_without_limit_synchronisation(self):
        token = (await self.review())['result']['token']
        await self.client.request('eos_setup', {'operation': 'apply', 'token': token, 'confirm': True})
        rates = self.backend.current['devices']['electric_vehicles']['ev1']['charge_rates']
        vehicle = self.backend.current['devices']['electric_vehicles']['ev1']
        self.assertEqual((rates[0], len(rates)), (0, 12))
        # Each rate times the planned power is a whole current from 6 A, as control converts it;
        # the highest is the full power control releases.
        power = vehicle['profile_adjustment']['max_charge_power_w']
        self.assertEqual([round(rate * power / 690, 6) for rate in rates[1:]], list(range(6, 17)))
        self.assertEqual((rates[-1], power), (1, 16 * 3 * 230))

    async def test_applying_requires_released_control_and_an_explicit_confirmation(self):
        token = (await self.review())['result']['token']
        self.app.armed = True
        answer = await self.client.request('eos_setup', {'operation': 'apply', 'token': token, 'confirm': True})
        self.assertEqual(answer['error']['translation_placeholders']['reason'], 'setup_control_active')
        self.app.armed = False
        answer = await self.client.request('eos_setup', {'operation': 'apply', 'token': token, 'confirm': 'yes'})
        self.assertEqual(answer['error']['translation_placeholders']['reason'], 'invalid_type')
        answer = await self.client.request('eos_setup', {'operation': 'apply', 'token': 'forged', 'confirm': True})
        self.assertFalse(answer['success'])
        self.assertEqual(self.writes(), [])

    async def test_a_failed_save_is_reported_and_old_plans_stay_rejected(self):
        before = datetime.now(timezone.utc) - timedelta(seconds=5)
        token = (await self.review())['result']['token']
        self.backend.fail_save = True
        answer = await self.client.request('eos_setup', {'operation': 'apply', 'token': token, 'confirm': True})
        self.assertFalse(answer['success'])
        self.assertNotIn('private server response', json.dumps(answer))
        # The configuration may already be active in EOS; a plan of the old one must not return.
        self.accept_plan(before)
        self.assertEqual(self.app.resource_plans, {})
