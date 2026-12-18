"""A generic storage or wallbox without control entities is measured and planned, never controlled."""
from datetime import timedelta
import json
from unittest.mock import Mock

import pytest

from custom_components.eos_energiezentrale.const import DEFAULTS
from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS, WALLBOX_DRIVERS
from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
from custom_components.eos_energiezentrale.energy.control.plugin_registry import describe
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand, UnsupportedFeature
from custom_components.eos_energiezentrale.energy.sdk.failures import PluginParameterError
from custom_components.eos_energiezentrale.flow.validation import validate_options
from helpers.common import NOW, instruction, temporary_project_directory
from helpers.plugins import EntityHA, row

MODES = ['Normal', 'Manuell', 'Entladesperre', 'Zwangsladen']
CONTROL = {'mode': 'select.mode', 'charge_limit': 'number.charge', 'discharge_limit': 'number.discharge'}


def storage_rows(power=1500):
    return {'sensor.soc': row(60, '%'), 'sensor.battery_power': row(power, 'W'),
            'select.mode': row('Normal', options=MODES),
            'number.charge': row(0, 'W', min=0, max=5000, step=10),
            'number.discharge': row(0, 'W', min=0, max=5000, step=10)}


def measured_storage(**parameters):
    ha = EntityHA(storage_rows())
    return BATTERY_DRIVERS['generic'](ha, {'soc': 'sensor.soc', 'battery_power': 'sensor.battery_power', **parameters}), ha


def test_a_storage_with_state_of_charge_and_one_signed_power_is_read_and_never_written():
    battery, ha = measured_storage()
    reading = battery.read(ha.rows, NOW)
    assert (reading.soc, reading.charge, reading.discharge) == (60, 1500, 0)
    # Nothing to control with: no limits, no forced charging, nothing to hand back.
    assert describe(battery)['features'] == {'charge_limit': False, 'discharge_limit': False, 'grid_charge': False,
                                             'grid_discharge': False}
    assert battery.power_limits(ha.rows) is None
    with pytest.raises(UnsupportedFeature):
        battery.apply(BatteryCommand('limits', 1000, 1000), ha.rows)
    battery.release(ha.rows)
    assert ha.commands == []
    assert battery._source_problems == {}


@pytest.mark.parametrize('sign,power,expected', [('charging_positive', -800, (0, 800)),
                                                ('discharging_positive', -800, (800, 0)),
                                                ('discharging_positive', 300, (0, 300))])
def test_the_sign_of_the_power_sensor_says_which_direction_is_charging(sign, power, expected):
    ha = EntityHA(storage_rows(power))
    battery = BATTERY_DRIVERS['generic'](ha, {'soc': 'sensor.soc', 'battery_power': 'sensor.battery_power',
                                              'battery_power_sign': sign})
    reading = battery.read(ha.rows, NOW)
    assert (reading.charge, reading.discharge) == expected


def test_a_storage_with_only_a_state_of_charge_is_read_without_its_power():
    ha = EntityHA({'sensor.soc': row(61, '%')})
    battery = BATTERY_DRIVERS['generic'](ha, {'soc': 'sensor.soc'})
    state = battery.read(ha.rows, NOW)
    assert (state.soc, state.charge, state.discharge) == (61, None, None)
    # Nothing that is not measured is reported as missing.
    assert battery.measurement_keys == ('battery_soc',)
    assert battery.features.charge_limit is False


def test_the_power_of_a_storage_is_one_signed_sensor_or_both_directions():
    with pytest.raises(PluginParameterError) as half:
        BATTERY_DRIVERS['generic'](None, {'soc': 'sensor.soc', 'charge_power': 'sensor.charge'})
    assert half.value.parameter == 'discharge_power'
    ha = EntityHA({'sensor.soc': row(50, '%'), 'sensor.charge': row(0, 'W'), 'sensor.discharge': row(700, 'W')})
    both = BATTERY_DRIVERS['generic'](ha, {'soc': 'sensor.soc', 'charge_power': 'sensor.charge',
                                           'discharge_power': 'sensor.discharge'})
    assert both.read(ha.rows, NOW).discharge == 700


def test_a_missing_signed_power_is_reported_for_both_directions_and_no_control_entity_is_missed():
    battery, ha = measured_storage()
    del ha.rows['sensor.battery_power']
    reading = battery.read(ha.rows, NOW)
    assert (reading.soc, reading.charge, reading.discharge) == (60, None, None)
    assert set(battery._source_problems) == {'battery_charge', 'battery_discharge'}


def test_only_the_mapped_modes_are_used_and_an_unmapped_block_uses_the_limits():
    battery, ha = measured_storage(**CONTROL, grid_discharge_supported=True, mode_map={
        'auto': 'Normal', 'limits': 'Manuell', 'grid_charge': 'Zwangsladen'})
    # The device has no mode for feeding the grid: asked for or not, EOS never uses it.
    assert describe(battery)['features'] == {'charge_limit': True, 'discharge_limit': True, 'grid_charge': True,
                                             'grid_discharge': False}
    with pytest.raises(UnsupportedFeature):
        battery.apply(BatteryCommand('grid_discharge', 0, 1000), ha.rows)
    assert ha.commands == []
    battery.apply(BatteryCommand('block_discharge', 2000, 3000), ha.rows)
    assert ha.rows['select.mode']['state'] == 'Manuell'
    assert (float(ha.rows['number.charge']['state']), float(ha.rows['number.discharge']['state'])) == (2000, 0)
    battery.release(ha.rows)
    assert ha.rows['select.mode']['state'] == 'Normal'


@pytest.mark.parametrize('mapping', [{}, {'auto': 'Normal'}, {'limits': 'Manuell'}, {'auto': '', 'limits': 'Manuell'}])
def test_without_a_mode_for_normal_and_for_limits_the_storage_is_only_measured(mapping):
    battery, ha = measured_storage(**CONTROL, mode_map=mapping)
    assert not battery.features.charge_limit and not battery.features.discharge_limit
    battery.release(ha.rows)
    assert ha.commands == []


def test_a_mapping_with_an_unknown_mode_or_a_value_that_is_no_text_is_rejected():
    for mapping in ({'auto': 'Normal', 'party': 'Manuell'}, {'auto': 5}, {'auto': 'x' * 81}):
        with pytest.raises(PluginParameterError) as wrong:
            measured_storage(**CONTROL, mode_map=mapping)
        assert wrong.value.parameter == 'mode_map'


def wallbox_rows(plug='on', watts=0):
    return {'sensor.ev_w': row(watts, 'W'), 'binary_sensor.ev_plugged': row(plug)}


def test_a_wallbox_with_power_and_plug_only_is_read_and_never_written():
    ha = EntityHA(wallbox_rows(watts=3600))
    box = WALLBOX_DRIVERS['generic'](ha, {'power': 'sensor.ev_w', 'plugged': 'binary_sensor.ev_plugged'})
    reading = box.read(ha.rows, NOW)
    assert (reading.watts, reading.status, reading.enabled, reading.amps) == (3600, 'charging', False, None)
    assert describe(box)['features']['control'] is False and not describe(box)['features']['phase_switching']
    box.pause(reading)
    with pytest.raises(UnsupportedFeature):
        box._charge(6, reading)
    assert ha.commands == []
    # No release, current or phase entity is configured, so none is reported as missing.
    assert box._control_problems == [] and box._source_problems == {}
    ha.rows['binary_sensor.ev_plugged'] = row('off')
    assert box.read(ha.rows, NOW).status == 'disconnected'


def test_release_current_and_phases_of_a_wallbox_belong_together():
    with pytest.raises(PluginParameterError) as partial:
        WALLBOX_DRIVERS['generic'](None, {'power': 'sensor.ev_w', 'plugged': 'binary_sensor.ev_plugged',
                                         'enable': 'switch.ev'})
    assert partial.value.parameter == 'current'
    controlled = WALLBOX_DRIVERS['generic'](None, {
        'power': 'sensor.ev_w', 'plugged': 'binary_sensor.ev_plugged', 'enable': 'switch.ev',
        'current': 'number.ev_a', 'phases': 'sensor.ev_phases', 'phase_switching': False})
    assert controlled.features.control is True


def measured_site(storage=None):
    """One storage and one wallbox through Home Assistant, both without control entities."""
    devices = [{'id': 'keller', 'name': 'Keller', 'kind': 'battery', 'plugin': 'generic',
                'parameters': storage or {'soc': 'sensor.soc', 'battery_power': 'sensor.battery_power'},
                'capacity_wh': 10000, 'charge_w': 5000, 'discharge_w': 5000, 'grid_source': False}]
    vehicles = [{'id': 'auto', 'name': 'Auto', 'resource': 'ev1', 'soc_entity': '', 'capacity_wh': 58000,
                 'wallbox_type': 'generic',
                 'wallbox_parameters': {'power': 'sensor.ev_w', 'plugged': 'binary_sensor.ev_plugged'}}]
    return {**DEFAULTS, 'devices': json.dumps(devices), 'vehicles': json.dumps(vehicles), 'pv_entity': 'sensor.pv',
            'grid_entity': 'sensor.grid', 'house_entity': 'sensor.house', 'heat_entity': '', 'price_entity': ''}


@pytest.mark.parametrize('storage', [None, {'soc': 'sensor.soc'}], ids=['signed power', 'state of charge only'])
def test_a_measured_only_site_runs_without_control_areas_commands_or_missing_control_notices(storage):
    options = measured_site(storage)
    validate_options(options)
    rows = {**storage_rows(0), **wallbox_rows(), 'sensor.pv': row(3000, 'W'), 'sensor.grid': row(-2000, 'W'),
            'sensor.house': row(1000, 'W')}
    ha = EntityHA(rows)
    ha.states = lambda: {key: dict(value) for key, value in rows.items()}
    with temporary_project_directory() as directory:
        app = create_controller(ha, options, directory)
        app.config.eos = Mock()
        app.config.eos.solution.return_value = {}
        app.config.eos.plan.return_value = {'generated_at': NOW.isoformat(), 'instructions': [
            instruction(NOW, 'NON_EXPORT'), {**instruction(NOW, 'NON_EXPORT'), 'resource_id': 'ev1'}]}
        for seconds in (0, 30):
            app.tick(NOW + timedelta(seconds=seconds), seconds)
        snapshot = app.snapshot(NOW + timedelta(seconds=30))
        assert snapshot['control']['battery'] == {'available': False, 'enabled': False, 'release_pending': False}
        assert snapshot['control']['vehicle']['available'] is False
        with pytest.raises(ValueError):
            app.set_control(battery=True)
        with pytest.raises(ValueError):
            app.set_control(vehicle=True)
        assert ha.commands == []
        # EOS still plans both devices.
        assert {'battery1', 'ev1'} <= set(app.eos_resources())
        assert snapshot['live']['battery_soc'] == 60
        assert not {key: value for key, value in snapshot['errors'].items() if key != 'eos_price'}, snapshot['errors']
        # A plugged vehicle at a wallbox without current and phases is no incomplete reading.
        assert not any(snapshot['plugin_read_issues'].values()), snapshot['plugin_read_issues']
