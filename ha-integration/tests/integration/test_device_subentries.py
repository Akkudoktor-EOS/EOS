"""Storages, inverters and vehicles as subentries: forms built from the plugins, checks of the whole
configuration, the reconfigure menu, and what the energy core reads afterwards."""
import json
from types import MappingProxyType, SimpleNamespace

import probatio as vol
from unittest.mock import AsyncMock, Mock, call, patch

from homeassistant.config_entries import ConfigSubentry

from custom_components.eos_energiezentrale.bridge.configuration import ENTRY_VERSION, entry_options
from custom_components.eos_energiezentrale.config_flow import ConfigFlow
from custom_components.eos_energiezentrale.const import DOMAIN
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from custom_components.eos_energiezentrale.flow.device_pages import MODES
from custom_components.eos_energiezentrale.flow.subentry_flows import ApplianceFlow, InverterFlow, StorageFlow, VehicleFlow
from custom_components.eos_energiezentrale.flow.validation import validate_options
from helpers.common import ROOT
from helpers.forms import form_fields, suggested
from helpers.homeassistant import HomeAssistantCase
from helpers.plugins import generic_wallbox

FLOWS = {'storage': StorageFlow, 'inverter': InverterFlow, 'vehicle': VehicleFlow, 'appliance': ApplianceFlow}
EOS_CONFIG = 'custom_components.eos_energiezentrale.energy.sdk.http.request'
# EOS as it answers when it has no vehicle yet: a new one is created for a vehicle with a wallbox.
EOS_WITHOUT_VEHICLES = {'devices': {'electric_vehicles': {}}}
GENERIC = {'soc': 'sensor.soc', 'charge_power': 'sensor.charge', 'discharge_power': 'sensor.discharge',
           'mode': 'input_select.battery', 'charge_limit': 'input_number.charge', 'discharge_limit': 'input_number.discharge'}
# A house as clicked through live: helpers of the device ("ez_"), demo helpers of another setup that fit as
# well and sort first, and the house battery of a DVhub that the energy dashboard names.
HOUSE = {
    'sensor.dvhub_batterie_soc': ('55', 'battery', '%', 'DVhub Batterie SoC'),
    'sensor.dvhub_batterie_leistung': ('-300', 'power', 'W', 'DVhub Batterie Leistung'),
    'sensor.ez_akku_ladeleistung': ('0', 'power', 'W', 'EZ Akku Ladeleistung'),
    'sensor.ez_akku_entladeleistung': ('300', 'power', 'W', 'EZ Akku Entladeleistung'),
    'input_select.demo_wechselrichter_modus': ('Auto', None, None, 'Wechselrichter-Modus (Demo)'),
    'input_select.ez_akku_modus': ('Auto', None, None, 'EZ Akku Modus'),
    'input_number.demo_akku_sollwert': ('0', None, 'W', 'Akku Ladesollwert (Demo)'),
    'input_number.ez_akku_ladegrenze': ('0', None, 'W', 'EZ Akku Ladegrenze'),
    'input_number.ez_akku_entladegrenze': ('0', None, 'W', 'EZ Akku Entladegrenze'),
    'sensor.ez_auto_ladestand': ('40', 'battery', '%', 'EZ Auto Ladestand'),
    'input_boolean.ez_auto_angesteckt': ('on', None, None, 'EZ Auto angesteckt'),
    'sensor.ez_wallbox_ladeleistung': ('0', 'power', 'W', 'EZ Wallbox Ladeleistung'),
    'input_boolean.demo_wallbox_freigabe': ('off', None, None, 'Wallbox-Freigabe (Demo)'),
    'input_boolean.ez_wallbox_freigabe': ('off', None, None, 'EZ Wallbox Freigabe'),
    'input_number.demo_wallbox_ladestrom': ('6', None, 'A', 'Wallbox-Ladestrom (Demo)'),
    'input_number.ez_wallbox_ladestrom': ('6', None, 'A', 'EZ Wallbox Ladestrom'),
    'sensor.ez_wallbox_phasen': ('3', None, None, 'EZ Wallbox Phasen'),
}
MODES_OPTIONS = ('Automatisch', 'Manuell', 'Entladesperre', 'Zwangsladen', 'Zwangsentladen')
# The entities a wallbox through Home Assistant is controlled with: collapsed, empty means "only shown".
WALLBOX_CONTROLS = ('enable', 'current', 'phases', 'phase_switching')


def wallbox_input(params, **more):
    """The control page of a wallbox through Home Assistant as the browser sends it."""
    values = {**params, **more}
    return {**{key: value for key, value in values.items() if key not in WALLBOX_CONTROLS},
            'advanced': {key: values[key] for key in WALLBOX_CONTROLS if key in values}}


HOUSE_STORAGE = {'soc': 'sensor.dvhub_batterie_soc', 'charge_power': 'sensor.ez_akku_ladeleistung',
                 'discharge_power': 'sensor.ez_akku_entladeleistung', 'mode': 'input_select.ez_akku_modus',
                 'charge_limit': 'input_number.ez_akku_ladegrenze',
                 'discharge_limit': 'input_number.ez_akku_entladegrenze'}


def fields(result, key):
    return next(value for name, value in result['data_schema'].schema.items() if str(name) == key)


class SubentryCase(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # Devices live in subentries from version 2; this entry starts without any device.
        self.hass.config_entries.async_update_entry(self.entry, version=ENTRY_VERSION, data={
            key: value for key, value in self.entry.data.items() if key not in ('devices', 'vehicles')})
        self.device_ids = {}

    def add(self, kind, data, title=None):
        subentry = ConfigSubentry(data=MappingProxyType(data), subentry_type=kind, title=title or data.get('name', data['id']),
                                  unique_id=f"{kind}:{data['id']}")
        self.hass.config_entries.async_add_subentry(self.entry, subentry)
        return subentry

    def flow(self, kind, subentry=None, language='de', topology='separate'):
        """A device flow; a new storage starts after "Hängen PV und Speicher an einem Gerät?" (``topology``)."""
        flow = FLOWS[kind]()
        if kind == 'storage' and topology is not None:
            flow.topology = topology
        flow.hass = self.hass
        flow.handler = (self.entry.entry_id, kind)
        flow.context = {'source': 'reconfigure' if subentry else 'user', 'language': language,
                        **({'subentry_id': subentry.subentry_id} if subentry else {})}
        return flow

    def saved(self, kind, result):
        """Keep what a finished flow returns as Home Assistant would."""
        self.assertEqual(result['type'], 'create_entry', result.get('errors'))
        return self.add(kind, result['data'], result['title'])

    def options(self):
        return entry_options(self.entry)

    def device(self, platform, name, *entities, maker=None, model=None):
        """A device of an integration with ``entities`` as (domain, object id, device class, unit[, state])."""
        from homeassistant.config_entries import ConfigEntry
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        entry = ConfigEntry(domain=platform, data={}, options={}, version=1, minor_version=1, source='user', title=name,
                            unique_id=name, discovery_keys=MappingProxyType({}), subentries_data=[])
        self.hass.config_entries._entries[entry.entry_id] = entry
        device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(platform, name)}, manufacturer=maker or name.split()[0],
            model=model or name.split()[-1], name=name)
        self.device_ids[name] = device.id
        found = []
        for domain, object_id, device_class, unit, *state in entities:
            found.append(er.async_get(self.hass).async_get_or_create(
                domain, platform, object_id, suggested_object_id=object_id, device_id=device.id,
                original_device_class=device_class, unit_of_measurement=unit).entity_id)
            if state:
                self.hass.states.async_set(found[-1], state[0], {key: value for key, value in (
                    ('device_class', device_class), ('unit_of_measurement', unit)) if value})
        return found

    def house(self):
        for entity_id, (state, device_class, unit, name) in HOUSE.items():
            self.hass.states.async_set(entity_id, state, {key: value for key, value in (
                ('device_class', device_class), ('unit_of_measurement', unit), ('friendly_name', name)) if value})

    async def through_basics(self, kind, plugin, name='Keller', **basics):
        """A new device up to its measurements page."""
        flow = self.flow(kind)
        result = await flow.async_step_user({'plugin': plugin})
        self.assertEqual(result['step_id'], 'basics')
        values = {'name': name, **({'capacity_kwh': 10, 'charge_kw': 5, 'discharge_kw': 4} if kind == 'storage' else {}),
                  **basics}
        result = await flow.async_step_basics(values)
        self.assertEqual(result['step_id'], 'measurements', result.get('errors'))
        return flow, result


class Storages(SubentryCase):
    async def test_the_integration_page_offers_each_kind_of_device(self):
        self.assertEqual(set(ConfigFlow.async_get_supported_subentry_types(self.entry)),
                         {'storage', 'inverter', 'vehicle', 'appliance'})

    async def test_a_storage_is_added_page_by_page_without_network_access(self):
        self.hass.states.async_set('input_select.battery', 'Automatisch', {'options': [
            'Automatisch', 'Manuell', 'Entladesperre', 'Zwangsladen', 'Zwangsentladen']})
        with patch('socket.create_connection') as connect:
            flow, form = await self.through_basics('storage', 'generic', charge_kw=5, discharge_kw=4)
            # One signed power sensor is asked for; a sensor per direction, the sign and the unit are collapsed, as
            # are the values of the storage's own inverter, which would duplicate the house values.
            self.assertEqual({str(key) for key in form['data_schema'].schema},
                             {'soc', 'battery_power', 'advanced', 'inverter_values'})
            self.assertEqual({str(key) for key in fields(form, 'advanced').schema.schema},
                             {'soc_scale', 'battery_power_sign', 'charge_power', 'discharge_power'})
            inverter = fields(form, 'inverter_values')
            self.assertEqual(({str(key) for key in inverter.schema.schema}, inverter.options['collapsed']),
                             ({'solar', 'inverter_ac', 'grid', 'grid_source'}, True))
            form = await flow.async_step_measurements({
                'soc': GENERIC['soc'], 'inverter_values': {'grid_source': False},
                'advanced': {key: GENERIC[key] for key in ('charge_power', 'discharge_power')}})
            # Shown only, or controlled by mode and limits: "only show" comes first and saves without a page.
            self.assertEqual((form['type'], form['step_id'], list(form['menu_options'])),
                             ('menu', 'control', ['control_observe', 'control_modes']))
            form = await flow.async_step_control_modes()
            self.assertEqual(set(form_fields(form)), {'mode', 'charge_limit', 'discharge_limit', 'grid_charge_supported',
                                                      'grid_discharge_supported'})
            form = await flow.async_step_control_modes({key: GENERIC[key] for key in ('mode', 'charge_limit', 'discharge_limit')}
                                                       | {'grid_charge_supported': True, 'grid_discharge_supported': False})
            self.assertEqual((form['step_id'], form['description_placeholders']), ('mode_map', {'entity': 'input_select.battery'}))
            # Nothing is mandatory, and discharging into the grid is not asked for a storage that cannot do it.
            self.assertTrue(all(isinstance(marker, vol.Optional) for marker, _ in form_fields(form).values()))
            shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
            self.assertEqual(shown, {'auto': 'Automatisch', 'limits': 'Manuell', 'block_discharge': 'Entladesperre',
                                     'grid_charge': 'Zwangsladen'})
            result = await flow.async_step_mode_map({**shown, 'grid_charge': 'Gibt es nicht'})
            self.assertEqual(result['errors'], {'grid_charge': 'pick_choice'})
            # What is left empty EOS does not use.
            shown.pop('grid_charge')
            result = await flow.async_step_mode_map(shown)
            subentry = self.saved('storage', result)
            connect.assert_not_called()
        self.assertEqual((subentry.title, subentry.unique_id), ('Keller', 'storage:keller'))
        (row,) = json.loads(self.options()['devices'])
        self.assertEqual({key: row[key] for key in ('id', 'kind', 'plugin', 'capacity_wh', 'charge_w', 'discharge_w', 'grid_source')},
                         {'id': 'keller', 'kind': 'battery', 'plugin': 'generic', 'capacity_wh': 10000, 'charge_w': 5000,
                          'discharge_w': 4000, 'grid_source': False})
        self.assertEqual({key: row['parameters'][key] for key in GENERIC}, GENERIC)
        self.assertEqual(row['parameters']['mode_map'], shown)
        validate_options(self.options())

    async def test_a_storage_that_is_only_shown_needs_no_control_and_is_saved_from_the_menu(self):
        flow, form = await self.through_basics('storage', 'generic')
        await flow.async_step_measurements({'soc': GENERIC['soc'], 'battery_power': 'sensor.battery_power',
                                            'inverter_values': {'grid_source': False}})
        subentry = self.saved('storage', await flow.async_step_control_observe())
        parameters = subentry.data['parameters']
        self.assertEqual((parameters['battery_power'], parameters['mode'], parameters['charge_limit'],
                          parameters['discharge_limit']), ('sensor.battery_power', '', '', ''))
        validate_options(self.options())
        # The words of the choice, in every language of the integration.
        for language, words in (('de', ('Nur anzeigen (empfohlen für den Anfang)', 'Keine Sorge: Es passiert noch nichts.')),
                                ('en', ('Show only (recommended to begin with)', "Don't worry: nothing happens yet.")),
                                ('es', ('Solo mostrar (recomendado para empezar)', 'Tranquilo: todavía no pasa nada.'))):
            texts = json.loads((ROOT / f'custom_components/eos_energiezentrale/translations/{language}.json').read_text(
                encoding='utf-8'))['config_subentries']['storage']['step']
            self.assertEqual(texts['control']['menu_options']['control_observe'], words[0])
            self.assertIn(words[1], texts['control']['description'])
            self.assertIn(words[1], texts['quick']['description'])
        # Later the control is set up under "Neu konfigurieren"; the storage's own way comes first.
        flow = self.flow('storage', subentry)
        await flow.async_step_reconfigure()
        menu = await flow.async_step_control()
        self.assertEqual(list(menu['menu_options']), ['control_observe', 'control_modes'])

    def foreign_house(self, *more):
        """Sensors of other devices that look like a storage's: a car, a wallbox, a heating rod, the PV."""
        for entity_id, state, device_class, unit, name in (
                ('sensor.pv_leistung', '2500', 'power', 'W', 'PV Leistung'),
                ('sensor.id4_ladestand', '60', 'battery', '%', 'ID.4 Ladestand'),
                ('sensor.wallbox_ladeleistung', '0', 'power', 'W', 'Wallbox Ladeleistung'),
                ('sensor.heizstab_soll_leistung', '0', 'power', 'W', 'Heizstab Soll-Leistung'),
                ('number.akku_ladelimit', '3000', 'power', 'W', 'Akku Ladelimit'), *more):
            self.hass.states.async_set(entity_id, state, {'device_class': device_class, 'unit_of_measurement': unit,
                                                          'friendly_name': name})

    async def test_a_storage_added_by_hand_is_never_suggested_the_sensor_of_another_device(self):
        from homeassistant.const import EntityCategory
        from homeassistant.helpers import entity_registry as er
        self.foreign_house()
        # The battery of a window sensor and of a phone: named "Batterie", and still no storage.
        registry = er.async_get(self.hass)
        registry.async_get_or_create('sensor', 'zha', 'window', suggested_object_id='fenster_batterie',
                                     original_device_class='battery', unit_of_measurement='%',
                                     entity_category=EntityCategory.DIAGNOSTIC)
        registry.async_get_or_create('sensor', 'mobile_app', 'phone', suggested_object_id='handy_battery_level',
                                     original_device_class='battery', unit_of_measurement='%')
        flow, form = await self.through_basics('storage', 'generic')
        shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
        # Rather empty than wrong: the car's state of charge, the power of the wallbox, of the PV or the target of
        # the heating rod are not the storage's, and a limit is no measurement.
        self.assertEqual({key: shown[key] for key in ('soc', 'battery_power', 'charge_power', 'discharge_power')},
                         {'soc': None, 'battery_power': None, 'charge_power': None, 'discharge_power': None})

    async def test_the_sensors_of_the_storage_are_still_suggested_next_to_those_of_other_devices(self):
        self.foreign_house(('sensor.akku_ladestand', '55', 'battery', '%', 'Akku Ladestand'),
                           ('sensor.akku_leistung', '-400', 'power', 'W', 'Akku Leistung'))
        flow, form = await self.through_basics('storage', 'generic')
        shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
        self.assertEqual({key: shown[key] for key in ('soc', 'battery_power', 'charge_power', 'discharge_power')}, {
            'soc': 'sensor.akku_ladestand', 'battery_power': 'sensor.akku_leistung', 'charge_power': None,
            'discharge_power': None})

    async def test_a_storage_with_only_a_state_of_charge_can_be_saved(self):
        flow, form = await self.through_basics('storage', 'generic')
        await flow.async_step_measurements({'soc': GENERIC['soc'], 'inverter_values': {'grid_source': False}})
        self.saved('storage', await flow.async_step_control_observe())
        validate_options(self.options())

    async def test_one_direction_of_the_power_alone_is_named_on_its_field(self):
        flow, form = await self.through_basics('storage', 'generic')
        await flow.async_step_measurements({'soc': GENERIC['soc'], 'inverter_values': {'grid_source': False},
                                            'advanced': {'charge_power': GENERIC['charge_power']}})
        result = await flow.async_step_control_observe()
        self.assertEqual(result['errors'], {'base': 'other_page_invalid'})

    async def test_measurements_and_controls_are_suggested_from_the_device_of_the_dashboard_battery(self):
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        device = dr.async_get(self.hass).async_get_or_create(config_entry_id=self.entry.entry_id,
                                                              identifiers={('test', 'speicher')})
        registry = er.async_get(self.hass)

        def add(domain, object_id, device_class=None, unit=None, on_device=True):
            return registry.async_get_or_create(domain, 'test', object_id, suggested_object_id=object_id,
                                                device_id=device.id if on_device else None,
                                                original_device_class=device_class, unit_of_measurement=unit).entity_id
        soc = add('sensor', 'speicher_ladezustand', 'battery', '%')
        charge = add('sensor', 'speicher_ladeleistung', 'power', 'W')
        discharge = add('sensor', 'speicher_entladeleistung', 'power', 'W')
        add('sensor', 'speicher_pv_leistung', 'power', 'W')
        mode = add('select', 'speicher_betriebsmodus')
        charge_limit = add('number', 'speicher_ladegrenze')
        discharge_limit = add('number', 'speicher_entladegrenze')
        add('sensor', 'waermepumpe_leistung', 'power', 'W', on_device=False)
        flow = self.flow('storage')
        flow.suggestions = {'battery_soc': soc, 'battery_capacity_kwh': 9.6}
        await flow.async_step_user({'plugin': 'generic'})
        form = await flow.async_step_basics({'name': 'Speicher', 'capacity_kwh': 9.6, 'charge_kw': 5, 'discharge_kw': 5})
        shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
        self.assertEqual({key: shown[key] for key in ('soc', 'charge_power', 'discharge_power', 'battery_power')},
                         {'soc': soc, 'charge_power': charge, 'discharge_power': discharge, 'battery_power': None})
        # The device has a sensor per direction and no signed one: those are shown, the signed one is collapsed.
        self.assertEqual({str(key) for key in form['data_schema'].schema},
                         {'soc', 'charge_power', 'discharge_power', 'advanced', 'inverter_values'})
        # Optional fields stay empty: the device would report them twice. The PV power is no charging power.
        self.assertEqual((shown['solar'], shown['grid']), (None, None))
        await flow.async_step_measurements({'soc': soc, 'charge_power': charge, 'discharge_power': discharge,
                                            'inverter_values': {'grid_source': False}})
        form = await flow.async_step_control_modes()
        shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
        self.assertEqual({key: shown[key] for key in ('mode', 'charge_limit', 'discharge_limit')},
                         {'mode': mode, 'charge_limit': charge_limit, 'discharge_limit': discharge_limit})

    async def test_values_of_the_storage_inverter_are_never_suggested_and_stay_empty_or_as_stored(self):
        self.house()
        self.hass.states.async_set('sensor.ez_akku_pv_leistung', '900', {'device_class': 'power', 'unit_of_measurement': 'W'})
        measured = {key: HOUSE_STORAGE[key] for key in ('soc', 'charge_power', 'discharge_power')}
        rows = []
        for sent in ({}, {'inverter_values': {'solar': '', 'inverter_ac': '', 'grid': '', 'grid_source': False}}):
            flow, form = await self.through_basics('storage', 'generic', name='Akku')
            shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
            self.assertEqual({key: shown[key] for key in ('solar', 'inverter_ac', 'grid', 'grid_source')},
                             {'solar': None, 'inverter_ac': None, 'grid': None, 'grid_source': False})
            await flow.async_step_measurements({**measured, **sent})
            rows.append((flow.data['grid_source'], {key: flow.data['parameters'].get(key) or ''
                                                    for key in ('solar', 'inverter_ac', 'grid')}))
        self.assertEqual(rows, [(False, dict.fromkeys(('solar', 'inverter_ac', 'grid'), ''))] * 2)
        stored = self.add('storage', {'id': 'akku', 'name': 'Akku', 'kind': 'battery', 'plugin': 'generic', 'grid_source': False,
                                      'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000,
                                      'parameters': {**HOUSE_STORAGE, 'solar': 'sensor.ez_akku_pv_leistung'}})
        flow = self.flow('storage', stored)
        await flow.async_step_reconfigure()
        form = await flow.async_step_measurements()
        self.assertEqual(suggested(form_fields(form)['solar'][0]), 'sensor.ez_akku_pv_leistung')
        # A browser that did not send the collapsed section keeps what was stored.
        result = await flow.async_step_measurements(measured)
        self.assertEqual(result['type'], 'abort', result.get('errors'))
        (row,) = json.loads(self.options()['devices'])
        self.assertEqual((row['grid_source'], row['parameters']['solar']), (False, 'sensor.ez_akku_pv_leistung'))

    async def test_a_hybrid_inverter_gives_the_storage_its_pv_and_ac_power(self):
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        device = dr.async_get(self.hass).async_get_or_create(config_entry_id=self.entry.entry_id,
                                                              identifiers={('test', 'hybrid')})
        registry = er.async_get(self.hass)

        def add(object_id, device_class='power', unit='W', on_device=True):
            return registry.async_get_or_create('sensor', 'test', object_id, suggested_object_id=object_id,
                                                device_id=device.id if on_device else None,
                                                original_device_class=device_class, unit_of_measurement=unit).entity_id
        soc = add('hybrid_akku_ladezustand', 'battery', '%')
        charge, discharge = add('hybrid_akku_ladeleistung'), add('hybrid_akku_entladeleistung')
        pv, ac = add('hybrid_pv_leistung'), add('hybrid_wechselrichter_wirkleistung')
        add('balkon_pv_leistung', on_device=False)
        self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, 'pv_entity': pv})
        flow = self.flow('storage', topology='hybrid')
        flow.suggestions = {'battery_soc': soc}
        await flow.async_step_user({'plugin': 'generic'})
        form = await flow.async_step_basics({'name': 'Hybrid', 'capacity_kwh': 10, 'charge_kw': 5, 'discharge_kw': 5})
        top = {str(key) for key in form['data_schema'].schema}
        self.assertTrue({'soc', 'charge_power', 'discharge_power', 'solar', 'inverter_ac'} <= top, top)
        self.assertEqual({str(key) for key in fields(form, 'inverter_values').schema.schema}, {'grid', 'grid_source'})
        shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
        self.assertEqual({key: shown[key] for key in ('soc', 'charge_power', 'discharge_power', 'solar', 'inverter_ac')},
                         {'soc': soc, 'charge_power': charge, 'discharge_power': discharge, 'solar': pv, 'inverter_ac': ac})
        await flow.async_step_measurements({key: shown[key] for key in ('soc', 'charge_power', 'discharge_power', 'solar',
                                                                         'inverter_ac')})
        result = await flow.async_step_control_modes({**{key: GENERIC[key] for key in ('mode', 'charge_limit', 'discharge_limit')},
                                                      'grid_charge_supported': True, 'grid_discharge_supported': False})
        subentry = self.saved('storage', await flow.async_step_mode_map({mode: mode for mode in MODES if mode != 'grid_discharge'}))
        self.assertEqual((subentry.data['topology'], subentry.data['parameters']['solar']), ('hybrid', pv))
        # EOS and the plugins read the device row as before: the answer stays in the subentry.
        (row,) = json.loads(self.options()['devices'])
        self.assertNotIn('topology', row)
        validate_options(self.options())
        # Reconfigure shows the answer under "Eckdaten" and changes it there.
        flow = self.flow('storage', subentry)
        await flow.async_step_reconfigure()
        form = await flow.async_step_basics()
        self.assertEqual(suggested(form_fields(form)['topology'][0]), 'hybrid')
        result = await flow.async_step_basics({'name': 'Hybrid', 'plugin': 'generic', 'topology': 'separate',
                                               'capacity_kwh': 10, 'charge_kw': 5, 'discharge_kw': 5})
        self.assertEqual(result['type'], 'abort', result.get('errors'))
        self.assertEqual(next(iter(self.entry.subentries.values())).data['topology'], 'separate')

    async def test_dont_know_counts_as_separate(self):
        flow = self.flow('storage', topology=None)
        menu = await flow.async_step_user({'maker': 'other'})
        self.assertEqual((menu['type'], menu['step_id']), ('menu', 'topology'))
        await flow.async_step_topology_unknown()
        self.assertEqual(flow.data['topology'], 'separate')
        form = await flow.async_step_basics({'name': 'Akku', 'capacity_kwh': 10, 'charge_kw': 5, 'discharge_kw': 5})
        self.assertIn('solar', {str(key) for key in fields(form, 'inverter_values').schema.schema})

    async def test_only_a_storage_of_another_maker_is_asked_whether_it_shares_the_inverter_with_the_pv(self):
        for maker, plugin, topology in (('huawei', 'huawei_modbus', 'hybrid'), ('deye', 'deye_modbus', 'hybrid')):
            with self.subTest(maker=maker):
                flow = self.flow('storage', topology=None)
                form = await flow.async_step_user({'maker': maker})
                self.assertEqual((form['type'], form['step_id']), ('form', 'basics'))
                self.assertEqual((flow.data['plugin'], flow.data['topology']), (plugin, topology))

    def test_the_storage_through_home_assistant_has_a_plain_model(self):
        from custom_components.eos_energiezentrale.bridge.devices import storage_devices
        (device,) = storage_devices('entry', {'devices': json.dumps([{'id': 'akku', 'name': 'Akku', 'kind': 'battery',
                                                                      'plugin': 'generic'}])})
        self.assertEqual(device.model, 'Speicher über Home Assistant')

    async def test_an_entity_another_device_uses_is_not_suggested(self):
        self.add('storage', {'id': 'main', 'name': 'Main', 'kind': 'battery', 'plugin': 'generic', 'grid_source': False,
                             'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000, 'parameters': GENERIC})
        flow = self.flow('storage')
        flow.suggestions = {'battery_soc': GENERIC['soc']}
        _, form = await self.through_basics('storage', 'generic', name='Zweiter')
        self.assertIsNone(suggested(form_fields(form)['soc'][0]))

    async def test_controls_are_suggested_next_to_the_measurements_of_the_storage_not_from_a_demo(self):
        self.house()
        flow, form = await self.through_basics('storage', 'generic', name='Akku')
        flow.suggestions = {'battery_soc': 'sensor.dvhub_batterie_soc'}
        measured = {key: HOUSE_STORAGE[key] for key in ('soc', 'charge_power', 'discharge_power')}
        await flow.async_step_measurements({'soc': measured['soc'], 'inverter_values': {'grid_source': False}, 'advanced': {
            key: measured[key] for key in ('charge_power', 'discharge_power')}})
        form = await flow.async_step_control_modes()
        shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
        self.assertEqual({key: shown[key] for key in ('mode', 'charge_limit', 'discharge_limit')},
                         {key: HOUSE_STORAGE[key] for key in ('mode', 'charge_limit', 'discharge_limit')})

    async def test_pages_say_weiter_until_the_page_that_saves(self):
        self.hass.states.async_set('input_select.battery', 'auto', {'options': list(MODES_OPTIONS)})
        flow = self.flow('storage', topology=None)
        form = await flow.async_step_user()
        shown = [(form['step_id'], form['last_step'])]
        # The maker says which plugin; a storage of another maker is asked how it is connected to the PV.
        menu = await flow.async_step_user({'maker': 'other'})
        self.assertEqual((menu['type'], list(menu['menu_options'])),
                         ('menu', ['topology_hybrid', 'topology_separate', 'topology_unknown']))
        form = await flow.async_step_topology_unknown()
        shown.append((form['step_id'], form['last_step']))
        for step, values in ((flow.async_step_basics, {'name': 'Keller', 'capacity_kwh': 10, 'charge_kw': 5, 'discharge_kw': 4}),
                             (flow.async_step_measurements, {'soc': GENERIC['soc'], 'inverter_values': {'grid_source': False}}),
                             (flow.async_step_control_modes, None),
                             (flow.async_step_control_modes, {key: GENERIC[key] for key in ('mode', 'charge_limit', 'discharge_limit')}
                              | {'grid_charge_supported': True, 'grid_discharge_supported': False})):
            form = await step(values)
            if form['type'] == 'form':
                shown.append((form['step_id'], form['last_step']))
        self.assertEqual(shown, [('user', False), ('basics', False), ('measurements', False), ('control_modes', False),
                                 ('mode_map', True)])
        subentry = self.saved('storage', await flow.async_step_mode_map(dict(zip(MODES[:4], MODES_OPTIONS))))
        # Reconfiguring one page saves on that page.
        for step in ('basics', 'measurements'):
            flow = self.flow('storage', subentry)
            await flow.async_step_reconfigure()
            form = await getattr(flow, f'async_step_{step}')()
            self.assertEqual((form['step_id'], form['last_step']), (step, True))

    async def test_victron_is_observed_or_follows_a_grid_setpoint(self):
        self.hass.states.async_set('number.victron_charge', '70', {'min': 0, 'max': 100, 'step': 1})
        measured = {'soc': 'sensor.victron_soc', 'battery_power': 'sensor.victron_power', 'grid': 'sensor.victron_grid',
                    'inverter_values': {'grid_source': False}}
        flow, _ = await self.through_basics('storage', 'victron_ha')
        menu = await flow.async_step_measurements(measured)
        self.assertEqual((menu['type'], menu['step_id']), ('menu', 'control'))
        self.assertEqual(menu['menu_options'], {'control_observe': 'Nur anzeigen (empfohlen für den Anfang)',
                                                'control_setpoint': 'EOS darf steuern: über den Netz-Sollwert (ESS)'})
        # Nothing to enter: the choice saves the storage, without an empty page.
        result = await flow.async_step_control_observe()
        self.assertEqual(result['type'], 'create_entry')
        self.assertIs(result['data']['parameters']['control_enabled'], False)
        flow, _ = await self.through_basics('storage', 'victron_ha', name='GX')
        await flow.async_step_measurements(measured)
        form = await flow.async_step_control_setpoint()
        shown = form_fields(form)
        self.assertNotIn('control_enabled', shown)
        self.assertTrue({'ess_mode', 'grid_setpoint', 'charge_limit', 'discharge_limit', 'release_charge_limit'} <= set(shown))
        setpoint = {'ess_mode': 'select.victron_ess', 'grid_setpoint': 'number.victron_setpoint',
                    'charge_limit': 'number.victron_charge', 'discharge_limit': 'number.victron_discharge'}
        result = await flow.async_step_control_setpoint(setpoint)
        # The release values are needed to give control back; today's value of the limit is offered.
        self.assertEqual(result['errors'], {'release_charge_limit': 'enter_number'})
        self.assertEqual(suggested(form_fields(result)['release_charge_limit'][0]), 70.0)
        result = await flow.async_step_control_setpoint({**setpoint, 'release_charge_limit': 70,
                                                         'release_discharge_limit': 5000})
        self.assertEqual(result['type'], 'create_entry', result.get('errors'))
        self.assertIs(result['data']['parameters']['control_enabled'], True)

    async def test_a_value_missing_on_another_page_is_named_in_the_form(self):
        flow, _ = await self.through_basics('storage', 'victron_ha')
        await flow.async_step_measurements({'soc': 'sensor.victron_soc', 'battery_power': 'sensor.victron_power',
                                            'inverter_values': {'grid_source': False}})
        result = await flow.async_step_control_setpoint({
            'ess_mode': 'select.victron_ess', 'grid_setpoint': 'number.victron_setpoint', 'charge_limit': 'number.c',
            'discharge_limit': 'number.d', 'release_charge_limit': 70, 'release_discharge_limit': 5000})
        # ESS control needs the grid power, which belongs on the measurements page.
        self.assertEqual(result['errors'], {'base': 'other_page_invalid'})
        self.assertEqual(self.entry.subentries, {})

    async def test_a_storage_is_chosen_by_its_maker_and_an_inverter_by_plain_names(self):
        form = await self.flow('storage').async_step_user()
        self.assertEqual([(row['value'], row['label']) for row in fields(form, 'maker').config['options']], [
            ('deye', 'Deye'), ('fronius', 'Fronius'), ('huawei', 'Huawei'), ('victron', 'Victron'),
            ('other', 'Anderer Hersteller (über Home Assistant)')])
        self.assertEqual(form_fields(form)['maker'][0].default(), 'other')
        form = await self.flow('inverter').async_step_user()
        self.assertEqual([row['label'] for row in fields(form, 'plugin').config['options']],
                         ['Anderer Wechselrichter über Home Assistant', 'Deye (Modbus)', 'Fronius (Modbus)',
                          'Huawei SUN2000 (Modbus)'])
        self.assertEqual(form_fields(form)['plugin'][0].default(), 'generic')
        options = fields(await self.flow('storage', language='en').async_step_user(), 'maker').config['options']
        self.assertIn({'value': 'other', 'label': 'Another maker (through Home Assistant)'}, options)

    async def test_the_integration_of_the_battery_decides_which_storage_is_preselected(self):
        maker = lambda form: form_fields(form)['maker'][0].default()
        # A PV inverter of a known integration says nothing about the storage.
        self.device('fronius', 'Fronius Symo', ('sensor', 'symo_power', 'power', 'W'))
        self.assertEqual(maker(await self.flow('storage').async_step_user()), 'other')
        # The battery of the Victron integration from HACS: Victron, read at the GX device itself.
        self.device('victron', 'Victron MultiPlus', ('sensor', 'victron_battery_soc', 'battery', '%'),
                    ('sensor', 'victron_battery_power', 'power', 'W'))
        flow = self.flow('storage')
        found = await flow.async_step_user()
        # A found storage is offered first; by hand its maker is preselected.
        self.assertEqual(found['step_id'], 'found')
        form = await flow.async_step_found({'device': 'manual'})
        self.assertEqual(maker(form), 'victron')
        form = await flow.async_step_user({'maker': 'victron'})
        self.assertEqual((form['step_id'], flow.data['plugin'], flow.data['topology']), ('basics', 'victron_modbus', 'separate'))
        # The battery of the energy dashboard decides over a found one.
        (soc,) = self.device('huawei_solar', 'Huawei LUNA2000', ('sensor', 'luna_soc', 'battery', '%'))
        flow = self.flow('storage')
        flow.suggestions = {'battery_soc': soc}
        await flow.async_step_user()
        self.assertEqual(maker(await flow.async_step_found({'device': 'manual'})), 'huawei')

    async def test_two_integrations_of_one_maker_ask_how_the_storage_is_connected(self):
        self.device('victron_gx', 'Victron GX', ('sensor', 'gx_battery_soc', 'battery', '%'))
        self.device('victron_mqtt', 'Victron Venus', ('sensor', 'venus_battery_soc', 'battery', '%'))
        flow = self.flow('storage')
        await flow.async_step_user()
        await flow.async_step_found({'device': 'manual'})
        form = await flow.async_step_user({'maker': 'victron'})
        self.assertEqual(form['step_id'], 'connection')
        self.assertEqual([row['value'] for row in fields(form, 'plugin').config['options']], ['victron_gx', 'victron_ha'])
        form = await flow.async_step_connection({'plugin': 'victron_ha'})
        self.assertEqual((form['step_id'], flow.data['plugin']), ('basics', 'victron_ha'))

    async def test_plugin_forms_need_only_what_the_plugin_reads(self):
        # Plugin: measurement fields, control styles and the switch each style sets.
        cases = {'fronius_modbus': ({'host': 'inverter.local'}, ['remote'], {}),
                 'deye_modbus': ({'host': 'gateway.local'}, ['observe', 'remote'], {'remote_control': False}),
                 'huawei_modbus': ({'host': 'inverter.local'}, ['observe', 'remote'], {'remote_control': False}),
                 'victron_modbus': ({'host': 'gx.local'}, ['observe', 'setpoint'], {'control_enabled': False}),
                 'victron_ha': ({'soc': 'sensor.victron_soc', 'battery_power': 'sensor.victron_power',
                                 'grid': 'sensor.victron_grid'}, ['observe', 'setpoint'], {'control_enabled': False}),
                 'victron_gx': ({'soc': 'sensor.victron_soc', 'battery_power': 'sensor.victron_power',
                                 'grid': 'sensor.victron_grid'}, ['observe', 'setpoint'], {'control_enabled': False})}
        for plugin, (measured, styles, fixed) in cases.items():
            with self.subTest(plugin=plugin), patch('socket.create_connection') as connect:
                flow, form = await self.through_basics('storage', plugin)
                top = {str(key) for key in form['data_schema'].schema}
                self.assertTrue(set(measured) - {'grid'} <= top, top)
                if 'host' in measured:
                    # The address is asked; port and Modbus address keep their defaults under "Erweitert".
                    self.assertIn('port', {str(key) for key in fields(form, 'advanced').schema.schema})
                self.assertFalse({'control_enabled', 'remote_control', 'grid_meter_enabled'} & set(form_fields(form)))
                result = await flow.async_step_measurements({**measured, 'inverter_values': {'grid_source': True}})
                if len(styles) > 1:
                    self.assertEqual(list(result['menu_options']), [f'control_{style}' for style in styles])
                    result = await getattr(flow, f'async_step_control_{styles[0]}')({})
                else:
                    self.assertEqual(result['step_id'], f'control_{styles[0]}')
                    result = await getattr(flow, f'async_step_control_{styles[0]}')({'grid_discharge_supported': False})
                self.assertEqual(result['type'], 'create_entry', result.get('errors'))
                self.assertEqual({key: result['data']['parameters'][key] for key in fixed}, fixed)
                subentry = self.saved('storage', result)
                values = self.options()
                self.hass.config_entries.async_remove_subentry(self.entry, subentry.subentry_id)
                validate_options(values)
                driver = Configuration(values, Mock(), self.directory).battery.batteries[0][1]
                self.assertEqual(driver.info.identifier, plugin)
                if plugin != 'fronius_modbus':
                    # Victron, Huawei and Deye only charge from the grid once control is enabled.
                    self.assertFalse(driver.features.grid_charge)
                # The only network access is the question whether the address answers; the device is not read.
                self.assertEqual(connect.call_args_list, [call((measured['host'], 502), timeout=3)] if 'host' in measured else [])

    async def test_victron_parameter_errors_name_the_field_and_save_nothing(self):
        for measured, control, error in (({'advanced': {'port': 502.5}}, {}, {'base': 'victron_port'}),
                                         ({'host': 'http://private-host'}, {}, {'base': 'victron_host'}),
                                         ({}, {'advanced': {'charge_efficiency': 95}}, {'base': 'victron_charge_efficiency'}),
                                         ({}, {}, {'release_charge_current': 'victron_release_charge_current'}),
                                         ({}, {'release_charge_current': -1}, {'release_discharge_power': 'victron_release_discharge_power'}),
                                         ({}, {'release_charge_current': 10, 'release_discharge_power': 1000,
                                               'advanced': {'max_discharge_power': 4501}}, {'base': 'victron_max_discharge_power'})):
            with self.subTest(measured=measured, control=control), patch('socket.create_connection') as connect:
                flow, _ = await self.through_basics('storage', 'victron_modbus', capacity_kwh=32)
                await flow.async_step_measurements({'host': 'gx.test', 'inverter_values': {'grid_source': True}, **measured})
                result = await flow.async_step_control_setpoint(control)
                # Asked is only whether the address answers, once; the GX is not read.
                self.assertLessEqual(connect.call_count, 1)
                self.assertEqual((result['type'], result['errors']), ('form', error))
        self.assertEqual(self.entry.subentries, {})

    async def test_an_address_that_does_not_answer_is_said_on_the_page_and_taken_when_sent_again(self):
        flow, _ = await self.through_basics('storage', 'huawei_modbus')
        page = {'host': 'inverter.local', 'inverter_values': {'grid_source': True}}
        with patch('socket.create_connection', side_effect=OSError('refused')):
            result = await flow.async_step_measurements(page)
            self.assertEqual((result['step_id'], result['errors']), ('measurements', {'host': 'device_unreachable'}))
            # The device may just be switched off: the same address a second time is taken.
            result = await flow.async_step_measurements(page)
        self.assertEqual((result['type'], result['step_id']), ('menu', 'control'))
        for language, word in (('de', 'antwortet'), ('en', 'answer'), ('es', 'responde')):
            texts = json.loads((ROOT / f'custom_components/eos_energiezentrale/translations/{language}.json').read_text(
                encoding='utf-8'))['config_subentries']['storage']['error']
            self.assertIn(word, texts['device_unreachable'])

    async def test_a_second_device_gets_its_own_id_and_two_grid_meters_are_refused(self):
        self.add('storage', {'id': 'main', 'name': 'Main', 'kind': 'battery', 'plugin': 'fronius_modbus', 'grid_source': True,
                             'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000, 'parameters': {'host': 'main.local'}})
        flow, form = await self.through_basics('inverter', 'generic', name='Main')
        self.assertEqual(flow.data['id'], 'main_2')
        self.assertEqual(set(form_fields(form)), {'solar', 'inverter_ac', 'grid', 'grid_source'})
        result = await flow.async_step_measurements({'grid_source': True, 'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac',
                                                     'grid': 'sensor.grid'})
        self.assertEqual(result['errors'], {'base': 'invalid_config'})
        # A PV inverter has nothing to control: saved with its measurements.
        result = await flow.async_step_measurements({'grid_source': False, 'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac'})
        self.saved('inverter', result)
        config = Configuration(self.options(), Mock(), self.directory)
        self.assertEqual(len(config.battery.devices), 2)

    async def test_reconfigure_opens_a_menu_and_changes_only_its_part(self):
        storage = self.add('storage', {'id': 'keller', 'name': 'Keller', 'kind': 'battery', 'plugin': 'generic',
                                       'grid_source': False, 'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000,
                                       'parameters': GENERIC})
        menu = await self.flow('storage', storage).async_step_reconfigure()
        self.assertEqual(menu['menu_options'], {'basics': 'Eckdaten', 'measurements': 'Messwerte', 'control': 'Steuerung'})
        flow = self.flow('storage', storage)
        await flow.async_step_reconfigure()
        form = await flow.async_step_basics()
        self.assertEqual({str(key) for key in form['data_schema'].schema},
                         {'name', 'plugin', 'topology', 'capacity_kwh', 'charge_kw', 'discharge_kw'})
        with patch.object(flow, 'async_update_and_abort', wraps=flow.async_update_and_abort) as update:
            result = await flow.async_step_basics({'name': 'Keller', 'plugin': 'generic', 'capacity_kwh': 10,
                                                   'charge_kw': 3, 'discharge_kw': 2.5})
        self.assertEqual((result['type'], result['reason']), ('abort', 'reconfigure_successful'))
        data = update.call_args.kwargs['data']
        self.assertEqual((data['charge_w'], data['discharge_w'], data['parameters'], data['id']), (3000, 2500, GENERIC, 'keller'))
        # A PV inverter offers no control.
        inverter = self.add('inverter', {'id': 'roof', 'name': 'Roof', 'kind': 'inverter', 'plugin': 'generic',
                                         'grid_source': False, 'parameters': {'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac'}})
        menu = await self.flow('inverter', inverter).async_step_reconfigure()
        self.assertEqual(list(menu['menu_options']), ['basics', 'measurements'])

    async def test_another_plugin_asks_for_its_own_parameters(self):
        inverter = self.add('inverter', {'id': 'roof', 'name': 'Roof', 'kind': 'inverter', 'plugin': 'generic',
                                         'grid_source': False, 'parameters': {'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac'}})
        flow = self.flow('inverter', inverter)
        await flow.async_step_reconfigure()
        form = await flow.async_step_basics({'name': 'Roof', 'plugin': 'fronius_modbus'})
        self.assertEqual(form['step_id'], 'measurements')
        control = form_fields(form)
        self.assertIn('host', control)
        self.assertNotIn('solar', control)
        with patch('socket.create_connection') as connect:
            result = await flow.async_step_measurements({'host': 'roof.local'})
            connect.assert_not_called()
        self.assertEqual(result['reason'], 'reconfigure_successful')
        row = json.loads(self.options()['devices'])[0]
        self.assertEqual((row['plugin'], row['parameters']['host']), ('fronius_modbus', 'roof.local'))

    async def test_a_single_storage_of_an_older_version_becomes_a_listed_device_when_changed(self):
        params = {'host': 'primary.local', 'battery_capacity_wh': 10000, 'additional_inverters': json.dumps({
            'roof': {'host': 'pv.local'}, 'garage': {'host': 'battery.local', 'battery': True, 'capacity_wh': 20000}})}
        legacy = self.add('storage', {'id': 'primary', 'name': '', 'legacy': {
            'battery_type': 'fronius_modbus', 'battery_parameters': json.dumps(params)}}, 'Fronius GEN24 direct Modbus TCP')
        self.assertEqual(self.options()['devices'], 'null')
        flow = self.flow('storage', legacy)
        await flow.async_step_reconfigure()
        with patch('socket.create_connection') as connect:
            result = await flow.async_step_control_remote({'grid_discharge_supported': False})
            connect.assert_not_called()
        self.assertEqual(result['reason'], 'reconfigure_successful')
        kinds = sorted((subentry.subentry_type, subentry.unique_id) for subentry in self.entry.subentries.values())
        self.assertEqual(kinds, [('inverter', 'inverter:roof'), ('storage', 'storage:garage'), ('storage', 'storage:primary')])
        # The device identifier of the primary storage stays <entry>_storage_primary.
        self.assertEqual(flow.data['id'], 'primary')

    async def test_stored_parameters_are_shown_in_their_own_fields(self):
        row = {'id': 'gx', 'name': 'GX', 'kind': 'battery', 'plugin': 'victron_modbus', 'grid_source': True,
               'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000,
               'parameters': {'host': 'gx.local', 'phases': '1', 'dc_pv_enabled': False, 'ac_pv_output_enabled': True,
                              'control_enabled': True, 'release_charge_current': 10, 'release_discharge_power': 1000}}
        flow = self.flow('storage', self.add('storage', row))
        await flow.async_step_reconfigure()
        form = form_fields(await flow.async_step_measurements())
        self.assertEqual({key: suggested(form[key][0]) for key in ('host', 'phases', 'dc_pv_enabled', 'ac_pv_output_enabled')},
                         {'host': 'gx.local', 'phases': '1', 'dc_pv_enabled': False, 'ac_pv_output_enabled': True})
        self.assertEqual(form['phases'][1].config['translation_key'], 'plugin_battery_victron_modbus_phases')
        # The style in use is offered first.
        menu = await flow.async_step_control()
        self.assertEqual(list(menu['menu_options']), ['control_setpoint', 'control_observe'])

    async def test_plugin_labels_resolve_through_native_ha_translations_with_english_fallback(self):
        from homeassistant.helpers.translation import async_get_translations
        integration = SimpleNamespace(file_path=ROOT / 'custom_components' / DOMAIN, has_translations=True,
                                      name='EOS Energiezentrale')
        step = f'component.{DOMAIN}.config_subentries.storage.step.measurements.sections.advanced'
        with patch('homeassistant.helpers.translation.async_get_integrations', new=AsyncMock(return_value={DOMAIN: integration})):
            for language, label, option in (('de', 'Phasen der Anlage', 'Dreiphasig'), ('en', 'System phases', 'Three phases'),
                                            ('fr', 'System phases', 'Three phases')):
                translated = await async_get_translations(self.hass, language, 'config_subentries', {DOMAIN})
                self.assertEqual(translated[f'{step}.data.phases'], label)
                self.assertTrue(translated[f'{step}.data_description.phases'])
                options = await async_get_translations(self.hass, language, 'selector', {DOMAIN})
                self.assertEqual(options[f'component.{DOMAIN}.selector.plugin_battery_victron_modbus_phases.options.3'], option)
            for language in ('de', 'en', 'es'):
                translated = await async_get_translations(self.hass, language, 'config_subentries', {DOMAIN})
                for kind in ('storage', 'inverter', 'vehicle', 'appliance'):
                    with self.subTest(language=language, kind=kind):
                        self.assertTrue(translated[f'component.{DOMAIN}.config_subentries.{kind}.initiate_flow.user'])
                        self.assertTrue(translated[f'component.{DOMAIN}.config_subentries.{kind}.step.reconfigure.menu_options.basics'])


class Vehicles(SubentryCase):
    async def test_a_vehicle_with_its_own_wallbox_gets_a_new_eos_resource(self):
        params, _ = generic_wallbox()
        with patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
            flow = self.flow('vehicle')
            form = await flow.async_step_user()
            self.assertEqual(set(form_fields(form)), {'name', 'capacity_kwh'})
            self.assertEqual(suggested(form_fields(form)['name'][0]), 'E-Auto')
            form = await flow.async_step_user({'name': 'Familienauto', 'capacity_kwh': 77})
            self.assertEqual(form['step_id'], 'measurements')
            form = await flow.async_step_measurements({'soc_entity': 'sensor.ev_soc', 'soc_scale': 'percent',
                                                       'range_entity': 'sensor.ev_range'})
            self.assertEqual(form['step_id'], 'wallbox')
            choices = fields(form, 'wallbox_type').config['options']
            # Without a wallbox EOS only shows the car: said in the list, last and never preselected.
            self.assertEqual(choices[-1], {'value': 'none', 'label': 'Keine eigene Wallbox / später – EOS zeigt das Auto dann nur an'})
            self.assertEqual(next(row['label'] for row in choices if row['value'] == 'goe_http_v2'), 'go-e Charger')
            self.assertIs(form_fields(form)['wallbox_type'][0].default, vol.UNDEFINED)
            form = await flow.async_step_wallbox({'wallbox_type': 'generic'})
            self.assertEqual(form['step_id'], 'control')
            # What the wallbox is read with is asked; what it is controlled with is collapsed.
            self.assertEqual([str(key) for key in form['data_schema'].schema],
                             ['power', 'status', 'plugged', 'soc', 'max_current_a', 'max_phases', 'advanced'])
            self.assertTrue(set(WALLBOX_CONTROLS) <= {str(key) for key in fields(form, 'advanced').schema.schema})
            self.assertIn('input_boolean', form_fields(form)['enable'][1].config['domain'])
            # EOS has no vehicle to take over: the new resource is not asked for.
            self.assertNotIn('resource', form_fields(form))
            result = await flow.async_step_control(wallbox_input(params, max_current_a=16, max_phases='1'))
        self.saved('vehicle', result)
        rows = json.loads(self.options()['vehicles'])
        self.assertEqual([(row['id'], row['resource'], row['max_phases'], row['capacity_wh'], row['range_entity']) for row in rows],
                         [('familienauto', 'ev1', 1, 77000, 'sensor.ev_range')])
        validate_options(self.options())

    async def test_the_car_and_its_wallbox_are_suggested_from_their_integrations(self):
        from homeassistant.helpers import entity_registry as er
        registry = er.async_get(self.hass)
        car = {key: registry.async_get_or_create(domain, 'tesla_fleet', key, suggested_object_id=name,
                                                 original_device_class=device_class, unit_of_measurement=unit).entity_id
               for key, domain, name, device_class, unit in (
                   ('soc', 'sensor', 'model_y_battery_level', 'battery', '%'),
                   ('range', 'sensor', 'model_y_battery_range', 'distance', 'km'),
                   ('plug', 'binary_sensor', 'model_y_charge_cable', 'plug', None))}
        registry.async_get_or_create('sensor', 'nrgkick', 'power', suggested_object_id='nrgkick_ladeleistung',
                                     original_device_class='power', unit_of_measurement='W')
        flow = self.flow('vehicle')
        # The house battery of the energy dashboard is never the car's state of charge.
        flow.suggestions = {'battery_soc': 'sensor.house_battery_soc'}
        self.hass.states.async_set('sensor.house_battery_soc', '50', {'device_class': 'battery', 'unit_of_measurement': '%'})
        await flow.async_step_user({'name': 'Model Y', 'capacity_kwh': 75})
        form = await flow.async_step_measurements()
        shown = {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}
        self.assertEqual((shown['soc_entity'], shown['range_entity'], shown['connected_entity']),
                         (car['soc'], car['range'], car['plug']))
        form = await flow.async_step_measurements({'soc_entity': car['soc'], 'soc_scale': 'percent'})
        self.assertEqual(next(key for key in form['data_schema'].schema if str(key) == 'wallbox_type').default(), 'nrgkick')

    def house_with_storage(self):
        self.house()
        self.add('storage', {'id': 'akku', 'name': 'Akku', 'kind': 'battery', 'plugin': 'generic', 'grid_source': False,
                             'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000, 'parameters': HOUSE_STORAGE})

    async def house_wallbox_form(self, dashboard):
        flow = self.flow('vehicle')
        flow.suggestions = dashboard
        await flow.async_step_user({'name': 'Auto', 'capacity_kwh': 60})
        await flow.async_step_measurements({'soc_entity': 'sensor.ez_auto_ladestand', 'soc_scale': 'percent',
                                            'connected_entity': 'input_boolean.ez_auto_angesteckt'})
        with patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
            form = await flow.async_step_wallbox({'wallbox_type': 'generic'})
        self.assertEqual(form['step_id'], 'control')
        return {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}

    async def test_the_wallbox_is_suggested_next_to_the_car_never_the_house_battery_or_a_demo(self):
        self.house_with_storage()
        shown = await self.house_wallbox_form({'battery_soc': 'sensor.dvhub_batterie_soc'})
        # Suggested is what the wallbox is read with. What it is controlled with stays empty: a suggestion in the
        # collapsed section would let EOS control a wallbox nobody asked it to.
        self.assertEqual({key: shown[key] for key in ('power', 'enable', 'current', 'phases')},
                         {'power': 'sensor.ez_wallbox_ladeleistung', 'enable': None, 'current': None, 'phases': None})

    async def test_a_sensor_of_the_house_is_never_suggested_for_a_wallbox(self):
        self.house_with_storage()
        self.hass.states.async_remove('sensor.ez_wallbox_ladeleistung')
        # The dashboard names the house battery's power only in ``power_config``; it is still the house's.
        shown = await self.house_wallbox_form({'battery_soc': 'sensor.dvhub_batterie_soc',
                                               'house_entities': ['sensor.dvhub_batterie_leistung',
                                                                  'sensor.dvhub_batterie_soc']})
        self.assertIsNone(shown['power'])

    async def test_the_power_of_a_household_appliance_is_never_suggested_for_a_wallbox(self):
        self.house_with_storage()
        self.hass.states.async_remove('sensor.ez_wallbox_ladeleistung')
        for entity, name in (('sensor.ez_geschirrspueler_leistung', 'EZ Geschirrspüler Leistung'),
                             ('sensor.waschmaschine_power', 'Waschmaschine Power')):
            self.hass.states.async_set(entity, 12, {'unit_of_measurement': 'W', 'device_class': 'power',
                                                    'friendly_name': name})
        shown = await self.house_wallbox_form({'battery_soc': 'sensor.dvhub_batterie_soc'})
        self.assertIsNone(shown['power'])

    async def test_vehicle_pages_say_weiter_until_the_control_of_the_wallbox(self):
        with patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
            flow = self.flow('vehicle')
            shown = [((form := await flow.async_step_user())['step_id'], form['last_step'])]
            for step, values in ((flow.async_step_user, {'name': 'Auto', 'capacity_kwh': 60}),
                                 (flow.async_step_measurements, {'soc_scale': 'percent'}),
                                 (flow.async_step_wallbox, {'wallbox_type': 'generic'})):
                form = await step(values)
                shown.append((form['step_id'], form['last_step']))
        self.assertEqual(shown, [('user', False), ('measurements', False), ('wallbox', False), ('control', True)])

    async def wallbox_form(self):
        flow = self.flow('vehicle')
        await flow.async_step_user({'name': 'Auto', 'capacity_kwh': 60})
        await flow.async_step_measurements({'soc_scale': 'percent'})
        await flow.async_step_wallbox({'wallbox_type': 'generic'})
        return flow

    async def test_a_wrong_or_missing_wallbox_entity_is_named_on_its_field(self):
        params, _ = generic_wallbox()
        with patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
            flow = await self.wallbox_form()
            for change, errors in (({'status': 'select.wallbox_mode'}, {'status': 'pick_select_sensor'}),
                                   ({'plugged': '', 'status': ''}, {'status': 'pick_select_sensor'}),
                                   # A field of the collapsed section cannot show an error of its own.
                                   ({'enable': 'sensor.not_a_switch'}, {'base': 'advanced_invalid'})):
                with self.subTest(change=change):
                    result = await flow.async_step_control(wallbox_input(params, **change, max_current_a=16, max_phases='3'))
                    self.assertEqual((result['type'], result['errors']), ('form', errors))
                    # The form keeps what was entered.
                    shown = form_fields(result)
                    self.assertEqual(suggested(shown['power'][0]), params['power'])
        self.assertEqual(self.entry.subentries, {})
        german = json.loads((ROOT / 'custom_components' / DOMAIN / 'translations/de.json').read_text(encoding='utf-8'))
        self.assertEqual(german['config_subentries']['vehicle']['error']['pick_select_sensor'],
                         'Bitte einen Sensor oder eine Auswahlliste wählen.')

    async def test_mappings_are_prefilled_in_a_collapsed_section_and_checked(self):
        params, _ = generic_wallbox()
        with patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
            flow = await self.wallbox_form()
            form = await flow.async_step_control()
            advanced = fields(form, 'advanced')
            self.assertTrue(advanced.options['collapsed'])
            self.assertEqual(set(form_fields(form)) & {'status_map'}, {'status_map'})
            result = await flow.async_step_control({**params, 'advanced': {'status_map': '{"charging": 1}'},
                                                    'max_current_a': 16, 'max_phases': '3', 'resource': 'ev1'})
            self.assertEqual(result['errors'], {'base': 'advanced_invalid'})

    async def test_eos_resources_come_from_a_list_never_from_free_text(self):
        self.add('vehicle', {'id': 'first', 'name': 'First', 'resource': 'ev1', 'wallbox_type': 'nrgkick', 'wallbox_parameters': {}})
        eos = {'devices': {'electric_vehicles': {'ev1': {}, 'garage_ev': {}, 'bad/id': {}}}}
        with patch(EOS_CONFIG, return_value=eos) as request:
            flow = self.flow('vehicle')
            await flow.async_step_user({'name': 'Second', 'capacity_kwh': 60})
            await flow.async_step_measurements({'soc_scale': 'percent'})
            form = await flow.async_step_wallbox({'wallbox_type': 'goe_http_v2'})
            # A new resource for this vehicle first, then those EOS has that no other vehicle uses.
            self.assertEqual(fields(form, 'resource').config['options'], ['ev2', 'garage_ev'])
            self.assertEqual(request.call_args.args[0], self.entry.data['eos_url'] + '/v1/config')
            for forged in ('ev1', 'battery1', 'typed-by-hand'):
                with self.subTest(resource=forged):
                    result = await flow.async_step_control({'url': 'http://charger.local',
                                                            'max_current_a': 16, 'max_phases': '3', 'resource': forged})
                    self.assertEqual(result['errors'], {'base': 'invalid_config'})
            result = await flow.async_step_control({'url': 'http://charger.local',
                                                    'max_current_a': 32, 'max_phases': '3', 'resource': 'garage_ev'})
        self.saved('vehicle', result)
        self.assertEqual([row['resource'] for row in json.loads(self.options()['vehicles'])], ['ev1', 'garage_ev'])

    async def vehicle_control(self, answer=None, **failure):
        """The control page of a second vehicle with a wallbox, with EOS as it answers (or fails)."""
        self.add('vehicle', {'id': 'home', 'name': 'Home', 'resource': 'ev1', 'wallbox_type': 'nrgkick', 'wallbox_parameters': {}})
        flow = self.flow('vehicle')
        await flow.async_step_user({'name': 'Zoe', 'capacity_kwh': 52})
        await flow.async_step_measurements({'soc_scale': 'percent'})
        with patch(EOS_CONFIG, return_value=answer, **failure):
            return flow, await flow.async_step_wallbox({'wallbox_type': 'generic'})

    async def test_an_eos_that_cannot_be_read_creates_no_resource_and_offers_a_new_try(self):
        params, _ = generic_wallbox()
        flow, result = await self.vehicle_control(side_effect=TimeoutError('timed out'))
        # No list without the vehicles EOS has: the way on is "try again", nothing is saved.
        self.assertEqual((result['type'], result['step_id'], list(result['menu_options'])),
                         ('menu', 'control_unreadable', ['control_retry', 'control_cancel']))
        # A form sent in from before is no way around it.
        with patch(EOS_CONFIG, side_effect=TimeoutError('timed out')):
            result = await flow.async_step_control({**params, 'max_current_a': 16, 'max_phases': '3', 'resource': 'ev2'})
            self.assertEqual((result['type'], result['step_id']), ('menu', 'control_unreadable'))
            result = await flow.async_step_control_retry()
            self.assertEqual((result['type'], result['step_id']), ('menu', 'control_unreadable'))
        self.assertEqual(len(self.entry.subentries), 1)
        # EOS answers: the vehicle it has is offered, taken over without a new resource.
        eos = {'devices': {'electric_vehicles': {'ev1': {}, 'e-auto': {}}}}
        with patch(EOS_CONFIG, return_value=eos):
            form = await flow.async_step_control_retry()
            self.assertEqual(form['step_id'], 'control')
            self.assertEqual(fields(form, 'resource').config['options'], ['ev2', 'e-auto'])
            result = await flow.async_step_control({**params, 'max_current_a': 16, 'max_phases': '3', 'resource': 'e-auto'})
        self.assertEqual(self.saved('vehicle', result).data['resource'], 'e-auto')

    async def test_the_new_try_can_be_given_up_without_changing_anything(self):
        flow, _ = await self.vehicle_control(side_effect=OSError('offline'))
        result = await flow.async_step_control_cancel()
        self.assertEqual((result['type'], result['reason']), ('abort', 'eos_unreadable'))
        self.assertEqual(len(self.entry.subentries), 1)
        german = json.loads((ROOT / 'custom_components' / DOMAIN / 'translations/de.json').read_text(encoding='utf-8'))
        vehicle = german['config_subentries']['vehicle']
        self.assertEqual(set(vehicle['step']['control_unreadable']['menu_options']), {'control_retry', 'control_cancel'})
        self.assertIn('eos_unreadable', vehicle['abort'])

    async def test_a_slow_eos_is_waited_for_as_long_as_it_is_configured(self):
        self.hass.config_entries.async_update_entry(self.entry, options={'eos_timeout_s': 40})
        eos = {'devices': {'electric_vehicles': {'ev1': {}, 'e-auto': {}}}}
        flow, form = await self.vehicle_control(eos)
        self.assertEqual(fields(form, 'resource').config['options'], ['ev2', 'e-auto'])
        with patch(EOS_CONFIG, return_value=eos) as request:
            await flow.async_step_control()
        self.assertEqual(request.call_args.kwargs['timeout'], 40.0)

    async def test_a_vehicle_is_saved_without_a_question_only_when_eos_has_nothing_to_take_over(self):
        """The first setup saves a found vehicle on one page: not when EOS has a vehicle it could belong to."""
        self.add('vehicle', {'id': 'home', 'name': 'Home', 'resource': 'ev1', 'wallbox_type': 'nrgkick', 'wallbox_parameters': {}})
        flow = self.flow('vehicle')
        for answer, expected in (({'devices': {'electric_vehicles': {'ev1': {}}}}, True),
                                 ({'devices': {'electric_vehicles': {'ev1': {}, 'e-auto': {}}}}, False),
                                 ({'devices': {}}, True)):
            with self.subTest(eos=answer), patch(EOS_CONFIG, return_value=answer):
                self.assertIs(await flow.creates_new_resource(), expected)
        with patch(EOS_CONFIG, side_effect=TimeoutError('timed out')):
            self.assertIs(await flow.creates_new_resource(), False)

    async def test_a_vehicle_without_own_wallbox_has_no_eos_resource(self):
        self.add('vehicle', {'id': 'home', 'name': 'Home', 'resource': 'ev1', 'wallbox_type': 'nrgkick', 'wallbox_parameters': {}})
        flow = self.flow('vehicle')
        await flow.async_step_user({'name': 'Zoe', 'capacity_kwh': 52})
        await flow.async_step_measurements({'soc_entity': 'sensor.soc_zoe', 'connected_entity': 'binary_sensor.zoe_plug',
                                            'soc_scale': 'percent'})
        result = await flow.async_step_wallbox({'wallbox_type': 'none'})
        self.saved('vehicle', result)
        zoe = json.loads(self.options()['vehicles'])[1]
        self.assertEqual((zoe['wallbox_type'], zoe['connected_entity']), ('none', 'binary_sensor.zoe_plug'))
        self.assertNotIn('resource', zoe)

    async def test_wallbox_plugins_that_talk_to_the_charger_need_no_entities_and_no_network(self):
        for plugin, parameters, absent in (('nrgkick_local', {'url': 'http://nrgkick.local'}, 'power'),
                                           ('goe_http_v2', {'url': 'http://charger.local'}, 'power'),
                                           ('switched_socket', {'switch': 'switch.socket', 'power': 'sensor.socket_power',
                                                                'current': 16, 'phases': '1', 'plugged': '', 'soc': ''}, None)):
            with self.subTest(plugin=plugin), patch('urllib.request.OpenerDirector.open') as opened, \
                    patch('socket.create_connection') as connect, patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
                flow = self.flow('vehicle')
                await flow.async_step_user({'name': plugin, 'capacity_kwh': 60})
                await flow.async_step_measurements({'soc_scale': 'percent'})
                form = await flow.async_step_wallbox({'wallbox_type': plugin})
                if absent:
                    self.assertNotIn(absent, form_fields(form))
                result = await flow.async_step_control({**parameters, 'max_current_a': 16,
                                                        'max_phases': '1', 'resource': 'ev1'})
                self.assertEqual(result['type'], 'create_entry', result.get('errors'))
                self.assertEqual(result['data']['wallbox_type'], plugin)
                opened.assert_not_called()
                connect.assert_not_called()

    async def test_a_second_vehicle_turns_a_single_wallbox_into_a_vehicle_list(self):
        single = self.add('vehicle', {'id': 'vehicle1', 'single': True, 'name': 'E-Auto', 'resource': 'ev1',
                                      'wallbox_type': 'nrgkick', 'wallbox_parameters': {}, 'capacity_wh': 77000})
        self.assertEqual(self.options()['vehicles'], '[]')
        self.assertEqual(self.options()['vehicle_resource'], 'ev1')
        with patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
            flow = self.flow('vehicle')
            await flow.async_step_user({'name': 'Second', 'capacity_kwh': 60})
            await flow.async_step_measurements({'soc_scale': 'percent'})
            await flow.async_step_wallbox({'wallbox_type': 'generic'})
            params, _ = generic_wallbox()
            result = await flow.async_step_control({**params, 'max_current_a': 16, 'max_phases': '3',
                                                    'resource': 'ev2'})
        self.saved('vehicle', result)
        self.assertNotIn('single', self.entry.subentries[single.subentry_id].data)
        self.assertEqual([(row['id'], row['wallbox_type']) for row in json.loads(self.options()['vehicles'])],
                         [('vehicle1', 'nrgkick'), ('second', 'generic')])

    async def test_a_renamed_vehicle_keeps_its_id_and_eos_resource(self):
        vehicle = self.add('vehicle', {'id': 'ev', 'name': 'E-Auto', 'resource': 'ev1', 'wallbox_type': 'nrgkick',
                                       'wallbox_parameters': {}, 'capacity_wh': 77000})
        flow = self.flow('vehicle', vehicle)
        await flow.async_step_reconfigure()
        with patch.object(flow, 'async_update_and_abort', wraps=flow.async_update_and_abort) as update:
            result = await flow.async_step_basics({'name': 'Familienauto', 'capacity_kwh': 77})
        self.assertEqual(result['reason'], 'reconfigure_successful')
        self.assertEqual(update.call_args.kwargs['title'], 'Familienauto')
        data = update.call_args.kwargs['data']
        self.assertEqual((data['id'], data['resource'], data['name']), ('ev', 'ev1', 'Familienauto'))

    async def test_without_any_own_wallbox_the_remaining_vehicles_wait_and_nothing_fails(self):
        # Home Assistant deletes a subentry without asking the integration.
        self.add('vehicle', {'id': 'guest', 'name': 'Guest', 'wallbox_type': 'none', 'wallbox_parameters': {}})
        options = self.options()
        self.assertEqual((options['vehicles'], options['wallbox_type']), ('[]', 'none'))
        validate_options(options)

    async def test_an_unknown_wallbox_plugin_is_aborted(self):
        flow = self.flow('vehicle')
        await flow.async_step_user({'name': 'Forged', 'capacity_kwh': 60})
        result = await flow.async_step_wallbox({'wallbox_type': 'forged'})
        self.assertEqual((result['type'], result['reason']), ('abort', 'invalid_plugin'))
        result = await self.flow('storage').async_step_user({'plugin': 'forged'})
        self.assertEqual((result['type'], result['reason']), ('abort', 'invalid_plugin'))


class RealFlowManager(SubentryCase):
    """Through Home Assistant's own subentry flow manager, schema validation included."""

    async def test_adding_and_reconfiguring_runs_through_home_assistant(self):
        manager = self.hass.config_entries.subentries
        with patch('homeassistant.config_entries._async_get_flow_handler', new=AsyncMock(return_value=ConfigFlow)), \
                patch('socket.create_connection') as connect:
            result = await manager.async_init((self.entry.entry_id, 'inverter'), context={'source': 'user'})
            result = await manager.async_configure(result['flow_id'], {'plugin': 'generic'})
            result = await manager.async_configure(result['flow_id'], {'name': 'Dach'})
            result = await manager.async_configure(result['flow_id'], {
                'grid_source': False, 'solar': 'sensor.pv', 'inverter_ac': 'sensor.ac'})
            self.assertEqual(result['type'], 'create_entry')
            subentry = next(iter(self.entry.subentries.values()))
            self.assertEqual((subentry.subentry_type, subentry.title, subentry.unique_id), ('inverter', 'Dach', 'inverter:dach'))
            result = await manager.async_init((self.entry.entry_id, 'inverter'),
                                              context={'source': 'reconfigure', 'subentry_id': subentry.subentry_id})
            self.assertEqual(result['type'], 'menu')
            result = await manager.async_configure(result['flow_id'], {'next_step_id': 'measurements'})
            result = await manager.async_configure(result['flow_id'], {'solar': 'sensor.pv2', 'inverter_ac': 'sensor.ac'})
            self.assertEqual(result['reason'], 'reconfigure_successful')
            connect.assert_not_called()
        self.assertEqual(json.loads(self.options()['devices'])[0]['parameters']['solar'], 'sensor.pv2')

    async def test_optional_wallbox_entities_may_stay_empty_in_the_real_form(self):
        params, _ = generic_wallbox()
        manager = self.hass.config_entries.subentries
        with patch('homeassistant.config_entries._async_get_flow_handler', new=AsyncMock(return_value=ConfigFlow)), \
                patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
            result = await manager.async_init((self.entry.entry_id, 'vehicle'), context={'source': 'user'})
            result = await manager.async_configure(result['flow_id'], {'name': 'Auto', 'capacity_kwh': 60})
            result = await manager.async_configure(result['flow_id'], {'soc_scale': 'percent'})
            result = await manager.async_configure(result['flow_id'], {'wallbox_type': 'generic'})
            self.assertEqual(result['step_id'], 'control')
            # Cleared by the browser ('') or not sent at all.
            result = await manager.async_configure(result['flow_id'], {
                'power': params['power'], 'plugged': params['plugged'], 'status': '', 'max_current_a': 16, 'max_phases': '3'})
        self.assertEqual(result['type'], 'create_entry', result.get('errors'))
        row = json.loads(self.options()['vehicles'])[0]['wallbox_parameters']
        self.assertEqual((row['status'], row['soc'], row['plugged']), ('', '', params['plugged']))
        # Nothing to control it with: the wallbox is measured and shown.
        self.assertEqual([row[key] for key in ('enable', 'current', 'phases')], ['', '', ''])


class FoundDevices(SubentryCase):
    """"Gefunden – welches soll dazu?" on the integration page: one found device fills the pages."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from helpers.found_devices import add_house
        with patch.object(self.hass.config_entries, 'async_setup', new=AsyncMock(return_value=True)):
            self.devices = await add_house(self.hass)

    def options_of(self, form):
        return {row['value']: row['label'] for row in fields(form, 'device').config['options']}

    async def test_a_found_storage_skips_the_plugin_page_and_fills_the_name(self):
        flow = self.flow('storage', topology=None)
        form = await flow.async_step_user()
        self.assertEqual((form['step_id'], self.options_of(form)), ('found', {
            f"storage:{self.devices['luna']}": 'Huawei LUNA2000', 'manual': 'Ein anderes von Hand eintragen'}))
        result = await flow.async_step_found({'device': f"storage:{self.devices['luna']}"})
        # A Huawei storage hangs at the inverter of the PV: no question.
        self.assertEqual(result['step_id'], 'basics')
        self.assertEqual((flow.data['plugin'], flow.data['topology'], form_fields(result)['name'][0].default()),
                         ('huawei_modbus', 'hybrid', 'Huawei LUNA2000'))

    def test_the_pages_of_a_device_name_the_device_and_the_list_fits_every_kind(self):
        texts = json.loads((ROOT / 'custom_components/eos_energiezentrale/translations/de.json').read_text(encoding='utf-8'))
        for kind, word, steps in (('storage', 'Speicher', ('basics', 'measurements', 'control_modes', 'mode_map')),
                                  ('vehicle', 'E-Auto', ('user', 'measurements', 'wallbox', 'control')),
                                  ('appliance', 'Haushaltsgerät', ('user', 'measurements', 'window', 'control'))):
            for step in steps:
                with self.subTest(kind=kind, step=step):
                    self.assertIn(word, texts['config_subentries'][kind]['step'][step]['title'])
        # No heading with a symbol that repeats the title ("Gefunden: Speicher" / "🔋 Speicher").
        for kind in ('storage', 'vehicle', 'appliance'):
            self.assertNotIn('**', texts['config_subentries'][kind]['step']['found']['description'])
        # "Anderen" fitted the storage only.
        self.assertEqual(texts['selector']['detected']['options']['manual'], 'Ein anderes von Hand eintragen')
        # The battery size of a car is not in its registration papers.
        self.assertNotIn('Fahrzeugschein', json.dumps(texts['config_subentries']['vehicle'], ensure_ascii=False))

    async def test_a_found_device_is_called_as_the_user_named_it(self):
        from homeassistant.helpers import device_registry as dr
        dr.async_get(self.hass).async_update_device(self.devices['luna'], name_by_user='Akku im Keller')
        flow = self.flow('storage', topology=None)
        form = await flow.async_step_user()
        self.assertEqual(self.options_of(form)[f"storage:{self.devices['luna']}"], 'Akku im Keller (Huawei LUNA2000)')
        result = await flow.async_step_found({'device': f"storage:{self.devices['luna']}"})
        self.assertEqual(form_fields(result)['name'][0].default(), 'Akku im Keller')

    async def test_by_hand_the_pages_start_empty(self):
        flow = self.flow('storage', topology=None)
        await flow.async_step_user()
        result = await flow.async_step_found({'device': 'manual'})
        self.assertEqual(result['step_id'], 'user')
        # The found storage is a Huawei: its maker is preselected.
        self.assertEqual(form_fields(result)['maker'][0].default(), 'huawei')

    async def test_a_found_car_brings_its_sensors_and_its_wallbox(self):
        flow = self.flow('vehicle')
        form = await flow.async_step_user()
        self.assertEqual(list(self.options_of(form)), [f"vehicle:{self.devices['id3']}", 'manual'])
        result = await flow.async_step_found({'device': f"vehicle:{self.devices['id3']}"})
        self.assertEqual(form_fields(result)['name'][0].default(), 'Volkswagen ID.3')
        result = await flow.async_step_user({'name': 'ID.3', 'capacity_kwh': 58})
        shown = {key: suggested(value[0]) or value[0].default() for key, value in form_fields(result).items()
                 if key != 'soc_scale'}
        self.assertEqual(shown, {'soc_entity': 'sensor.id3_battery_level', 'range_entity': 'sensor.id3_range',
                                 'connected_entity': 'binary_sensor.id3_plug'})
        result = await flow.async_step_measurements({**shown, 'soc_scale': 'percent'})
        # One car and one wallbox in Home Assistant: they belong together.
        self.assertEqual(form_fields(result)['wallbox_type'][0].default(), 'goe_http_v2')

    async def test_found_appliances_are_kind_and_switch_and_the_lamp_is_not_offered(self):
        self.entry.runtime_data = Mock(appliance_entries=Mock(), data={'appliances': []})
        flow = self.flow('appliance')
        form = await flow.async_step_user()
        self.assertEqual(sorted(self.options_of(form).values()), [
            'Ein anderes von Hand eintragen', 'Geschirrspüler (Bosch SMV6ZCX42E)', 'Steckdose Waschmaschine (Shelly Plug S)'])
        result = await flow.async_step_found({'device': f"appliance:{self.devices['plug']}"})
        self.assertEqual(form_fields(result)['kind'][0].default(), 'washer')
        self.assertEqual((flow.config['entity'], flow.config['power_entity']), ('switch.plug_relay', 'sensor.plug_power'))

    async def test_a_device_in_use_is_not_found_again(self):
        self.add('storage', {'id': 'luna', 'name': 'Luna', 'kind': 'battery', 'plugin': 'generic',
                             'parameters': {'soc': 'sensor.luna_soc'}})
        result = await self.flow('storage').async_step_user()
        self.assertEqual(result['step_id'], 'user')


class FoundCharger(SubentryCase):
    """A charger two integrations show, no car integration: read from Home Assistant's own registries."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from helpers.found_devices import add_charger
        with patch.object(self.hass.config_entries, 'async_setup', new=AsyncMock(return_value=True)):
            self.devices = await add_charger(self.hass)

    async def test_the_car_at_the_wallbox_is_offered_once_and_brings_the_wallbox_filled_in(self):
        flow = self.flow('vehicle')
        form = await flow.async_step_user()
        # One piece of hardware (the same address in both identifiers): the device that fills more fields.
        car = f"vehicle:{self.devices['evse_mqtt']}"
        self.assertEqual({row['value']: row['label'] for row in fields(form, 'device').config['options']}, {
            car: 'Beispiel Elektronik OpenEVSE V5 (E-Auto an der Wallbox)', 'manual': 'Ein anderes von Hand eintragen'})
        english = await self.flow('vehicle', language='en').async_step_user()
        self.assertEqual(fields(english, 'device').config['options'][0]['label'],
                         'Beispiel Elektronik OpenEVSE V5 (electric car at the wallbox)')
        result = await flow.async_step_found({'device': car})
        # The wallbox says nothing about the car: its name is the usual suggestion, not the wallbox's.
        self.assertEqual(form_fields(result)['name'][0].default(), 'E-Auto')
        result = await flow.async_step_user({'name': 'Auto', 'capacity_kwh': 58})
        shown = {key: suggested(value[0]) for key, value in form_fields(result).items() if key != 'soc_scale'}
        self.assertEqual((shown['soc_entity'], shown['range_entity']), (
            'sensor.ladepunkt_5301_fahrzeug_soc', 'sensor.ladepunkt_5301_fahrzeug_reichweite'))
        result = await flow.async_step_measurements({'soc_entity': shown['soc_entity'], 'range_entity': shown['range_entity'],
                                                     'soc_scale': 'percent'})
        self.assertEqual(form_fields(result)['wallbox_type'][0].default(), 'generic')
        with patch(EOS_CONFIG, return_value=EOS_WITHOUT_VEHICLES):
            form = await flow.async_step_wallbox({'wallbox_type': 'generic'})
        shown = {key: suggested(value[0]) for key, value in form_fields(form).items()}
        # The disabled sensor of the charging power has no state and is not used. What the wallbox is controlled
        # with is not taken over: it is shown only until control is set up.
        self.assertEqual({key: shown[key] for key in ('power', 'plugged', 'enable', 'current', 'phases')}, {
            'power': 'sensor.ladepunkt_5301_ladeleistung', 'plugged': 'binary_sensor.ladepunkt_5301_fahrzeug_verbunden',
            'enable': None, 'current': None, 'phases': None})
        # The car's state of charge is asked once, with the car, not again with the wallbox.
        self.assertIsNone(shown['soc'])
        result = await flow.async_step_control({key: shown[key] for key in ('power', 'plugged')}
                                               | {'max_current_a': 16, 'max_phases': '3'})
        self.assertEqual(result['type'], 'create_entry', result.get('errors'))

    async def test_no_storage_is_offered_for_the_state_of_charge_of_the_car(self):
        result = await self.flow('storage').async_step_user()
        self.assertEqual(result['step_id'], 'user')


class FoundHub(SubentryCase):
    """An energy manager and battery packs: found with a state of charge only, and still a storage EOS plans."""

    def manager(self):
        return self.device('mqtt', 'Zentrale', ('sensor', 'zentrale_batterie_soc', 'battery', '%', '55'),
                           ('sensor', 'zentrale_batterieleistung', 'power', 'W', '-800'),
                           ('sensor', 'zentrale_heizstab_soll_leistung', 'power', 'W', '0'),
                           ('sensor', 'zentrale_wallbox_ladeleistung', 'power', 'W', '0'),
                           ('sensor', 'zentrale_pv_gesamt', 'power', 'W', '2500'),
                           ('select', 'zentrale_wallbox_modus', None, None, 'pv'),
                           ('number', 'zentrale_entladegrenze_setzen', None, 'W', '3000'),
                           ('number', 'zentrale_e_auto_ziel_soc', None, '%', '80'),
                           maker='Beispiel', model='HEMS')

    def shown(self, form):
        return {key: suggested(marker) for key, (marker, _) in form_fields(form).items()}

    async def found_storage(self, language='de'):
        flow = self.flow('storage', topology=None, language=language)
        form = await flow.async_step_user()
        self.assertEqual(form['step_id'], 'found')
        return flow, form

    async def test_a_found_energy_manager_is_named_in_the_language_of_the_user(self):
        self.manager()
        key = f"storage:{self.device_ids['Zentrale']}"
        for language, label in (('de', 'Zentrale (Beispiel HEMS, Speicher über Home Assistant)'),
                                ('en', 'Zentrale (Beispiel HEMS, battery through Home Assistant)'),
                                ('es', 'Zentrale (Beispiel HEMS, batería a través de Home Assistant)')):
            with self.subTest(language=language):
                _, form = await self.found_storage(language)
                self.assertEqual({row['value']: row['label'] for row in fields(form, 'device').config['options']}[key], label)

    async def test_what_detection_left_empty_is_not_guessed_from_the_heater_or_the_wallbox(self):
        self.manager()
        flow, form = await self.found_storage()
        form = await flow.async_step_found({'device': f"storage:{self.device_ids['Zentrale']}"})
        # How a storage through Home Assistant is connected to the PV is not known.
        self.assertEqual((form['type'], form['step_id']), ('menu', 'topology'))
        form = await flow.async_step_topology_separate()
        self.assertEqual((form['step_id'], form_fields(form)['name'][0].default()), ('basics', 'Zentrale'))
        form = await flow.async_step_basics({'name': 'Zentrale', 'capacity_kwh': 10, 'charge_kw': 5, 'discharge_kw': 5})
        shown = self.shown(form)
        # The state of charge detection found; the signed power of the battery on the same device. Never the target
        # power of the heating rod, the power of the wallbox or of the PV as a power of the storage.
        self.assertEqual({key: shown[key] for key in ('soc', 'battery_power', 'charge_power', 'discharge_power')}, {
            'soc': 'sensor.zentrale_batterie_soc', 'battery_power': 'sensor.zentrale_batterieleistung',
            'charge_power': None, 'discharge_power': None})
        await flow.async_step_measurements({'soc': shown['soc'], 'battery_power': shown['battery_power'],
                                            'inverter_values': {'grid_source': False}})
        # To control the storage with, only what is named for it: not the mode of the wallbox, not the target of the car.
        form = await flow.async_step_control_modes()
        shown = self.shown(form)
        self.assertEqual([shown[key] for key in ('mode', 'charge_limit', 'discharge_limit')],
                         [None, None, 'number.zentrale_entladegrenze_setzen'])
        subentry = self.saved('storage', await flow.async_step_control_observe())
        self.assertEqual({key: value for key, value in subentry.data['parameters'].items()
                          if value and isinstance(value, str)}, {
            'soc': 'sensor.zentrale_batterie_soc', 'battery_power': 'sensor.zentrale_batterieleistung',
            'battery_power_sign': 'charging_positive', 'soc_scale': 'percent'})
        validate_options(self.options())

    async def test_battery_packs_are_one_storage_with_the_state_of_charge_alone(self):
        for index in (1, 2):
            self.device('bms_ble', f'Pack {index}', ('sensor', f'pack_{index}_batterie', 'battery', '%', '60'),
                        ('sensor', f'pack_{index}_spannung', 'voltage', 'V', '52'), maker='Jikong', model='JK_PB2A16S20P')
        flow, form = await self.found_storage()
        (key, label), _ = [(row['value'], row['label']) for row in fields(form, 'device').config['options']]
        self.assertEqual(label, '2 Akkupacks (nur Messwerte)')
        english = (await self.found_storage('en'))[1]
        self.assertEqual(fields(english, 'device').config['options'][0]['label'], '2 battery packs (measured only)')
        await flow.async_step_found({'device': key})
        form = await flow.async_step_topology_separate()
        self.assertEqual(form_fields(form)['name'][0].default(), '2 Akkupacks')
        form = await flow.async_step_basics({'name': 'Akkupacks', 'capacity_kwh': 28, 'charge_kw': 5, 'discharge_kw': 5})
        shown = self.shown(form)
        self.assertEqual((shown['soc'], shown['battery_power']), ('sensor.pack_1_batterie', None))
        # Without any power sensor: EOS plans with the state of charge and the capacity.
        await flow.async_step_measurements({'soc': shown['soc'], 'inverter_values': {'grid_source': False}})
        self.saved('storage', await flow.async_step_control_observe())
        validate_options(self.options())
