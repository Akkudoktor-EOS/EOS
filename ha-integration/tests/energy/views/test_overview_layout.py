import json

import pytest

from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from custom_components.eos_energiezentrale.energy.views.overview_layout import (
    MAX_ITEMS, consumer_options, default_layout, live_values, load_layout, periods, previous_date,
    previous_periods, save_layout, tile_key, tile_values, validate_layout,
)


def test_the_default_is_the_previous_start_page():
    assert [tile_key(item) for item in default_layout()] == [
        'pv_today::', 'grid::', 'battery::', 'savings:day:total', 'flow::', 'plan::']
    # A fresh copy: editing the returned layout never changes the default.
    default_layout()[0]['id'] = 'grid'
    assert default_layout()[0] == {'id': 'pv_today'}


def test_a_layout_keeps_the_chosen_order_and_tiles():
    layout = [{'id': 'flow'}, {'id': 'price_now'}, {'id': 'consumption', 'period': 'year', 'consumer': 'heat'},
              {'id': 'pv_energy', 'period': 'month'}, {'id': 'cost', 'period': 'month', 'consumer': 'car/a/b'},
              {'id': 'savings', 'period': 'year', 'consumer': 'total'}]
    assert validate_layout(layout) == layout
    assert periods(layout) == ['month', 'year']
    assert validate_layout([]) == []


@pytest.mark.parametrize('layout', [
    None, {}, [{'id': 'unknown'}], [{'id': 'flow', 'period': 'day'}], [{'id': 'flow'}, {'id': 'flow'}],
    [{'id': 'consumption', 'period': 'week', 'consumer': 'total'}],
    [{'id': 'consumption', 'period': 'day'}],
    [{'id': 'consumption', 'period': 'day', 'consumer': 'garage'}],
    [{'id': 'consumption', 'period': 'day', 'consumer': 'car/\n'}],
    [{'id': 'pv_energy', 'period': 'day', 'consumer': 'total'}],
    [{'id': 'savings', 'period': 'day', 'consumer': 'total'}] * 2,
    [{'id': 'grid'}] + [{'id': 'consumption', 'period': 'day', 'consumer': f'car/{index}'} for index in range(MAX_ITEMS)],
])
def test_an_invalid_layout_is_rejected_with_a_fixed_reason(layout):
    with pytest.raises(BackendError) as error:
        validate_layout(layout)
    assert error.value.reason == 'invalid_layout' and error.value.fields == ['layout']


def test_a_stored_layout_survives_and_an_unreadable_one_falls_back_to_the_default(tmp_path):
    path = tmp_path / 'overview.json'
    assert load_layout(path) == (default_layout(), None)
    save_layout(path, [{'id': 'plan'}, {'id': 'grid'}])
    assert load_layout(path) == ([{'id': 'plan'}, {'id': 'grid'}], None)
    assert not path.with_suffix('.tmp').exists()
    for content in ('{broken', json.dumps([{'id': 'unknown'}])):
        path.write_text(content, encoding='utf-8')
        layout, error = load_layout(path)
        assert layout == default_layout() and isinstance(error, ValueError)


def report(**values):
    amount = {'kwh': 12.5, 'cost_eur': 3.1, 'cost_available': True, 'cost_partial': False, 'average_price_ct': 24.8}
    result = {'total': {'total': amount},
              'consumers': {'heat': {'total': {**amount, 'kwh': 4., 'cost_eur': None, 'cost_available': False}},
                            'car': {'total': {**amount, 'kwh': 6., 'estimated': True}}},
              'balance': {'pv_kwh': 20.},
              'savings': {'saving_eur': 1.5, 'percent': 12.0, 'estimated': False,
                          'consumers': {'heat': {'saving_eur': -0.2, 'percent': None, 'estimated': True}}}}
    result.update(values)
    return result


def test_period_tiles_take_their_values_from_the_report_of_their_period():
    layout = [{'id': 'grid'}, {'id': 'consumption', 'period': 'month', 'consumer': 'total'},
              {'id': 'consumption', 'period': 'month', 'consumer': 'car'},
              {'id': 'cost', 'period': 'month', 'consumer': 'total'}, {'id': 'cost', 'period': 'month', 'consumer': 'heat'},
              {'id': 'savings', 'period': 'month', 'consumer': 'total'}, {'id': 'savings', 'period': 'month', 'consumer': 'heat'},
              {'id': 'savings', 'period': 'month', 'consumer': 'house'}, {'id': 'pv_energy', 'period': 'month'},
              {'id': 'consumption', 'period': 'year', 'consumer': 'house'}, {'id': 'cost', 'period': 'day', 'consumer': 'total'}]
    values = tile_values(layout, {'month': report(), 'year': None})
    assert values == {
        'consumption:month:total': {'available': True, 'kwh': 12.5, 'estimated': False},
        'consumption:month:car': {'available': True, 'kwh': 6., 'estimated': True},
        'cost:month:total': {'available': True, 'eur': 3.1, 'partial': False, 'estimated': False, 'price_ct': 24.8},
        'cost:month:heat': {'available': False, 'eur': None, 'partial': False, 'estimated': False, 'price_ct': 24.8},
        'savings:month:total': {'available': True, 'eur': 1.5, 'percent': 12.0, 'estimated': False},
        'savings:month:heat': {'available': True, 'eur': -0.2, 'percent': None, 'estimated': True},
        'savings:month:house': {'available': False},
        'pv_energy:month:': {'available': True, 'kwh': 20.},
        # The year report is unavailable; the day was not requested.
        'consumption:year:house': {'available': False},
    }


def test_the_editor_offers_the_consumers_of_the_installation():
    assert consumer_options({'heat': False, 'car': False}, []) == [{'key': 'total'}, {'key': 'house'}]
    single = consumer_options({'heat': True, 'car': True}, [{'id': 'id4', 'name': 'VW ID.4'}])
    assert single == [{'key': 'total'}, {'key': 'house'}, {'key': 'heat'}, {'key': 'car'}]
    fleet = consumer_options({'car': True}, [{'id': 'id4', 'name': 'VW ID.4'}, {'id': 'a/b', 'name': None}])
    assert fleet[2:] == [{'key': 'car'}, {'key': 'car/id4', 'name': 'VW ID.4'}, {'key': 'car/a/b', 'name': 'a/b'}]


def test_grid_price_grid_energy_and_battery_supply_describe_the_whole_home():
    layout = [{'id': 'grid_price', 'period': 'year'}, {'id': 'grid_energy', 'period': 'year'},
              {'id': 'battery_energy', 'period': 'year'}, {'id': 'battery_energy', 'period': 'month'},
              {'id': 'grid_price', 'period': 'day'}]
    year = {'balance': {'grid_import_kwh': 900.5, 'export_kwh': 1200., 'grid_import_price_ct': 28.4,
                        'grid_import_cost_eur': 255.7, 'cost_partial': True, 'estimated': False},
            'total': {'total': {'kwh': 4000., 'sources': {'battery': {'kwh': 850., 'average_price_ct': 9.5}}}}}
    # Without battery energy the month shows 0 kWh, not a missing value.
    month = {'balance': {}, 'total': {'total': {'kwh': 300., 'sources': {'grid': {'kwh': 300.}}}}}
    assert validate_layout(layout) == layout
    assert tile_values(layout, {'year': year, 'month': month, 'day': {}}) == {
        'grid_price:year:': {'available': True, 'price_ct': 28.4, 'eur': 255.7, 'partial': True},
        'grid_energy:year:': {'available': True, 'kwh': 900.5, 'export_kwh': 1200., 'estimated': False},
        'battery_energy:year:': {'available': True, 'kwh': 850., 'price_ct': 9.5, 'estimated': False},
        'battery_energy:month:': {'available': True, 'kwh': 0., 'price_ct': None, 'estimated': False},
        'grid_price:day:': {'available': False, 'price_ct': None, 'eur': None, 'partial': False},
    }
    with pytest.raises(BackendError):
        validate_layout([{'id': 'grid_energy', 'period': 'year', 'consumer': 'heat'}])


def test_grid_and_battery_costs_of_a_period():
    layout = [{'id': 'grid_cost', 'period': 'month'}, {'id': 'battery_cost', 'period': 'month'},
              {'id': 'battery_cost', 'period': 'year'}, {'id': 'battery_cost', 'period': 'day'},
              {'id': 'cost', 'period': 'month', 'consumer': 'car'}]
    month = {'balance': {'grid_import_cost_eur': 61.2, 'grid_import_price_ct': 27.1, 'cost_partial': False},
             'total': {'total': {'kwh': 400., 'sources': {'battery': {'kwh': 80., 'cost_eur': 7.6, 'average_price_ct': 9.5}}}},
             'consumers': {'car': {'total': {'kwh': 150., 'cost_eur': 21.3, 'cost_available': True}}}}
    # Battery energy without a known price has no cost; without battery energy the cost is zero.
    year = {'total': {'total': {'kwh': 4000., 'sources': {'battery': {'kwh': 850.}}}}}
    day = {'total': {'total': {'kwh': 10., 'sources': {}}}}
    values = tile_values(layout, {'month': month, 'year': year, 'day': day})
    assert values['grid_cost:month:'] == {'available': True, 'eur': 61.2, 'price_ct': 27.1, 'partial': False}
    assert values['battery_cost:month:'] == {'available': True, 'kwh': 80., 'price_ct': 9.5, 'estimated': False,
                                             'eur': 7.6, 'partial': False}
    assert values['battery_cost:year:'] == {'available': False}
    assert values['battery_cost:day:']['eur'] == 0. and values['battery_cost:day:']['available']
    assert values['cost:month:car']['eur'] == 21.3


ZONE = ZoneInfo('Europe/Berlin')


def test_home_ratios_feed_in_net_cost_and_savings_split_of_a_period():
    layout = [{'id': kind, 'period': 'month'} for kind in ('autarky', 'self_consumption', 'feed_in', 'net_cost', 'savings_split')]
    month = {'balance': {'autarky_percent': 71.5, 'self_consumption_percent': 64.2, 'pv_kwh': 410., 'export_kwh': 120.,
                         'export_eur': 9.6, 'feed_in_price_ct': 8., 'net_eur': 48.3, 'base_eur': 12., 'cost_partial': False},
             'savings': {'saving_eur': 18.4, 'car_eur': 11.1, 'other_eur': 7.3, 'estimated': True}}
    assert tile_values(layout, {'month': month}) == {
        'autarky:month:': {'available': True, 'percent': 71.5},
        'self_consumption:month:': {'available': True, 'percent': 64.2, 'kwh': 410.},
        'feed_in:month:': {'available': True, 'kwh': 120., 'eur': 9.6, 'price_ct': 8.},
        'net_cost:month:': {'available': True, 'eur': 48.3, 'base_eur': 12., 'partial': False},
        'savings_split:month:': {'available': True, 'eur': 18.4, 'car_eur': 11.1, 'other_eur': 7.3, 'estimated': True},
    }
    assert tile_values(layout, {'month': {}})['autarky:month:']['available'] is False


def test_comparison_uses_the_whole_previous_period_and_the_projection_the_elapsed_share():
    layout = [{'id': 'cost_compare', 'period': 'month'}, {'id': 'cost_forecast', 'period': 'month'},
              {'id': 'cost_forecast', 'period': 'year'}]
    assert previous_periods(layout) == ['month'] and periods(layout) == ['month', 'year']
    assert previous_date('day', date(2026, 3, 1)) == date(2026, 2, 28)
    assert previous_date('month', date(2026, 1, 15)) == date(2025, 12, 1)
    assert previous_date('year', date(2026, 6, 30)) == date(2025, 1, 1)
    cost = lambda eur: {'total': {'total': {'kwh': 1., 'cost_eur': eur}}}
    month = {**cost(40.), 'date': '2026-12-01', 'end': '2027-01-01'}
    year = {**cost(500.), 'date': '2026-01-01', 'end': '2027-01-01'}
    # 10 of 31 December days have passed; the year is in its first days of the first month.
    now = datetime(2026, 12, 11, tzinfo=ZONE)
    values = tile_values(layout, {'month': month, 'year': year}, {'month': cost(110.)}, now)
    assert values['cost_compare:month:'] == {'available': True, 'eur': 40., 'previous_eur': 110.}
    assert values['cost_forecast:month:']['eur'] == pytest.approx(40 * 31 / 10)
    assert values['cost_forecast:month:']['estimated'] is True
    early = tile_values(layout, {'month': {**month, 'date': '2026-12-01'}}, {}, datetime(2026, 12, 1, 6, tzinfo=ZONE))
    assert early['cost_forecast:month:'] == {'available': False}
    with pytest.raises(BackendError):
        validate_layout([{'id': 'cost_forecast', 'period': 'day'}])


NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


def rows(prices, soc=None, start=NOW - timedelta(minutes=30), step=timedelta(minutes=30)):
    return [{'time': (start + step * index).isoformat(), 'end': (start + step * (index + 1)).isoformat(), 'price': price,
             **({'battery_soc': soc[index]} if soc else {})} for index, price in enumerate(prices)]


def test_the_cheapest_hour_of_the_next_day_and_the_current_price():
    forecast = rows([30, 31, 29, 20, 18, 26, 40])
    values = live_values([{'id': 'cheapest_window'}], {'forecast': forecast}, NOW)
    window = values['cheapest_window::']
    # 20 and 18 ct in two half hours: one hour at 19 ct from 13:00; now (12:00) costs 31 ct.
    assert window['start'] == (NOW + timedelta(hours=1)).isoformat() and window['end'] == (NOW + timedelta(hours=2)).isoformat()
    assert window['price_ct'] == pytest.approx(19) and window['now_price_ct'] == 31
    assert live_values([{'id': 'cheapest_window'}], {'forecast': rows([30])}, NOW)['cheapest_window::'] == {'available': False}


def test_battery_outlook_names_the_next_full_or_empty_battery():
    data = {'settings': {'battery_min_soc': 20, 'battery_max_soc': 90}, 'live': {'battery_soc': 60},
            'forecast': rows([30] * 6, soc=[60, 70, 80, 90, 90, 70])}
    outlook = live_values([{'id': 'battery_outlook'}], data, NOW)['battery_outlook::']
    assert outlook == {'available': True, 'state': 'full', 'time': (NOW + timedelta(hours=1)).isoformat(), 'soc': 90}
    data['forecast'] = rows([30] * 4, soc=[60, 40, 20, 20])
    assert live_values([{'id': 'battery_outlook'}], data, NOW)['battery_outlook::']['state'] == 'empty'
    data['forecast'] = rows([30] * 4, soc=[60, 55, 50, 50])
    assert live_values([{'id': 'battery_outlook'}], data, NOW)['battery_outlook::'] == {'available': True, 'state': 'steady', 'soc': 60}


def test_pv_tomorrow_and_the_vehicle_tile():
    data = {'pv_forecast_totals': [{'kwh': 2., 'total_kwh': 5.5}, {'kwh': 9.2}], 'features': {'car': True},
            'vehicle_name': 'Leapmotor', 'live': {'car_soc': 57, 'car_range': 210, 'car_range_source': 'vehicle',
                                                  'car_connected': True, 'car': 3600},
            'charge_plan': {'target_soc': 80, 'reached_at': '2026-12-07T05:30:00+00:00', 'state': 'active'}}
    values = live_values([{'id': 'pv_tomorrow'}, {'id': 'vehicle', 'consumer': 'car'}], data, NOW)
    assert values['pv_tomorrow::'] == {'available': True, 'kwh': 9.2, 'today_kwh': 5.5}
    assert values['vehicle::car'] == {'available': True, 'name': 'Leapmotor', 'soc': 57, 'range_km': 210,
                                      'range_estimated': False, 'connected': True, 'charging_w': 3600, 'target_soc': 80,
                                      'reached_at': '2026-12-07T05:30:00+00:00', 'plan_state': 'active'}
    fleet = {'features': {'car': True}, 'vehicles': [
        {'id': 'id4', 'name': 'VW ID.4', 'live': {'car_soc': 40, 'car_connected': False}, 'charge_plan': None},
        {'id': 'a/b', 'name': 'Leapmotor', 'live': {'car_soc': 75, 'car_range': 180.4, 'car_range_source': 'estimate'}}]}
    values = live_values([{'id': 'vehicle', 'consumer': 'car/a/b'}, {'id': 'vehicle', 'consumer': 'car/gone'}], fleet, NOW)
    assert values['vehicle::car/a/b']['range_km'] == 180.4 and values['vehicle::car/a/b']['range_estimated'] is True
    assert values['vehicle::car/gone'] == {'available': False}
    assert validate_layout([{'id': 'vehicle', 'consumer': 'car/a/b'}]) == [{'id': 'vehicle', 'consumer': 'car/a/b'}]
    for raw in ({'id': 'vehicle', 'consumer': 'heat'}, {'id': 'vehicle'}, {'id': 'vehicle', 'consumer': 'car', 'period': 'day'}):
        with pytest.raises(BackendError):
            validate_layout([raw])


def test_comparison_and_projection_of_unpriced_consumption_are_unavailable_instead_of_free():
    layout = [{'id': 'cost_compare', 'period': 'month'}, {'id': 'cost_forecast', 'period': 'month'}]
    cost = lambda **values: {'date': '2026-12-01', 'end': '2027-01-01', 'total': {'total': {'kwh': 10., **values}}}
    unpriced, known = cost(cost_eur=0., cost_available=False), cost(cost_eur=40., cost_available=True)
    now = datetime(2026, 12, 11, tzinfo=ZONE)
    values = tile_values(layout, {'month': unpriced}, {'month': known}, now)
    assert values['cost_compare:month:'] == {'available': False, 'eur': None, 'previous_eur': 40.}
    assert values['cost_forecast:month:'] == {'available': False}
    values = tile_values(layout, {'month': known}, {'month': unpriced}, now)
    assert values['cost_compare:month:']['previous_eur'] is None
    # A known cost of zero stays one, and a partly priced one says so.
    values = tile_values(layout, {'month': cost(cost_eur=0., cost_available=True, cost_partial=True)}, {}, now)
    assert values['cost_forecast:month:'] == {'available': True, 'eur': 0., 'so_far_eur': 0., 'estimated': True, 'partial': True}


def test_grid_cost_is_partial_when_the_storage_charged_at_an_unknown_price():
    balance = {'grid_import_cost_eur': 1., 'grid_import_price_ct': 30., 'cost_partial': False, 'grid_cost_partial': True}
    values = tile_values([{'id': 'grid_cost', 'period': 'month'}, {'id': 'grid_price', 'period': 'month'}], {'month': {'balance': balance}})
    assert values['grid_cost:month:']['partial'] is True and values['grid_price:month:']['partial'] is True


def test_feed_in_without_a_known_tariff_has_no_credit_instead_of_zero():
    layout = [{'id': 'feed_in', 'period': 'month'}]
    unknown = {'export_kwh': 12., 'export_eur': 0., 'export_available': False, 'feed_in_price_ct': None}
    assert tile_values(layout, {'month': {'balance': unknown}})['feed_in:month:'] == {
        'available': True, 'kwh': 12., 'eur': None, 'price_ct': None}
    # A known tariff of zero stays a credit of zero.
    free = {**unknown, 'export_available': True, 'feed_in_price_ct': 0.}
    assert tile_values(layout, {'month': {'balance': free}})['feed_in:month:']['eur'] == 0.
