"""Vehicle charging limits in EOS: only a confirmed write counts, a failure stays visible."""
from time import monotonic
from unittest.mock import Mock, patch

from custom_components.eos_energiezentrale.coordinator import EnergyCoordinator
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from helpers.common import DEFAULTS
from helpers.homeassistant import HomeAssistantCase

CLOCK = 'custom_components.eos_energiezentrale.bridge.eos_sync.monotonic'
ACTIVE = (2300., 1380., (0., .6, 1.), True)


class VehicleLimits(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        config = Configuration(dict(DEFAULTS), Mock(), self.directory)
        config.eos = Mock()
        self.app = Controller(Mock(), config)
        self.app.vehicle_profile = ACTIVE
        self.coordinator = EnergyCoordinator(self.hass, self.entry, self.app)

    async def sync(self):
        self.coordinator.eos_sync.schedule_vehicles()
        await self.settle()

    async def test_a_failed_write_withdraws_the_confirmation_and_names_the_reason(self):
        self.app.vehicle_profile_confirmed = ACTIVE
        self.app.config.eos.set_vehicle_charging_limits.side_effect = BackendError(
            'Configured vehicle is missing in EOS', reason='resource_missing')
        await self.sync()
        self.assertIsNone(self.app.vehicle_profile_confirmed)
        self.assertEqual(self.app.errors['vehicle_limits'], 'BackendError')
        self.assertEqual(self.app.error_details['vehicle_limits']['reason'], 'resource_missing')
        # The failure is published with the next snapshot, without waiting for the poll.
        self.assertIn('vehicle_limits', self.coordinator.data['errors'])

    async def test_a_later_confirmed_write_clears_the_failure(self):
        self.app.config.eos.set_vehicle_charging_limits.side_effect = TimeoutError('EOS busy')
        await self.sync()
        self.assertIn('vehicle_limits', self.app.errors)
        self.app.config.eos.set_vehicle_charging_limits.side_effect = None
        # An unconfirmed profile is sent again after 30 s.
        with patch(CLOCK, return_value=monotonic() + 31):
            await self.sync()
        self.assertEqual(self.app.vehicle_profile_confirmed, ACTIVE)
        self.assertIsNotNone(self.app.vehicle_profile_at)
        self.assertNotIn('vehicle_limits', self.app.errors)

    async def test_an_unchanged_failing_profile_is_not_resent_at_once(self):
        self.app.config.eos.set_vehicle_charging_limits.side_effect = OSError('offline')
        await self.sync()
        await self.sync()
        self.assertEqual(self.app.config.eos.set_vehicle_charging_limits.call_count, 1)
