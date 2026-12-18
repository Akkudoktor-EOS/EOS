"""The comparison vehicle follows the current goal and is corrected in its own hours."""
from contextlib import closing
from datetime import timedelta
import json
from zoneinfo import ZoneInfo

import pytest

from custom_components.eos_energiezentrale.energy.accounting.ledger import savings
from custom_components.eos_energiezentrale.energy.accounting.ledger import Accounting
from helpers.accounting import sample
from helpers.common import NOW, temporary_project_directory

PLUG = {'connected': True, 'soc': 16, 'target_soc': 80, 'capacity_wh': 77000, 'efficiency': .9, 'max_power_w': 11000}
NIGHT = {'solar': 0, 'grid': 500, 'house_total': 500}


def test_a_charge_plan_set_after_plug_in_changes_the_need_of_the_comparison_vehicle():
    model = savings.SavingsModel()
    model.interval(NIGHT, .05, 30, 8, None, {'car': (0, PLUG)}, '1|d')
    session = model.sessions['car']
    assert session['need_kwh'] == pytest.approx(64 * 770 / 1000 / .9)
    # Two minutes later the plan asks for 50 %: the SoC at plug-in stays 16 %.
    model.interval(NIGHT, .05, 30, 8, None, {'car': (0, {**PLUG, 'soc': 17, 'target_soc': 50})}, '1|d')
    assert session['start_soc'] == 16 and session['need_kwh'] == pytest.approx(34 * 770 / 1000 / .9)
    for _ in range(4):
        model.interval(NIGHT, 1, 30, 8, None, {'car': (0, {**PLUG, 'target_soc': 50})}, '2|d')
    assert session['baseline_kwh'] == pytest.approx(session['need_kwh'])


def test_unplugging_removes_the_excess_from_the_latest_simulated_hours_with_energy_and_cost():
    model = savings.SavingsModel()
    context = {**PLUG, 'soc': 20, 'capacity_wh': 50000, 'efficiency': 1.}
    hours = {}
    for slot, watts in (('1|d', 0), ('2|d', 0), ('3|d', 4000)):
        hours[slot] = model.interval(NIGHT, 1, 30, 8, None, {'car': (watts, context)}, slot)
    # 30 kWh needed: 11 + 11 + 8 kWh simulated, 4 kWh real.
    assert [hours[slot]['car_baseline_kwh'] for slot in hours] == pytest.approx([11, 11, 8])
    done = model.interval(NIGHT, 1, 30, 8, None, {'car': (0, {**context, 'connected': False})}, '4|d')
    corrections = {item['slot']: item for item in done['corrections']}
    # 26 kWh too much: all of hours 3 and 2, then 7 of hour 1.
    assert {slot: item['kwh'] for slot, item in corrections.items() if item['kwh']} == pytest.approx(
        {'3|d': -8, '2|d': -11, '1|d': -7})
    assert corrections['3|d']['eur'] == pytest.approx(-8 * .3)
    for slot, item in corrections.items():
        savings.correct(hours[slot], item)
    assert sum(hours[slot]['car_baseline_kwh'] for slot in hours) == pytest.approx(4)
    assert hours['2|d']['sim_load_kwh'] == pytest.approx(.5) and hours['2|d']['full_eur'] == pytest.approx(.15)
    # The simulated SoC follows the corrected energy: 4 kWh of 50 kWh after hour 1.
    assert hours['1|d']['soc']['car|sim'] == pytest.approx(28) and hours['3|d']['soc']['car|sim'] == pytest.approx(28)
    assert done['car_baseline_kwh'] == 0 and model.sessions == {}


def test_a_brief_unplug_report_or_missing_power_keeps_the_session():
    model = savings.SavingsModel()
    model.interval(NIGHT, .1, 30, 8, None, {'car': (0, PLUG)}, '1|d')
    away = model.interval(NIGHT, 1 / 60, 30, 8, None, {'car': (None, {**PLUG, 'connected': False})}, '1|d')
    assert 'corrections' not in away and 'car' in model.sessions
    model.interval(NIGHT, .1, 30, 8, None, {'car': (None, PLUG)}, '1|d')
    assert model.sessions['car']['away_s'] == 0
    # Neither plugged in nor charging: no session.
    other = savings.SavingsModel()
    other.interval(NIGHT, 1, 30, 8, None, {'car': (0, {'connected': None})}, '1|d')
    assert other.sessions == {}


def test_the_vehicle_soc_and_energy_are_reported_separately():
    model = savings.SavingsModel()
    first = model.interval(NIGHT, 1, 30, 8, None, {'car': (2000, {**PLUG, 'efficiency': 1.})}, '1|d')
    assert first['soc']['car|real'] == 16 and first['soc']['car|sim'] == pytest.approx(16 + 11 / 77 * 100)
    first.update(actual_eur=1., costs={'car': .6})
    view = savings.report(first)['compare']
    assert view['vehicle'] == pytest.approx({'real_kwh': 2., 'sim_kwh': 11., 'real_cost_eur': .6,
                                             'sim_cost_eur': first['full_eur'] - first['rest_eur'],
                                             'real_soc': 16, 'sim_soc': 16 + 11 / 77 * 100})
    assert view['other'] == pytest.approx({'real_cost_eur': .4, 'sim_cost_eur': first['rest_eur']})


def test_the_ledger_corrects_stored_hours_on_unplug_and_marks_open_sessions_provisional():
    zone = ZoneInfo('Europe/Berlin')
    vehicle = {**PLUG, 'soc': 50, 'target_soc': 60, 'capacity_wh': 40000, 'efficiency': 1.}
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.})
        values = {'battery_soc': 50, 'car': 0, 'house_total': 2700, 'grid': 900}
        for minute in (0, 30):
            ledger.observe(sample(NOW + timedelta(minutes=minute), **values), (), {'vehicle': vehicle})
        open_report = ledger.report({'period': 'day'}, NOW + timedelta(minutes=30))['savings']
        assert open_report['vehicle_pending'] and open_report['car_baseline_kwh'] == pytest.approx(4)
        # Reality charged about 1 kWh, then the vehicle was unplugged for more than five minutes.
        ledger.observe(sample(NOW + timedelta(minutes=36), **{**values, 'car': 10000, 'house_total': 12700}), (),
                       {'vehicle': vehicle})
        for minute in (40, 47):
            ledger.observe(sample(NOW + timedelta(minutes=minute), **values), (),
                           {'vehicle': {**vehicle, 'connected': False}})
        result = ledger.report({'period': 'day'}, NOW + timedelta(minutes=47))['savings']
        assert not result['vehicle_pending'] and ledger.savings.sessions == {}
        assert result['car_baseline_kwh'] == pytest.approx(result['car_actual_kwh'])
        assert result['compare']['sim']['load_kwh'] == pytest.approx(result['compare']['real']['load_kwh'])


def test_a_session_of_the_previous_release_gets_its_hours_from_the_stored_comparison():
    zone = ZoneInfo('Europe/Berlin')
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        hour = 1764622800
        with closing(ledger.connect()) as db, db:
            for offset, payload in ((-3600, {}), (0, {'car/v': {'kwh': 4., 'eur': 1.2}}),
                                    (3600, {'car/v': {'kwh': 11., 'eur': 3.3}})):
                db.execute('INSERT INTO savings VALUES (?,?,?)',
                           (hour + offset, '2026-12-01', json.dumps({**savings.empty(), 'vehicles': payload})))
            state = {'version': savings.VERSION, 'content': {}, 'value': {},
                     'sessions': {'car/v': {'need_kwh': 15., 'actual_kwh': 2., 'baseline_kwh': 15.,
                                            'marginal_eur': 4.5, 'power_w': 11000.}}}
            db.execute("INSERT OR REPLACE INTO meta VALUES ('savings',?)", (json.dumps(state),))
        restarted = Accounting(directory, zone)
        assert restarted.savings.sessions['car/v']['slots'] == {
            f'{hour}|2026-12-01': savings.Slot(4., 1.2), f'{hour + 3600}|2026-12-01': savings.Slot(11., 3.3)}
        # The restored session keeps booking, also into a restored hour, with its fixed need.
        context = {'connected': True, 'soc': 48, 'target_soc': 50, 'capacity_wh': 77000, 'max_power_w': 11000}
        amount = restarted.savings.interval({'solar': 0, 'grid': 500, 'house_total': 500}, 1 / 60, 30, 8, None,
                                            {'car/v': (0, context)}, f'{hour + 3600}|2026-12-01')
        assert amount['car_baseline_kwh'] == 0 and restarted.savings.sessions['car/v']['need_kwh'] == 15.
        corrections = restarted.savings.finish('car/v', 'unplugged')
        assert {item['slot']: item['kwh'] for item in corrections} == pytest.approx(
            {f'{hour + 3600}|2026-12-01': -11., f'{hour}|2026-12-01': -2.})


GOAL = {'connected': True, 'soc': 20, 'target_soc': 30, 'capacity_wh': 50000, 'efficiency': 1.,
        'max_power_w': 11000, 'goal_active': True}


def test_reaching_the_goal_settles_the_session_while_the_vehicle_stays_plugged_in():
    model = savings.SavingsModel()
    first = model.interval(NIGHT, 1, 30, 8, None, {'car': (1000, GOAL)}, '1|d')
    # 5 kWh to the goal at once, 1 kWh real so far.
    assert first['car_baseline_kwh'] == pytest.approx(5)
    reached = model.interval(NIGHT, 1, 30, 8, None, {'car': (0, {**GOAL, 'soc': 30})}, '2|d')
    assert {item['slot']: item['kwh'] for item in reached['corrections'] if item['kwh']} == pytest.approx({'1|d': -4})
    session = model.sessions['car']
    assert session['start_soc'] == 30 and session['need_kwh'] == 0 and session['reached']
    # Further charging beyond the goal is followed, but settles nothing again.
    again = model.interval(NIGHT, 1, 30, 8, None, {'car': (2000, {**GOAL, 'soc': 34})}, '3|d')
    assert again['car_baseline_kwh'] == pytest.approx(2) and 'corrections' not in again
    # A higher goal later charges from the SoC where the last session ended.
    model.interval(NIGHT, .1, 30, 8, None, {'car': (0, {**GOAL, 'soc': 34, 'target_soc': 40})}, '4|d')
    assert model.sessions['car']['need_kwh'] == pytest.approx(5) and 'reached' not in model.sessions['car']


def test_removing_the_goal_settles_the_session_and_then_follows_the_real_energy():
    model = savings.SavingsModel()
    model.interval(NIGHT, 1, 30, 8, None, {'car': (1000, GOAL)}, '1|d')
    removed = model.interval(NIGHT, 1, 30, 8, None,
                             {'car': (500, {**GOAL, 'soc': 22, 'target_soc': 80, 'goal_active': False})}, '2|d')
    # The general target of 80 % applies to no plan: the session ends without the goal.
    assert {item['slot']: item['kwh'] for item in removed['corrections'] if item['kwh']} == pytest.approx({'1|d': -4})
    assert removed['car_baseline_kwh'] == pytest.approx(.5)
    session = model.sessions['car']
    assert session['need_kwh'] == 0 and session['target_soc'] is None and session['start_soc'] == 22


def test_an_unknown_goal_state_settles_nothing():
    model = savings.SavingsModel()
    model.interval(NIGHT, 1, 30, 8, None, {'car': (1000, GOAL)}, '1|d')
    amount = model.interval(NIGHT, 1, 30, 8, None, {'car': (0, {**GOAL, 'soc': 31, 'goal_active': None})}, '2|d')
    assert 'corrections' not in amount and model.sessions['car']['baseline_kwh'] == pytest.approx(5)
