"""Characteristic maps of EOS devices: which devices use a profile, where an edit is saved, what fits the schema."""
import pytest

from custom_components.eos_energiezentrale.energy.eos.profile_maps import (
    Rejected, default_profile, device_rows, heat_pump_problems, operating_point_view, profile_entries, profile_users, revision, save_target, schema_problems,
    vehicle_standard)

DEVICES = {
    'batteries': {
        'bat_a': {'device_id': 'bat_a', 'battery_profile': 'generic-lfp', 'profile_adjustment': {'nominal_capacity_wh': 10000, 'charge_efficiency': None},
                  'effective_nominal_capacity_wh': 10000, 'effective_max_charge_power_w': 5000.0, 'effective_charging_efficiency': 0.96},
        'bat_b': {'device_id': 'bat_b', 'battery_profile': 'generic-lfp', 'profile_adjustment': {'charge_efficiency': 0.92}},
    },
    'electric_vehicles': {'ev1': {'device_id': 'ev1', 'battery_profile': 'my-car', 'profile_adjustment': {}}},
    'inverters': {'inv1': {'device_id': 'inv1', 'inverter_profile': 'generic-hybrid', 'battery_id': 'bat_a',
                           'profile_adjustment': {'dc_to_ac_efficiency': 0.95, 'dc_to_ac_efficiency_curve': [[0.1, 0.9], [1.0, 0.95]]}}},
    'heat_sources': {
        'hp1': {'kind': 'heat_pump', 'enabled': False, 'heat_pump': {'preset': 'stiebel_07_2', 'custom_profile': None}},
        'hp2': {'kind': 'heat_pump', 'heat_pump': {'preset': None, 'custom_profile': {'profile_id': 'mine', 'heat_pump_type': 'air_to_water', 'operating_points': [{'x': 1}]}}},
        'heater': {'kind': 'electric_room', 'heat_pump': None},
    },
}


def test_devices_with_a_map_are_listed_with_their_profile_and_the_constants_that_replace_a_curve():
    rows = {(row['type'], row['id']): row for row in device_rows(DEVICES)}
    assert list(rows) == [('battery', 'bat_a'), ('battery', 'bat_b'), ('electric_vehicle', 'ev1'), ('inverter', 'inv1'),
                          ('heat_pump', 'hp1'), ('heat_pump', 'hp2')]
    assert rows['battery', 'bat_a']['overrides'] == {}
    assert rows['battery', 'bat_b']['overrides'] == {'charge_efficiency': 0.92}
    # An inverter also carries the installation limits that the efficiency fit of EOS depends on.
    assert rows['inverter', 'inv1']['adjustment'] == {'nominal_power_w': None, 'max_power_w': None, 'max_ac_charge_power_w': None}
    assert rows['battery', 'bat_a']['effective']['nominal_capacity_wh'] == 10000
    assert rows['inverter', 'inv1']['overrides'] == {'dc_to_ac_efficiency': 0.95, 'dc_to_ac_efficiency_curve': [[0.1, 0.9], [1.0, 0.95]]}
    assert rows['inverter', 'inv1']['battery_id'] == 'bat_a'
    assert (rows['heat_pump', 'hp1']['source'], rows['heat_pump', 'hp1']['preset']) == ('preset', 'stiebel_07_2')
    assert (rows['heat_pump', 'hp2']['source'], rows['heat_pump', 'hp2']['operating_points']) == ('custom', True)


def test_a_device_without_a_usable_id_or_profile_is_not_offered():
    devices = {'batteries': {'../x': {'battery_profile': 'a'}, 'ok': {'battery_profile': 3}, 'fine': {'battery_profile': 'a'}}}
    assert [row['id'] for row in device_rows(devices)] == ['fine']
    assert device_rows(None) == []


def test_batteries_and_vehicles_share_the_users_of_a_battery_profile():
    users = profile_users(device_rows(DEVICES))
    assert users['battery']['generic-lfp'] == [{'type': 'battery', 'id': 'bat_a'}, {'type': 'battery', 'id': 'bat_b'}]
    assert users['battery']['my-car'] == [{'type': 'electric_vehicle', 'id': 'ev1'}]
    assert users['inverter']['generic-hybrid'] == [{'type': 'inverter', 'id': 'inv1'}]


ENTRIES = profile_entries([{'name': 'generic-lfp', 'source': 'package', 'packaged': True},
                           {'name': 'mine', 'source': 'user', 'packaged': False},
                           {'name': 'shared', 'source': 'user', 'packaged': False},
                           {'name': 'generic-hybrid', 'source': 'user', 'packaged': True}, {'name': 3}])
A, B = {'type': 'battery', 'id': 'bat_a'}, {'type': 'battery', 'id': 'bat_b'}
USERS = {'generic-lfp': [A, B], 'mine': [A], 'shared': [A, B]}


@pytest.mark.parametrize('current, name, overwrite, expected', [
    ('mine', None, False, ('mine', False)),
    ('mine', 'mine', False, ('mine', False)),
    ('generic-lfp', 'bat_a-lfp', False, ('bat_a-lfp', True)),
    ('shared', 'bat_a-copy', False, ('bat_a-copy', True)),
    ('generic-lfp', 'mine', True, ('mine', True)),
    # Under its own name a shared profile, or an override of a packaged one, changes for everybody: only when confirmed.
    ('shared', 'shared', True, ('shared', False)),
    ('generic-hybrid', 'generic-hybrid', True, ('generic-hybrid', False)),
])
def test_an_edit_is_saved_in_place_only_in_the_own_user_profile_of_the_device(current, name, overwrite, expected):
    assert save_target(A, current, ENTRIES, USERS, name, overwrite) == expected


@pytest.mark.parametrize('current, name, overwrite, reason', [
    ('generic-lfp', None, False, 'name_missing'),
    ('shared', None, False, 'name_missing'),
    ('generic-lfp', 'schema', False, 'name_invalid'),
    ('generic-lfp', '../escape', False, 'name_invalid'),
    ('generic-lfp', 'generic-lfp', False, 'name_packaged'),
    ('generic-lfp', 'generic-hybrid', False, 'name_packaged'),
    ('generic-lfp', 'shared', True, 'name_in_use'),
    ('generic-lfp', 'mine', False, 'name_exists'),
    ('shared', 'shared', False, 'shared_unconfirmed'),
    ('generic-hybrid', 'generic-hybrid', False, 'shared_unconfirmed'),
])
def test_an_edit_never_takes_a_name_of_the_standard_or_of_another_devices_profile(current, name, overwrite, reason):
    with pytest.raises(Rejected) as refused:
        save_target(A, current, ENTRIES, USERS, name, overwrite)
    assert refused.value.reason == reason


SCHEMA = {'$defs': {'Curve': {'type': 'object', 'additionalProperties': False, 'required': ['c_rate', 'efficiency'], 'properties': {
    'c_rate': {'type': 'array', 'minItems': 2, 'items': {'type': 'number'}},
    'efficiency': {'type': 'array', 'minItems': 2, 'items': {'type': 'number'}}}}},
    'type': 'object', 'additionalProperties': False, 'required': ['battery_model', 'curve'],
    'properties': {'battery_model': {'type': 'string', 'minLength': 1}, 'curve': {'$ref': '#/$defs/Curve'},
                   'capacity': {'anyOf': [{'type': 'number', 'exclusiveMinimum': 0}, {'type': 'null'}]},
                   'unit': {'enum': ['W', 'A']}}}
GOOD = {'battery_model': 'x', 'curve': {'c_rate': [0.1, 1], 'efficiency': [0.9, 0.8]}, 'capacity': None}


def test_a_document_that_fits_the_schema_has_no_problems():
    assert schema_problems(SCHEMA, GOOD) == []
    assert schema_problems(SCHEMA, {**GOOD, 'capacity': 5000, 'unit': 'W'}) == []


@pytest.mark.parametrize('change, path, code', [
    ({'battery_model': ''}, 'battery_model', 'length'),
    ({'battery_model': 7}, 'battery_model', 'type'),
    ({'curve': {'c_rate': [0.1], 'efficiency': [0.9, 0.8]}}, 'curve.c_rate', 'length'),
    ({'curve': {'c_rate': [0.1, 'x'], 'efficiency': [0.9, 0.8]}}, 'curve.c_rate[1]', 'type'),
    ({'curve': {'c_rate': [0.1, 1]}}, 'curve.efficiency', 'required'),
    ({'curve': {'c_rate': [0.1, 1], 'efficiency': [0.9, 0.8], 'extra': 1}}, 'curve', 'unknown_field'),
    ({'capacity': 0}, 'capacity', 'range'),
    ({'capacity': True}, 'capacity', 'type'),
    ({'unit': 'kW'}, 'unit', 'enum'),
    ({'capacity': float('nan')}, 'capacity', 'type'),
])
def test_schema_problems_name_the_field_and_a_fixed_code_but_never_the_submitted_value(change, path, code):
    problems = schema_problems(SCHEMA, {**GOOD, **change})
    assert {'path': path, 'code': code} in problems
    assert 'kW' not in str(problems) and "'x'" not in str(problems)


def test_unknown_top_level_keys_are_reported_without_naming_them():
    assert schema_problems(SCHEMA, {**GOOD, 'private_key': 1}) == [{'path': '', 'code': 'unknown_field'}]


def test_the_revision_follows_the_content_not_the_key_order():
    assert revision({'a': 1, 'b': [1, 2]}) == revision({'b': [1, 2], 'a': 1})
    assert revision({'a': 1}) != revision({'a': 2})


PROFILE = {'profile_id': 'mine', 'heat_pump_type': 'air_to_water', 'provenance': {'source': 'me', 'quality': 'user_supplied'},
           'thermal_max_points': [{'outdoor_temperature_c': 7, 'delivery_temperature_c': 35, 'thermal_power_w': 6000}],
           'cop_points': [{'outdoor_temperature_c': 7, 'delivery_temperature_c': 35, 'cop': 4.1},
                          {'outdoor_temperature_c': 2, 'delivery_temperature_c': 35, 'cop': 3.4}]}


def test_a_complete_heat_pump_profile_has_no_problems():
    assert heat_pump_problems(PROFILE) == []


@pytest.mark.parametrize('change, path, code', [
    ({'cop_points': [{'outdoor_temperature_c': 7, 'delivery_temperature_c': 35, 'cop': 0}]}, 'cop_points[0].cop', 'range'),
    ({'cop_points': PROFILE['cop_points'] + [PROFILE['cop_points'][0]]}, 'cop_points[2]', 'duplicate'),
    ({'cop_points': [{'outdoor_temperature_c': 7, 'delivery_temperature_c': None, 'cop': 3}]}, 'cop_points[0]', 'type'),
    ({'cop_points': []}, 'cop_points', 'length'),
    ({'thermal_max_points': []}, 'thermal_max_points', 'length'),
    ({'heat_pump_type': 'magic'}, 'heat_pump_type', 'enum'),
    ({'profile_id': ' '}, 'profile_id', 'length'),
])
def test_heat_pump_problems_find_what_eos_would_refuse(change, path, code):
    assert {'path': path, 'code': code} in heat_pump_problems({**PROFILE, **change})


ENTRIES_041 = {'generic-lfp': {'source': 'package', 'packaged': True}, 'mine': {'source': 'user', 'packaged': False}}
ENTRIES_EV = {**ENTRIES_041, 'generic-ev': {'source': 'package', 'packaged': True}}


def test_a_vehicle_gets_the_vehicle_standard_only_where_eos_ships_it():
    # EOS 0.4.1 has none: it applies the house battery profile to a vehicle, and so does the editor.
    assert vehicle_standard(ENTRIES_041) is None
    assert default_profile('electric_vehicle', ENTRIES_041) == 'generic-lfp'
    assert vehicle_standard(ENTRIES_EV) == 'generic-ev'
    assert default_profile('electric_vehicle', ENTRIES_EV) == 'generic-ev'


def test_a_user_profile_named_like_the_vehicle_standard_is_not_the_packaged_standard():
    entries = {**ENTRIES_041, 'generic-ev': {'source': 'user', 'packaged': False}}
    assert vehicle_standard(entries) is None
    assert default_profile('electric_vehicle', entries) == 'generic-lfp'


def test_batteries_and_inverters_keep_their_packaged_default_whatever_the_vehicle_has():
    assert default_profile('battery', ENTRIES_EV) == 'generic-lfp'
    assert default_profile('inverter', ENTRIES_EV) == 'generic-hybrid'


def _point(outdoor, delivery, heat, electric, **extra):
    return {'outdoor_temperature_c': outdoor, 'delivery_temperature_c': delivery, 'thermal_power_w': heat, 'electric_power_w': electric, **extra}


def test_operating_points_are_grouped_by_temperature_pair_and_sorted():
    view = operating_point_view({'operating_points': [
        _point(7, 35, 4000, 1000), _point(-7, 35, 3000, 1200, point_id='a'), _point(7, 35, 2000, 400), _point(-7, 45, 2800, 1400)]})
    assert [(entry['outdoor_c'], entry['delivery_c']) for entry in view['series']] == [(-7, 35), (-7, 45), (7, 35)]
    assert [point['heat_w'] for point in view['series'][2]['points']] == [2000, 4000]
    assert view['count'] == 4 and view['skipped'] == 0 and view['heat_max_w'] == 4000
    assert view['delivery_varies'] is True


def test_operating_point_cop_is_heat_over_electric_power():
    view = operating_point_view({'operating_points': [_point(7, 35, 3000, 1000), _point(7, 35, 1000, 500)]})
    assert [point['cop'] for point in view['series'][0]['points']] == [2.0, 3.0]
    assert (view['cop_min'], view['cop_max']) == (2.0, 3.0)
    assert view['delivery_varies'] is False


def test_unusable_operating_points_are_skipped_and_counted():
    view = operating_point_view({'operating_points': [
        _point(7, 35, 3000, 1000), _point(7, 35, 3000, 0), _point(7, 35, 3000, -5), _point(7, 35, -1, 500),
        _point(7, 35, float('nan'), 500), _point(float('inf'), 35, 3000, 500), _point(7, 35, None, 500), 'x', {'outdoor_temperature_c': 1}]})
    assert (view['count'], view['skipped']) == (1, 8)
    assert len(view['series']) == 1


def test_operating_point_view_is_none_without_a_valid_point():
    assert operating_point_view(None) is None
    assert operating_point_view({'cop_points': []}) is None
    assert operating_point_view({'operating_points': []}) is None
    assert operating_point_view({'operating_points': 'x'}) is None
    assert operating_point_view({'operating_points': [_point(7, 35, 3000, 0)]}) is None
