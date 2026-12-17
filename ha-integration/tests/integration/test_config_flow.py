"""Config and options flows reject invalid input with a form error or abort, never with a saved entry."""
from unittest.mock import patch

from homeassistant.data_entry_flow import AbortFlow

from custom_components.eos_energiezentrale.config_flow import ConfigFlow, OptionsFlow
from custom_components.eos_energiezentrale.const import DOMAIN
from helpers.homeassistant import HomeAssistantCase

REQUEST = 'custom_components.eos_energiezentrale.config_flow.request'
VEHICLE = {'id': 'vehicle1', 'name': 'E-Auto', 'resource': 'ev1', 'soc_entity': '', 'soc_scale': 'factor',
           'range_entity': '', 'capacity_wh': 77000, 'charging_efficiency': .9, 'max_current_a': 16,
           'max_phases': 3, 'wallbox_type': 'nrgkick', 'wallbox_parameters': {}}


class Flows(HomeAssistantCase):
    def options(self, **changes):
        if changes:
            self.hass.config_entries.async_update_entry(self.entry, options={**self.entry.options, **changes})
        flow = OptionsFlow()
        flow.hass = self.hass
        flow.handler = self.entry.entry_id
        flow.context = {'entry_id': self.entry.entry_id, 'language': 'en'}
        return flow

    async def test_a_second_setup_is_aborted(self):
        flow = ConfigFlow()
        flow.hass = self.hass
        flow.handler = DOMAIN
        flow.context = {'source': 'user'}
        with self.assertRaises(AbortFlow) as aborted:
            await flow.async_step_user()
        self.assertEqual(aborted.exception.reason, 'already_configured')

    async def test_an_unreachable_eos_is_a_form_error_and_keeps_the_options(self):
        with patch(REQUEST, side_effect=OSError('refused')):
            result = await self.options().async_step_connection({'eos_url': 'http://eos.invalid:8503'})
        self.assertEqual((result['type'], result['errors']), ('form', {'base': 'cannot_connect'}))
        self.assertEqual(dict(self.entry.options), {})
        with patch(REQUEST, return_value={}):
            result = await self.options().async_step_connection({'eos_url': 'http://eos.local:8503'})
        self.assertEqual((result['type'], result['data']['eos_url']), ('create_entry', 'http://eos.local:8503'))
