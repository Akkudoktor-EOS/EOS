"""The plugin boundary rejects every incompatible or misbehaving implementation.

These checks protect the control from plugins that would bypass entity scoping, confirmation
or command validation. A plugin whose entity mapping did not match the wallbox contract once
made a whole wallbox type impossible to configure; every rejection is therefore tested here.
"""
from datetime import datetime, timezone
import sys
from types import MappingProxyType

import pytest

from custom_components.eos_energiezentrale.energy.sdk.contracts import (
    BatteryDriver, BatteryFeatures, PluginContractError, PluginField, PluginInfo, WallboxDriver,
    WallboxFeatures, WallboxReading,
)
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.sdk.failures import PluginParameterError
from custom_components.eos_energiezentrale.energy.sdk.parameters import parameters
from custom_components.eos_energiezentrale.energy.control.plugin_registry import (
    PluginFactory, load_plugins, validate_class,
)
from custom_components.eos_energiezentrale.energy.sdk.sanitiser import battery_command, wallbox_reading
from helpers.common import temporary_project_directory

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
WALLBOX_IDS = {'power': 'sensor.power', 'status': '', 'enable': 'switch.enable', 'current': '', 'phases': ''}


def reading(**changes):
    values = dict(watts=0., status='connected', enabled=False, phases=3, amps=6., step=1., maximum=16.,
                  sample=NOW, max_phases=3, nominal_voltage=230.)
    return WallboxReading(**{**values, **changes})


class Box(WallboxDriver):
    """A minimal valid wallbox plugin; every test changes exactly one aspect."""
    info = PluginInfo('contract_box', 'Contract box', 'wallbox')
    configuration = (PluginField('power', 'Power', domains=('sensor',)),)
    result = None

    def __init__(self, ha, params):
        self.ids = dict(WALLBOX_IDS, power=params['power'])
        self.features = WallboxFeatures()

    def _read(self, states, now):
        return reading()

    def _pause(self, state):
        return self.result

    def _phase(self, phases, state):
        return self.result

    def _charge(self, amps, state):
        return self.result

    def _hold(self, amps, state):
        return self.result


class Battery(BatteryDriver):
    info = PluginInfo('contract_battery', 'Contract battery', 'battery')
    configuration = ()
    result = None

    def __init__(self, ha, params):
        self.ids = {key: '' for key in ('soc', 'charge_power', 'discharge_power', 'mode')}
        self.features = BatteryFeatures()

    def _read(self, states, now):
        return None

    def _apply(self, command, states):
        return self.result

    def _release(self, states):
        return self.result


def variant(base, **attributes):
    return type(base.__name__ + 'Variant', (base,), attributes)


def box(**attributes):
    return PluginFactory(variant(Box, **attributes))(None, {'power': 'sensor.power'})


def test_the_minimal_plugins_are_valid_and_their_entity_mapping_is_read_only():
    driver = box()
    assert isinstance(driver.ids, MappingProxyType)
    assert validate_class(Battery) is Battery


@pytest.mark.parametrize('plugin', [
    'not a class',
    WallboxDriver,  # abstract
], ids=['object', 'abstract'])
def test_only_concrete_plugin_classes_are_accepted(plugin):
    with pytest.raises(PluginContractError, match='concrete class'):
        validate_class(plugin)


def test_a_plugin_must_implement_the_interface_of_its_kind():
    # Wallbox metadata on a battery implementation.
    with pytest.raises(PluginContractError, match='correct ABC'):
        validate_class(variant(Battery, info=PluginInfo('mixed', 'Mixed', 'wallbox')))


@pytest.mark.parametrize('configuration', [
    [PluginField('power', 'Power', domains=('sensor',))],  # list instead of tuple
    ({'key': 'power'},),
], ids=['list', 'untyped'])
def test_the_configuration_schema_must_be_a_typed_tuple(configuration):
    with pytest.raises(PluginContractError, match='typed configuration schema'):
        validate_class(variant(Box, configuration=configuration))


@pytest.mark.parametrize('field', [
    PluginField('Power', 'Power', domains=('sensor',)),            # key is no identifier
    PluginField('power', ' ', domains=('sensor',)),                # empty label
    PluginField('power', 'Power', kind='script', domains=('sensor',)),
    PluginField('power', 'Power', domains=()),                     # entity without domains
    PluginField('power', 'Power', domains=('script',)),            # domain outside the allow-list
    PluginField('power', 'Power', kind='choice', choices=()),
    PluginField('power', 'Power', kind='choice', choices=(1, 3)),  # non-text choices
], ids=['key', 'label', 'kind', 'no_domain', 'domain', 'no_choice', 'choice_type'])
def test_every_invalid_configuration_field_is_rejected(field):
    with pytest.raises(PluginContractError, match='configuration field'):
        validate_class(variant(Box, configuration=(field,)))


def test_configuration_keys_must_be_unique():
    field = PluginField('power', 'Power', domains=('sensor',))
    with pytest.raises(PluginContractError, match='configuration field'):
        validate_class(variant(Box, configuration=(field, field)))


@pytest.mark.parametrize('ids,message', [
    # The switched socket once used its own keys; the contract keys are required.
    ({'switch': 'switch.enable', 'power': 'sensor.power'}, 'Missing entity mapping'),
    ({**WALLBOX_IDS, 'enable': 'not an entity'}, 'Invalid entity mapping'),
    ({**WALLBOX_IDS, 'enable': None}, 'Invalid entity mapping'),
    (['power'], 'Missing entity mapping'),
], ids=['own_keys', 'malformed', 'none', 'not_a_mapping'])
def test_the_entity_mapping_must_cover_the_contract(ids, message):
    class Mapped(Box):
        def __init__(self, ha, params):
            super().__init__(ha, params)
            self.ids = ids
    with pytest.raises(PluginContractError, match=message):
        PluginFactory(Mapped)(None, {'power': 'sensor.power'})


@pytest.mark.parametrize('device_key', ['', 'x' * 513, 'device\nkey', 5])
def test_a_direct_device_identity_must_be_bounded_printable_text(device_key):
    with pytest.raises(PluginContractError, match='direct device identity'):
        box(device_key=device_key)


@pytest.mark.parametrize('features', [None, BatteryFeatures(), WallboxFeatures(phase_switching=1)],
                         ids=['missing', 'other_kind', 'truthy_int'])
def test_features_must_be_of_the_plugins_kind_with_strict_booleans(features):
    class Featured(Box):
        def __init__(self, ha, params):
            super().__init__(ha, params)
            self.features = features
    with pytest.raises(PluginContractError, match='features'):
        PluginFactory(Featured)(None, {'power': 'sensor.power'})


@pytest.mark.parametrize('operation', [
    lambda driver: driver.pause(reading()),
    lambda driver: driver.charge(6, reading()),
    lambda driver: driver.hold(6, reading()),
], ids=['pause', 'charge', 'hold'])
def test_wallbox_commands_must_not_return_values(operation):
    with pytest.raises(PluginContractError, match='must return None'):
        operation(box(result=True))


def test_phase_switching_needs_a_valid_count_and_a_boolean_answer():
    driver = box(result=True)
    for phases in (2, True, 3.0):
        with pytest.raises(PluginContractError, match='Invalid phase count'):
            driver.phase(phases, reading())
    assert driver.phase(1, reading()) is True
    with pytest.raises(PluginContractError, match='must return bool'):
        box(result=1).phase(1, reading())


@pytest.mark.parametrize('operation', [
    lambda driver: driver.apply(BatteryCommand('limits', 1000, 1000), {}),
    lambda driver: driver.release({}),
], ids=['apply', 'release'])
def test_battery_commands_must_not_return_values(operation):
    driver = PluginFactory(variant(Battery, result='done'))(None, {})
    with pytest.raises(PluginContractError, match='must return None'):
        operation(driver)


def test_a_wallbox_reading_must_be_typed_and_unknown_states_are_neutral():
    with pytest.raises(PluginContractError, match='must return WallboxReading'):
        wallbox_reading({'watts': 0})
    with pytest.raises(PluginContractError, match='enabled must be boolean'):
        wallbox_reading(reading(enabled=1))
    # An unknown or non-text status never counts as a connected vehicle.
    assert wallbox_reading(reading(status='plugged_in')).status == 'unknown'
    assert wallbox_reading(reading(status=None)).status == 'unknown'


@pytest.mark.parametrize('command,message', [
    (BatteryCommand('discharge_everything'), 'Invalid battery command'),
    ({'mode': 'limits'}, 'Invalid battery command'),
    (BatteryCommand('limits', charge_w=-1), 'Invalid battery power'),
    (BatteryCommand('limits', discharge_w=float('nan')), 'Invalid battery power'),
], ids=['mode', 'untyped', 'negative', 'nan'])
def test_invalid_battery_commands_never_reach_a_plugin(command, message):
    with pytest.raises(PluginContractError, match=message):
        battery_command(command)


@pytest.mark.parametrize('value', ['{not json', '[1, 2]', 7], ids=['syntax', 'list', 'number'])
def test_json_parameters_must_be_objects(value):
    with pytest.raises(PluginParameterError) as error:
        parameters((PluginField('map', 'Map', kind='json'),), {'map': value})
    assert error.value.parameter == 'map'


@pytest.mark.parametrize('value', ['', 'x' * 201, 5], ids=['empty', 'long', 'number'])
def test_text_parameters_are_bounded_text(value):
    with pytest.raises(PluginParameterError) as error:
        parameters((PluginField('name', 'Name', kind='text'),), {'name': value})
    assert error.value.parameter == 'name'


def test_one_broken_plugin_module_does_not_hide_the_valid_ones():
    with temporary_project_directory() as root:
        package = root / 'contract_plugins'
        package.mkdir()
        (package / '__init__.py').write_text('', encoding='utf-8')
        (package / 'a_missing.py').write_text('X = 1\n', encoding='utf-8')
        (package / 'b_valid.py').write_text(
            'from test_plugin_contract import Box\nPLUGINS = (Box,)\n', encoding='utf-8')
        (package / '_private.py').write_text('raise RuntimeError("never imported")\n', encoding='utf-8')
        sys.path.insert(0, str(root))
        try:
            _, wallboxes, errors = load_plugins('contract_plugins')
        finally:
            sys.path.remove(str(root))
            for name in [name for name in sys.modules if name.startswith('contract_plugins')]:
                del sys.modules[name]
    assert list(wallboxes) == ['contract_box']
    assert dict(errors) == {'a_missing': 'PluginContractError'}
