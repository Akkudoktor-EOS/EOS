"""Charging as late as possible: grid charging waits for the latest start, PV surplus does not."""
from datetime import timedelta
import logging
from zoneinfo import ZoneInfo

import pytest

from custom_components.eos_energiezentrale.energy.control.charge_plans import selected_late, validate_plans
from custom_components.eos_energiezentrale.energy.sdk.values import instant
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from custom_components.eos_energiezentrale.energy.control.late_charging import (
    BUFFER_S, MARGIN, LateCharging, charge_power, latest_start,
)
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from helpers.common import NOW
import helpers.controller as requirements


def test_the_latest_start_leaves_time_for_the_energy_a_reserve_and_the_buffer():
    departure = NOW + timedelta(hours=10)
    # 40 % of 50 kWh at 90 % efficiency with 7.36 kW.
    start = latest_start(40, 80, 50000, .9, 7360, departure)
    hours = 0.4 * 50000 / .9 / 7360 * MARGIN
    assert start == departure - timedelta(hours=hours, seconds=BUFFER_S)
    assert latest_start(80, 80, 50000, .9, 7360, departure) is None
    assert latest_start(40, 80, None, .9, 7360, departure) is None
    assert latest_start(40, 80, 50000, .9, None, departure) is None


def test_the_charging_power_prefers_the_vehicle_profile_and_assumes_one_phase_when_unknown():
    assert charge_power(9000, 16, 3) == 9000
    assert charge_power(None, 16, 3) == 16 * 230 * 3
    assert charge_power(None, 16, 1) == 16 * 230
    assert charge_power(None, 16, None) == 16 * 230
    assert charge_power(None, None, 3) is None


def test_the_decision_holds_then_latches_charging_until_the_goal_is_reached():
    late = LateCharging()
    departure, start = NOW + timedelta(hours=8), NOW + timedelta(hours=4)
    assert late.decide(True, 80, departure, 40, start, NOW) == 'hold'
    assert late.decide(True, 80, departure, 40, start, start) == 'charge'
    # Charging moves the latest start later; the decision stays on until the goal.
    later = start + timedelta(hours=1)
    assert late.decide(True, 80, departure, 60, later, start + timedelta(minutes=30)) == 'charge'
    assert late.decide(True, 80, departure, 80, None, start + timedelta(hours=2)) == 'off'
    # Another goal starts over; without a computable start nothing is held back.
    assert late.decide(True, 80, departure + timedelta(days=1), 40, later, start) == 'hold'
    assert late.decide(True, 80, departure, 40, None, NOW) == 'off'
    assert late.decide(False, 80, departure, 40, start, NOW) == 'off'


def test_a_goal_can_be_marked_late_and_only_the_selected_goal_decides():
    rows = [{'id': 'work', 'schedule': 'once', 'departure': (NOW + timedelta(hours=8)).isoformat(), 'late': True},
            {'id': 'trip', 'schedule': 'once', 'departure': (NOW + timedelta(days=2)).isoformat()}]
    checked = validate_plans(rows)
    assert [row['late'] for row in checked] == [True, False]
    settings = daily_settings({'charge_plans': checked}, 20)
    assert selected_late(settings, NOW, ZoneInfo('Europe/Berlin')) is True
    settings = daily_settings({'charge_plans': [{**checked[0], 'active': False}, checked[1]]}, 20)
    assert selected_late(settings, NOW, ZoneInfo('Europe/Berlin')) is False
    with pytest.raises(BackendError):
        validate_plans([{**rows[0], 'late': 'yes'}])


@pytest.fixture
def case():
    case = requirements.ControllerCase()
    case.setUp()
    try:
        yield case
    finally:
        case.doCleanups()


def run(case, departure, *, solar=0):
    """Two cycles with a confirmed goal and an EOS plan that charges from the grid."""
    case.config.daily = daily_settings({'charge_plans': [{'id': 'work', 'schedule': 'once', 'target_soc': 80,
                                                          'departure': departure.isoformat(), 'late': True}]}, 20)
    case.app.set_armed(True)
    for offset in (0, 134):
        now = NOW + timedelta(seconds=offset)
        states = case.states(when=now)
        states['sensor.pv'] = requirements.state(solar, when=now)
        case.box.read.return_value = requirements.wallbox()
        case.eos.plan.return_value = case.plan(now)
        case.ha.states.return_value = states
        case.app.tick(now, offset)
    return case.app.live['late_charging']


def test_grid_charging_planned_by_eos_waits_for_the_latest_start(case):
    # 40 % to 80 % of 77 kWh at 11 kW needs about four hours with reserve and buffer.
    late = run(case, NOW + timedelta(hours=12))
    assert late['state'] == 'hold'
    assert NOW + timedelta(hours=7) < instant(late['latest_start']) < NOW + timedelta(hours=9)
    case.box.charge.assert_not_called()


def test_after_the_latest_start_the_vehicle_charges_with_full_power(case):
    late = run(case, NOW + timedelta(hours=3))
    assert late['state'] == 'charge'
    amps, _ = case.box.charge.call_args.args
    # Full power: the maximum current up to the 11 kW limit of the plan (15.9 A on three phases).
    assert amps == pytest.approx(11000 / 690, abs=.1)


def test_the_late_charging_decision_is_logged_once_per_change_without_values(case, caplog):
    caplog.set_level(logging.INFO, 'custom_components.eos_energiezentrale')
    run(case, NOW + timedelta(hours=12))
    assert caplog.text.count('Vehicle late charging decision: state=hold') == 1
    run(case, NOW + timedelta(hours=3))
    assert caplog.text.count('Vehicle late charging decision: state=charge') == 1
    decisions = [record.getMessage() for record in caplog.records if 'late charging decision' in record.getMessage()]
    # Only the state: no target, SoC or latest start time.
    assert decisions == ['Vehicle late charging decision: state=hold', 'Vehicle late charging decision: state=charge']
