"""With automatic phase selection off, a switchable wallbox can be held on one or three phases."""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from custom_components.eos_energiezentrale.energy.sdk.contracts import WallboxReading
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from custom_components.eos_energiezentrale.energy.vehicles.limits import charging_profile, fixed_phases
from helpers.common import NOW
import helpers.controller as requirements

SWITCHING = SimpleNamespace(features=SimpleNamespace(phase_switching=True, optional_connection=True))
FIXED = SimpleNamespace(features=SimpleNamespace(phase_switching=False, optional_connection=True))


def box(phases=3, max_phases=3):
    return WallboxReading(0, 'connected', False, phases, 6, 1, 16, NOW, max_phases=max_phases, nominal_voltage=230)


def test_the_setting_accepts_one_three_or_none_and_defaults_to_keeping_the_wallbox():
    assert daily_settings({}, 20)['fixed_phases'] is None
    for value in (1, 3, None):
        assert daily_settings({'fixed_phases': value}, 20)['fixed_phases'] == value
    for value in (2, '1', True, 0):
        with pytest.raises(BackendError) as error:
            daily_settings({'fixed_phases': value}, 20)
        assert error.value.reason == 'out_of_range' and tuple(error.value.fields) == ('fixed_phases',)


def test_fixed_phases_apply_only_without_automatic_selection_on_a_switchable_wallbox():
    manual = {'phase_auto': False, 'fixed_phases': 1}
    assert fixed_phases(box(), SWITCHING, manual) == 1
    assert fixed_phases(box(), SWITCHING, {**manual, 'fixed_phases': 3}) == 3
    assert fixed_phases(box(), SWITCHING, {**manual, 'phase_auto': True}) is None
    assert fixed_phases(box(), SWITCHING, {**manual, 'fixed_phases': None}) is None
    assert fixed_phases(box(), FIXED, manual) is None
    # A single-phase connection is never asked for three phases.
    assert fixed_phases(box(1, 1), SWITCHING, {**manual, 'fixed_phases': 3}) == 1


def test_the_eos_profile_follows_the_fixed_phases():
    options = {'max_current_a': 16}
    one = charging_profile(box(3), SWITCHING, options, {'phase_auto': False, 'fixed_phases': 1}, True)
    three = charging_profile(box(1), SWITCHING, options, {'phase_auto': False, 'fixed_phases': 3}, True)
    assert (one[0], one[1]) == (16 * 230, 6 * 230)
    assert (three[0], three[1]) == (16 * 3 * 230, 6 * 3 * 230)
    # Without a choice the wallbox's current phases stay the basis.
    assert charging_profile(box(1), SWITCHING, options, {'phase_auto': False, 'fixed_phases': None}, True)[0] == 16 * 230


@pytest.fixture
def case():
    case = requirements.ControllerCase()
    case.setUp()
    case.box.features = SimpleNamespace(phase_switching=True, optional_connection=False)
    try:
        yield case
    finally:
        case.doCleanups()


def regulate(case, reading, seconds, grid=-9000, solar=12000):
    now = NOW + timedelta(seconds=seconds)
    fresh = replace(reading, sample=now)
    case.app.regulate_car(fresh, {'grid': grid, 'solar': solar, 'battery_discharge': 0},
                          0, True, now, seconds, case.states(when=now))
    return fresh


def test_a_large_surplus_keeps_a_wallbox_fixed_on_one_phase(case):
    case.config.daily = daily_settings({'pv': True, 'phase_auto': False, 'fixed_phases': 1}, 20)
    three = requirements.wallbox(watts=4140, status='charging', enabled=True, phases=3, amps=6)
    for seconds in (0, 100):
        fresh = regulate(case, three, seconds)
    case.box.phase.assert_called_with(1, fresh)
    case.box.phase.reset_mock()
    one = requirements.wallbox(watts=3680, status='charging', enabled=True, phases=1, amps=16)
    for seconds in (200, 300, 400):
        regulate(case, one, seconds)
    case.box.phase.assert_not_called()


def test_a_small_surplus_keeps_a_wallbox_fixed_on_three_phases(case):
    case.config.daily = daily_settings({'pv': True, 'phase_auto': False, 'fixed_phases': 3}, 20)
    one = requirements.wallbox(watts=1380, status='charging', enabled=True, phases=1, amps=6)
    for seconds in (0, 100):
        fresh = regulate(case, one, seconds, grid=-4000, solar=6000)
    case.box.phase.assert_called_with(3, fresh)


def test_without_a_choice_the_wallbox_keeps_its_phases(case):
    case.config.daily = daily_settings({'pv': True, 'phase_auto': False}, 20)
    one = requirements.wallbox(watts=3680, status='charging', enabled=True, phases=1, amps=16)
    for seconds in (0, 100, 200):
        regulate(case, one, seconds)
    case.box.phase.assert_not_called()


def test_a_single_phase_vehicle_stays_on_one_phase_despite_a_fixed_three(case):
    case.config.daily = daily_settings({'pv': True, 'phase_auto': False, 'fixed_phases': 3}, 20)
    case.config.options['max_phases'] = case.app.input_options['max_phases'] = 1
    one = requirements.wallbox(watts=3680, status='charging', enabled=True, phases=1, amps=16)
    for seconds in (0, 100, 200):
        regulate(case, one, seconds)
    case.box.phase.assert_not_called()
