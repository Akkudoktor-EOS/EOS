"""The facts of the Forecasts page are worked out by the backend: the worth of the battery charge at the plan end, the
parts of the plan cost, the price levels, the cheapest stretch of hours and the price as days by hours.

Every value is invented. The price series of the overview below is the one the panel's tests use: two published days
at 20 + hour ct and one estimated day at 18 + hour / 2 ct, for Thursday 2026-12-17 14:30 in Berlin.
"""
import json
import re
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from custom_components.eos_energiezentrale.energy.views import forecast_facts as facts
from custom_components.eos_energiezentrale.energy.views.forecast_facts import (
    PAST_DAYS, cost, hourly_means, level_of, plan_facts, price_facts, saving, terciles)
from helpers.common import ROOT

HOUR = 3_600_000
DAY = 24 * HOUR
BERLIN = ZoneInfo('Europe/Berlin')
NOW = int(datetime(2026, 12, 17, 13, 30, tzinfo=timezone.utc).timestamp() * 1000)
# Local midnight of today in Berlin.
TODAY = int(datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc).timestamp() * 1000)


def hours(start, count, value):
    return [[start + index * HOUR, value(index % 24, index)] for index in range(count)]


def overview(price=None, **values):
    """The overview of the panel's tests: the price section can be replaced by a list of prices from 16:00 today."""
    published = hours(TODAY, 48, lambda hour, _: 20 + hour)
    estimated = hours(TODAY + 2 * DAY, 24, lambda hour, _: 18 + hour / 2)
    section = {'unit': 'ct/kWh', 'price': published, 'now': 24.5, 'estimated_from': TODAY + 2 * DAY,
               'estimate_beyond_horizon': estimated, 'daily': []}
    return {'generated_at': NOW, 'timezone': 'Europe/Berlin', 'start': TODAY - 7 * DAY, 'end': TODAY + 3 * DAY, 'today': TODAY,
            'price': {**section, **(price or {})}, **values}


def priced(prices):
    """The price of the overview replaced by these hourly values from 16:00 on, today; the first one is the price now."""
    points = [[TODAY + 16 * HOUR + index * HOUR, value] for index, value in enumerate(prices)]
    return overview({'price': points, 'estimate_beyond_horizon': [], 'estimated_from': None, 'now': prices[0]})


def terminal(battery_wh=12500, energy=(0, 2500, 5000, 7500, 10000, 12500, 15000),
             value=(-8.46, -7.06, -5.76, -4.61, -3.74, -3.2, -3.07)):
    return {'battery_energy_wh': battery_wh, 'curve': {'energy_wh': list(energy), 'value_euro': list(value)}}


def plan(**values):
    """What EOS reports for the battery left at the plan end: 12.5 kWh, a credit of -3.20 EUR that is
    -6.00 for the power of the outlook and +2.80 for the charge at its end; 8.30 - (-3.20) = 11.50 EUR."""
    return {'terminal': terminal(), 'tail': {'operating_euro': -6.0, 'continuation_euro': 2.8, 'end_hour': 72.0},
            'objective': {'balance_eur': 8.3, 'terminal_value_eur': -3.2, 'vehicle_value_eur': 0.0,
                          'heat_terminal_eur': 0.0, 'comfort_penalty_eur': 0.0, 'total_eur': 11.5}, **values}


def jagged(slope=lambda index: 1.0):
    """100 points whose worth per kWh jumps between 45 and 22 ct from point to point, like the grid steps of EOS."""
    energy, value = [], [-5.0]
    for index in range(100):
        energy.append(index * 150)
        if index > 0:
            value.append(value[index - 1] + (0.22 if index % 6 == 0 else 0.45) * 0.15 * slope(index))
    return energy, value


class SavingTests(unittest.TestCase):
    def test_the_charge_at_the_plan_end_saves_the_difference_to_an_empty_battery_never_the_credit(self):
        result = saving(terminal())
        # 12.5 kWh of the curve: -3.20 - (-8.46) = 5.26 EUR, about 42 ct/kWh; the credit of the objective (-3.20) is not it.
        self.assertAlmostEqual(result['worth_euro'], 5.26, places=10)
        self.assertAlmostEqual(result['average_ct_per_kwh'], 42.08, places=8)
        self.assertEqual(result['kwh'], 12.5)
        self.assertTrue(result['falls'])
        self.assertEqual(len(result['curve']), 7)
        self.assertEqual(result['curve'][0], [0, 0])
        self.assertEqual(result['curve'][6][0], 15)
        self.assertAlmostEqual(result['curve'][6][1], 5.39, places=10)

    def test_it_does_not_depend_on_the_level_of_the_curve(self):
        shifted = terminal(value=[euro + 100 for euro in terminal()['curve']['value_euro']])
        self.assertAlmostEqual(saving(shifted)['worth_euro'], 5.26, places=8)
        self.assertEqual(saving(shifted)['curve'][0], [0, 0])

    def test_it_interpolates_between_the_breakpoints_and_reads_the_nearest_end_beyond_the_curve(self):
        # 1 kWh of the first 2.5 kWh that save 1.40 EUR.
        self.assertAlmostEqual(saving(terminal(battery_wh=1000))['worth_euro'], 0.56, places=10)
        beyond = saving(terminal(battery_wh=20000))
        self.assertAlmostEqual(beyond['worth_euro'], 5.39, places=10)
        self.assertEqual(beyond['kwh'], 20)
        # The average is per kWh of the curve, not of the charge beyond it.
        self.assertAlmostEqual(beyond['average_ct_per_kwh'], 5.39 * 100 / 15, places=8)

    def test_there_is_no_saving_for_an_empty_battery_or_a_charge_that_saves_nothing(self):
        self.assertIsNone(saving(terminal(battery_wh=0)))
        self.assertIsNone(saving(terminal(battery_wh=-50)))
        self.assertIsNone(saving(terminal(energy=[0, 5000, 10000], value=[-3, -3, -3])))
        self.assertIsNone(saving(terminal(energy=[0, 5000, 10000], value=[-3, -4, -5])))
        self.assertIsNone(saving(terminal(energy=[0, 5000, 10000], value=[0, 0.004, 0.004], battery_wh=10000)))

    def test_every_further_kwh_is_worth_less_only_where_the_worth_clearly_falls(self):
        self.assertTrue(saving(terminal())['falls'])
        for value in ([0, 2, 4, 6], [0, 1, 3, 6]):
            self.assertFalse(saving(terminal(10000, [0, 5000, 10000, 15000], value))['falls'], value)
        # Falling by 1.6 ct/kWh from the first to the last part of the curve is not clear enough.
        self.assertFalse(saving(terminal(10000, [0, 5000, 10000, 15000], [0, 2.08, 4.08, 6.08]))['falls'])

    def test_the_steps_of_the_grid_do_not_decide_whether_the_worth_falls(self):
        energy, value = jagged()
        even = saving(terminal(12000, energy, value))
        self.assertFalse(even['falls'])
        # Smoothed over the charge the worth is the one of the grid steps on average: about 41 ct/kWh.
        self.assertGreater(even['average_ct_per_kwh'], 40)
        self.assertLess(even['average_ct_per_kwh'], 42.5)
        energy, value = jagged(lambda index: 1.6 - index / 80)
        self.assertTrue(saving(terminal(12000, energy, value))['falls'])

    def test_a_curve_that_does_not_hold_together_gives_no_saving(self):
        self.assertIsNone(saving(None))
        self.assertIsNone(saving({}))
        self.assertIsNone(saving({'battery_energy_wh': 1000}))
        self.assertIsNone(saving(terminal(energy=[0, 5000], value=[0])))
        self.assertIsNone(saving(terminal(energy=[0], value=[0])))
        self.assertIsNone(saving(terminal(energy=[0, 5000], value=[0, float('nan')])))
        self.assertIsNone(saving(terminal(energy=[0, 5000], value=[0, 'x'])))
        self.assertIsNone(saving(terminal(energy=[5000, 0], value=[0, 1])))
        self.assertIsNone(saving(terminal(energy=[0, 0], value=[0, 1])))
        self.assertIsNone(saving(terminal(battery_wh=float('nan'))))
        self.assertIsNone(saving(terminal(energy='0,5000')))


def amounts(result):
    return [(line['id'], round(line['amount_euro'], 10)) for line in result['lines']]


class CostTests(unittest.TestCase):
    def test_the_credit_for_the_battery_is_split_into_the_outlook_and_the_charge_at_its_end(self):
        result = cost(plan())
        self.assertEqual(amounts(result), [('balance', 8.3), ('tail_operating', 6.0), ('tail_continuation', -2.8)])
        self.assertEqual(result['lines'][1]['hours'], 72.0)
        self.assertEqual(result['total_euro'], 11.5)
        # 8.30 + 6.00 - 2.80 = 11.50: no credit appears as a cost.
        self.assertAlmostEqual(sum(line['amount_euro'] for line in result['lines']), result['total_euro'], places=10)

    def test_the_real_shape_splits_the_same_way(self):
        result = cost({'objective': {'balance_eur': 21.15, 'terminal_value_eur': -8.28, 'total_eur': 29.43},
                       'tail': {'operating_euro': -15.4, 'continuation_euro': 7.12, 'end_hour': 72}})
        self.assertEqual(amounts(result), [('balance', 21.15), ('tail_operating', 15.4), ('tail_continuation', -7.12)])
        self.assertAlmostEqual(sum(line['amount_euro'] for line in result['lines']), 29.43, places=10)

    def test_without_an_outlook_the_credit_is_one_line_with_the_sign_it_has_in_the_sum(self):
        fixed = {'balance_eur': 1.25, 'terminal_value_eur': 0.87, 'heat_terminal_eur': 0.05, 'total_eur': 0.43}
        for tail in (None, {'operating_euro': 0, 'continuation_euro': 0, 'end_hour': 48}):
            result = cost({'objective': fixed, 'tail': tail})
            self.assertEqual(amounts(result), [('balance', 1.25), ('terminal', -0.87), ('heat_terminal', 0.05)], tail)
            self.assertEqual(result['total_euro'], 0.43)
        self.assertEqual(amounts(cost({'objective': fixed})), [('balance', 1.25), ('terminal', -0.87), ('heat_terminal', 0.05)])

    def test_what_the_two_parts_do_not_explain_is_not_split(self):
        objective = {'balance_eur': 8.3, 'terminal_value_eur': -3.2, 'total_eur': 11.5}
        self.assertEqual(amounts(cost({'objective': objective, 'tail': {'operating_euro': -6, 'continuation_euro': 2, 'end_hour': 72}})),
                         [('balance', 8.3), ('terminal', 3.2)])
        for tail in ({'operating_euro': float('nan'), 'continuation_euro': 2.8, 'end_hour': 72},
                     {'operating_euro': -6, 'continuation_euro': 2.8},
                     {'operating_euro': -6, 'continuation_euro': 'x', 'end_hour': 72}, 'tail'):
            self.assertEqual([line['id'] for line in cost({'objective': objective, 'tail': tail})['lines']], ['balance', 'terminal'], tail)

    def test_each_part_carries_the_sign_it_has_in_the_sum_surcharges_plus_credits_minus(self):
        parts = {'balance_eur': 1, 'terminal_value_eur': 0.5, 'vehicle_value_eur': 0.4, 'heat_terminal_eur': 0.3,
                 'vehicle_target_penalty_eur': 0.2, 'full_charge_penalty_eur': 0.1, 'reserve_penalty_eur': 0.05,
                 'ac_break_even_penalty_eur': 0.06, 'import_limit_penalty_eur': 0.07, 'comfort_penalty_eur': 0.08,
                 'protection_penalty_eur': 0.09, 'total_eur': 1.05}
        result = cost({'objective': parts})
        self.assertEqual([line['id'] for line in result['lines']],
                         ['balance', 'terminal', 'vehicle_value', 'heat_terminal', 'vehicle_target', 'full_charge',
                          'reserve', 'break_even', 'import_limit', 'comfort', 'protection'])
        signs = {line['id']: 1 if line['amount_euro'] > 0 else -1 for line in result['lines']}
        self.assertEqual(signs, {'balance': 1, 'terminal': -1, 'vehicle_value': -1, 'heat_terminal': 1, 'vehicle_target': 1,
                                 'full_charge': 1, 'reserve': 1, 'break_even': 1, 'import_limit': 1, 'comfort': 1, 'protection': 1})
        self.assertAlmostEqual(sum(line['amount_euro'] for line in result['lines']), result['total_euro'], places=10)

    def test_a_part_that_is_zero_or_rounds_to_zero_is_left_out(self):
        result = cost({'objective': {'balance_eur': 2, 'comfort_penalty_eur': 0.004, 'protection_penalty_eur': 0, 'total_eur': 2.004}})
        self.assertEqual([line['id'] for line in result['lines']], ['balance'])
        self.assertEqual(cost({'objective': {'balance_eur': -0.004, 'total_eur': 0}}), None)

    def test_what_the_panel_has_no_line_for_stays_visible_so_that_the_lines_add_up(self):
        result = cost({'objective': {'balance_eur': 1, 'future_penalty_eur': 0.5, 'total_eur': 1.5}})
        self.assertEqual(amounts(result), [('balance', 1), ('other', 0.5)])
        # Also next to the split of the credit.
        result = cost(plan(objective={'balance_eur': 8.3, 'terminal_value_eur': -3.2, 'future_penalty_eur': 0.5, 'total_eur': 12}))
        self.assertEqual(amounts(result), [('balance', 8.3), ('tail_operating', 6.0), ('tail_continuation', -2.8), ('other', 0.5)])

    def test_a_credit_of_a_part_the_panel_knows_is_shown_with_the_sign_it_has_in_the_sum(self):
        result = cost({'objective': {'balance_eur': 0.2, 'vehicle_value_eur': 0.5, 'total_eur': -0.3}})
        self.assertEqual(amounts(result), [('balance', 0.2), ('vehicle_value', -0.5)])
        self.assertEqual(result['total_euro'], -0.3)

    def test_without_a_sum_the_lines_come_without_it(self):
        self.assertEqual(cost({'objective': {'balance_eur': 1}}), {'lines': [{'id': 'balance', 'amount_euro': 1.0}], 'total_euro': None})

    def test_there_is_nothing_without_parts_or_when_all_are_zero(self):
        for value in (None, {}, {'objective': None}, {'objective': {}}, {'objective': 'x'},
                      {'objective': {'balance_eur': 0, 'terminal_value_eur': 0, 'total_eur': 0},
                       'tail': {'operating_euro': 0, 'continuation_euro': 0, 'end_hour': 48}}):
            self.assertIsNone(cost(value), value)

    def test_every_line_the_backend_delivers_has_its_text_in_all_three_languages(self):
        ids = [line for _, _, line in facts.COST_PARTS] + ['tail_operating', 'tail_continuation', 'other', 'total']
        for code in ('de', 'en', 'es'):
            messages = json.loads((ROOT / 'custom_components' / 'eos_energiezentrale' / 'energy' / 'i18n' / f'{code}.json')
                                  .read_text(encoding='utf-8'))['messages']
            for line in ids:
                self.assertTrue(messages.get(f'plan.cost_{line}'), (code, line))
            self.assertIn('{hours}', messages['plan.cost_tail_operating'], code)

    def test_the_facts_of_the_plan_hold_the_saving_and_the_cost_or_nothing(self):
        result = plan_facts(plan())
        self.assertAlmostEqual(result['saving']['worth_euro'], 5.26, places=10)
        self.assertEqual(result['cost']['total_euro'], 11.5)
        self.assertIsNone(plan_facts({'terminal': None, 'tail': None, 'objective': {}}))
        self.assertIsNone(plan_facts(None))
        # No battery: the cost split stays.
        self.assertIsNone(plan_facts({'terminal': None, 'objective': {'balance_eur': 1, 'total_eur': 1}})['saving'])


class RoundingTests(unittest.TestCase):
    def test_a_value_is_rounded_half_up_and_never_to_negative_zero(self):
        self.assertEqual(facts.clean(24.5, 0), 25)
        self.assertEqual(facts.clean(-2.5, 0), -2)
        self.assertEqual(str(facts.clean(-0.3, 0)), '0.0')
        self.assertEqual(facts.clean(2.675, 2), 2.68)


class HourlyMeansTests(unittest.TestCase):
    def test_the_samples_of_an_hour_are_one_sample_with_their_mean_at_the_start_of_the_hour(self):
        samples = [(TODAY + 15 * 60_000, 10.0), (TODAY + 45 * 60_000, 20.0), (TODAY + HOUR, 30.0)]
        self.assertEqual(hourly_means(samples, TODAY), [(TODAY, 15.0), (TODAY + HOUR, 30.0)])

    def test_the_hours_are_counted_from_the_origin_so_a_zone_with_a_half_hour_offset_keeps_its_hours(self):
        origin = TODAY + 30 * 60_000
        self.assertEqual(hourly_means([(origin + 10 * 60_000, 1.0), (origin + 70 * 60_000, 2.0)], origin), [(origin, 1.0), (origin + HOUR, 2.0)])

    def test_the_hours_come_in_order_whatever_the_order_of_the_samples(self):
        self.assertEqual([hour for hour, _ in hourly_means([(TODAY + 2 * HOUR, 1.0), (TODAY, 2.0)], TODAY)], [TODAY, TODAY + 2 * HOUR])


class TercileTests(unittest.TestCase):
    def test_the_limits_split_the_values_into_thirds(self):
        limits = terciles([1, 2, 3, 4, 5, 6, 7])
        self.assertAlmostEqual(limits['low'], 3, places=9)
        self.assertAlmostEqual(limits['high'], 5, places=9)
        self.assertEqual([level_of(value, limits) for value in (1, 3, 4, 5, 7)], ['low', 'low', 'mid', 'high', 'high'])

    def test_values_that_are_not_numbers_are_ignored_and_the_limits_interpolate(self):
        self.assertEqual(terciles([float('nan'), 0, 10, 20, 30]), {'low': 10, 'high': 20})
        self.assertAlmostEqual(terciles([0, 2, 4, 6])['low'], 2, places=9)

    def test_there_are_no_limits_for_too_few_values_or_values_that_do_not_differ(self):
        for values in ([1, 2], [5, 5, 5, 5], []):
            self.assertIsNone(terciles(values), values)


class PriceFactsTests(unittest.TestCase):
    def test_the_levels_are_the_thirds_of_the_hourly_prices_of_the_window(self):
        window = price_facts(overview(), BERLIN)['1']
        # Two published days and one estimated day: 72 hours, no hour left out.
        self.assertEqual(len(window['hours']), 72)
        self.assertEqual(window['hours'][0], [TODAY, 20.0, 'low'])
        self.assertEqual(round(window['limits']['low'], 1), 24.8)
        self.assertEqual(round(window['limits']['high'], 1), 31.3)
        counts = {level: sum(1 for _, _, kind in window['hours'] if kind == level) for level in ('low', 'mid', 'high')}
        self.assertTrue(all(count > 10 for count in counts.values()), counts)
        self.assertEqual(sum(counts.values()), 72)
        # The level of every hour is the one of its mean, so the panel colours the bar with it.
        for _, value, level in window['hours']:
            self.assertEqual(level, level_of(value, window['limits']))

    def test_the_price_now_and_its_level_are_those_eos_names_or_else_of_the_hour_of_the_overview(self):
        self.assertEqual(price_facts(overview(), BERLIN)['1']['now'], {'value': 24.5, 'level': 'low'})
        self.assertEqual(price_facts(overview({'now': 40}), BERLIN)['1']['now'], {'value': 40, 'level': 'high'})
        self.assertEqual(price_facts(overview({'now': 28}), BERLIN)['1']['now'], {'value': 28, 'level': 'mid'})
        # Without a price now: the hour that holds the time of the overview, 14:00 local = 34 ct.
        self.assertEqual(price_facts(overview({'now': None}), BERLIN)['1']['now'], {'value': 34.0, 'level': 'high'})
        self.assertEqual(price_facts(overview({'now': 'x'}), BERLIN)['1']['now'], {'value': 34.0, 'level': 'high'})
        # No price now and no hour that holds the time: no price now.
        late = overview({'now': None}, generated_at=TODAY + 5 * DAY)
        self.assertIsNone(price_facts(late, BERLIN)['1']['now'])

    def test_the_cheapest_stretch_is_the_run_of_lower_third_hours_around_the_lowest_price(self):
        window = price_facts(overview(), BERLIN)['1']
        # Saturday 00:00 to 14:00 at 18 to 24.5 ct (the next hour, 25 ct, is above the limit of 24.8 ct).
        self.assertEqual(window['cheapest'], {'from': TODAY + 2 * DAY, 'until': TODAY + 2 * DAY + 14 * HOUR, 'low': 18.0, 'high': 24.5})
        self.assertIsNone(window['flat'])

    def test_the_lowest_and_the_highest_hour_ahead_are_named_the_earliest_one_where_several_are_equal(self):
        window = price_facts(overview(), BERLIN)['1']
        # The cheapest hour is Saturday 00:00 (18 ct) and the dearest today 23:00 (43 ct); today 14:00 (34 ct) is past.
        self.assertEqual(window['lowest'], [TODAY + 2 * DAY, 18.0])
        self.assertEqual(window['highest'], [TODAY + 23 * HOUR, 43])
        # Past hours do not count: 1 ct at 10:00 is no longer ahead at 14:30, and of two equal prices the earlier wins.
        points = [[TODAY + 10 * HOUR, 1], [TODAY + 16 * HOUR, 9], [TODAY + 17 * HOUR, 9], [TODAY + 18 * HOUR, 40], [TODAY + 19 * HOUR, 40]]
        window = price_facts(overview({'price': points, 'estimate_beyond_horizon': [], 'estimated_from': None}), BERLIN)['1']
        self.assertEqual(window['lowest'], [TODAY + 16 * HOUR, 9])
        self.assertEqual(window['highest'], [TODAY + 18 * HOUR, 40])
        # Without a time zone the stretch is left out, the two hours stay.
        window = price_facts(overview(timezone=None), None)['1']
        self.assertIsNone(window['cheapest'])
        self.assertEqual(window['lowest'], [TODAY + 2 * DAY, 18.0])

    def test_a_price_that_does_not_change_has_neither_a_lowest_nor_a_highest_hour(self):
        window = price_facts(priced([25, 25, 25]), BERLIN)['1']
        self.assertEqual((window['flat'], window['lowest'], window['highest'], window['cheapest']), (25, None, None, None))
        # A single hour ahead cannot differ from itself.
        window = price_facts(priced([25]), BERLIN)['1']
        self.assertEqual((window['flat'], window['lowest'], window['highest']), (25, None, None))
        # With the hours that vary it is the other way round.
        window = price_facts(priced([20, 30]), BERLIN)['1']
        self.assertEqual((window['flat'], window['lowest'], window['highest']), (None, [TODAY + 16 * HOUR, 20], [TODAY + 17 * HOUR, 30]))

    def test_the_price_that_does_not_change_has_no_levels_and_no_stretch_only_the_price(self):
        flat = overview({'price': [[TODAY + index * HOUR, 25] for index in range(48)], 'estimate_beyond_horizon': [], 'now': 25})
        window = price_facts(flat, BERLIN)['1']
        self.assertIsNone(window['limits'])
        self.assertIsNone(window['cheapest'])
        self.assertEqual(window['flat'], 25)
        self.assertEqual(window['now'], {'value': 25, 'level': None})
        self.assertEqual({level for _, _, level in window['hours']}, {None})

    def test_fewer_than_three_hours_have_no_levels_and_the_lowest_hour_is_the_stretch(self):
        window = price_facts(priced([20, 30]), BERLIN)['1']
        self.assertIsNone(window['limits'])
        self.assertEqual(window['now'], {'value': 20, 'level': None})
        self.assertEqual(window['cheapest'], {'from': TODAY + 16 * HOUR, 'until': TODAY + 17 * HOUR, 'low': 20, 'high': 20})

    def test_a_range_with_negative_prices_is_the_lowest_and_the_highest_of_the_run(self):
        window = price_facts(priced([-3, -0.3, 5, 6, 7, 8]), BERLIN)['1']
        self.assertEqual(window['cheapest'], {'from': TODAY + 16 * HOUR, 'until': TODAY + 18 * HOUR, 'low': -3, 'high': -0.3})

    def test_the_stretch_is_cut_at_midnight_and_does_not_wrap_around(self):
        window = price_facts(priced([5] * 28 + [20] * 12), BERLIN)['1']
        self.assertEqual(window['cheapest'], {'from': TODAY + 16 * HOUR, 'until': TODAY + 24 * HOUR, 'low': 5, 'high': 5})

    def test_the_stretch_is_cut_at_midnight_of_the_zone_not_of_utc(self):
        cheap = priced([5] * 12 + [20] * 8)
        # Berlin: the local day of 16:00 ends at 24:00 local, 8 hours later.
        self.assertEqual(price_facts(cheap, BERLIN)['1']['cheapest']['until'], TODAY + 24 * HOUR)
        # The same hours in a zone one hour behind: that local day ends an hour later.
        self.assertEqual(price_facts({**cheap, 'timezone': 'UTC'}, BERLIN)['1']['cheapest']['until'], TODAY + 25 * HOUR)

    def test_a_gap_in_the_hours_ends_the_stretch(self):
        points = [[TODAY + 16 * HOUR, 5], [TODAY + 17 * HOUR, 5], [TODAY + 19 * HOUR, 5], [TODAY + 20 * HOUR, 30], [TODAY + 21 * HOUR, 40], [TODAY + 22 * HOUR, 50]]
        window = price_facts(overview({'price': points, 'estimate_beyond_horizon': [], 'estimated_from': None, 'now': 5}), BERLIN)['1']
        self.assertEqual(window['cheapest'], {'from': TODAY + 16 * HOUR, 'until': TODAY + 18 * HOUR, 'low': 5, 'high': 5})

    def test_only_the_hours_ahead_count_for_the_stretch(self):
        # The overview is from 14:30: the cheap hours before it are past and are not the stretch, but the thirds
        # are those of all hours shown, so 9 ct is no longer in the lower third and only the lowest hour ahead is.
        window = price_facts(overview({'price': [[TODAY + 10 * HOUR, 1], [TODAY + 11 * HOUR, 1], [TODAY + 16 * HOUR, 9], [TODAY + 17 * HOUR, 9], [TODAY + 18 * HOUR, 30], [TODAY + 19 * HOUR, 40]],
                                       'estimate_beyond_horizon': [], 'estimated_from': None}), BERLIN)['1']
        self.assertEqual(window['cheapest'], {'from': TODAY + 16 * HOUR, 'until': TODAY + 17 * HOUR, 'low': 9, 'high': 9})
        self.assertEqual(round(window['limits']['low'], 2), 6.33)
        # The hour that holds the time of the overview is still ahead.
        current = price_facts(overview({'price': [[TODAY + 14 * HOUR, 9], [TODAY + 15 * HOUR, 30]], 'estimate_beyond_horizon': [], 'estimated_from': None}), BERLIN)['1']
        self.assertEqual(current['cheapest']['from'], TODAY + 14 * HOUR)

    def test_the_levels_follow_the_window_of_the_past_days(self):
        week = hours(TODAY - 7 * DAY, 7 * 24, lambda hour, _: 100 + hour) + hours(TODAY, 48, lambda hour, _: 20 + hour)
        result = price_facts(overview({'price': week, 'estimate_beyond_horizon': [], 'estimated_from': None}), BERLIN)
        self.assertEqual(sorted(result), [str(days) for days in PAST_DAYS])
        self.assertEqual([len(result[str(days)]['hours']) for days in PAST_DAYS], [24 + 48, 3 * 24 + 48, 7 * 24 + 48])
        self.assertEqual(result['1']['hours'][0][0], TODAY - DAY)
        # The expensive past days move the thirds up: the same price is cheaper the further the window reaches back.
        lows = [result[str(days)]['limits']['low'] for days in PAST_DAYS]
        self.assertEqual(lows, sorted(lows))
        self.assertNotEqual(lows[0], lows[2])

    def test_the_window_does_not_start_before_the_overview(self):
        result = price_facts(overview({'price': hours(TODAY - 4 * DAY, 4 * 24 + 48, lambda hour, _: 20 + hour),
                                       'estimate_beyond_horizon': [], 'estimated_from': None}, start=TODAY - 2 * DAY), BERLIN)
        self.assertEqual(result['7']['hours'][0][0], TODAY - 2 * DAY)

    def test_a_window_without_hours_has_none(self):
        result = price_facts(overview({'price': [], 'estimate_beyond_horizon': []}), BERLIN)
        self.assertEqual(result, {'1': None, '3': None, '7': None})

    def test_the_price_as_days_by_hours_marks_the_cheapest_hour_of_each_day_and_the_estimated_hours(self):
        heat = price_facts(overview(), BERLIN)['1']['heat']
        self.assertEqual((heat['low'], heat['high']), (18.0, 43.0))
        self.assertEqual([row['day'] for row in heat['rows']], ['2026-12-17', '2026-12-18', '2026-12-19'])
        self.assertEqual([row['time'] for row in heat['rows']], [TODAY, TODAY + DAY, TODAY + 2 * DAY])
        self.assertTrue(all(len(row['cells']) == 24 and None not in row['cells'] for row in heat['rows']))
        cells = [cell for row in heat['rows'] for cell in row['cells']]
        self.assertEqual([cell['time'] for cell in cells if cell['cheapest']], [TODAY, TODAY + DAY, TODAY + 2 * DAY])
        self.assertEqual(sum(1 for cell in cells if cell['estimated']), 24)
        self.assertTrue(all(cell['estimated'] == (cell['time'] >= TODAY + 2 * DAY) for cell in cells))
        # 0 for the cheapest hour shown, 1 for the dearest.
        by_time = {cell['time']: cell for cell in cells}
        self.assertEqual(by_time[TODAY + 2 * DAY]['level'], 0)
        self.assertEqual(by_time[TODAY + 23 * HOUR]['level'], 1)
        self.assertAlmostEqual(by_time[TODAY + 12 * HOUR]['level'], (32 - 18) / 25, places=12)
        self.assertEqual(by_time[TODAY + 12 * HOUR]['value'], 32.0)

    def test_hours_that_cost_the_same_all_count_as_the_cheapest_and_a_flat_price_is_mid_level(self):
        flat = price_facts(overview({'price': [[TODAY + 16 * HOUR, 7], [TODAY + 17 * HOUR, 7]], 'estimate_beyond_horizon': [], 'estimated_from': None}), BERLIN)['1']['heat']
        cells = flat['rows'][0]['cells']
        self.assertEqual([cell['cheapest'] for cell in cells if cell], [True, True])
        self.assertEqual([cell['level'] for cell in cells if cell], [0.5, 0.5])
        self.assertEqual([cell['estimated'] for cell in cells if cell], [False, False])

    def test_the_hours_are_those_of_the_local_day_also_where_the_clocks_change(self):
        # 2026-10-25: 02:00 happens twice in Berlin (00:00Z and 01:00Z); the two hours are one cell with their mean.
        midnight = int(datetime(2026, 10, 24, 22, 0, tzinfo=timezone.utc).timestamp() * 1000)
        points = [[midnight + index * HOUR, 10 + index] for index in range(26)]
        result = price_facts({'generated_at': midnight, 'timezone': 'Europe/Berlin', 'start': midnight - DAY, 'end': midnight + 3 * DAY,
                              'today': midnight, 'price': {'price': points}}, BERLIN)['1']
        row = result['heat']['rows'][0]
        self.assertEqual(row['day'], '2026-10-25')
        self.assertEqual(row['cells'][2]['value'], (12 + 13) / 2)
        self.assertEqual(row['cells'][2]['time'], midnight + 2 * HOUR)
        self.assertEqual(row['cells'][3]['value'], 14)
        self.assertEqual(result['heat']['rows'][1]['day'], '2026-10-26')

    def test_the_day_the_clocks_go_back_has_one_cell_for_the_hour_that_happens_twice_and_says_so(self):
        # 2026-10-25 in Berlin: 02:00 happens twice (00:00Z and 01:00Z), the day has 25 hours.
        midnight = int(datetime(2026, 10, 24, 22, 0, tzinfo=timezone.utc).timestamp() * 1000)
        points = [[midnight + index * HOUR, 10 + index] for index in range(25)]
        result = price_facts({'generated_at': midnight, 'timezone': 'Europe/Berlin', 'start': midnight - DAY, 'end': midnight + 3 * DAY,
                              'today': midnight, 'price': {'price': points}}, BERLIN)['1']
        row = result['heat']['rows'][0]
        self.assertEqual(row['day'], '2026-10-25')
        self.assertEqual([hour for hour, cell in enumerate(row['cells']) if cell and cell['repeated']], [2])
        self.assertEqual(row['cells'][2]['value'], (12 + 13) / 2)
        self.assertEqual(row['cells'][2]['time'], midnight + 2 * HOUR)
        # The hours of the day around it are in their own cells, 24 cells for 25 hours.
        self.assertEqual([cell['value'] for cell in row['cells'][:2]], [10, 11])
        self.assertEqual([cell['value'] for cell in row['cells'][3:6]], [14, 15, 16])
        self.assertEqual(sum(cell is not None for cell in row['cells']), 24)
        self.assertEqual(len(result['heat']['rows']), 1)
        # The hourly list for the bars keeps both hours, they are two hours of the clock.
        self.assertEqual(len(result['hours']), 25)
        self.assertEqual([value for _, value, _ in result['hours'][2:4]], [12, 13])

    def test_the_day_the_clocks_go_forward_has_no_cell_for_the_hour_that_does_not_exist(self):
        # 2026-03-29 in Berlin: 02:00 does not exist (01:00Z jumps to 03:00 local), the day has 23 hours.
        midnight = int(datetime(2026, 3, 28, 23, 0, tzinfo=timezone.utc).timestamp() * 1000)
        points = [[midnight + index * HOUR, 10 + index] for index in range(24)]
        result = price_facts({'generated_at': midnight, 'timezone': 'Europe/Berlin', 'start': midnight - DAY, 'end': midnight + 3 * DAY,
                              'today': midnight, 'price': {'price': points}}, BERLIN)['1']
        first, second = result['heat']['rows']
        self.assertEqual((first['day'], second['day']), ('2026-03-29', '2026-03-30'))
        self.assertEqual([hour for hour, cell in enumerate(first['cells']) if cell is None], [2])
        self.assertEqual(first['cells'][1]['value'], 11)
        self.assertEqual(first['cells'][3]['value'], 12)
        self.assertEqual(first['cells'][22]['value'], 31)
        self.assertEqual(sum(cell is not None for cell in first['cells']), 23)
        self.assertFalse(any(cell and cell['repeated'] for row in (first, second) for cell in row['cells']))
        # The first hour of the next day is the 24th of the clock.
        self.assertEqual(second['cells'][0]['value'], 33)
        self.assertEqual(second['cells'][0]['time'], midnight + 23 * HOUR)

    def test_a_missing_or_unknown_zone_falls_back_to_the_one_of_the_installation(self):
        for name in (None, '', 'Mars/Olympus', 5):
            heat = price_facts(overview(timezone=name), BERLIN)['1']['heat']
            self.assertEqual(heat['rows'][0]['day'], '2026-12-17', name)
        # Without any zone the facts that need local days are left out, the levels stay.
        window = price_facts(overview(timezone=None), None)['1']
        self.assertIsNone(window['heat'])
        self.assertIsNone(window['cheapest'])
        self.assertEqual(len(window['hours']), 72)
        self.assertIsNotNone(window['limits'])

    def test_a_time_no_date_can_hold_is_skipped_like_a_value_that_is_no_number(self):
        points = [[1e300, 5], [253_402_300_800_000, 6], [-1, 7], [TODAY + 16 * HOUR, 20], [TODAY + 17 * HOUR, 30], [TODAY + 18 * HOUR, 40]]
        window = price_facts(overview({'price': points, 'estimate_beyond_horizon': [[10 ** 30, 1]], 'estimated_from': None}), BERLIN)['1']
        self.assertEqual([time for time, _, _ in window['hours']], [TODAY + 16 * HOUR, TODAY + 17 * HOUR, TODAY + 18 * HOUR])
        for key in ('today', 'start', 'end', 'generated_at'):
            # A bad time of the overview itself gives no facts or ones that have no hours, but never an exception.
            result = price_facts(overview(**{key: 1e300}), BERLIN)
            self.assertTrue(result is None or all(window is None or window['hours'] is not None for window in result.values()), key)

    def test_samples_that_are_not_numbers_are_skipped(self):
        points = [[TODAY, 20], [TODAY + HOUR, None], ['x', 5], [TODAY + 2 * HOUR], None, [TODAY + 3 * HOUR, float('nan')], [TODAY + 4 * HOUR, 22], [TODAY + 5 * HOUR, 30]]
        window = price_facts(overview({'price': points, 'estimate_beyond_horizon': 'x', 'estimated_from': None}), BERLIN)['1']
        self.assertEqual([time for time, _, _ in window['hours']], [TODAY, TODAY + 4 * HOUR, TODAY + 5 * HOUR])

    def test_there_are_no_facts_without_a_price_or_with_an_overview_that_is_not_one(self):
        for value in (None, [], 'x', {}, {'price': None}, {'price': []}, overview({'price': 'x', 'estimate_beyond_horizon': 'x'}), overview(today=None), overview(generated_at='x')):
            result = price_facts(value, BERLIN)
            self.assertTrue(result is None or all(window is None for window in result.values()), value)

    def test_the_answer_survives_json(self):
        text = json.dumps(price_facts(overview(), BERLIN), allow_nan=False)
        self.assertEqual(json.loads(text)['1']['hours'][0], [TODAY, 20.0, 'low'])

    def test_the_panel_offers_exactly_the_windows_the_facts_exist_for(self):
        source = (ROOT / 'frontend' / 'src' / 'stores' / 'forecasts.ts').read_text(encoding='utf-8')
        found = re.search(r'BACK_CHOICES\s*=\s*\[([\d,\s]+)\]', source)
        self.assertIsNotNone(found)
        self.assertEqual(tuple(int(part) for part in found.group(1).split(',')), PAST_DAYS)


if __name__ == '__main__':
    unittest.main()
