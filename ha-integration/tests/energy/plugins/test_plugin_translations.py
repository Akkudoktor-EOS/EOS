"""Every bundled plugin's native form can be translated without changing values."""
import json
from pathlib import Path
import pytest

from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS, INVERTER_DRIVERS, WALLBOX_DRIVERS
from custom_components.eos_energiezentrale.flow.plugin_forms import (
    plugin_object, configured, plugin_configuration_error,
)
from custom_components.eos_energiezentrale.energy.sdk.failures import PluginParameterError

from helpers.common import ROOT


def test_all_bundled_plugin_fields_and_choices_have_german_english_and_spanish_translations():
    root=ROOT/'custom_components'/'eos_energiezentrale'
    english=json.loads((root/'translations/en.json').read_text(encoding='utf-8'))
    german=json.loads((root/'translations/de.json').read_text(encoding='utf-8'))
    spanish=json.loads((root/'translations/es.json').read_text(encoding='utf-8'))
    assert json.loads((root/'strings.json').read_text(encoding='utf-8'))==english
    for registry in (BATTERY_DRIVERS,INVERTER_DRIVERS,WALLBOX_DRIVERS):
        for factory in registry.values():
            if not factory.configuration: continue
            control,_=plugin_object(factory)
            config=control.serialize()['selector']['object']
            for resource in (english,german,spanish):
                translated=resource['selector'][config['translation_key']]['fields']
                assert set(translated)==set(config['fields'])
                assert all(field['name'].strip() for field in translated.values())
                for field in factory.configuration:
                    descriptor=config['fields'][field.key]
                    # Keep the descriptor's English label if client translations are unavailable.
                    assert descriptor['label']==field.label
                    if field.kind=='choice':
                        choice=descriptor['selector']['select']
                        options=resource['selector'][choice['translation_key']]['options']
                        assert set(options)==set(field.choices)
                        assert choice['options']==list(field.choices)
                        assert all(label.strip() for label in options.values())


def test_native_plugin_numbers_allow_decimals_without_rounding_defaults():
    for registry in (BATTERY_DRIVERS,INVERTER_DRIVERS,WALLBOX_DRIVERS):
        for factory in registry.values():
            control,defaults=plugin_object(factory)
            fields=control.serialize()['selector']['object']['fields']
            for field in factory.configuration:
                if field.kind=='number':
                    assert fields[field.key]['selector']['number']['step']=='any'
                    if field.default is not None:
                        assert defaults[field.key]==field.default


def test_victron_fractional_efficiencies_save_while_hardware_constraints_stay_enforced():
    factory=BATTERY_DRIVERS['victron_modbus']
    values=configured(factory,{'host':'gx.test','charge_efficiency':.95,'discharge_efficiency':.955})
    assert values['charge_efficiency']==.95 and values['discharge_efficiency']==.955
    for change in ({'charge_efficiency':1.01},{'discharge_efficiency':0},{'port':502.5}):
        with pytest.raises(ValueError): configured(factory,values | change)


def test_victron_parameter_errors_have_safe_messages_for_every_field_in_every_language():
    factory=BATTERY_DRIVERS['victron_modbus']
    root=ROOT/'custom_components'/'eos_energiezentrale'
    for language in ('de','en','es'):
        text=json.loads((root/f'translations/{language}.json').read_text(encoding='utf-8'))
        for key in [field.key for field in factory.configuration]+[None]:
            result=plugin_configuration_error('victron_modbus',PluginParameterError('private-host/test-secret',key))
            assert result['base']!='invalid_config'
            for area in ('config','options'):
                assert text[area]['error'][result['base']].strip()
            assert 'private-host' not in json.dumps(result) and 'test-secret' not in json.dumps(result)
    assert plugin_configuration_error('generic',ValueError('private'))=={'base':'invalid_config'}
