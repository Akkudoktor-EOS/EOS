"""Why the vehicle goal or charging limits go to EOS, and which plan decision releases charging."""
from datetime import timedelta
import logging
from types import SimpleNamespace

import pytest

from custom_components.eos_energiezentrale.bridge.eos_sync import goal_reason, profile_changes
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from helpers.common import NOW
import helpers.controller as requirements

DEPARTURE = NOW + timedelta(hours=8)


def app(**values):
    defaults = dict(goal=(80, DEPARTURE), goal_at=NOW, vehicle_connected=True, soc_mode='vehicle',
                    vehicle_profile=(3680, 1380, (0., 1.), True))
    return SimpleNamespace(**{**defaults, **values})


@pytest.mark.parametrize('values, desired, reason', [
    ({}, (80, DEPARTURE), 'unchanged'),
    ({'goal_at': None}, (80, DEPARTURE), 'unconfirmed'),
    ({'goal': None}, (80, DEPARTURE), 'set'),
    ({}, (90, DEPARTURE), 'changed:target'),
    ({}, (90, DEPARTURE + timedelta(days=1)), 'changed:target,departure'),
    ({'vehicle_connected': False}, None, 'cleared:vehicle_disconnected'),
    ({'soc_mode': 'none'}, None, 'cleared:soc_unavailable'),
    # A wallbox reading without power (e.g. a read timeout) makes the profile inactive.
    ({'vehicle_profile': (3680, 1380, (0.,), False)}, None, 'cleared:profile_inactive'),
    ({}, None, 'cleared:no_departure'),
])
def test_the_goal_reason_names_what_changed_without_values(values, desired, reason):
    assert goal_reason(app(**values), desired, False) == reason
    assert goal_reason(app(**values), desired, True) == 'retry'


def test_the_profile_changes_name_the_changed_limits():
    active = (3680, 1380, (0., 1.), True)
    assert profile_changes(None, active) == ['unconfirmed']
    assert profile_changes(active, active) == []
    assert profile_changes(active, (3680, 1380, (0.,), False)) == ['rates', 'active']
    assert profile_changes(active, (5750, 1380, (0., 1.), True)) == ['maximum']


@pytest.fixture
def case():
    case = requirements.ControllerCase()
    case.setUp()
    try:
        yield case
    finally:
        case.doCleanups()


def test_the_plan_decision_is_logged_once_per_change(case, caplog):
    case.config.daily = daily_settings({'schedule': 'once', 'departure': DEPARTURE.isoformat(), 'target_soc': 70}, 20)
    case.app.set_armed(True)
    with caplog.at_level(logging.INFO, logger='custom_components.eos_energiezentrale.energy.control.controller'):
        for offset in (0, 20, 134, 160):
            now = NOW + timedelta(seconds=offset)
            # EOS computes a new plan once, two minutes after the goal; until then it waits.
            case.eos.plan.return_value = case.plan(NOW if offset < 134 else NOW + timedelta(seconds=134))
            case.ha.states.return_value = case.states(when=now)
            case.app.tick(now, offset)
    decisions = [record.getMessage() for record in caplog.records if record.getMessage().startswith('Vehicle plan decision')]
    # First waiting for a plan newer than the goal, then ready with the planned grid charge.
    assert len(decisions) == 2
    assert 'state=plan_pending' in decisions[0]
    assert decisions[1].startswith('Vehicle plan decision: state=ready order=GRID_SUPPORT_IMPORT factor=0.5 since=')
    assert f'plan={(NOW + timedelta(seconds=134)).isoformat()}' in decisions[1]
