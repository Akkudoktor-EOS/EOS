"""One direction of a device as the editor shows it: the model, the handles, the dots and what each input leads to."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from custom_components.eos_energiezentrale.energy.eos.profile_loss import Loss
from custom_components.eos_energiezentrale.energy.eos.profile_view import (
    MAX_UNKNOWN_C_RATE, axis_end, curve_view, curve_views, known_values, power_scale, standard_curves, unused)
from custom_components.eos_energiezentrale.energy.eos.profile_estimate import valid_value

FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'eos_profiles'


def profile(kind, name):
    return json.loads((FIXTURES / kind / f'{name}.json').read_text(encoding='utf-8'))


def battery(**overrides):
    return {'type': 'battery', 'id': 'bat', 'profile': 'generic-lfp', 'overrides': overrides,
            'effective': {'nominal_capacity_wh': 10000.0, 'max_charge_power_w': 5000.0, 'max_discharge_power_w': 5000.0}}


def inverter(**overrides):
    return {'type': 'inverter', 'id': 'inv', 'profile': 'generic-hybrid', 'overrides': overrides,
            'adjustment': {'nominal_power_w': 8000.0, 'max_power_w': None, 'max_ac_charge_power_w': None},
            'effective': {'nominal_power_w': 8000.0}}


def test_a_stored_curve_is_fitted_and_shows_its_points_as_dots_with_the_largest_deviation():
    view = curve_view('inverter', 'dc_to_ac_efficiency', profile('inverter', 'generic-hybrid'), inverter())
    assert (view['mode'], view['source'], view['known']) == ('fitted', 'stored', None)
    assert [dot['x'] for dot in view['dots']] == [0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0]
    assert view['deviation_pp'] == pytest.approx(0.145, abs=0.001) and view['worst_x'] == 0.2
    # Only the points a straight line needs: the steep start is dense, the flat part is thin.
    assert view['curve']['x'][0] == 0.01 and view['curve']['x'][-1] == 1.0 and 30 <= len(view['curve']['y']) <= 42
    assert [handle['x'] for handle in view['handles']] == [0.05, 0.1, 0.25, 0.5, 1.0]
    # Placed on the fitted model itself, rounded like the stored values.
    loss = Loss(view['loss']['a'], view['loss']['b'], view['loss']['c'])
    assert [handle['y'] for handle in view['handles']] == [round(loss.efficiency(x), 6) for x in (0.05, 0.1, 0.25, 0.5, 1.0)]
    assert view['shown']['unit'] == 'w' and view['shown']['idle'] == pytest.approx(view['loss']['a'] * 8000)
    assert 'Loss model' in view['description']


def test_the_known_efficiency_of_the_device_scales_the_curve_before_it_is_fitted():
    plain = curve_view('battery', 'charge_efficiency', profile('battery', 'generic-lfp'), battery())
    known = curve_view('battery', 'charge_efficiency', profile('battery', 'generic-lfp'), battery(charge_efficiency=0.9), 0.9)
    assert (known['source'], known['known']) == ('scaled', 'scaled')
    assert known['handles'][-1]['y'] < plain['handles'][-1]['y']
    # 90 % at the maximum power of the device (5 kW of 10 kWh: 0.5 C).
    at_half = {dot['x']: dot['y'] for dot in known['dots']}[0.5]
    assert at_half == pytest.approx(0.9)


def test_a_known_efficiency_of_a_profile_that_does_not_scale_is_one_constant_and_still_a_model():
    document = profile('battery', 'generic-lfp')
    document['scale_efficiency_curves'] = False
    view = curve_view('battery', 'charge_efficiency', document, battery(), 0.92)
    assert (view['source'], view['known']) == ('constant', 'constant')
    assert view['loss']['a'] == 0 and view['loss']['c'] == 0 and view['loss']['b'] == pytest.approx(1 / 0.92 - 1)
    assert all(handle['y'] == pytest.approx(0.92, abs=1e-6) for handle in view['handles'])


def test_handles_or_typed_values_replace_the_stored_curve_and_the_known_efficiency_does_not_apply():
    document = profile('battery', 'generic-lfp')
    handles = [(0.05, 0.9), (0.1, 0.95), (0.25, 0.96), (0.5, 0.95), (1.0, 0.9)]
    view = curve_view('battery', 'charge_efficiency', document, battery(charge_efficiency=0.9), 0.9, points=handles)
    assert (view['source'], view['known'], view['dots']) == ('handles', None, None)
    assert view['deviation_pp'] > 0
    typed = curve_view('battery', 'charge_efficiency', document, battery(), shown={'idle': 5.0, 'proportional': 1.0, 'full': 200.0})
    assert typed['source'] == 'typed' and typed['deviation_pp'] is None
    assert typed['shown'] == pytest.approx({'idle': 5.0, 'proportional': 1.0, 'full': 200.0, 'unit': 'w'})
    # A curve without any loss does not exist: the view says so and offers a model to start from instead.
    lossless = curve_view('battery', 'charge_efficiency', document, battery(), shown={'idle': 0.0, 'proportional': 0.0, 'full': 0.0})
    assert lossless['mode'] == 'lossless' and 'curve' not in lossless
    stored = document['charge_efficiency']['efficiency']
    assert lossless['start']['proportional'] == pytest.approx(100 * (sum(len(stored) * [1.0]) / sum(stored) - 1))
    # Handles that all say 100 % are the same lossless curve; at 99.9 % there is a loss.
    flat = curve_view('battery', 'charge_efficiency', document, battery(), points=[(x, 1.0) for x in (0.025, 0.05, 0.125, 0.25, 0.5)])
    assert flat['mode'] == 'lossless'
    nearly = curve_view('battery', 'charge_efficiency', document, battery(), points=[(x, 0.999) for x in (0.025, 0.05, 0.125, 0.25, 0.5)])
    assert nearly['mode'] == 'fitted' and nearly['loss']['b'] == pytest.approx(1 / 0.999 - 1)


def test_too_few_points_unused_directions_switched_off_charging_and_broken_curves_have_no_curve():
    document = profile('battery', 'generic-lfp')
    assert curve_view('battery', 'charge_efficiency', document, battery(), points=[(0.1, 0.9), (0.5, 0.95)])['mode'] == 'few'
    flat = curve_view('battery', 'charge_efficiency', profile('battery', 'legacy-flat'), battery())
    assert flat['mode'] == 'few'
    vehicle = profile('battery', 'generic-ev')
    assert unused(vehicle, 'discharge_efficiency') and not unused(vehicle, 'charge_efficiency')
    assert curve_view('electric_vehicle', 'discharge_efficiency', vehicle, battery())['mode'] == 'unused'
    assert curve_view('inverter', 'ac_to_dc_efficiency', profile('inverter', 'generic-hybrid'), inverter(ac_to_dc_efficiency=0), 0)['mode'] == 'off'
    broken = deepcopy(document)
    broken['charge_efficiency']['efficiency'] = [0.9]
    assert curve_view('battery', 'charge_efficiency', broken, battery())['mode'] == 'invalid'


def test_the_power_scale_is_the_rated_power_of_an_inverter_or_the_capacity_of_a_battery():
    assert power_scale('inverter', {}, inverter()) == 8000.0
    assert power_scale('inverter', {'nominal_power_w': 5000}, {'adjustment': {}}) == 5000.0
    assert power_scale('battery', {}, battery()) == 10000.0
    assert power_scale('electric_vehicle', {'efficiency_reference_capacity_wh': 50000}, battery()) == 50000.0
    assert power_scale('battery', {}, {'effective': {}}) is None
    # Without a scale the three values are percent of the rated power.
    view = curve_view('inverter', 'dc_to_ac_efficiency', profile('inverter', 'generic-hybrid'), {'overrides': {}, 'effective': {}})
    assert (view['scale_w'], view['shown']['unit']) == (None, 'percent')


def test_the_views_of_a_device_and_the_standard_without_its_known_efficiencies():
    document = profile('battery', 'generic-lfp')
    row = battery(charge_efficiency=0.9)
    assert known_values('battery', row) == {'charge_efficiency': 0.9}
    views = curve_views('battery', document, row)
    assert set(views) == {'charge_efficiency', 'discharge_efficiency'} and views['charge_efficiency']['source'] == 'scaled'
    assert views['discharge_efficiency']['source'] == 'stored'
    standard = standard_curves('battery', document, row)
    assert set(standard) == {'charge_efficiency', 'discharge_efficiency'}
    assert standard['charge_efficiency'] == curve_view('battery', 'charge_efficiency', document, battery())['curve']


def test_a_flat_profile_starts_from_its_own_efficiency_not_from_a_fixed_loss():
    # 88 % in the profile: the start is a proportional loss of 1 / 0.88 - 1 = 13.6 % and nothing else, so no value changes.
    view = curve_view('battery', 'charge_efficiency', profile('battery', 'legacy-flat'), battery())
    assert view['mode'] == 'few'
    assert view['start']['idle'] == 0 and view['start']['full'] == 0 and view['start']['proportional'] == pytest.approx(100 * (1 / 0.88 - 1))
    # Typing exactly the start values gives the curve at 88 % everywhere.
    start = {key: view['start'][key] for key in ('idle', 'proportional', 'full')}
    started = curve_view('battery', 'charge_efficiency', profile('battery', 'legacy-flat'), battery(), shown=start)
    assert started['mode'] == 'fitted' and all(handle['y'] == pytest.approx(0.88, abs=1e-6) for handle in started['handles'])
    # An inverter profile that is flat at 100 % is held just below it.
    inverter_view = curve_view('inverter', 'dc_to_ac_efficiency', profile('inverter', 'legacy-flat'), inverter())
    assert inverter_view['mode'] == 'few' and inverter_view['start']['proportional'] == pytest.approx(100 * (1 / 0.999 - 1))


def test_the_axis_of_a_battery_ends_at_the_highest_c_rate_a_device_of_the_curve_really_reaches():
    flat = profile('battery', 'legacy-flat')
    flat['charge_efficiency'] = {**flat['charge_efficiency'], 'c_rate': [0.1, 500.0, 1000.0], 'efficiency': [0.8, 0.88, 0.9]}
    view = curve_view('battery', 'charge_efficiency', flat, battery())
    # 5 kW over 10 kWh: 0.5 C, not the 1000 C of the stored curve; the handles and the stored table lie inside it.
    assert view['mode'] == 'fitted' and view['last'] == 0.5
    assert [handle['x'] for handle in view['handles']] == [0.025, 0.05, 0.125, 0.25, 0.5]
    assert view['curve']['x'][0] == 0.005 and view['curve']['x'][-1] == 0.5
    # The devices that use the same curve count: the fastest one decides, and a device without the data does not.
    fast = {'type': 'battery', 'id': 'fast', 'profile': 'legacy-flat', 'overrides': {}, 'effective': {'nominal_capacity_wh': 10000.0, 'max_charge_power_w': 15000.0, 'max_discharge_power_w': 5000.0}}
    unknown = {'type': 'battery', 'id': 'unknown', 'profile': 'legacy-flat', 'overrides': {}, 'effective': {}}
    assert curve_view('battery', 'charge_efficiency', flat, battery(), peers=[battery(), fast, unknown])['last'] == 1.5
    # The direction counts with its own power: the same devices discharge at 0.5 C.
    flat['discharge_efficiency'] = {**flat['discharge_efficiency'], 'c_rate': [0.1, 500.0, 1000.0], 'efficiency': [0.8, 0.88, 0.9]}
    assert curve_view('battery', 'discharge_efficiency', flat, battery(), peers=[battery(), fast])['last'] == 0.5


def test_without_a_device_that_knows_its_capacity_the_axis_follows_the_stored_points_but_never_goes_past_three_c():
    flat = profile('battery', 'legacy-flat')
    flat['charge_efficiency'] = {**flat['charge_efficiency'], 'c_rate': [0.1, 500.0, 1000.0], 'efficiency': [0.8, 0.88, 0.9]}
    unknown = {'type': 'battery', 'id': 'bat', 'profile': 'legacy-flat', 'overrides': {}, 'effective': {}}
    assert curve_view('battery', 'charge_efficiency', flat, unknown)['last'] == MAX_UNKNOWN_C_RATE == 3.0
    lfp = profile('battery', 'generic-lfp')
    assert curve_view('battery', 'charge_efficiency', lfp, unknown)['last'] == 1.0
    assert axis_end('dc_to_ac_efficiency', {}, [unknown], 1.2) == 1.2


def test_stored_points_up_to_three_c_stay_in_the_picture_even_where_the_devices_are_slower():
    lfp = profile('battery', 'generic-lfp')
    # generic-lfp charges up to 1 C and discharges up to 0.5 C; the device reaches 0.5 C: the axis keeps the stored points.
    charge = curve_view('battery', 'charge_efficiency', lfp, battery())
    assert charge['last'] == 1.0 and charge['curve']['x'][-1] == 1.0 and charge['handles'][-1]['x'] == 1.0
    assert curve_view('battery', 'discharge_efficiency', lfp, battery())['last'] == 0.5
    # A faster device moves the end of the axis, and the stored table ends at the same place.
    fast = battery()
    fast['effective'] = {**fast['effective'], 'max_charge_power_w': 20000.0}
    view = curve_view('battery', 'charge_efficiency', lfp, fast)
    assert view['last'] == 2.0 and view['curve']['x'][-1] == 2.0
    # Above three C the stored curve is a flat one that says nothing about the devices: the real C-rate counts, else three C.
    flat = profile('battery', 'legacy-flat')
    flat['charge_efficiency'] = {**flat['charge_efficiency'], 'c_rate': [0.1, 500.0, 1000.0], 'efficiency': [0.8, 0.88, 0.9]}
    assert axis_end('charge_efficiency', flat, [battery()], 1000.0) == 0.5
    assert axis_end('charge_efficiency', flat, [{'effective': {}}], 1000.0) == MAX_UNKNOWN_C_RATE
    assert axis_end('charge_efficiency', lfp, [battery()], 3.0) == 3.0 and axis_end('charge_efficiency', lfp, [battery()], 3.5) == 0.5


def test_a_first_stored_breakpoint_below_the_grid_is_a_point_of_the_stored_table():
    document = profile('inverter', 'generic-hybrid')
    curve = document['dc_to_ac_efficiency']
    low = {**document, 'dc_to_ac_efficiency': {**curve, 'load_fraction': [0.004, *curve['load_fraction'][1:]]}}
    view = curve_view('inverter', 'dc_to_ac_efficiency', low, inverter())
    assert view['curve']['x'][0] == 0.004 and 0.01 in view['curve']['x'] and view['curve']['x'] == sorted(set(view['curve']['x']))
    # The usual first point (0.05) is above the grid start: the table starts at 0.01 as before.
    assert curve_view('inverter', 'dc_to_ac_efficiency', document, inverter())['curve']['x'][0] == 0.01


def test_a_stored_efficiency_of_100_percent_is_a_hint_while_an_entered_one_is_held_below_it():
    assert [valid_value('charge_efficiency', value) for value in (1, 0.9995)] == [True, True]
    assert [valid_value('charge_efficiency', value, entered=True) for value in (1, 0.9995, 0.999, 0.5)] == [False, False, True, True]
    # EOS 0.4.1 writes 1.0 for an adopted inverter: both directions are constant 100 %, a direction without losses with a start.
    adopted = inverter(dc_to_ac_efficiency=1.0, ac_to_dc_efficiency=1.0)
    views = curve_views('inverter', profile('inverter', 'generic-hybrid'), adopted)
    for key in ('dc_to_ac_efficiency', 'ac_to_dc_efficiency'):
        assert views[key]['mode'] == 'lossless'
        assert views[key]['start']['proportional'] == pytest.approx(100 * (1 / 0.999 - 1))


def test_the_standard_is_the_packaged_curve_even_where_the_device_has_a_curve_of_its_own():
    document = profile('inverter', 'generic-hybrid')
    own = [[0.1, 0.5], [0.5, 0.6], [1.0, 0.7]]
    row = inverter(dc_to_ac_efficiency_curve=own)
    views = curve_views('inverter', document, row)
    assert views['dc_to_ac_efficiency']['source'] == 'device' and views['dc_to_ac_efficiency']['handles'][-1]['y'] < 0.75
    plain = curve_view('inverter', 'dc_to_ac_efficiency', document, inverter())
    standard = standard_curves('inverter', document, row)
    assert standard['dc_to_ac_efficiency'] == plain['curve'] != views['dc_to_ac_efficiency']['curve']
    assert standard['dc_to_ac_efficiency']['y'][-1] > 0.9
    # A known efficiency of the device changes the device curve, never the standard.
    scaled = standard_curves('battery', profile('battery', 'generic-lfp'), battery(charge_efficiency=0.9))
    assert scaled['charge_efficiency'] == curve_view('battery', 'charge_efficiency', profile('battery', 'generic-lfp'), battery())['curve']


def test_the_grey_dots_are_only_what_is_stored_or_stored_and_scaled_and_never_made_up():
    document = profile('battery', 'generic-lfp')
    stored = curve_view('battery', 'charge_efficiency', document, battery())
    assert stored['source'] == 'stored' and len(stored['dots']) == 6
    scaled = curve_view('battery', 'charge_efficiency', document, battery(charge_efficiency=0.9), 0.9)
    assert scaled['source'] == 'scaled' and len(scaled['dots']) == 6
    document['scale_efficiency_curves'] = False
    constant = curve_view('battery', 'charge_efficiency', document, battery(), 0.92)
    assert constant['source'] == 'constant' and constant['dots'] is None and constant['ignored'] == []


def test_a_stored_point_at_load_zero_is_not_used_by_the_fit_and_the_view_says_so():
    document = profile('inverter', 'generic-hybrid')
    document['dc_to_ac_efficiency'] = {**document['dc_to_ac_efficiency'], 'load_fraction': [0.0, 0.1, 0.5, 1.0], 'efficiency': [0.5, 0.93, 0.97, 0.96]}
    view = curve_view('inverter', 'dc_to_ac_efficiency', document, inverter())
    assert view['mode'] == 'fitted' and view['ignored'] == [0.0] and [dot['x'] for dot in view['dots']] == [0.1, 0.5, 1.0]
    assert curve_view('inverter', 'dc_to_ac_efficiency', profile('inverter', 'generic-hybrid'), inverter())['ignored'] == []
