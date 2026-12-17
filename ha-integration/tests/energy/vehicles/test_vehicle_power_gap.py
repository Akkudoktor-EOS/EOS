"""A short gap in the wallbox power reading does not end a running plan-based charge."""
from dataclasses import replace

import pytest

from custom_components.eos_energiezentrale.energy.control.controller import (
    VEHICLE_POWER_GAP_S, WALLBOX_READ_HOLD_S,
)

from helpers.controller import case, plan_charging, tick


def test_one_missing_power_reading_keeps_the_eos_goal_and_the_plan(case):
    charging = plan_charging(case)
    view = tick(case, 145, replace(charging, watts=None))
    # No charge command without the reading, but goal, limits and plan stay valid.
    case.box.charge.assert_not_called()
    case.eos.set_vehicle_goal.assert_not_called()
    assert view['vehicle_planning'] is None
    assert view['vehicle_limits']['confirmed'] is True
    paused = replace(charging, enabled=False, watts=0, status='connected')
    # Charging resumes from the existing plan instead of waiting for EOS to replan.
    for seconds in (150, 160):
        view = tick(case, seconds, paused)
        assert view['vehicle_planning'] is None
    case.box.charge.assert_called()
    case.eos.set_vehicle_goal.assert_not_called()


def test_a_lasting_power_gap_still_marks_the_vehicle_not_ready(case):
    charging = plan_charging(case)
    missing = replace(charging, watts=None)
    # The first WALLBOX_READ_HOLD_S hold the last reading; the power gap starts afterwards.
    start = 140 + WALLBOX_READ_HOLD_S + 1
    for seconds in (145, start, start + 60, start + VEHICLE_POWER_GAP_S):
        tick(case, seconds, missing)
    case.eos.set_vehicle_goal.assert_not_called()
    view = tick(case, start + VEHICLE_POWER_GAP_S + 10, missing)
    case.eos.set_vehicle_goal.assert_called_once_with('ev1', 0, None)
    assert view['vehicle_limits']['confirmed'] is False or view['vehicle_limits']['profile'][-1] is False


@pytest.mark.parametrize('change', [{'status': 'disconnected'}, {'maximum': 10}])
def test_a_real_change_is_never_hidden_by_the_gap(case, change):
    charging = plan_charging(case)
    tick(case, 145, replace(charging, watts=None, **change))
    assert case.app.vehicle_profile[-1] is False or case.app.vehicle_profile[0] != 16 * 3 * 230
