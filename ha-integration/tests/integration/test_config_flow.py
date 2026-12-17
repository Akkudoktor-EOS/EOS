"""Config and options flows reject invalid input with a form error or abort, never with a saved entry."""
import json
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

    async def test_vehicle_resource_assignments_must_name_exactly_the_charging_vehicles(self):
        flow = self.options(vehicles=json.dumps([VEHICLE]))
        for resources in ({}, {'vehicle2': 'ev1'}, {'vehicle1': 'ev1', 'vehicle2': 'ev2'}, {'vehicle1': 7}, ['ev1']):
            with self.subTest(resources=resources), patch(REQUEST, return_value={}):
                result = await flow.async_step_connection({'vehicle_resources': resources})
                self.assertEqual((result['type'], result['errors']), ('form', {'base': 'invalid_config'}))
        with patch(REQUEST, return_value={}):
            result = await flow.async_step_connection({'vehicle_resources': {'vehicle1': 'ev7'}})
        self.assertEqual(json.loads(result['data']['vehicles'])[0]['resource'], 'ev7')

    async def test_editing_or_removing_needs_a_configured_vehicle(self):
        for step in ('async_step_vehicle_edit', 'async_step_vehicle_remove'):
            with self.subTest(step=step):
                flow = self.options(wallbox_type='none', vehicles='[]')
                result = await getattr(flow, step)()
                self.assertEqual((result['type'], result['reason']), ('abort', 'no_vehicles'))
                flow = self.options(wallbox_type='nrgkick', vehicles=json.dumps([VEHICLE]))
                result = await getattr(flow, step)({'vehicle_id': 'forged'})
                self.assertEqual((result['type'], result['reason']), ('abort', 'no_vehicles'))

    async def test_the_last_vehicle_with_a_wallbox_cannot_be_removed_while_others_need_one(self):
        guest = {**VEHICLE, 'id': 'vehicle2', 'wallbox_type': 'none', 'resource': ''}
        result = await self.options(vehicles=json.dumps([VEHICLE, guest])).async_step_vehicle_remove(
            {'vehicle_id': 'vehicle1'})
        self.assertEqual((result['type'], result['reason']), ('abort', 'wallbox_required'))

    async def test_an_unknown_wallbox_plugin_is_aborted(self):
        flow = self.options(vehicles=json.dumps([VEHICLE]))
        await flow.async_step_vehicle_add()
        result = await flow.async_step_vehicle_plugin({'wallbox_type': 'forged'})
        self.assertEqual((result['type'], result['reason']), ('abort', 'invalid_plugin'))

    async def test_an_edited_vehicle_keeps_its_identity(self):
        guest = {**VEHICLE, 'id': 'vehicle2', 'wallbox_type': 'none', 'resource': ''}
        submitted = {key: guest[key] for key in ('name', 'soc_entity', 'soc_scale', 'range_entity', 'capacity_wh',
                                                 'charging_efficiency', 'max_current_a', 'max_phases')}
        for identity, expected in (('vehicle3', 'form'), ('vehicle2', 'create_entry')):
            with self.subTest(identity=identity):
                flow = self.options(vehicles=json.dumps([VEHICLE, guest]))
                await flow.async_step_vehicle_edit({'vehicle_id': 'vehicle2'})
                await flow.async_step_vehicle_plugin({'wallbox_type': 'none'})
                result = await flow.async_step_vehicle_parameters({**submitted, 'id': identity, 'wallbox_parameters': {}})
                self.assertEqual(result['type'], expected, result.get('errors'))
                if expected == 'form':
                    self.assertEqual(result['errors'], {'base': 'invalid_config'})
                else:
                    self.assertEqual([row['id'] for row in json.loads(result['data']['vehicles'])],
                                     ['vehicle1', 'vehicle2'])
