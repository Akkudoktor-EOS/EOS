"""Fallback charging towards a goal while EOS delivers no plan ("Ersatzladen")."""
from datetime import timedelta
import logging

import pytest

from custom_components.eos_energiezentrale.energy.control.plan_fallback import (
    FALLBACK_AFTER_S, PlanFallback, charge_seconds, cheapest_now,
)
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from custom_components.eos_energiezentrale.energy.views.status import view_state
from helpers.common import NOW
import helpers.controller as requirements

HOUR = timedelta(hours=1)


def slots(*prices, start=NOW, step=HOUR):
    return [(start + step * index, start + step * (index + 1), price) for index, price in enumerate(prices)]


def test_the_charging_time_includes_the_reserve_of_the_latest_start():
    # 40 % to 80 % of 77 kWh at 11 kW: 2.8 h plus 15 % reserve.
    assert charge_seconds(40, 80, 77000, 1, 11000) == pytest.approx(2.8 * 3600 * 1.15)
    assert charge_seconds(80, 80, 77000, 1, 11000) == 0
    assert charge_seconds(None, 80, 77000, 1, 11000) is None
    assert charge_seconds(40, 80, 77000, 1, 0) is None


def test_only_the_cheapest_slots_before_the_departure_charge():
    departure = NOW + 6 * HOUR
    prices = slots(30, 30, 5, 5, 30, 30)
    assert cheapest_now(prices, NOW, departure, 2 * 3600) is False
    assert cheapest_now(prices, NOW + 2 * HOUR, departure, 2 * 3600) is True
    # Equal prices prefer the earlier slot; the buffer before the departure is not used.
    assert cheapest_now(slots(5, 5, 5, 5, 5, 5), NOW, departure, 3600) is True
    # Only the half hour of the last slot before the buffer counts.
    assert cheapest_now(slots(5, 5, 5, 5, 5, 1), NOW, departure, 1800) is False
    assert cheapest_now(slots(5, 5, 5, 5, 5, 1), NOW, departure, 3600) is True
    # Too few known slots for the charging time: the caller charges right away.
    assert cheapest_now(slots(5, 5), NOW, departure, 3 * 3600) is None


def test_the_decision_charges_without_prices_and_ends_at_the_goal():
    fallback = PlanFallback()
    departure = NOW + 6 * HOUR
    assert fallback.decide(True, 40, 80, departure, 3600, NOW) == 'charge'
    fallback.store_prices(slots(30, 5, 5, 5, 5, 5), 0)
    assert fallback.decide(True, 40, 80, departure, 3600, NOW) == 'wait'
    assert fallback.decide(True, 80, 80, departure, 3600, NOW) == 'off'
    assert fallback.prices is None
    assert fallback.decide(False, 40, 80, departure, 3600, NOW) == 'off'


@pytest.fixture
def case():
    case = requirements.ControllerCase()
    case.setUp()
    try:
        yield case
    finally:
        case.doCleanups()


# EOS plans normally first; from STALE on it keeps returning its last plan.
STALE = 200
LATER = STALE + FALLBACK_AFTER_S


def run(case, *, plan_age=2 * HOUR, prices=None, offsets=(0, 134, STALE, LATER - 300, LATER + 60)):
    """Cycles with a goal 12 h ahead; from STALE on EOS returns a plan of the given age."""
    case.config.daily = daily_settings({'charge_plans': [{'id': 'work', 'schedule': 'once', 'target_soc': 80,
                                                          'departure': (NOW + 12 * HOUR).isoformat()}]}, 20)
    if isinstance(prices, Exception):
        case.eos.electricity_prices.side_effect = prices
    else:
        case.eos.electricity_prices.return_value = [
            {'time': start.isoformat(), 'end': end.isoformat(), 'price_ct': price}
            for start, end, price in (prices or [])]
    case.app.set_armed(True)
    states = {}
    for offset in offsets:
        now = NOW + timedelta(seconds=offset)
        case.box.read.return_value = requirements.wallbox()
        case.eos.plan.return_value = case.plan(now - plan_age if offset >= STALE else now)
        case.ha.states.return_value = case.states(when=now)
        # Only the commands of the last cycle are checked.
        case.box.charge.reset_mock()
        case.app.tick(now, offset)
        states[offset] = case.app.live.get('plan_fallback')
    return states, view_state(case.app.snapshot(now), now)


def notice(view, code):
    return next((row for row in view['notices'] if row['code'] == code), None)


def test_without_a_new_eos_plan_the_vehicle_charges_in_the_cheapest_hours(case):
    states, view = run(case, prices=slots(5, 5, 5, 5, 30, 30, 30, 30, 30, 30, 30, 30))
    # The cached plan and EOS replanning cover the first quarter of an hour.
    assert states[LATER - 300] == 'off'
    assert states[LATER + 60] == 'charge'
    amps, _ = case.box.charge.call_args.args
    assert amps == pytest.approx(11000 / 690, abs=.1)
    assert notice(view, 'eos')['message'] == 'notice.eos_plan_stale'
    assert notice(view, 'eos')['details']['reason'] == 'plan_stale'
    fallback = notice(view, 'plan_fallback')
    assert (fallback['message'], fallback['severity']) == ('notice.plan_fallback_charge', 'warning')


def test_the_fallback_waits_for_cheaper_hours_before_the_departure(case):
    _, view = run(case, prices=slots(30, 30, 30, 30, 30, 30, 5, 5, 5, 5, 5, 5))
    assert case.app.live['plan_fallback'] == 'wait'
    case.box.charge.assert_not_called()
    assert notice(view, 'plan_fallback')['message'] == 'notice.plan_fallback_wait'


def test_without_prices_the_fallback_charges_right_away(case, caplog):
    caplog.set_level(logging.INFO, 'custom_components.eos_energiezentrale')
    _, view = run(case, prices=OSError('unreachable'))
    assert case.app.live['plan_fallback'] == 'charge'
    case.box.charge.assert_called()
    assert notice(view, 'plan_fallback')['message'] == 'notice.plan_fallback_no_prices'
    assert 'Vehicle plan fallback without prices: OSError' in caplog.text
    # Only the decision is logged: no SoC, goal or prices.
    decisions = [record for record in caplog.records if 'Vehicle plan fallback: state=' in record.getMessage()]
    assert [(record.levelname, record.getMessage()) for record in decisions] == [
        ('WARNING', 'Vehicle plan fallback: state=charge')]


def test_a_fresh_eos_plan_needs_no_fallback(case):
    _, view = run(case, plan_age=timedelta(0), prices=slots(5, 5, 5))
    assert case.app.live['plan_fallback'] == 'off'
    assert notice(view, 'plan_fallback') is None
    case.eos.electricity_prices.assert_not_called()


@pytest.mark.parametrize('reason', ['plan_stale', 'plan_incomplete'])
def test_the_eos_notice_names_why_the_plan_is_unusable(reason):
    data = {'errors': {'eos': 'PlanIncomplete'},
            'error_details': {'eos': {'exception': 'PlanIncomplete', 'reason': reason}}}
    assert notice(view_state(data, NOW), 'eos')['message'] == 'notice.eos_' + reason
    data['error_details']['eos']['reason'] = 'other'
    assert notice(view_state(data, NOW), 'eos')['message'] == 'notice.eos'
