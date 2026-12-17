"""A charger on a switched socket: only on or off at its own fixed current."""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.eos_energiezentrale.energy.sdk.contracts import WallboxReading
from custom_components.eos_energiezentrale.energy.control.drivers import WALLBOX_DRIVERS
from custom_components.eos_energiezentrale.energy.sdk.failures import PluginParameterError
from custom_components.eos_energiezentrale.energy.plugins.switched_socket import SwitchedSocket
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from helpers.common import NOW
import helpers.controller as requirements

PARAMS = {'switch': 'switch.socket', 'power': 'sensor.socket_power', 'current': 16, 'phases': '1'}


def states(switch='off', watts=0, plugged=None, soc=None, when=NOW):
    result = {'switch.socket': {'state': switch}, 'sensor.socket_power': requirements.state(watts, when=when)}
    if plugged is not None:
        result['binary_sensor.plug'] = {'state': plugged}
    if soc is not None:
        result['sensor.car_soc'] = requirements.state(soc, '%', when)
    return result


def socket(**params):
    # Through the registry factory, so the wallbox contract (entity mapping, features) is checked.
    ha = Mock()
    return WALLBOX_DRIVERS['switched_socket'](ha, {**PARAMS, **params}), ha


def test_the_plugin_is_offered_and_checks_its_fixed_current():
    assert WALLBOX_DRIVERS['switched_socket'].info.identifier == 'switched_socket'
    with pytest.raises(PluginParameterError):
        socket(current=40)
    with pytest.raises(PluginParameterError):
        socket(phases='2')


def test_the_reading_has_the_fixed_current_as_only_step_and_the_power_tells_charging():
    driver, _ = socket()
    off = driver.read(states(), NOW)
    assert (off.status, off.enabled, off.phases, off.amps, off.step, off.maximum) == ('connected', False, 1, 16, 16, 16)
    assert off.max_power_w == 16 * 230
    assert driver.read(states('on', 3600), NOW).status == 'charging'
    # Released without power: connected, the control's idle detection decides further.
    assert driver.read(states('on', 0), NOW).status == 'connected'
    assert driver.read({'sensor.socket_power': requirements.state(0)}, NOW).status == 'unknown'
    assert driver.features.fixed_current and not driver.features.phase_switching


def test_an_optional_plug_sensor_and_vehicle_soc_are_used():
    driver, _ = socket(plugged='binary_sensor.plug', soc='sensor.car_soc')
    assert driver.read(states(plugged='off', soc=55), NOW).status == 'disconnected'
    assert driver.read(states(plugged='off', soc=55), NOW).measurements['car_soc'].value is None
    connected = driver.read(states(plugged='on', soc=55), NOW)
    assert connected.status == 'connected' and connected.measurements['car_soc'].value == 55


def test_charge_and_pause_only_switch_the_socket_with_confirmation():
    driver, ha = socket()
    ha.state.return_value = {'state': 'on'}
    off = driver.read(states(), NOW)
    driver.charge(16, off)
    ha.set.assert_called_once_with('switch.socket', True)
    ha.set.reset_mock()
    # Already on: the charger keeps its current, nothing is sent.
    driver.charge(16, driver.read(states('on', 3600), NOW))
    ha.set.assert_not_called()
    ha.state.return_value = {'state': 'off'}
    ha.state.side_effect = [{'state': 'on'}, {'state': 'off'}]
    driver.pause(driver.read(states('on', 3600), NOW))
    ha.set.assert_called_once_with('switch.socket', False)


@pytest.fixture
def case():
    case = requirements.ControllerCase()
    case.setUp()
    case.box.features = SimpleNamespace(phase_switching=False, optional_connection=False, fixed_current=True)
    case.config.daily = daily_settings({'pv': True, 'phase_auto': True}, 20)
    try:
        yield case
    finally:
        case.doCleanups()


def reading(enabled=False, watts=0, status='connected'):
    return WallboxReading(watts, status, enabled, 1, 16, 16, 16, NOW, max_phases=1, nominal_voltage=230)


def regulate(case, box, *, solar, grid, planned=0, pv=True, seconds=(0, 100)):
    for second in seconds:
        now = NOW + timedelta(seconds=second)
        case.app.regulate_car(replace(box, sample=now), {'grid': grid, 'solar': solar, 'battery_discharge': 0, 'battery_charge': 0},
                              planned, pv, now, second, case.states(when=now))


def test_surplus_charging_switches_on_only_when_the_whole_power_is_available(case):
    regulate(case, reading(), solar=3000, grid=-2500)
    case.box.charge.assert_not_called()
    regulate(case, reading(), solar=6000, grid=-4500, seconds=(200, 300))
    amps, _ = case.box.charge.call_args.args
    assert amps == 16 and case.app.commanded_car_w == 16 * 230


def test_a_planned_grid_charge_needs_half_of_the_power_and_the_configured_maximum(case):
    regulate(case, reading(), solar=0, grid=500, planned=1000, pv=False)
    case.box.charge.assert_not_called()
    regulate(case, reading(), solar=0, grid=500, planned=2000, pv=False, seconds=(200,))
    assert case.box.charge.call_args.args[0] == 16
    case.box.charge.reset_mock()
    # A maximum current below the charger's fixed current: it would be exceeded, so it stays off.
    case.config.options['max_current_a'] = case.app.input_options['max_current_a'] = 10
    regulate(case, reading(), solar=0, grid=500, planned=6000, pv=False, seconds=(400,))
    case.box.charge.assert_not_called()
