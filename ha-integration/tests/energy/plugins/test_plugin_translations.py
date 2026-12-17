"""Every bundled plugin's form: one field per parameter, translated labels, help texts and errors."""
import importlib.util
import json

import probatio as vol
import pytest
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS, INVERTER_DRIVERS, WALLBOX_DRIVERS
from custom_components.eos_energiezentrale.energy.sdk.failures import PluginParameterError
from custom_components.eos_energiezentrale.flow.device_pages import advanced as collapsed
from custom_components.eos_energiezentrale.flow.plugin_forms import (
    ADVANCED, ENTITY_ERRORS, FIELD_ERRORS, configured, entity_error, plugin_configuration_error, plugin_field_errors,
    plugin_fields, plugin_input,
)

from helpers.common import ROOT

INTEGRATION = ROOT / 'custom_components' / 'eos_energiezentrale'
REGISTRIES = {'battery': BATTERY_DRIVERS, 'inverter': INVERTER_DRIVERS, 'wallbox': WALLBOX_DRIVERS}
PLUGINS = [(kind, key, factory) for kind, registry in REGISTRIES.items() for key, factory in registry.items()]
# Steps that show the plugin fields of a kind, as Home Assistant looks up their texts.
STORAGE_STEPS = ('measurements', 'control_observe', 'control_modes', 'control_setpoint', 'control_remote', 'control_device')
STEPS = {'battery': (*(('config', 'step', f'storage_{step}') for step in STORAGE_STEPS),
                     *(('config_subentries', 'storage', 'step', step) for step in STORAGE_STEPS)),
         'inverter': (('config_subentries', 'inverter', 'step', 'measurements'),),
         'wallbox': (('config', 'step', 'vehicle_control'), ('config_subentries', 'vehicle', 'step', 'control'))}
ERRORS = (('config', 'error'), ('config_subentries', 'storage', 'error'), ('config_subentries', 'inverter', 'error'),
          ('config_subentries', 'vehicle', 'error'))


def texts(language):
    name = 'strings.json' if language == 'strings' else f'translations/{language}.json'
    return json.loads((INTEGRATION / name).read_text(encoding='utf-8'))


def at(resource, path):
    for part in path:
        resource = resource[part]
    return resource


def flat(fields):
    """Field name -> (marker, control, inside the advanced section)."""
    found = {}
    for marker, control in fields.items():
        if isinstance(control, section):
            assert str(marker) == ADVANCED and control.options['collapsed'] is True
            found.update({str(key): (key, value, True) for key, value in control.schema.schema.items()})
        else:
            found[str(marker)] = (marker, control, False)
    return found


@pytest.mark.parametrize('kind,plugin,factory', PLUGINS, ids=[f'{kind}-{key}' for kind, key, _ in PLUGINS])
def test_every_plugin_parameter_is_its_own_field_never_one_object(kind, plugin, factory):
    fields = plugin_fields(factory)
    assert not any(isinstance(control, selector.ObjectSelector) for control in fields.values())
    shown = flat(fields)
    assert set(shown) == {field.key for field in factory.configuration}
    for field in factory.configuration:
        marker, control, advanced = shown[field.key]
        # Mappings and rarely changed fields with a valid default are collapsed under "Erweitert".
        assert advanced is collapsed(field)
        assert not advanced or field.kind == 'json' or field.default not in (None, '') or not field.required
        assert isinstance(marker, vol.Required) is (field.required or field.kind == 'json')
        if field.kind == 'entity':
            assert isinstance(control, selector.EntitySelector)
            assert control.config['domain'] == list(field.domains)
        elif field.kind == 'choice':
            assert isinstance(control, selector.SelectSelector) and control.config['options'] == list(field.choices)
            options = texts('en')['selector'][control.config['translation_key']]['options']
            assert set(options) == set(field.choices)
        elif field.kind == 'boolean':
            assert isinstance(control, selector.BooleanSelector) and marker.default() is field.default
        elif field.kind == 'number':
            # HA's default step of 1 would reject fractional values in the browser.
            assert control.config['step'] == 'any'
            if field.default is not None:
                assert marker.default() == field.default
        elif field.kind == 'json':
            # Prefilled with the default, which the plugin accepts as it is.
            assert json.loads(marker.default()) == field.default
        else:
            assert isinstance(control, selector.TextSelector)


def test_power_sensors_offer_only_power_sensors_and_choices_are_translated_in_every_language():
    fields = flat(plugin_fields(BATTERY_DRIVERS['generic']))
    assert fields['charge_power'][1].config['device_class'] == ['power']
    assert 'device_class' not in fields['soc'][1].config
    assert flat(plugin_fields(BATTERY_DRIVERS['victron_ha']))['battery_voltage'][1].config['device_class'] == ['voltage']
    for language in ('de', 'en', 'es'):
        resource = texts(language)['selector']
        for _, _, factory in PLUGINS:
            for field in factory.configuration:
                if field.kind == 'choice':
                    key = f'plugin_{factory.info.kind}_{factory.info.identifier}_{field.key}'
                    assert all(resource[key]['options'][option].strip() for option in field.choices)


@pytest.mark.parametrize('language', ['de', 'en', 'es'])
def test_every_field_has_a_label_and_a_help_text_in_every_step_that_shows_it(language):
    resource = texts(language)
    for kind, steps in STEPS.items():
        for factory in REGISTRIES[kind].values():
            for field in factory.configuration:
                for path in steps:
                    step = at(resource, path)
                    if collapsed(field):
                        step = step['sections'][ADVANCED]
                        assert step['name'].strip()
                    assert step['data'][field.key].strip(), (path, field.key)
                    assert step['data_description'][field.key].strip(), (path, field.key)
    for path in ERRORS:
        errors = at(resource, path)
        assert all(errors[key].strip() for key in FIELD_ERRORS), path


def test_the_copies_of_the_field_texts_are_up_to_date():
    spec = importlib.util.spec_from_file_location('plugin_form_texts', ROOT / 'tools' / 'plugin_form_texts.py')
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    keys, errors = tool.plugin_keys()
    assert texts('strings') == texts('en')
    for language in ('strings', 'de', 'en', 'es'):
        resource = texts(language)
        # Run "python tools/plugin_form_texts.py" after changing a text in its source step.
        assert tool.synced(resource, keys, errors) == resource, language


def test_an_empty_optional_entity_is_accepted_and_stays_empty():
    factory = WALLBOX_DRIVERS['generic']
    fields = flat(plugin_fields(factory))
    assert fields['status'][1]('') == ''
    with pytest.raises(vol.Invalid):
        fields['power'][1]('')
    values = plugin_input(factory, {'power': 'sensor.ev_w', 'enable': 'switch.ev', 'current': 'number.ev_a',
                                    'phases': 'sensor.ev_phases', 'phase_switching': False, 'plugged': 'binary_sensor.ev',
                                    'advanced': {}})
    assert (values['status'], values['soc'], values['phase_feedback']) == ('', '', '')
    # A collapsed section the browser did not send keeps what was stored.
    assert 'phase_feedback' not in plugin_input(factory, {'power': 'sensor.ev_w'})
    checked = configured(factory, values)
    status_map = next(field.default for field in factory.configuration if field.key == 'status_map')
    assert checked['status'] == '' and checked['status_map'] == status_map


@pytest.mark.parametrize('kind,plugin,factory', PLUGINS, ids=[f'{kind}-{key}' for kind, key, _ in PLUGINS])
def test_a_wrong_entity_is_named_on_its_field_in_plain_words(kind, plugin, factory):
    for field in factory.configuration:
        if field.kind != 'entity':
            continue
        error = entity_error(field)
        assert error in ENTITY_ERRORS, (plugin, field.key, error)
        wrong = 'weather.wrong_kind'
        # Home Assistant shows no field errors inside a section: the form error points there.
        expected = {'base': 'advanced_invalid'} if collapsed(field) else {field.key: error}
        assert plugin_field_errors(factory, {field.key: wrong}, PluginParameterError('x', field.key)) == expected


def test_the_wallbox_status_asks_for_a_sensor_or_a_select_entity():
    factory = WALLBOX_DRIVERS['generic']
    field = next(field for field in factory.configuration if field.key == 'status')
    assert entity_error(field) == 'pick_select_sensor'
    # Status and plug both left empty: the plugin needs one of them.
    values = plugin_input(factory, {'power': 'sensor.ev_w', 'enable': 'switch.ev', 'current': 'number.ev_a',
                                    'phases': 'sensor.ev_phases', 'phase_switching': False})
    with pytest.raises(PluginParameterError) as error:
        configured(factory, values)
    assert plugin_field_errors(factory, values, error.value) == {'status': 'pick_select_sensor'}
    assert texts('de')['config_subentries']['vehicle']['error']['pick_select_sensor'] == \
        'Bitte einen Sensor oder eine Auswahlliste wählen.'


def test_other_wrong_values_name_their_field_and_mappings_point_to_the_advanced_section():
    factory = BATTERY_DRIVERS['generic']
    assert plugin_field_errors(factory, {'mode': 'sensor.x'}, PluginParameterError('x', 'mode')) == {'mode': 'pick_select'}
    assert plugin_field_errors(factory, {'soc_scale': 'kWh'}, PluginParameterError('x', 'soc_scale')) == \
        {'base': 'advanced_invalid'}
    assert plugin_field_errors(factory, {'mode_map': '{"auto": 1}'}, PluginParameterError('x', 'mode_map')) == \
        {'base': 'advanced_invalid'}
    ocpp = WALLBOX_DRIVERS['ocpp']
    assert plugin_field_errors(ocpp, {'max_current': 'abc'}, PluginParameterError('x', 'max_current')) == \
        {'max_current': 'enter_number'}
    # A value of the right type that the plugin still rejects.
    assert plugin_field_errors(ocpp, {'max_current': 70000}, PluginParameterError('x', 'max_current')) == \
        {'max_current': 'value_rejected'}
    # A field of another page of the device.
    shown = [field for field in factory.configuration if field.key == 'mode']
    assert plugin_field_errors(factory, {}, PluginParameterError('x', 'soc'), shown) == {'base': 'other_page_invalid'}
    assert plugin_field_errors(factory, {}, ValueError('private')) == {'base': 'invalid_config'}


def test_victron_fractional_efficiencies_save_while_hardware_constraints_stay_enforced():
    factory=BATTERY_DRIVERS['victron_modbus']
    values=configured(factory,{'host':'gx.test','charge_efficiency':.95,'discharge_efficiency':.955})
    assert values['charge_efficiency']==.95 and values['discharge_efficiency']==.955
    for change in ({'charge_efficiency':1.01},{'discharge_efficiency':0},{'port':502.5}):
        with pytest.raises(ValueError): configured(factory,values | change)


def test_victron_parameter_errors_have_safe_messages_for_every_field_in_every_language():
    factory=BATTERY_DRIVERS['victron_modbus']
    for language in ('de','en','es'):
        text=texts(language)
        for key in [field.key for field in factory.configuration]+[None]:
            result=plugin_configuration_error('victron_modbus',PluginParameterError('private-host/test-secret',key))
            assert result['base']!='invalid_config'
            for area in ('config','options'):
                assert text[area]['error'][result['base']].strip()
            assert 'private-host' not in json.dumps(result) and 'test-secret' not in json.dumps(result)
            if key is not None:
                shown = plugin_field_errors(factory, {}, PluginParameterError('private-host/test-secret', key))
                assert 'private-host' not in json.dumps(shown)
                for path in ERRORS:
                    assert all(at(text, path)[value].strip() for value in shown.values())
    assert plugin_configuration_error('generic',ValueError('private'))=={'base':'invalid_config'}


@pytest.mark.parametrize('language', ['de', 'en', 'es'])
def test_every_bundled_plugin_has_a_plain_name_in_every_language(language):
    resource = texts(language)['selector']
    for kind, registry in REGISTRIES.items():
        names = resource[f'plugin_choice_{kind}']['options']
        assert set(names) == set(registry), kind
        assert all(name.strip() and '_' not in name for name in names.values())
