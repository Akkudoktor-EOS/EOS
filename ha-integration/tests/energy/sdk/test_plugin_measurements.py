"""Additional plugin measurements pass the SDK boundary only declared, typed, bounded and fresh."""
from datetime import datetime, timedelta, timezone

import pytest

from custom_components.eos_energiezentrale.energy.control.plugin_registry import PluginFactory
from custom_components.eos_energiezentrale.energy.sdk import (
    Measurement, PluginContractError, PluginInfo, PluginParameterError, WallboxDriver, WallboxFeatures,
    WallboxReading, entities,
)

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


class Wallbox(WallboxDriver):
    info = PluginInfo('measurement_box', 'Measurement box', 'wallbox')
    configuration = ()
    measurement_keys = ('car', 'grid')
    extra = {}

    def __init__(self, ha, params):
        self.ids = {'power': '', 'status': '', 'enable': '', 'current': '', 'phases': ''}
        self.features = WallboxFeatures()

    def _read(self, states, now):
        return WallboxReading(watts=0., status='connected', enabled=False, phases=3, amps=6., step=1., maximum=16.,
                              sample=now, measurements=self.extra, max_phases=3, nominal_voltage=230.)

    def _pause(self, state): pass
    def _phase(self, phases, state): pass
    def _charge(self, amps, state): pass
    def _hold(self, amps, state): pass


def read(measurements):
    plugin = PluginFactory(type('Variant', (Wallbox,), {'extra': measurements}))(None, {})
    return plugin.read({}, NOW).measurements


@pytest.mark.parametrize('measurements', [
    {'solar': Measurement(1000., NOW)},           # not declared by this plugin
    {'grid': 1000.},                              # a bare number instead of a Measurement
    {'grid': (1000., NOW)}, ['grid'], None])
def test_undeclared_or_untyped_measurements_are_a_contract_violation(measurements):
    with pytest.raises(PluginContractError):
        read(measurements)


@pytest.mark.parametrize('sample', [None, NOW - timedelta(minutes=5), NOW + timedelta(seconds=5),
                                    datetime(2026, 12, 6, 12)])
def test_a_stale_future_or_naive_sample_is_no_measured_value(sample):
    assert read({'grid': Measurement(1500., sample)})['grid'] == Measurement(None, None)


@pytest.mark.parametrize('value', [float('nan'), float('inf'), 10_000_000., True, 'many'])
def test_an_invalid_or_implausible_value_is_no_measured_value(value):
    assert read({'grid': Measurement(value, NOW)})['grid'].value is None


def test_a_valid_fresh_measurement_passes_unchanged():
    assert read({'grid': Measurement(-2500., NOW)})['grid'] == Measurement(-2500., NOW)


@pytest.mark.parametrize('supplied', [{'unknown': 'sensor.x'}, ['sensor.x'], None])
def test_unknown_entity_parameters_are_rejected(supplied):
    with pytest.raises(PluginParameterError):
        entities({'power': 'sensor.power'}, supplied)


@pytest.mark.parametrize('value', ['switch.power', 'sensor.Power', 'sensor', 42])
def test_an_entity_of_the_wrong_domain_or_form_names_its_parameter(value):
    with pytest.raises(PluginParameterError) as failure:
        entities({'power': 'sensor.power'}, {'power': value})
    assert failure.value.parameter == 'power'
