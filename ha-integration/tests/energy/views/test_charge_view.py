from datetime import datetime, timedelta, timezone

import pytest

from custom_components.eos_energiezentrale.energy.views.charge import charge_plan

NOW = datetime(2026, 11, 18, 14, 0, tzinfo=timezone.utc)
LIMITS = {'capacity_wh': 50000, 'efficiency': 1, 'maximum_w': 11000, 'max_current_a': 16, 'phases': None}


def row(hours, car, soc, *, grid=0, price=30., solar=0., house=500., length=1):
    start = NOW + timedelta(hours=hours)
    return {'time': start.isoformat(), 'end': (start + timedelta(hours=length)).isoformat(), 'car': car,
            'car_soc': soc, 'grid': grid, 'price': price, 'solar': solar, 'house_total': house}


def data(forecast, **values):
    result = {'armed': True, 'live': {'car_soc': 40, 'car_connected': True}, 'charge_target_soc': 80,
              'charge_departure': (NOW + timedelta(hours=8)).isoformat(), 'charge_limits': LIMITS,
              'vehicle_forecast_source': 'eos', 'settings': {'fast': False}, 'errors': {},
              'plan_generated_at': (NOW - timedelta(minutes=2)).isoformat(), 'forecast': forecast}
    result.update(values)
    return result


def plan_rows():
    # 1 h PV surplus at 3.7 kW, 3 h pause, 2.5 h grid charging at 7.4 kW, then the target is held.
    return [row(0, 3700, 40, solar=5000, price=30),
            *[row(hours, 0, 47.4, price=36) for hours in (1, 2, 3)],
            row(4, 7400, 47.4, grid=7900, price=24), row(5, 7400, 62.2, grid=7900, price=24),
            row(6, 3700, 77, grid=4200, price=24, length=.5), row(6.5, 0, 80.7, price=25, length=1.5)]


def test_charge_plan_splits_the_forecast_into_pv_pause_grid_and_ready_with_costs():
    plan = charge_plan(data(plan_rows()), NOW, pv_price_ct=8.)
    assert [item['kind'] for item in plan['segments']] == ['pv', 'pause', 'grid', 'grid', 'ready']
    pv, pause, grid, tail, ready = plan['segments']
    assert pv['kwh'] == pytest.approx(3.7) and pv['phases'] == 1 and pv['cost_eur'] == pytest.approx(3.7 * .08)
    assert pv['value_ct'] == 8. and pause['kwh'] == 0 and pause['price_ct'] == pytest.approx(36)
    assert grid['start'] == (NOW + timedelta(hours=4)).isoformat() and grid['phases'] == 3
    assert grid['kwh'] == pytest.approx(14.8) and grid['price_ct'] == pytest.approx(24)
    assert grid['power_w'] == pytest.approx(7400) and grid['end'] == tail['start']
    # The final half hour at half the power is its own step on one phase.
    assert (tail['power_w'], tail['phases'], tail['kwh']) == (pytest.approx(3700), 1, pytest.approx(1.85))
    assert ready['end'] == (NOW + timedelta(hours=8)).isoformat()
    assert plan['state'] == 'active' and plan['remaining_kwh'] == pytest.approx(20)
    assert plan['pv_until'] == (NOW + timedelta(hours=1)).isoformat()
    assert plan['grid_from'] == grid['start'] and plan['grid_price_ct'] == pytest.approx(24)
    assert plan['reached_at'] == (NOW + timedelta(hours=6.5)).isoformat()
    assert plan['buffer_s'] == pytest.approx(1.5 * 3600)
    cost = 3.7 * .08 + 16.65 * .24
    assert plan['plan_cost']['eur'] == pytest.approx(cost)
    assert plan['plan_cost']['price_ct'] == pytest.approx(cost / (3.7 + 16.65) * 100)
    assert plan['curve'][0] == {'time': NOW.isoformat(), 'soc': 40}


def test_immediate_charging_uses_full_power_and_forecast_pv_surplus():
    plan = charge_plan(data(plan_rows()), NOW, pv_price_ct=8.)
    now = plan['immediate_cost']
    # 20 kWh at 11 kW: 4.5 kWh surplus in the first hour, the rest from the grid at 30 and 36 ct.
    assert now['pv_kwh'] == pytest.approx(4.5) and now['grid_kwh'] == pytest.approx(15.5)
    assert now['eur'] == pytest.approx(4.5 * .08 + 6.5 * .30 + 9 * .36)
    assert now['reached_at'] == (NOW + timedelta(hours=1 + 9 / 11)).isoformat()
    assert plan['plan_cost']['eur'] < now['eur']


@pytest.mark.parametrize(('values', 'state'), [
    ({'armed': False}, 'read_only'),
    ({'errors': {'wallbox': 'TimeoutError'}}, 'suspended'),
    ({'settings': {'fast': True}}, 'overridden'),
    ({'live': {'car_soc': 40, 'car_connected': False}}, 'disconnected'),
    ({'live': {'car_soc': 80, 'car_connected': True}}, 'reached'),
    ({'vehicle_forecast_source': 'constant'}, 'no_plan'),
])
def test_charge_plan_states_explain_why_the_plan_is_not_followed(values, state):
    assert charge_plan(data(plan_rows(), **values), NOW, 8.)['state'] == state


def test_charge_plan_without_eos_curve_keeps_the_projection_but_no_segments_or_costs():
    rows = [{'time': row(hours, 0, 40)['time'], 'end': row(hours, 0, 40)['end'], 'car_soc': 40 + hours}
            for hours in range(3)]
    plan = charge_plan(data(rows, vehicle_forecast_source='pv_estimate'), NOW, None)
    assert plan['segments'] == [] and plan['plan_cost'] is None and plan['immediate_cost'] is None
    assert [point['soc'] for point in plan['curve']] == [40, 41, 42]


def test_charge_plan_counts_pv_as_free_without_tariff_and_marks_unpriced_grid():
    rows = plan_rows()
    rows[4]['price'] = None
    plan = charge_plan(data(rows), NOW, None)
    assert plan['segments'][0]['cost_eur'] == 0 and plan['pv_price_ct'] is None
    assert plan['segments'][2]['cost_eur'] is None and plan['plan_cost'] is None


def test_charge_plan_without_departure_covers_24_hours():
    plan = charge_plan(data(plan_rows(), charge_departure=None), NOW, 8.)
    assert plan['end'] == (NOW + timedelta(hours=24)).isoformat() and plan['buffer_s'] is None
    assert plan['segments'][-1]['kind'] == 'ready'


def test_grid_charge_steps_keep_their_own_power_and_phases():
    # Field plan: 7.6 kW (3 phases) for the rest of a slot, 15 min idle, then 1.4 kW
    # (1 phase). It was shown as one "1-phase 2.9 kW" charge while the wallbox drew 7.2 kW.
    quarter = .25
    rows = [row(0, 7560, 40, grid=7560, length=.2), row(.2, 0, 43, length=quarter),
            row(.45, 1375, 43, grid=1375, length=quarter), row(.7, 1460, 43.7, grid=1460, length=quarter),
            row(.95, 0, 44.4, length=7)]
    plan = charge_plan(data(rows), NOW, pv_price_ct=8.)
    assert [item['kind'] for item in plan['segments']] == ['grid', 'pause', 'grid', 'pause']
    first, _, second, _ = plan['segments']
    assert (first['power_w'], first['phases']) == (pytest.approx(7560), 3)
    # Steps within a few percent stay one segment.
    assert (second['power_w'], second['phases']) == (pytest.approx((1375 + 1460) / 2), 1)
    assert plan['grid_kwh'] == pytest.approx(7.56 * .2 + (1.375 + 1.46) * quarter)


def test_a_short_pause_does_not_join_grid_charges_of_different_power():
    rows = [row(0, 7400, 40, grid=7400), row(1, 0, 54.8, length=1 / 12),
            row(1 + 1 / 12, 3700, 54.8, grid=3700), row(2 + 1 / 12, 0, 62.2, length=6)]
    plan = charge_plan(data(rows), NOW, pv_price_ct=8.)
    assert [item['kind'] for item in plan['segments']] == ['grid', 'pause', 'grid', 'pause']
    rows[2]['car'] = rows[2]['grid'] = 7300
    plan = charge_plan(data(rows), NOW, pv_price_ct=8.)
    assert [item['kind'] for item in plan['segments']] == ['grid', 'pause']
    assert plan['segments'][0]['kwh'] == pytest.approx(14.7)


def test_short_segment_between_two_pauses_joins_them_without_losing_energy():
    rows = [row(0, 3700, 40, solar=5000), row(1, 0, 47.4), row(2, 3700, 47.4, solar=5000, length=1 / 30),
            row(2 + 1 / 30, 0, 47.6, length=2 - 1 / 30), row(4, 7400, 47.6, grid=7900, price=24, length=2.5)]
    plan = charge_plan(data(rows), NOW, pv_price_ct=8.)
    assert [item['kind'] for item in plan['segments']] == ['pv', 'pause', 'grid']
    pause = plan['segments'][1]
    assert pause['start'] == (NOW + timedelta(hours=1)).isoformat() and pause['end'] == (NOW + timedelta(hours=4)).isoformat()
    assert pause['pv_kwh'] == pytest.approx(3.7 / 30)
    assert plan['pv_kwh'] == pytest.approx(3.7 + 3.7 / 30) and plan['pv_until'] == (NOW + timedelta(hours=1)).isoformat()


def test_an_evening_charge_from_the_house_battery_is_not_shown_as_pv_surplus():
    # No PV and no grid draw: EOS plans to charge the car from the house battery.
    rows = [row(0, 3700, 40, solar=0), row(1, 3700, 47.4, solar=300, house=500),
            row(2, 0, 54.8, length=6)]
    plan = charge_plan(data(rows), NOW, pv_price_ct=8.)
    assert [item['kind'] for item in plan['segments']] == ['battery', 'pause']
    battery = plan['segments'][0]
    assert battery['battery_kwh'] == pytest.approx(7.4) and battery['pv_kwh'] == 0 and battery['grid_kwh'] == 0
    assert plan['pv_kwh'] == 0 and plan['pv_until'] is None and plan['battery_kwh'] == pytest.approx(7.4)
    # Stored energy is valued like own PV, so the plan cost does not change.
    assert battery['value_ct'] == 8. and plan['plan_cost']['eur'] == pytest.approx(7.4 * .08)


def test_a_charge_names_the_source_that_covers_most_of_it():
    # 3.7 kWh: 1 kWh from the grid, 1.5 kWh PV surplus, 1.2 kWh from the house battery.
    mostly_pv = row(0, 3700, 40, grid=1000, solar=2000, house=500)
    mostly_battery = row(1, 3700, 47.4, grid=1000, solar=1500, house=500)
    plan = charge_plan(data([mostly_pv, mostly_battery, row(2, 0, 54.8, length=6)]), NOW, pv_price_ct=8.)
    assert [item['kind'] for item in plan['segments']] == ['pv', 'battery', 'pause']
    pv, battery, _ = plan['segments']
    assert (pv['grid_kwh'], pv['pv_kwh'], pv['battery_kwh']) == pytest.approx((1, 1.5, 1.2))
    assert (battery['grid_kwh'], battery['pv_kwh'], battery['battery_kwh']) == pytest.approx((1, 1, 1.7))
    assert plan['plan_cost']['eur'] == pytest.approx(2 * .30 + 5.4 * .08)


def test_a_forecast_without_pv_values_keeps_the_rest_of_a_charge_as_pv():
    rows = [row(0, 3700, 40), row(1, 0, 47.4, length=7)]
    del rows[0]['solar']
    plan = charge_plan(data(rows), NOW, pv_price_ct=8.)
    assert [item['kind'] for item in plan['segments']] == ['pv', 'pause']
    assert plan['pv_kwh'] == pytest.approx(3.7) and plan['battery_kwh'] == 0


def test_vehicles_charging_together_share_the_site_grid_and_pv_once():
    from custom_components.eos_energiezentrale.energy.adapters.history import vehicle_forecast
    # 4 kW PV, 1 kW house and 3 kW import supply two vehicles with 3 kW each.
    curve = {'car': 3000, 'car_soc': 40}
    site = {key: value for key, value in row(0, 0, 0, grid=3000, solar=4000, house=1000).items() if key not in curve}
    rows = [{**site, 'vehicles': {'ev1': curve, 'ev2': curve}}]
    plans = [charge_plan(data(vehicle_forecast(rows, None, name)), NOW, pv_price_ct=8.) for name in ('ev1', 'ev2')]
    assert sum(plan['grid_kwh'] for plan in plans) == pytest.approx(3)
    assert sum(plan['pv_kwh'] for plan in plans) == pytest.approx(3)
    assert sum(plan['plan_cost']['eur'] for plan in plans) == pytest.approx(3 * .30 + 3 * .08)


def test_immediate_charging_leaves_the_pv_planned_for_other_vehicles():
    rows = [{**row(0, 0, 79, solar=4000, house=0), 'fleet_car': 3000}]
    plan = charge_plan(data(rows, live={'car_soc': 78, 'car_connected': True},
                            charge_limits={**LIMITS, 'maximum_w': 2000}), NOW, pv_price_ct=8.)
    # 1 kWh in half an hour: the other vehicle leaves 1 kW of the 4 kW surplus.
    assert plan['immediate_cost']['pv_kwh'] == pytest.approx(.5)


def test_immediate_charging_counts_pv_only_until_it_finishes():
    rows = [row(0, 0, 78, solar=1500, house=500)]
    plan = charge_plan(data(rows, live={'car_soc': 78, 'car_connected': True},
                            charge_limits={**LIMITS, 'maximum_w': 10000}), NOW, pv_price_ct=8.)
    # 1 kWh takes six minutes; the 1 kW surplus contributes 0.1 kWh.
    now = plan['immediate_cost']
    assert now['pv_kwh'] == pytest.approx(.1) and now['grid_kwh'] == pytest.approx(.9)
    assert now['eur'] == pytest.approx(.278) and now['reached_at'] == (NOW + timedelta(minutes=6)).isoformat()


def test_a_target_reached_exactly_at_departure_is_reached():
    departure = NOW + timedelta(hours=1)
    rows = [row(0, 1000, 78, grid=1000), row(1, 5000, 80, grid=5000)]
    plan = charge_plan(data(rows, live={'car_soc': 78, 'car_connected': True}, charge_departure=departure.isoformat()),
                       NOW, pv_price_ct=8.)
    assert plan['reached_at'] == departure.isoformat() and plan['buffer_s'] == 0
    assert plan['curve'][-1] == {'time': departure.isoformat(), 'soc': 80}
    # The energy after the departure stays out of the plan.
    assert plan['grid_kwh'] == pytest.approx(1)


@pytest.mark.parametrize('fast', [False, True])
def test_battery_control_alone_leaves_the_vehicle_plan_display_only(fast):
    control = {'battery': {'enabled': True}, 'vehicle': {'enabled': False}}
    assert charge_plan(data(plan_rows(), control=control, settings={'fast': fast}), NOW, 8.)['state'] == 'read_only'
    control['vehicle']['enabled'] = True
    assert charge_plan(data(plan_rows(), control=control), NOW, 8.)['state'] == 'active'
