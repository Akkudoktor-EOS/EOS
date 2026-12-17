"""Savings against a comparison home without EOS Energiezentrale."""
from contextlib import closing
from datetime import timedelta
import json
from zoneinfo import ZoneInfo

import pytest

from custom_components.eos_energiezentrale.energy.accounting.ledger import savings
from custom_components.eos_energiezentrale.energy.accounting.ledger import Accounting
from custom_components.eos_energiezentrale.energy.eos.efficiency_curves import efficiency
from custom_components.eos_energiezentrale.energy.accounting.report_values import report_values

from helpers.accounting import curves, sample
from helpers.common import NOW, temporary_project_directory

EFFECTIVE = {'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.}
LIMITS = {'min_soc': 10, 'max_soc': 90, 'charge_w': 3000, 'discharge_w': 2000}
WINDOW = savings.battery_window(EFFECTIVE, LIMITS)


def test_the_virtual_battery_stores_pv_surplus_within_its_limits_and_losses():
    # 4 kW surplus for one hour: 3 kW charging limit, 90 % charge efficiency.
    result = savings.step((1., 0.), 5000, 1000, 1, WINDOW, 30, 8)
    assert (result['import_kwh'], result['export_kwh']) == pytest.approx((0, 1.))
    # The stored 3 kWh would have earned the feed-in tariff.
    assert result['battery'] == pytest.approx((1. + 2.7, 3 * .08))
    # PV used directly at the feed-in tariff, less the feed-in credit.
    assert result['cost_eur'] == pytest.approx(1 * .08 - 1 * .08)
    # Full at 90 %: the rest is exported.
    result = savings.step((8.5, 0.), 5000, 1000, 1, WINDOW, 30, 8)
    assert result['battery'][0] == pytest.approx(9.) and result['export_kwh'] == pytest.approx(4 - .5 / .9)


def test_virtual_battery_energy_costs_the_feed_in_tariff_of_its_charge_and_its_losses():
    # 3 kWh PV at 8 ct stored as 2.7 kWh above the minimum of 1 kWh.
    stored = savings.step((1., 0.), 4000, 1000, 1, WINDOW, 30, 8)['battery']
    result = savings.step(stored, 0, 1350, 1, WINDOW, 30, 8)
    # Half of the content is delivered; it costs half of the PV that charged it.
    assert result['battery_kwh'] == pytest.approx(1.35) and result['battery_eur'] == pytest.approx(.12)
    assert result['cost_eur'] == pytest.approx(.12) and result['import_kwh'] == 0
    assert result['battery'] == pytest.approx((1. + 1.35, .12))
    # Per delivered kWh: the feed-in tariff divided by the charging efficiency.
    assert result['battery_eur'] / result['battery_kwh'] == pytest.approx(.08 / .9)


def test_the_discharge_price_follows_the_efficiency_at_the_power_of_the_moment():
    effective = {'capacity_wh': 10000., 'charge_efficiency': .94, 'discharge_efficiency': .96, 'curves': curves()}
    window = savings.battery_window(effective, {**LIMITS, 'discharge_w': 5000})
    for watts in (500, 3000):
        result = savings.step((5., .4), 0, watts, 1, window, 30, 8)
        rate = efficiency(effective, 'discharge', watts)
        # 4 kWh above the minimum are worth 0.40 EUR; the losses raise the price per delivered kWh.
        assert result['battery_eur'] == pytest.approx(.4 * watts / 1000 / rate / 4)
        assert result['battery_eur'] / result['battery_kwh'] == pytest.approx(.1 / rate)


def test_the_virtual_battery_covers_a_deficit_down_to_its_minimum_and_power_then_the_grid():
    result = savings.step((5., .4), 0, 3000, 1, WINDOW, 30, 8)
    # 2 kW discharging limit: the third kWh comes from the grid.
    assert (result['import_kwh'], result['battery_kwh']) == pytest.approx((1., 2.))
    assert result['cost_eur'] == pytest.approx(.3 + .2)
    result = savings.step((1.5, .05), 0, 1000, 1, WINDOW, 30, 8)
    # Down to the minimum: its whole value is used up.
    assert (result['import_kwh'], result['battery_eur']) == pytest.approx((.5, .05))
    assert result['battery'] == pytest.approx((1., 0.))


def test_without_battery_limits_the_comparison_home_has_no_battery():
    assert savings.battery_window(EFFECTIVE, None) is None
    assert savings.battery_window(EFFECTIVE, {**LIMITS, 'min_soc': 95}) is None
    result = savings.step(None, 500, 1500, 1, None, 30, 8)
    assert (result['import_kwh'], result['export_kwh'], result['battery']) == pytest.approx((1., 0, None))
    assert result['cost_eur'] == pytest.approx(.3 + .5 * .08)


def test_the_virtual_battery_starts_at_its_minimum_and_never_charges_from_the_grid():
    model = savings.SavingsModel()
    night = model.interval({'solar': 0, 'grid': 4000, 'house_total': 1000, 'battery_soc': 50}, 1, 10, 8, WINDOW, {})
    # Reality charged its battery at night; the comparison buys the house load from the grid.
    assert night['full_eur'] == pytest.approx(.1) and night['actual_eur'] == 0
    assert model.content['full'] == pytest.approx(1.) and model.value['full'] == 0


def test_a_comparison_vehicle_charges_at_full_power_from_plug_in_to_its_target():
    model = savings.SavingsModel()
    context = {'connected': True, 'soc': 50, 'target_soc': 80, 'capacity_wh': 40000, 'efficiency': 1.,
               'max_power_w': 11000}
    first = model.interval({'solar': 0, 'grid': 500, 'house_total': 500}, 1, 30, 8, None, {'car': (0, context)})
    # 12 kWh are needed; 11 kWh in the first hour although reality waited.
    assert first['car_baseline_kwh'] == pytest.approx(11) and first['full_eur'] == pytest.approx(11.5 * .3)
    second = model.interval({'solar': 0, 'grid': 500, 'house_total': 500}, 1, 30, 8, None, {'car': (0, context)})
    assert second['car_baseline_kwh'] == pytest.approx(1)
    # Reality charged 12 kWh later and cheaper: the comparison vehicle got the same energy.
    cheap = model.interval({'solar': 0, 'grid': 12500, 'house_total': 12500}, 1, 10, 8, None,
                           {'car': (12000, context)})
    assert cheap['car_baseline_kwh'] == 0 and cheap['full_eur'] == pytest.approx(.05)
    total = savings.add(savings.add(first, second), cheap)
    total.update(actual_eur=1.5, costs={'car': 1.2})
    result = savings.report(total)
    assert result['car_eur'] == pytest.approx(12 * .3 - 1.2)
    assert result['saving_eur'] == pytest.approx(result['car_eur'] + result['other_eur'])
    car = result['consumers']['car']
    assert car['comparison_eur'] == pytest.approx(3.6) and car['actual_eur'] == pytest.approx(1.2)
    assert car['percent'] == pytest.approx((3.6 - 1.2) / 3.6 * 100)


def test_a_vehicle_charged_less_than_the_comparison_gets_the_excess_credited_on_unplug():
    model = savings.SavingsModel()
    context = {'connected': True, 'soc': 20, 'target_soc': 80, 'capacity_wh': 50000, 'efficiency': 1.,
               'max_power_w': 11000}
    model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None, {'car': (0, context)})
    model.interval({'solar': 0, 'grid': 4000, 'house_total': 4000}, 1, 30, 8, None, {'car': (4000, context)})
    # Unplugged after 4 kWh; the comparison vehicle had taken 22 kWh.
    done = model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None,
                          {'car': (0, {**context, 'connected': False})})
    assert done['car_baseline_kwh'] == pytest.approx(-18) and done['full_eur'] == pytest.approx(-18 * .3)
    assert model.sessions == {}


@pytest.mark.parametrize('context', [{'connected': True, 'max_power_w': 11000},
                                     {'connected': None, 'soc': 20, 'target_soc': 80, 'capacity_wh': 50000,
                                      'max_power_w': 11000}])
def test_without_a_known_goal_or_plug_in_the_comparison_vehicle_follows_the_real_energy(context):
    model = savings.SavingsModel()
    amount = model.interval({'solar': 0, 'grid': 2000, 'house_total': 2000}, .5, 30, 8, None,
                            {'car': (2000, context)})
    assert amount['car_baseline_kwh'] == pytest.approx(1.)


def test_incomplete_readings_book_nothing():
    model = savings.SavingsModel()
    assert model.interval({'solar': None, 'grid': 100, 'house_total': 100}, 1, 30, 8, WINDOW, {}) is None


def test_the_ledger_reports_savings_and_keeps_the_comparison_across_restarts():
    zone = ZoneInfo('Europe/Berlin')
    context = {'battery': LIMITS, 'vehicle': {'connected': True, 'soc': 50, 'target_soc': 60,
                                              'capacity_wh': 40000, 'efficiency': 1., 'max_power_w': 11000}}
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.})
        ledger.observe(sample(battery_soc=50, car=0, house_total=2700, grid=900), (), context)
        ledger.observe(sample(NOW + timedelta(minutes=1), battery_soc=50, car=0, house_total=2700, grid=900), (), context)
        state = ledger.savings.state()
        assert state['sessions']['car']['baseline_kwh'] > 0
        result = ledger.report({'period': 'day'}, NOW)['savings']
        assert result['saving_eur'] == pytest.approx(result['car_eur'] + result['other_eur'])
        assert set(result['consumers']) == {'car', 'house', 'heat'}
        parts = sum(result['consumers'][key]['saving_eur'] for key in ('car', 'house', 'heat'))
        assert parts == pytest.approx(result['saving_eur'])
        assert 'consumers' not in result['bins'][0]
        # The comparison vehicle charged at once; reality has not charged yet.
        assert result['car_baseline_kwh'] > 0 and result['car_actual_kwh'] == 0
        assert result['bins'] and not result['estimated']
        restarted = Accounting(directory, zone)
        assert restarted.savings.state() == state


def test_a_session_ends_without_credit_when_reality_charged_as_much_or_the_vehicle_is_gone():
    model = savings.SavingsModel()
    context = {'connected': True, 'max_power_w': 11000}
    model.interval({'solar': 0, 'grid': 2000, 'house_total': 2000}, 1, 30, 8, None, {'car': (2000, context)})
    done = model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None,
                          {'car': (0, {**context, 'connected': False})})
    assert done['car_baseline_kwh'] == 0 and done['full_eur'] == 0 and model.sessions == {}
    model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None,
                   {'car/a': (0, {**context, 'soc': 50, 'target_soc': 60, 'capacity_wh': 40000})})
    # A vehicle removed from the configuration ends its session and gets its excess credited.
    gone = model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None, {})
    assert gone['car_baseline_kwh'] == pytest.approx(-4) and model.sessions == {}


def test_house_and_heat_pump_share_the_other_saving_by_consumption_and_vehicles_get_their_own():
    total = {**savings.empty(), 'actual_eur': 4., 'rest_eur': 5., 'full_eur': 8., 'seconds': 3600,
             'vehicles': {'car/a': {'eur': 2., 'kwh': 8.}, 'car/b': {'eur': 1., 'kwh': 4.}},
             'costs': {'car': 1.5, 'car/a': 1., 'car/b': .5}, 'energy': {'house': 3., 'heat': 1.}}
    result = savings.report(total)
    consumers = result['consumers']
    assert result['saving_eur'] == pytest.approx(4.) and result['percent'] == pytest.approx(50)
    assert (result['comparison_eur'], result['actual_eur']) == pytest.approx((8., 4.))
    assert consumers['car']['saving_eur'] == pytest.approx(1.5)
    assert consumers['car/a']['saving_eur'] == pytest.approx(1.) and consumers['car/b']['percent'] == pytest.approx(50)
    assert consumers['house']['saving_eur'] == pytest.approx(2.5 * .75)
    assert consumers['heat']['comparison_eur'] == pytest.approx(5. * .25)
    assert consumers['house']['percent'] == consumers['heat']['percent'] == pytest.approx(50)


def test_the_percentage_is_relative_and_negative_when_control_was_more_expensive():
    total = {**savings.empty(), 'actual_eur': 10.5, 'rest_eur': 10., 'full_eur': 10.}
    result = savings.report(total)
    assert result['saving_eur'] == pytest.approx(-.5) and result['percent'] == pytest.approx(-5)


def test_no_percentage_without_a_meaningful_comparison_cost():
    total = {**savings.empty(), 'actual_eur': -2., 'rest_eur': -1., 'full_eur': -1.}
    result = savings.report(total)
    assert result['saving_eur'] == pytest.approx(1.) and result['percent'] is None


def test_the_cost_with_control_is_the_ledgers_net_cost_without_the_base_fee():
    zone = ZoneInfo('Europe/Berlin')
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.,
                          'base_price_eur_month': 15})
        # Battery energy, export and grid import in one ledger period.
        values = {'battery_soc': 50, 'battery_discharge': 1500, 'grid': -300, 'solar': 2400}
        for minute in range(0, 11):
            ledger.observe(sample(NOW + timedelta(minutes=minute), **values), (), {'battery': LIMITS})
        report = ledger.report({'period': 'day'}, NOW + timedelta(minutes=10))
        balance = report_values(report)['balance']
        result = report['savings']
        assert balance['base_eur'] > 0 and balance['export_eur'] > 0 and balance['self_cost_eur'] > 0
        assert result['actual_eur'] == pytest.approx(balance['net_eur'] - balance['base_eur'])
        car = report['savings']['consumers']['car']
        assert car['actual_eur'] == pytest.approx(report['consumers']['car']['total']['cost_eur'])


def test_hours_before_the_comparison_do_not_count_as_real_costs():
    zone = ZoneInfo('Europe/Berlin')
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.})
        ledger.observe(sample(NOW), (), {'battery': LIMITS})
        ledger.observe(sample(NOW + timedelta(minutes=1)), (), {'battery': LIMITS})
        with closing(ledger.connect()) as db, db:
            db.execute('DELETE FROM savings')
        assert ledger.report({'period': 'day'}, NOW)['savings'] is None


def test_a_comparison_stored_by_another_version_starts_again():
    zone = ZoneInfo('Europe/Berlin')
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        with closing(ledger.connect()) as db, db:
            db.execute("INSERT INTO savings VALUES (0,'2026-11-01','{}')")
            db.execute("INSERT OR REPLACE INTO meta VALUES ('savings',?)",
                       (json.dumps({'version': 3, 'content': {'full': 3.}}),))
        restarted = Accounting(directory, zone)
        assert restarted.savings.content['full'] is None
        with closing(restarted.connect()) as db:
            assert db.execute('SELECT COUNT(*) FROM savings').fetchone()[0] == 0
        assert restarted.savings.state()['version'] == savings.VERSION


def test_the_comparison_view_books_real_and_simulated_flows_side_by_side():
    model = savings.SavingsModel()
    # Noon: 5 kW PV, 1 kW load. Reality charges 2 kW and exports 2 kW; the virtual battery takes 3 kW.
    noon = model.interval({'solar': 5000, 'grid': -2000, 'house_total': 1000, 'battery_charge': 2000,
                           'battery_discharge': 0, 'battery_soc': 40}, 1, 30, 8, WINDOW, {})
    # Evening: 2 kW load; reality discharges 2 kW, the virtual battery is limited to 2 kW as well.
    evening = model.interval({'solar': 0, 'grid': 0, 'house_total': 2000, 'battery_charge': 0,
                              'battery_discharge': 2000, 'battery_soc': 22}, 1, 30, 8, WINDOW, {})
    total = savings.add(savings.add(savings.empty(), noon), evening)
    total['actual_eur'] = .2
    view = savings.report(total)['compare']
    assert view['pv_kwh'] == pytest.approx(5)
    assert (view['real']['export_kwh'], view['real']['charge_kwh'], view['real']['discharge_kwh']) == pytest.approx((2, 2, 2))
    assert (view['sim']['export_kwh'], view['sim']['charge_kwh'], view['sim']['discharge_kwh']) == pytest.approx((1, 3, 2))
    assert view['sim']['direct_kwh'] == pytest.approx(1) and view['sim']['import_kwh'] == 0
    assert view['real']['autarky_percent'] == view['sim']['autarky_percent'] == pytest.approx(100)
    assert view['real']['self_consumption_percent'] == pytest.approx(60)
    assert view['sim']['self_consumption_percent'] == pytest.approx(80)
    # The latest SoCs: real as measured, virtual from 1 + 2.7 - 2 kWh of 10 kWh.
    assert view['real']['soc'] == 22 and view['sim']['soc'] == pytest.approx(17)
    assert (view['real']['cost_eur'], view['sim']['cost_eur']) == pytest.approx((.2, total['full_eur']))
    # The virtual battery's energy is valued at the feed-in tariff of its PV charge.
    assert view['sim']['battery_eur'] == pytest.approx(.24 * 2 / 2.7)


def test_the_ledger_report_carries_the_comparison_per_bin():
    zone = ZoneInfo('Europe/Berlin')
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.})
        ledger.observe(sample(NOW, battery_soc=50), (), {'battery': LIMITS})
        ledger.observe(sample(NOW + timedelta(minutes=1), battery_soc=51), (), {'battery': LIMITS})
        result = ledger.report({'period': 'day'}, NOW)['savings']
        assert result['compare']['real']['soc'] == 50 and result['compare']['sim']['soc'] == pytest.approx(10)
        assert result['compare']['real']['import_kwh'] == pytest.approx(1.8 / 60)
        assert result['bins'][0]['compare']['sim']['import_kwh'] == pytest.approx(1.8 / 60)


def test_each_bin_carries_the_running_saving_of_the_period():
    zone = ZoneInfo('Europe/Berlin')
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.})
        for minute in (0, 30, 60, 90):
            ledger.observe(sample(NOW + timedelta(minutes=minute), battery_soc=50), (), {'battery': LIMITS})
        result = ledger.report({'period': 'day'}, NOW + timedelta(minutes=90))['savings']
        bins = result['bins']
        assert len(bins) >= 2
        assert bins[-1]['cumulative_saving_eur'] == pytest.approx(result['saving_eur'])
        assert bins[0]['cumulative_saving_eur'] == pytest.approx(bins[0]['saving_eur'])


def test_a_partly_covered_ledger_hour_counts_only_the_covered_share():
    consumers = {'house': {'kwh': .6, 'cost_eur': .24, 'seconds': 3600}, 'car': {'kwh': 0., 'cost_eur': 0., 'seconds': 3600}}
    # The comparison started late in the hour and saw 0.15 of the 0.6 kWh.
    assert savings.coverage({'seconds': 900, 'real_load_kwh': .15}, consumers) == pytest.approx(.25)
    assert savings.coverage({'seconds': 3600, 'real_load_kwh': .15}, consumers) == 1
    # Without consumption the covered time decides.
    idle = {'house': {'kwh': 0., 'cost_eur': 0., 'seconds': 3600}}
    assert savings.coverage({'seconds': 1800}, idle) == pytest.approx(.5)
    amount = savings.ledger_amounts(consumers, {'cost_eur': .04}, .25)
    assert amount['actual_eur'] == pytest.approx(.05) and amount['energy']['house'] == pytest.approx(.15)


def test_the_hour_the_comparison_starts_in_does_not_count_the_whole_ledger_hour():
    zone = ZoneInfo('Europe/Berlin')
    start = NOW.replace(minute=0, second=0, microsecond=0)
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.})
        ledger.observe(sample(start, battery_soc=50), (), {'battery': LIMITS})
        ledger.observe(sample(start + timedelta(minutes=20), battery_soc=50), (), {'battery': LIMITS})
        # The comparison begins only now, as after an update.
        with closing(ledger.connect()) as db, db:
            db.execute('DELETE FROM savings')
        ledger.observe(sample(start + timedelta(minutes=30), battery_soc=50), (), {'battery': LIMITS})
        report = ledger.report({'period': 'day'}, start + timedelta(minutes=30))
        net = report_values(report)['balance']
        result = report['savings']
        # Constant load: 10 of the 30 booked minutes are compared.
        assert result['actual_eur'] == pytest.approx((net['net_eur'] - net['base_eur']) / 3)


def fixed_tariff(price):
    return {'base_price_history': [{'valid_from': '', 'amount_eur': 0, 'period': 'month',
                                    'grid_price_source': 'fixed', 'grid_price_ct': price}]}


@pytest.mark.parametrize('earlier_release', [False, True])
@pytest.mark.parametrize('price', [10, 30, 40])
def test_a_tariff_corrected_afterwards_changes_both_homes_alike(price, earlier_release):
    start = NOW.replace(minute=0, second=0, microsecond=0)
    house = {'solar': 0, 'grid': 2000, 'house_total': 2000, 'house': 1000, 'heat': 0, 'car': 1000}
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, ZoneInfo('Europe/Berlin'))
        # A home that only buys from the grid saves nothing, whatever the electricity costs.
        for minute in range(0, 61, 10):
            ledger.observe(sample(start + timedelta(minutes=minute), **house))
        if earlier_release:
            with closing(ledger.connect()) as db, db:
                for hour, day, payload in db.execute('SELECT hour,day,payload FROM savings').fetchall():
                    old = {key: value for key, value in json.loads(payload).items() if key not in savings.IMPORTS}
                    db.execute('UPDATE savings SET payload=? WHERE hour=? AND day=?', (json.dumps(old), hour, day))
        ledger.configure(fixed_tariff(price))
        result = ledger.report({'period': 'day'}, start + timedelta(hours=1))['savings']
    assert result['actual_eur'] == pytest.approx(2 * price / 100)
    assert result['comparison_eur'] == pytest.approx(2 * price / 100)
    assert result['saving_eur'] == pytest.approx(0)
    assert result['car_eur'] == pytest.approx(0) and result['other_eur'] == pytest.approx(0)


@pytest.mark.parametrize('unpriced_minutes, comparison', [(70, 0.2), (30, 0.1)])
def test_an_old_hour_of_unpriced_import_is_not_valued_with_another_price(unpriced_minutes, comparison):
    """Booked as free it is valued with the tariff; an hour with both has no known comparison."""
    start = NOW.replace(minute=0, second=0, microsecond=0)
    house = {'solar': 0, 'grid': 1000, 'house_total': 1000, 'house': 1000, 'heat': 0, 'car': 0}
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, ZoneInfo('Europe/Berlin'))
        for minute in range(0, 121, 10):
            price = {'price': None} if minute < unpriced_minutes else {}
            ledger.observe(sample(start + timedelta(minutes=minute), **house, **price))
        with closing(ledger.connect()) as db, db:
            for hour, day, payload in db.execute('SELECT hour,day,payload FROM savings').fetchall():
                old = {key: value for key, value in json.loads(payload).items() if key not in savings.IMPORTS}
                db.execute('UPDATE savings SET payload=? WHERE hour=? AND day=?', (json.dumps(old), hour, day))
        ledger.configure(fixed_tariff(10))
        result = ledger.report({'period': 'day'}, start + timedelta(hours=2))['savings']
    assert result['comparison_eur'] == pytest.approx(comparison)
    assert result['saving_eur'] == pytest.approx(0)


@pytest.mark.parametrize('booked_ct, usable, cost', [(30, True, 1.), (None, False, 3.)])
def test_an_old_hour_without_any_known_price_has_no_comparison(booked_ct, usable, cost):
    amount = {**savings.empty(), 'sim_import_kwh': 10., 'full_eur': 3.}
    for key in savings.IMPORTS:
        del amount[key]
    assert savings.reprice(amount, 10, booked_ct) is usable
    assert amount['full_eur'] == pytest.approx(cost)


def test_a_session_correction_lowers_the_booked_import_cost_with_the_energy():
    # The house imported 1 kWh at 10 ct and the vehicle 1 kWh at 50 ct later in the hour.
    amount = {**savings.empty(), 'full_import_kwh': 2., 'full_import_eur': .6, 'full_eur': .6, 'car_baseline_kwh': 1.}
    savings.correct(amount, {'vehicle': 'car', 'kwh': -1., 'eur': -.5, 'import_kwh': -1., 'import_eur': -.5})
    assert amount['full_import_eur'] == pytest.approx(.1)
    savings.reprice(amount, 30, None)
    assert amount['full_eur'] == pytest.approx(.3)


def test_a_fixed_tariff_applies_to_the_import_of_each_vehicle():
    model, total = savings.SavingsModel(), savings.empty()
    for price, name in ((10, 'a'), (50, 'b')):
        watts = {key: 1000. if key == name else 0. for key in 'ab'}
        savings.add(total, model.interval({'solar': 0, 'house_total': 1000}, 1, price, 0, None,
                                          {key: (value, {}) for key, value in watts.items()}, 'hour|day'))
    assert {key: value['eur'] for key, value in total['vehicles'].items()} == pytest.approx({'a': .1, 'b': .5})
    savings.reprice(total, 30, None)
    assert {key: value['eur'] for key, value in total['vehicles'].items()} == pytest.approx({'a': .3, 'b': .3})
    assert total['full_eur'] == pytest.approx(.6)


def test_session_hours_are_stored_as_before_and_read_from_earlier_releases():
    state = {'version': savings.VERSION, 'content': {}, 'value': {}, 'sessions': {'car': {
        **savings.SavingsModel.new_session(20), 'slots': {'a': [4., 1.2], 'b': [2., .6, 6.], 'c': [1., .3, 7., 1., .3]}}}}
    model = savings.SavingsModel(json.loads(json.dumps(state)))
    slots = model.sessions['car']['slots']
    assert slots['a'] == savings.Slot(4., 1.2) and slots['b'] == savings.Slot(2., .6, 6.)
    assert slots['c'].imports() == {'import_kwh': 1., 'import_eur': .3} and slots['b'].imports() == {}
    # Unchanged on disk, so earlier releases still read the hours by position.
    assert json.loads(json.dumps(model.state()))['sessions']['car']['slots'] == state['sessions']['car']['slots']


def test_an_old_hour_without_own_import_is_not_valued_at_the_price_of_another_hour():
    """A changing tariff: the price of a neighbouring hour does not tell the price of this one."""
    start = NOW.replace(minute=0, second=0, microsecond=0)
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, ZoneInfo('Europe/Berlin'))
        bought = {'solar': 0, 'grid': 1000, 'house_total': 1000, 'house': 1000, 'heat': 0, 'car': 0, 'price': 60}
        stored = {**bought, 'grid': 0, 'battery_discharge': 1000, 'battery_soc': 50, 'price': 10}
        for minute in range(0, 121, 10):
            ledger.observe(sample(start + timedelta(minutes=minute), **(bought if minute < 60 else stored)))
        with closing(ledger.connect()) as db, db:
            for hour, day, payload in db.execute('SELECT hour,day,payload FROM savings').fetchall():
                old = {key: value for key, value in json.loads(payload).items() if key not in savings.IMPORTS}
                db.execute('UPDATE savings SET payload=? WHERE hour=? AND day=?', (json.dumps(old), hour, day))
            hours = db.execute('SELECT count(*) FROM savings').fetchone()[0]
        ledger.configure(fixed_tariff(30))
        result = ledger.report({'period': 'day'}, start + timedelta(hours=2))['savings']
    assert hours == 2
    # The hour on battery power: its stored comparison only bought from the grid, at 10 ct.
    assert result['bins'][1]['comparison_eur'] == pytest.approx(.30)


def test_the_import_price_of_an_old_hour_is_known_only_without_other_costs():
    amount = {**savings.empty(), 'sim_import_kwh': 2., 'full_eur': .2}
    assert savings.import_price(amount) == pytest.approx(10)
    for name in ('pv_kwh', 'sim_battery_eur'):
        assert savings.import_price({**amount, name: .5}) is None
    assert savings.import_price({**savings.empty(), 'full_eur': .2}) is None


def test_a_session_correction_lowers_the_shown_and_the_repriced_import_alike():
    # The vehicle charged 6 kWh, 4 kWh of them from the grid; 3 kWh are removed.
    amount = {**savings.empty(), 'sim_load_kwh': 6., 'sim_import_kwh': 4., 'full_import_kwh': 4.,
              'full_import_eur': 1.2, 'full_eur': 1.2, 'car_baseline_kwh': 6.}
    savings.correct(amount, {'vehicle': 'car', 'kwh': -3., 'eur': -.6, 'import_kwh': -2., 'import_eur': -.6})
    assert amount['sim_import_kwh'] == pytest.approx(amount['full_import_kwh']) == pytest.approx(2.)
    # An hour of an earlier release counts all removed energy as grid import, as before.
    old = {key: value for key, value in amount.items() if key not in savings.IMPORTS}
    savings.correct(old, {'vehicle': 'car', 'kwh': -1., 'eur': -.3})
    assert old['sim_import_kwh'] == pytest.approx(1.)
