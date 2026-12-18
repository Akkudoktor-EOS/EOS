"""The curve EOS derives from one known efficiency of a device, against the packaged profiles of EOS main."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from custom_components.eos_energiezentrale.energy.eos.profile_estimate import (
    curve_points, edited_efficiencies, estimate, fitted, keeps_value, lookup, valid_value)

FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'eos_profiles'


def profile(kind, name):
    return json.loads((FIXTURES / kind / f'{name}.json').read_text(encoding='utf-8'))


def vehicle(power_w=11000.0, capacity_wh=60000.0, **overrides):
    return {'type': 'electric_vehicle', 'id': 'ev1', 'profile': 'generic-ev', 'overrides': overrides,
            'effective': {'nominal_capacity_wh': capacity_wh, 'max_charge_power_w': power_w, 'max_discharge_power_w': 0.0}}


def inverter(nominal=8000.0, max_power=None, max_ac_charge=None, **overrides):
    return {'type': 'inverter', 'id': 'inv1', 'profile': 'generic-hybrid', 'overrides': overrides,
            'adjustment': {'nominal_power_w': nominal, 'max_power_w': max_power, 'max_ac_charge_power_w': max_ac_charge}}


def at(result, x):
    """The estimated value at a breakpoint of the curve."""
    return result['y'][result['x'].index(x)]


def test_an_ev_with_11_kw_and_94_percent_gives_87_65_percent_at_2_3_kw_while_the_profile_stays_at_85_8():
    document = profile('battery', 'generic-ev')
    before = deepcopy(document)
    result = estimate('electric_vehicle', vehicle(), document, {'charge_efficiency': 0.94})['charge_efficiency']
    assert result['mode'] == 'scaled'
    # 2.3 kW over the fixed reference capacity of 50 kWh is the breakpoint 0.046; the capacity of the car (60 kWh) does not matter.
    assert at(result, 0.046) == pytest.approx(0.8765, abs=1e-4)
    assert round(at(result, 0.046) * 100, 2) == 87.65
    # The known value applies at the maximum power: 11 kW is 0.22 of the reference capacity.
    assert result['reference'] == pytest.approx(0.22) and at(result, 0.22) == pytest.approx(0.94)
    # The profile curve is what the profile API delivers, before the adjustment of the device: 85.8 % at the same point.
    assert document == before and lookup(curve_points(document, 'charge_efficiency'), 0.046) == pytest.approx(0.858)
    assert result['base'] == pytest.approx(0.931) and result['factor'] == pytest.approx(0.06 / 0.069)


def test_a_second_vehicle_without_a_known_efficiency_has_no_estimate_and_keeps_the_profile_value():
    document = profile('battery', 'generic-ev')
    assert estimate('electric_vehicle', vehicle(), document, {}) == {}
    assert estimate('electric_vehicle', vehicle(), document, {'charge_efficiency': None}) == {}
    # The same call for the first vehicle does not change what the second one gets.
    estimate('electric_vehicle', vehicle(), document, {'charge_efficiency': 0.94})
    assert lookup(curve_points(document, 'charge_efficiency'), 0.046) == pytest.approx(0.858)


def test_a_house_battery_is_fitted_at_its_maximum_power_over_its_own_capacity():
    document = profile('battery', 'generic-lfp')
    row = {'type': 'battery', 'id': 'bat_a', 'overrides': {}, 'effective': {'nominal_capacity_wh': 10000.0, 'max_charge_power_w': 5000.0, 'max_discharge_power_w': 2500.0}}
    points = curve_points(document, 'charge_efficiency')
    result = estimate('battery', row, document, {'charge_efficiency': 0.9, 'discharge_efficiency': 0.9})
    charge, discharge = result['charge_efficiency'], result['discharge_efficiency']
    assert (charge['mode'], discharge['mode']) == ('scaled', 'scaled')
    assert charge['reference'] == pytest.approx(0.5) and discharge['reference'] == pytest.approx(0.25)
    assert lookup((charge['x'], charge['y'], 'linear', 'clamp_to_nearest'), 0.5) == pytest.approx(0.9)
    # All losses are scaled by the same factor: the shape of the curve stays.
    factor = (1 - 0.9) / (1 - lookup(points, 0.5))
    assert charge['y'] == pytest.approx([1 - factor * (1 - value) for value in points[1]])


def test_a_profile_without_scaling_takes_the_known_efficiency_as_a_constant():
    for kind, row, device_type, key in (('battery', vehicle(), 'electric_vehicle', 'charge_efficiency'), ('inverter', inverter(), 'inverter', 'dc_to_ac_efficiency')):
        document = profile(kind, 'legacy-flat')
        assert 'scale_efficiency_curves' not in document
        assert estimate(device_type, row, document, {key: 0.91}) == {key: {'mode': 'constant', 'value': 0.91, 'fallback': False}}


def test_a_lossless_point_cannot_be_scaled_and_falls_back_to_the_constant_like_eos():
    document = profile('battery', 'generic-lfp')
    document['charge_efficiency'] = {'c_rate': [0.1, 1.0], 'efficiency': [1.0, 1.0]}
    row = {'type': 'battery', 'id': 'b', 'overrides': {}, 'effective': {'nominal_capacity_wh': 10000.0, 'max_charge_power_w': 5000.0}}
    assert estimate('battery', row, document, {'charge_efficiency': 0.9}) == {'charge_efficiency': {'mode': 'constant', 'value': 0.9, 'fallback': True}}
    # A device that cannot charge (power 0) has no reference point either.
    row['effective']['max_charge_power_w'] = 0.0
    document['charge_efficiency']['efficiency'] = [0.9, 0.8]
    assert estimate('battery', row, document, {'charge_efficiency': 0.9})['charge_efficiency']['fallback'] is True


def test_a_battery_without_capacity_or_power_cannot_be_estimated():
    document = profile('battery', 'generic-lfp')
    row = {'type': 'battery', 'id': 'b', 'overrides': {}, 'effective': {'nominal_capacity_wh': None, 'max_charge_power_w': 5000.0}}
    assert estimate('battery', row, document, {'charge_efficiency': 0.9}) == {'charge_efficiency': {'mode': 'unknown'}}
    row['effective'] = {'nominal_capacity_wh': 10000.0, 'max_charge_power_w': None}
    assert estimate('battery', row, document, {'charge_efficiency': 0.9}) == {'charge_efficiency': {'mode': 'unknown'}}


def test_an_inverter_is_fitted_at_its_installed_limits_before_derating():
    document = profile('inverter', 'generic-hybrid')
    result = estimate('inverter', inverter(nominal=10000.0, max_power=8000.0, max_ac_charge=4000.0), document, {'dc_to_ac_efficiency': 0.95, 'ac_to_dc_efficiency': 0.93})
    dc, ac = result['dc_to_ac_efficiency'], result['ac_to_dc_efficiency']
    assert (dc['mode'], ac['mode']) == ('scaled', 'scaled')
    # DC to AC at the maximum output (8 kW of 10 kW), AC to DC at the AC charge limit (4 kW of 10 kW).
    assert dc['reference'] == pytest.approx(0.8) and ac['reference'] == pytest.approx(0.4)
    assert lookup((dc['x'], dc['y'], 'linear', 'clamp_to_nearest'), 0.8) == pytest.approx(0.95)
    assert lookup((ac['x'], ac['y'], 'linear', 'clamp_to_nearest'), 0.4) == pytest.approx(0.93)


def test_the_nominal_power_of_the_profile_and_its_ac_limit_count_when_the_device_sets_none():
    document = profile('inverter', 'generic-hybrid')
    document['nominal_power_w'], document['max_ac_charge_power_w'] = 5000.0, 2000.0
    result = estimate('inverter', inverter(nominal=None), document, {'ac_to_dc_efficiency': 0.9})['ac_to_dc_efficiency']
    assert result['reference'] == pytest.approx(0.4)
    assert estimate('inverter', inverter(nominal=None), profile('inverter', 'generic-hybrid'), {'ac_to_dc_efficiency': 0.9}) == {'ac_to_dc_efficiency': {'mode': 'unknown'}}


def test_an_ac_efficiency_of_zero_switches_ac_charging_off_and_zero_is_no_other_efficiency():
    document = profile('inverter', 'generic-hybrid')
    assert estimate('inverter', inverter(), document, {'ac_to_dc_efficiency': 0}) == {'ac_to_dc_efficiency': {'mode': 'off'}}
    assert estimate('inverter', inverter(), document, {'dc_to_ac_efficiency': 0}) == {}
    assert [valid_value('dc_to_ac_efficiency', value) for value in (0, 0.5, 1, 1.01, -0.1, True, None, 'x')] == [False, True, True, False, False, False, False, False]
    assert [valid_value('ac_to_dc_efficiency', value) for value in (0, 0.5)] == [True, True]


def test_a_device_curve_for_dc_to_ac_takes_precedence_until_it_is_removed():
    document = profile('inverter', 'generic-hybrid')
    row = inverter(dc_to_ac_efficiency_curve=[[0.1, 0.9], [1.0, 0.95]])
    assert estimate('inverter', row, document, {'dc_to_ac_efficiency': 0.95}) == {'dc_to_ac_efficiency': {'mode': 'replaced'}}
    assert estimate('inverter', row, document, {'dc_to_ac_efficiency': 0.95}, cleared=['dc_to_ac_efficiency_curve'])['dc_to_ac_efficiency']['mode'] == 'scaled'
    # AC to DC has no device curve.
    assert estimate('inverter', row, document, {'ac_to_dc_efficiency': 0.9})['ac_to_dc_efficiency']['mode'] == 'scaled'


def test_a_curve_that_is_not_usable_has_no_estimate_instead_of_an_error():
    document = profile('battery', 'generic-lfp')
    row = vehicle()
    for broken in (None, {}, {'c_rate': [0.1], 'efficiency': [0.9]}, {'c_rate': [0.5, 0.1], 'efficiency': [0.9, 0.8]},
                   {'c_rate': [0.1, 0.5], 'efficiency': [0.9, 1.5]}, {'c_rate': [0.1, 0.5], 'efficiency': [0.9, True]}, {'c_rate': 'x', 'efficiency': 'y'}):
        draft = {**document, 'charge_efficiency': broken}
        assert estimate('electric_vehicle', row, draft, {'charge_efficiency': 0.9}) == {}
    assert estimate('heat_pump', row, document, {'charge_efficiency': 0.9}) == {}


@pytest.mark.parametrize('interpolation, out_of_range, query, expected', [
    ('linear', 'clamp_to_nearest', 0.3, 0.85), ('linear', 'clamp_to_nearest', 0.0, 0.9), ('linear', 'clamp_to_nearest', 9.0, 0.8),
    ('linear', 'reject', 0.0, None), ('linear', 'reject', 9.0, None), ('linear', 'reject', 0.5, 0.8),
    ('nearest', 'clamp_to_nearest', 0.3, 0.9), ('nearest', 'clamp_to_nearest', 0.31, 0.8),
    ('none', 'clamp_to_nearest', 0.1, 0.9), ('none', 'clamp_to_nearest', 0.3, None),
])
def test_a_curve_is_read_between_and_beyond_its_points_like_eos(interpolation, out_of_range, query, expected):
    value = lookup(([0.1, 0.5], [0.9, 0.8], interpolation, out_of_range), query)
    assert (value == pytest.approx(expected)) if expected is not None else value is None


def test_fitting_keeps_the_values_in_zero_to_one_or_gives_up():
    # A known efficiency far below the profile value at the reference would push the lossier end of the curve below zero.
    assert fitted(([0.1, 1.0], [0.5, 0.99], 'linear', 'clamp_to_nearest'), 1.0, 0.9) is None
    values, base, factor = fitted(([0.1, 1.0], [0.99, 0.5], 'linear', 'clamp_to_nearest'), 1.0, 0.45)
    assert base == 0.5 and factor == pytest.approx(1.1) and values[1] == pytest.approx(0.45)
    assert fitted(([0.1, 1.0], [0.99, 0.5], 'linear', 'clamp_to_nearest'), 0.0, 0.9) is None


@pytest.mark.parametrize(('device_type', 'kind', 'name', 'edited_key', 'expected'), [
    ('battery', 'battery', 'generic-lfp', 'charge_efficiency', ['charge_efficiency']),
    ('battery', 'battery', 'generic-lfp', 'discharge_efficiency', ['discharge_efficiency']),
    ('electric_vehicle', 'battery', 'generic-ev', 'charge_efficiency', ['charge_efficiency']),
    ('inverter', 'inverter', 'generic-hybrid', 'dc_to_ac_efficiency', ['dc_to_ac_efficiency']),
    ('inverter', 'inverter', 'generic-hybrid', 'ac_to_dc_efficiency', ['ac_to_dc_efficiency']),
])
def test_only_the_edited_direction_counts_as_a_drawn_curve(device_type, kind, name, edited_key, expected):
    base = profile(kind, name)
    document = deepcopy(base)
    curve = document[edited_key]
    curve['efficiency'] = [round(value - 0.01, 4) for value in curve['efficiency']]
    assert edited_efficiencies(device_type, base, document) == expected


def test_nothing_else_than_an_efficiency_curve_counts_as_a_drawn_curve():
    base = profile('inverter', 'generic-hybrid')
    document = {**deepcopy(base), 'standby_power_w': 0.0, 'inverter_model': 'Renamed'}
    document['power_derating']['power_fraction'] = [0.5] * len(document['power_derating']['power_fraction'])
    assert edited_efficiencies('inverter', base, document) == []
    # A heat pump has none; neither does an unknown type.
    assert edited_efficiencies('heat_pump', base, {'x': 1}) == []


@pytest.mark.parametrize('flag', [True, False])
def test_eos_scales_a_direction_only_where_the_device_has_a_known_efficiency_for_it(flag):
    # With the flag, a direction without a value keeps its curve as it is (no estimate, no change); without it the other
    # direction's value is one constant for that direction alone.
    document = {**profile('battery', 'generic-lfp'), 'scale_efficiency_curves': flag}
    row = {'type': 'battery', 'id': 'bat', 'profile': 'generic-lfp', 'overrides': {},
           'effective': {'nominal_capacity_wh': 10000.0, 'max_charge_power_w': 5000.0, 'max_discharge_power_w': 5000.0}}
    result = estimate('battery', row, document, {'discharge_efficiency': 0.9})
    assert list(result) == ['discharge_efficiency']
    assert result['discharge_efficiency']['mode'] == ('scaled' if flag else 'constant')


def test_only_the_switch_for_ac_charging_survives_a_drawn_curve():
    assert keeps_value('ac_to_dc_efficiency', 0) and keeps_value('ac_to_dc_efficiency', 0.0)
    assert not keeps_value('ac_to_dc_efficiency', 0.9)
    assert not keeps_value('dc_to_ac_efficiency', 0) and not keeps_value('charge_efficiency', 0)
