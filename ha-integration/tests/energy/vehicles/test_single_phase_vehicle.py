"""A vehicle with a single-phase on-board charger is planned and regulated on one phase."""
from dataclasses import replace
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from custom_components.eos_energiezentrale.energy.sdk.contracts import WallboxReading
from custom_components.eos_energiezentrale.energy.control.fleet import vehicle_options
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from custom_components.eos_energiezentrale.energy.vehicles.limits import (
    charging_profile, reported_box, vehicle_box,
)
from custom_components.eos_energiezentrale.flow.validation import validate_options

from helpers.common import DEFAULTS, NOW
import helpers.controller as requirements
from helpers.controller import definitions

SWITCHING = SimpleNamespace(phase_switching=True, optional_connection=True)
FIXED = SimpleNamespace(phase_switching=False, optional_connection=True)


def box(phases=3, **values):
    return WallboxReading(0, 'connected', False, phases, 6, 1, 16, NOW, max_phases=3, nominal_voltage=230, **values)


def test_the_eos_profile_offers_only_single_phase_power():
    daily = daily_settings({'phase_auto': True}, 20)
    options = {'max_current_a': 16, 'max_phases': 1}
    for driver in (SimpleNamespace(features=SWITCHING), SimpleNamespace(features=FIXED)):
        maximum, minimum, rates, active = charging_profile(box(), driver, options, daily, True)
        assert (maximum, minimum, active) == (16 * 230, 6 * 230, True)
        assert rates[-1] == 1 and rates[1] == pytest.approx(6 / 16)
    # Three-phase vehicles keep the full profile.
    assert charging_profile(box(), SimpleNamespace(features=SWITCHING), {'max_current_a': 16}, daily, True)[0] == 16 * 3 * 230


def test_a_wallbox_without_phase_switching_counts_the_one_phase_the_vehicle_uses():
    options = {'max_phases': 1}
    assert vehicle_box(box(), SimpleNamespace(features=FIXED), options).phases == 1
    switching = vehicle_box(box(), SimpleNamespace(features=SWITCHING), options)
    # A switchable wallbox reports its real phases; the regulation moves it to one.
    assert (switching.phases, switching.max_phases) == (3, 1)
    assert vehicle_box(box(), SimpleNamespace(features=FIXED), {}) == box()


@pytest.fixture
def case():
    case = requirements.ControllerCase()
    case.setUp()
    case.box.features = SimpleNamespace(phase_switching=True, optional_connection=False)
    case.config.daily = daily_settings({'pv': True, 'phase_auto': True}, 20)
    phases(case, 1)
    try:
        yield case
    finally:
        case.doCleanups()


def phases(case, value):
    # The controller regulates with the options resolved at start; a reconfiguration restarts it.
    case.config.options['max_phases'] = case.app.input_options['max_phases'] = value


def regulate(case, reading, seconds):
    now = NOW + timedelta(seconds=seconds)
    fresh = replace(reading, sample=now)
    case.app.regulate_car(fresh, {'grid': -9000, 'solar': 12000, 'battery_discharge': 0},
                          0, True, now, seconds, case.states(when=now))
    return fresh


def test_a_large_surplus_never_switches_a_single_phase_vehicle_to_three_phases(case):
    charging = requirements.wallbox(watts=3680, status='charging', enabled=True, phases=1, amps=16)
    for seconds in (0, 100, 200):
        regulate(case, charging, seconds)
    assert all(call.args[0] == 1 for call in case.box.phase.call_args_list)
    # The same surplus switches a three-phase vehicle (control case).
    phases(case, 3)
    for seconds in (300, 400):
        fresh = regulate(case, charging, seconds)
    case.box.phase.assert_called_with(3, fresh)


def test_a_wallbox_on_three_phases_is_moved_to_one(case):
    three = requirements.wallbox(watts=4140, status='charging', enabled=True, phases=3, amps=6)
    for seconds in (0, 100):
        fresh = regulate(case, three, seconds)
    case.box.phase.assert_called_with(1, fresh)


def test_the_option_accepts_one_or_three_phases_for_single_vehicles_and_vehicle_lists():
    validate_options({**DEFAULTS, 'max_phases': 1})
    with pytest.raises(ValueError):
        validate_options({**DEFAULTS, 'max_phases': 2})
    rows = definitions()
    rows[0]['max_phases'] = 1
    vehicles = dict(vehicle_options({**DEFAULTS, 'vehicles': json.dumps(rows)}))
    assert vehicles['first']['max_phases'] == 1
    assert vehicles['second'].get('max_phases', 3) == 3


def test_a_wallbox_without_phase_switching_gets_its_own_reading_with_the_command(case):
    """A single-phase vehicle on a wallbox that cannot switch: the regulation calculates
    for one phase, the plugin checks the command against the three phases it reported."""
    case.box.features = SimpleNamespace(phase_switching=False, optional_connection=False)
    departure = NOW + timedelta(hours=4)
    case.config.daily = daily_settings({'schedule': 'once', 'departure': departure.isoformat(),
                                        'target_soc': 70}, 20)
    case.app.set_armed(True)
    for offset in (0, 134):
        now = NOW + timedelta(seconds=offset)
        reading = replace(requirements.wallbox(), sample=now)
        case.box.read.return_value = reading
        case.eos.plan.return_value = case.plan(now)
        case.ha.states.return_value = case.states(when=now)
        case.app.tick(now, offset)
    amps, state = case.box.charge.call_args.args
    assert state == reading and state.phases == 3
    # Half of the power EOS plans with for this vehicle: 16 A on the one phase it uses.
    assert amps == 8 and case.app.commanded_car_w == 8 * 230
    case.box.phase.assert_not_called()


def test_only_the_narrowed_view_of_the_same_reading_gets_its_phases_back():
    fixed, single = SimpleNamespace(features=FIXED), {'max_phases': 1}
    raw = box()
    narrowed = vehicle_box(raw, fixed, single)
    assert narrowed.phases == 1 and reported_box(narrowed, raw, fixed, single) is raw
    assert reported_box(raw, raw, fixed, single) is raw
    assert reported_box(narrowed, None, fixed, single) is narrowed
    # Without a single-phase vehicle or with phase switching nothing is narrowed or restored.
    one_phase = box(phases=1)
    assert reported_box(one_phase, raw, fixed, {}) is one_phase
    assert reported_box(one_phase, raw, SimpleNamespace(features=SWITCHING), single) is one_phase
    # A different reading, e.g. after a real phase change of the wallbox, is never mixed in.
    assert reported_box(replace(narrowed, watts=100), raw, fixed, single).phases == 1
