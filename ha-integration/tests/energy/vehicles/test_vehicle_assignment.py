"""Assignment of vehicles to wallboxes, guest vehicles and charging without a vehicle SoC."""
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.eos_energiezentrale.energy.vehicles.assignment import (
    GUEST, Assignments, checked_window, connected_state,
)
from helpers.common import NOW


def at(seconds):
    return NOW + timedelta(seconds=seconds)


def two_cars(**sensors):
    return {'tesla': {'name': 'Tesla', 'connected_entity': sensors.get('tesla', '')},
            'zoe': {'name': 'Zoe', 'connected_entity': sensors.get('zoe', '')}}


def plug(assignments, seconds, plugged, **connected):
    assignments.observe(at(seconds), plugged, connected)


def started(cars, points, *, plugged=None, connected=None, window=300):
    """An assignment that has seen every wallbox unplugged and every vehicle sensor off."""
    assignments = Assignments(cars, points, window)
    sensors = {car: False for car, value in cars.items() if value.get('connected_entity')}
    plug(assignments, -60, {point: False for point in points}, **sensors)
    if plugged:
        plug(assignments, -60, plugged, **(connected or {}))
    return assignments


def test_a_single_vehicle_is_always_assigned_but_a_guest_can_be_chosen_until_unplugged():
    assignments = started({'car': {'name': 'Auto'}}, {'car': 'car'})
    assert assignments.view('car')['vehicle'] == 'car' and assignments.view('car')['source'] == 'single'
    plug(assignments, 0, {'car': True})
    assert assignments.vehicle('car') == 'car'
    assignments.choose('car', GUEST, at(10))
    assert assignments.view('car')['source'] == 'manual' and assignments.vehicle('car') == GUEST
    plug(assignments, 20, {'car': True})
    assert assignments.vehicle('car') == GUEST
    plug(assignments, 30, {'car': False})
    assert assignments.vehicle('car') == 'car'


def test_a_guest_chosen_before_plugging_in_applies_to_that_plug_in_only():
    assignments = started({'car': {'name': 'Auto'}}, {'car': 'car'})
    assignments.choose('car', GUEST, at(0))
    plug(assignments, 10, {'car': True})
    assert assignments.vehicle('car') == GUEST
    plug(assignments, 20, {'car': False})
    plug(assignments, 30, {'car': True})
    assert assignments.vehicle('car') == 'car'


def test_the_vehicle_whose_sensor_switches_on_within_the_window_is_assigned():
    assignments = started(two_cars(tesla='binary_sensor.tesla', zoe='binary_sensor.zoe'), {'tesla': 'tesla'})
    plug(assignments, 0, {'tesla': True})
    # The window is still open: a provisional result can still change.
    assert assignments.view('tesla')['pending'] is True
    plug(assignments, 120, {'tesla': True}, zoe=True)
    assert assignments.vehicle('tesla') == 'zoe'
    assert assignments.view('tesla')['source'] == 'sensor'
    plug(assignments, 301, {'tesla': True})
    assert assignments.view('tesla')['pending'] is False
    # A report after the window does not change the decision of this plug-in.
    plug(assignments, 400, {'tesla': True}, tesla=True)
    assert assignments.vehicle('tesla') == 'zoe'


def test_a_vehicle_that_plugged_in_before_the_wallbox_reported_it_counts_as_well():
    assignments = started(two_cars(tesla='binary_sensor.tesla', zoe='binary_sensor.zoe'), {'tesla': 'tesla'})
    plug(assignments, 0, {'tesla': False}, zoe=True)
    plug(assignments, 200, {'tesla': True})
    assert assignments.vehicle('tesla') == 'zoe'


def test_the_window_is_configurable():
    assignments = started(two_cars(tesla='binary_sensor.tesla', zoe='binary_sensor.zoe'), {'tesla': 'tesla'}, window=60)
    plug(assignments, 0, {'tesla': True})
    plug(assignments, 120, {'tesla': True}, zoe=True)
    # Zoe reported too late for a match, but the Tesla's sensor still excludes the Tesla.
    assert assignments.vehicle('tesla') == 'zoe'
    assert assignments.view('tesla')['source'] == 'exclusion'
    late = started(two_cars(tesla='binary_sensor.tesla', zoe='binary_sensor.zoe'), {'tesla': 'tesla'}, window=60)
    plug(late, 0, {'tesla': True})
    plug(late, 120, {'tesla': True}, zoe=True, tesla=True)
    assert late.vehicle('tesla') == 'tesla' and late.view('tesla')['source'] == 'default'
    for value in (29, 3601, True, '300', None):
        with pytest.raises(ValueError):
            checked_window(value)


def test_two_vehicles_within_the_window_are_ambiguous_and_show_no_vehicle():
    assignments = started(two_cars(tesla='binary_sensor.tesla', zoe='binary_sensor.zoe'), {'tesla': 'tesla'})
    plug(assignments, 0, {'tesla': True}, tesla=True, zoe=True)
    plug(assignments, 301, {'tesla': True})
    assert assignments.vehicle('tesla') is None
    assert assignments.view('tesla')['source'] == 'ambiguous'
    assignments.choose('tesla', 'zoe', at(302))
    assert assignments.vehicle('tesla') == 'zoe'
    assignments.choose('tesla', None, at(303))
    assert assignments.vehicle('tesla') is None


def test_a_vehicle_reported_as_not_connected_is_excluded():
    assignments = started(two_cars(tesla='binary_sensor.tesla'), {'tesla': 'tesla'})
    plug(assignments, 0, {'tesla': True}, tesla=False)
    assert assignments.vehicle('tesla') == 'zoe'
    assert assignments.view('tesla')['source'] == 'exclusion'


def test_without_sensors_the_default_vehicle_applies_and_another_wallbox_takes_the_other_vehicle():
    cars = two_cars()
    assignments = started(cars, {'tesla': 'tesla', 'zoe': 'zoe'})
    plug(assignments, 0, {'tesla': True, 'zoe': False})
    assert assignments.vehicle('tesla') == 'tesla'
    assert assignments.view('tesla')['source'] == 'default'
    plug(assignments, 400, {'tesla': True, 'zoe': True})
    assert assignments.vehicle('zoe') == 'zoe'


def test_without_a_default_vehicle_an_open_choice_stays_unassigned():
    cars = {**two_cars(), 'id3': {'name': 'ID.3'}}
    assignments = started(cars, {'box': None})
    plug(assignments, 0, {'box': True})
    assert assignments.vehicle('box') is None
    assert assignments.view('box')['source'] == 'unassigned'


def test_choosing_a_vehicle_assigned_elsewhere_moves_it():
    assignments = started(two_cars(), {'tesla': 'tesla', 'zoe': 'zoe'})
    plug(assignments, 0, {'tesla': True, 'zoe': True})
    assert (assignments.vehicle('tesla'), assignments.vehicle('zoe')) == ('tesla', 'zoe')
    assignments.choose('zoe', 'tesla', at(10))
    assert assignments.vehicle('zoe') == 'tesla'
    assert assignments.vehicle('tesla') is None
    assert assignments.view('tesla')['source'] == 'unassigned'
    with pytest.raises(ValueError):
        assignments.choose('zoe', 'unknown', at(11))
    with pytest.raises(ValueError):
        assignments.choose('missing', GUEST, at(11))


def test_the_assignment_survives_a_restart():
    cars = two_cars(tesla='binary_sensor.tesla', zoe='binary_sensor.zoe')
    assignments = started(cars, {'tesla': 'tesla'})
    plug(assignments, 0, {'tesla': True}, zoe=True)
    plug(assignments, 301, {'tesla': True})
    saved = json.loads(json.dumps(assignments.state()))
    restored = Assignments(cars, {'tesla': 'tesla'}, 300, saved)
    plug(restored, 400, {'tesla': True}, zoe=True, tesla=False)
    assert restored.vehicle('tesla') == 'zoe'
    # A removed vehicle is not restored.
    reduced = Assignments({'tesla': cars['tesla']}, {'tesla': 'tesla'}, 300, saved)
    assert reduced.vehicle('tesla') is None
    assert Assignments(cars, {'tesla': 'tesla'}, 300, {'points': 'invalid'}).vehicle('tesla') is None


def test_a_wallbox_already_plugged_in_at_startup_uses_the_fallback_at_once():
    assignments = Assignments(two_cars(), {'tesla': 'tesla'}, 300)
    plug(assignments, 0, {'tesla': True})
    assert assignments.vehicle('tesla') == 'tesla'
    assert assignments.view('tesla')['pending'] is False


@pytest.mark.parametrize('value,expected', [('on', True), ('off', False), ('Connected', True), ('disconnected', False),
                                            ('unknown', None), (None, None)])
def test_connected_states(value, expected):
    assert connected_state({'binary_sensor.car': {'state': value}}, 'binary_sensor.car') is expected
    assert connected_state({}, '') is None


# Controller: charging without a vehicle SoC.

@pytest.fixture
def control():
    from helpers.controller import ControllerCase
    fixture = ControllerCase()
    fixture.setUp()
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def tick(control, seconds, *, soc=.4, grid=0):
    now = at(seconds)
    rows = control.states(soc=soc, grid=grid, when=now)
    if soc is None:
        rows.pop('sensor.soc')
    control.ha.states.return_value = rows
    control.app.tick(now, seconds)
    return control.app.snapshot(now)


def test_a_guest_vehicle_charges_fast_without_a_soc_and_gets_no_eos_goal(control):
    from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
    departure = NOW + timedelta(hours=4)
    control.config.daily = daily_settings({'fast': True, 'schedule': 'once', 'departure': departure.isoformat(),
                                           'target_soc': 70}, 20)
    control.app.set_armed(True)
    tick(control, 0)
    control.app.assign_vehicle(None, GUEST, at(1))
    snapshot = tick(control, 2)
    view = snapshot['assignment']
    assert view['vehicle'] == GUEST and view['soc_source'] == 'none' and view['plan_available'] is False
    assert snapshot['live']['car_soc'] is None
    # The vehicle's own SoC sensor no longer applies to the guest.
    assert control.app.config.options['car_soc_entity'] == ''
    control.box.charge.assert_called()
    assert control.app.vehicle_planning_state(at(2)) is None
    tick(control, 40)
    # The goal of the vehicle is withdrawn from EOS for the guest.
    control.eos.set_vehicle_goal.assert_called_with('ev1', 0, None)
    assert control.app.goal is None
    control.app.assign_vehicle(None, 'auto', at(41))
    snapshot = tick(control, 42)
    assert snapshot['assignment']['vehicle'] == 'vehicle'
    assert snapshot['live']['car_soc'] == pytest.approx(40)


def test_pv_charging_without_a_soc_has_no_target_limit(control):
    from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
    control.config.daily = daily_settings({'pv': True, 'pv_target_soc': 10}, 20)
    control.config.options['car_soc_entity'] = ''
    control.app.home_car['car_soc_entity'] = ''
    control.app.set_armed(True)
    control.app.regulate_car = Mock()
    tick(control, 0, soc=None, grid=-4000)
    assert control.app.soc_mode == 'none'
    # (box, live, planned W, PV charging, ...): PV charging is requested above the PV target.
    planned, pv = control.app.regulate_car.call_args.args[2:4]
    assert (planned, pv) == (0, True)


def test_a_configured_but_missing_soc_still_blocks_charging(control):
    from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
    control.config.daily = daily_settings({'fast': True}, 20)
    control.app.set_armed(True)
    tick(control, 0, soc=None)
    assert control.app.soc_mode == 'sensor'
    control.box.charge.assert_not_called()


def test_invalid_choices_are_rejected(control):
    from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
    for point, choice in ((None, 'unknown'), (None, 3), ('other', GUEST)):
        with pytest.raises(BackendError):
            control.app.assign_vehicle(point, choice, NOW)


# Fleet: a vehicle without its own wallbox.

def fleet_rows():
    from helpers.controller import definitions
    first = definitions()[0]
    return [first, {'id': 'zoe', 'name': 'Zoe', 'soc_entity': 'sensor.soc_zoe', 'connected_entity': 'binary_sensor.zoe',
                    'capacity_wh': 52000, 'wallbox_type': 'none'}]


def test_vehicle_rows_without_a_wallbox_are_vehicles_but_no_charging_points():
    from helpers.common import DEFAULTS
    from custom_components.eos_energiezentrale.energy.control.fleet import vehicle_options
    options = {**DEFAULTS, 'vehicles': json.dumps(fleet_rows())}
    assert [identity for identity, _ in vehicle_options(options)] == ['first']
    rows = vehicle_options(options, include_vehicles=True)
    assert [identity for identity, _ in rows] == ['first', 'zoe']
    assert rows[1][1]['car_connected_entity'] == 'binary_sensor.zoe'
    with pytest.raises(ValueError):
        vehicle_options({**DEFAULTS, 'vehicles': json.dumps(fleet_rows()[1:])})
    broken = fleet_rows()
    broken[1]['connected_entity'] = 'not an entity'
    with pytest.raises(ValueError):
        vehicle_options({**DEFAULTS, 'vehicles': json.dumps(broken)})


def test_a_vehicle_without_wallbox_is_detected_at_the_wallbox_and_brings_its_soc_and_capacity():
    from helpers.common import DEFAULTS
    from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
    from helpers.common import temporary_project_directory
    from helpers.controller import LocalHA
    with temporary_project_directory() as directory:
        options = {**DEFAULTS, 'vehicles': json.dumps(fleet_rows()), 'heat_entity': ''}
        ha = LocalHA(options)
        ha.rows['sensor.soc_zoe'] = {**ha.rows['sensor.soc_first'], 'state': '.7'}
        ha.rows['binary_sensor.zoe'] = {**ha.rows['sensor.soc_first'], 'state': 'off'}
        ha.rows['sensor.first_status'] = {**ha.rows['sensor.first_status'], 'state': 'disconnected'}
        app = create_controller(ha, options, directory)
        app.config.eos = Mock()
        app.config.eos.plan.return_value = {}
        app.config.eos.solution.return_value = {}
        app.tick(NOW, 0)
        ha.rows['sensor.first_status']['state'] = 'connected'
        ha.rows['binary_sensor.zoe']['state'] = 'on'
        app.tick(at(30), 30)
        snapshot = app.snapshot(at(30))
        vehicle = snapshot['vehicles'][0]
        assert vehicle['assignment']['vehicle'] == 'zoe' and vehicle['assignment']['source'] == 'sensor'
        assert vehicle['assignment']['name'] == 'Zoe'
        assert vehicle['live']['car_soc'] == pytest.approx(70)
        assert app.config.options['capacity_wh'] == 52000
        assert app.vehicle_capacity() == 52000
        stored = json.loads((directory / 'assignment.json').read_text(encoding='utf-8'))
        assert stored['points']['first']['vehicle'] == 'zoe'
        # The assignment is restored after a restart.
        restored = create_controller(ha, options, directory)
        restored.config.eos = app.config.eos
        restored.tick(at(60), 60)
        assert restored.snapshot(at(60))['vehicles'][0]['assignment']['vehicle'] == 'zoe'


def test_the_wallbox_soc_serves_a_guest_vehicle():
    from custom_components.eos_energiezentrale.energy.plugins.generic_wallbox import GenericWallbox
    params = {'power': 'sensor.power', 'status': 'sensor.status', 'enable': 'switch.enable',
              'current': 'number.current', 'phases': 'number.phases', 'soc': 'sensor.box_soc'}
    driver = GenericWallbox(None, params)
    assert 'car_soc' in driver.measurement_keys

    def row(value, unit=None, **attributes):
        return {'state': str(value), 'attributes': {**attributes, **({'unit_of_measurement': unit} if unit else {})},
                'last_reported': NOW.isoformat(), 'last_updated': NOW.isoformat()}
    states = {'sensor.power': row(0, 'W'), 'sensor.status': row('connected'), 'switch.enable': row('off'),
              'number.current': row(6, 'A', step=1, max=16), 'number.phases': row(3), 'sensor.box_soc': row(55, '%')}
    reading = driver.read(states, NOW)
    assert reading.measurements['car_soc'].value == 55
    states['sensor.status'] = row('disconnected')
    assert driver.read(states, NOW).measurements['car_soc'].value is None
    assert 'car_soc' not in GenericWallbox(None, {**params, 'soc': ''}).measurement_keys


def test_the_eos_vehicle_capacity_is_only_written_when_given():
    from custom_components.eos_energiezentrale.energy.adapters import eos_api
    eos = eos_api.EOS('http://eos', 10)
    with pytest.raises(ValueError):
        eos.set_vehicle_charging_limits('ev1', 11000, 1380, (0., 1.), True, capacity_wh=10)
    with pytest.raises(ValueError):
        eos.set_vehicle_charging_limits('ev1', 11000, 1380, (0., 1.), True, capacity_wh=True)
    calls = []
    device = {'capacity_wh': 77000, 'max_charge_power_w': 11000, 'min_charge_power_w': 1380, 'charge_rates': [0., 1.]}

    def request(url, method='GET', payload=None):
        calls.append((method, payload))
        if method == 'PUT':
            device.update(payload['ev1'])
        return {'devices': {'electric_vehicles': {'ev1': dict(device)}}}
    original = eos_api.request
    eos_api.request = request
    try:
        eos.set_vehicle_charging_limits('ev1', 11000, 1380, (0., 1.), True)
        assert [method for method, _ in calls] == ['GET']
        eos.set_vehicle_charging_limits('ev1', 11000, 1380, (0., 1.), True, capacity_wh=52000)
    finally:
        eos_api.request = original
    assert device['capacity_wh'] == 52000
