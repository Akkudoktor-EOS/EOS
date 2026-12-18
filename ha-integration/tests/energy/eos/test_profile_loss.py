"""The loss model of an efficiency curve and its fit (kennfeld-verlustmodell-spec), against the packaged profiles of EOS main."""
import json
from pathlib import Path
from random import Random

import pytest

from custom_components.eos_energiezentrale.energy.eos.profile_estimate import curve_points
from custom_components.eos_energiezentrale.energy.eos.profile_loss import (
    HANDLE_SHARES, Loss, THIN_TOLERANCE, _solve, deviation_at, facts, fit_loss, full_load, grid_loads, handle_loads, interpolation_error,
    is_lossless, loss_from_shown, refined_grid, sample_curve, start_loss, thinned_grid, usable_points, values_shown)

FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'eos_profiles'
LOADS = [0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0]


def profile(kind, name):
    return json.loads((FIXTURES / kind / f'{name}.json').read_text(encoding='utf-8'))


def points_of(loss, loads=LOADS):
    return [(x, loss.efficiency(x)) for x in loads]


def interpolate(xs, ys, x):
    for index in range(len(xs) - 1):
        if xs[index] <= x <= xs[index + 1]:
            return ys[index] + (ys[index + 1] - ys[index]) * (x - xs[index]) / (xs[index + 1] - xs[index])
    raise AssertionError(x)


# --- the model ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('loss', [Loss(0.006, 0.01, 0.02), Loss(0.0, 0.03, 0.0), Loss(0.01, 0.0, 0.0), Loss(0.0, 0.0, 0.1), Loss(0.02, 0.0, 0.05)])
def test_the_efficiency_is_between_zero_and_one_and_has_one_maximum_where_the_spec_says(loss):
    loads = [step / 1000 for step in range(1, 1001)]
    values = [loss.efficiency(x) for x in loads]
    assert all(0 < value < 1 for value in values)
    peak = max(range(len(values)), key=lambda index: values[index])
    assert all(right >= left - 1e-12 for left, right in zip(values[:peak], values[1:peak + 1]))
    assert all(right <= left + 1e-12 for left, right in zip(values[peak:], values[peak + 1:]))
    if loss.a > 0 and loss.c > 0 and 0.001 < (loss.a / loss.c) ** 0.5 < 1:
        assert loads[peak] == pytest.approx((loss.a / loss.c) ** 0.5, abs=0.001)
    if loss.a == 0:
        assert loss.efficiency(1e-9) == pytest.approx(1 / (1 + loss.b), abs=1e-6)


def test_a_lossless_model_has_an_efficiency_of_one():
    assert Loss(0.0, 0.0, 0.0).efficiency(0.3) == 1.0


# --- the fit ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('loss', [
    Loss(0.006, 0.01, 0.02), Loss(0.0, 0.03, 0.0), Loss(0.01, 0.0, 0.0), Loss(0.0, 0.0, 0.1), Loss(0.02, 0.0, 0.05),
    Loss(0.0, 0.02, 0.04), Loss(0.004, 0.015, 0.0)])
def test_the_fit_recovers_the_coefficients_the_points_came_from_and_the_terms_that_are_absent_stay_exactly_zero(loss):
    fit = fit_loss(points_of(loss))
    assert fit is not None
    assert (fit.loss.a, fit.loss.b, fit.loss.c) == pytest.approx((loss.a, loss.b, loss.c), abs=1e-9)
    assert [item == 0.0 for item in (fit.loss.a, fit.loss.b, fit.loss.c)] == [item == 0.0 for item in (loss.a, loss.b, loss.c)]
    assert fit.deviation_pp < 1e-6


def test_the_fit_works_on_the_loads_of_the_five_handles_and_of_a_battery():
    loss = Loss(0.001, 0.02, 0.05)
    for loads in (handle_loads(False, 1.0), handle_loads(True, 0.22), handle_loads(True, 0.5)):
        fit = fit_loss(points_of(loss, loads))
        assert (fit.loss.a, fit.loss.b, fit.loss.c) == pytest.approx((loss.a, loss.b, loss.c), rel=1e-6)


def test_no_coefficient_is_ever_negative_even_for_noisy_or_odd_points():
    random = Random(7)
    for _ in range(300):
        loads = sorted(random.sample([0.02, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0], random.randint(3, 8)))
        points = [(x, random.uniform(0.5, 1.0)) for x in loads]
        fit = fit_loss(points)
        assert fit is not None
        assert fit.loss.a >= 0 and fit.loss.b >= 0 and fit.loss.c >= 0
        assert 0 <= fit.deviation_pp <= 100
    # A curve that rises with the load all the way would need a negative term; the best feasible model is still returned.
    rising = fit_loss([(0.1, 0.80), (0.5, 0.90), (1.0, 0.95)])
    assert rising is not None and min(rising.loss.a, rising.loss.b, rising.loss.c) >= 0


def test_the_constrained_fit_is_not_worse_than_any_other_feasible_model_on_a_grid():
    points = [(0.05, 0.86), (0.1, 0.92), (0.25, 0.955), (0.5, 0.96), (1.0, 0.94)]
    fit = fit_loss(points)

    def weighted(loss):
        return sum((1 / y - 1 - (loss.a / x + loss.b + loss.c * x)) ** 2 for x, y in points)

    best = weighted(fit.loss)
    random = Random(3)
    for _ in range(2000):
        other = Loss(random.uniform(0, 0.02), random.uniform(0, 0.05), random.uniform(0, 0.1))
        assert weighted(other) >= best - 1e-12


def test_a_singular_system_is_skipped_and_fewer_than_three_distinct_loads_are_no_fit():
    assert _solve([[1.0, 2.0], [2.0, 4.0]], [1.0, 2.0]) is None
    assert _solve([[2.0, 0.0], [0.0, 4.0]], [2.0, 8.0]) == [1.0, 2.0]
    assert fit_loss([]) is None
    assert fit_loss([(0.5, 0.9)]) is None
    assert fit_loss([(0.1, 0.9), (0.5, 0.95)]) is None
    # Three points but two loads, and points that cannot be used (load 0, efficiency above 1, not a number).
    assert fit_loss([(0.1, 0.9), (0.1, 0.91), (0.5, 0.95)]) is None
    assert fit_loss([(0.0, 0.9), (0.1, 0.9), (0.5, 0.95), (0.6, 1.2), (0.7, float('nan')), (0.8, True)]) is None
    assert usable_points([(0.0, 0.9), (0.1, 1.0), (0.2, 1.01), (0.3, 0.0), (-1.0, 0.5)]) == [(0.1, 1.0)]


def test_points_with_the_same_load_are_both_used():
    fit = fit_loss([(0.1, 0.9), (0.1, 0.92), (0.5, 0.95), (1.0, 0.94)])
    assert fit is not None and fit.points == 4
    assert 0 < fit.deviation_pp < 2


def test_ties_go_to_fewer_terms_and_then_to_the_order_a_b_c():
    # Lossless points fit every subset exactly: the first one (only a) wins and it is zero.
    assert fit_loss([(0.1, 1.0), (0.5, 1.0), (1.0, 1.0)]).loss == Loss(0.0, 0.0, 0.0)
    # Points of b alone are also met by a+b, b+c and a+b+c with the other terms at zero: b alone wins.
    only_b = fit_loss(points_of(Loss(0.0, 0.04, 0.0)))
    assert (only_b.loss.a, only_b.loss.c) == (0.0, 0.0) and only_b.loss.b == pytest.approx(0.04)
    # Points of c alone: the subsets before it (a, b, a+b) cannot meet them, so c is found alone.
    only_c = fit_loss(points_of(Loss(0.0, 0.0, 0.08)))
    assert (only_c.loss.a, only_c.loss.b) == (0.0, 0.0) and only_c.loss.c == pytest.approx(0.08)


def test_the_deviation_is_the_largest_efficiency_difference_in_percentage_points_at_the_points():
    loss = Loss(0.0, 0.05, 0.0)
    points = [(0.1, loss.efficiency(0.1) + 0.01), (0.5, loss.efficiency(0.5)), (1.0, loss.efficiency(1.0) - 0.02)]
    deviation, worst = deviation_at(loss, points)
    assert (round(deviation, 6), worst) == (2.0, 1.0)
    assert deviation_at(loss, []) == (0.0, 0.0)


# --- the package profiles -----------------------------------------------------------------------------------------------

PACKAGED = [
    ('inverter', 'generic-hybrid', 'dc_to_ac_efficiency', 0.15), ('inverter', 'generic-hybrid', 'ac_to_dc_efficiency', 0.07),
    ('battery', 'generic-lfp', 'charge_efficiency', 0.01), ('battery', 'generic-lfp', 'discharge_efficiency', 0.01),
    ('battery', 'generic-ev', 'charge_efficiency', 0.2)]


@pytest.mark.parametrize(('kind', 'name', 'key', 'limit'), PACKAGED)
def test_the_packaged_curves_are_met_by_the_model_within_a_fifth_of_a_percentage_point(kind, name, key, limit):
    xs, ys, _, _ = curve_points(profile(kind, name), key)
    fit = fit_loss(list(zip(xs, ys)))
    assert fit is not None
    assert fit.deviation_pp < limit
    # The curves keep their shape: a converter has its maximum inside the range, a battery falls from its low loads on.
    battery = kind == 'battery'
    loads, values = sample_curve(fit.loss, battery, xs[-1])
    assert all(0 < value <= 1 for value in values)
    peak = values.index(max(values))
    if battery and name == 'generic-lfp':
        assert loads[peak] < 0.2 * xs[-1]
    if name == 'generic-ev':
        # The vehicle's AC chain (on-board charger) climbs over its whole measured range.
        assert loads[peak] > 0.8 * xs[-1]
    if not battery:
        assert 0.1 < loads[peak] < 1.0


@pytest.mark.parametrize(('kind', 'name', 'key', 'count'), [
    ('inverter', 'generic-hybrid', 'dc_to_ac_efficiency', (30, 42)), ('inverter', 'generic-hybrid', 'ac_to_dc_efficiency', (30, 42)),
    ('battery', 'generic-lfp', 'charge_efficiency', (6, 14)), ('battery', 'generic-lfp', 'discharge_efficiency', (6, 16)),
    ('battery', 'generic-ev', 'charge_efficiency', (40, 52))])
def test_the_stored_curve_is_thinned_and_its_line_stays_within_five_hundredths_of_a_percentage_point_of_the_model(kind, name, key, count):
    xs, ys, _, _ = curve_points(profile(kind, name), key)
    loss = fit_loss(list(zip(xs, ys))).loss
    battery = kind == 'battery'
    loads, values = sample_curve(loss, battery, xs[-1])
    dense = refined_grid(loss, battery, xs[-1])
    # Far fewer points than the refined grid (EOS looks the curve up on every step), all of them from it, first and last kept.
    assert count[0] <= len(loads) <= count[1] < len(dense)
    assert set(loads) <= set(dense) and loads[0] == dense[0] and loads[-1] == dense[-1]
    assert all(right > left for left, right in zip(loads, loads[1:]))
    # The true maximum against the exact model, measured on a grid far finer than the one the thinning looked at.
    low, high = loads[0], loads[-1]
    farthest = max(abs(interpolate(loads, values, x) - loss.efficiency(x)) for x in [low + (high - low) * step / 20000 for step in range(20001)])
    assert farthest <= 5e-4 + 2e-6
    assert interpolation_error(loss, dense, loads) <= 5e-4
    # The uniform grid is not kept as such any more, only what the line needs: the steep start keeps its points.
    assert any(load < 0.2 * high for load in loads[1:-1])


def test_the_thinning_keeps_the_ends_and_only_what_a_straight_line_misses():
    loads = [step / 100 for step in range(1, 101)]
    # A lossless model is a straight line: nothing but the two ends is left.
    assert thinned_grid(Loss(0.0, 0.0, 0.0), loads) == [0.01, 1.0]
    # Every other point is kept because of the chord of its segment, and no segment of the result is off by more than the tolerance.
    loss = Loss(0.006, 0.01, 0.019)
    kept = thinned_grid(loss, loads)
    assert kept[0] == 0.01 and kept[-1] == 1.0 and set(kept) <= set(loads) and kept == sorted(kept)
    for left, right in zip(kept, kept[1:]):
        for load in (x for x in loads if left < x < right):
            chord = loss.efficiency(left) + (loss.efficiency(right) - loss.efficiency(left)) * (load - left) / (right - left)
            assert abs(chord - loss.efficiency(load)) <= THIN_TOLERANCE + 2e-6
    # Two points cannot be thinned.
    assert thinned_grid(loss, [0.5, 1.0]) == [0.5, 1.0]


def test_a_constant_efficiency_keeps_three_loads_so_that_the_editor_can_take_the_curve_up_again():
    loss = Loss(0.0, 0.05, 0.0)
    loads, values = sample_curve(loss, False, 1.0)
    assert len(loads) == 3 and loads[0] == 0.01 and loads[-1] == 1.0 and 0.01 < loads[1] < 1.0
    fit = fit_loss(list(zip(loads, values)))
    assert fit is not None and (fit.loss.a, fit.loss.c) == (0.0, 0.0) and fit.loss.b == pytest.approx(0.05, rel=1e-3)


@pytest.mark.parametrize('loss', [Loss(0.006266, 0.010406, 0.018996), Loss(0.000229, 0.018843, 0.044719), Loss(0.0, 0.02, 0.05), Loss(0.01, 0.0, 0.0)])
def test_the_thinned_curve_is_taken_up_again_as_the_same_model(loss):
    loads, values = sample_curve(loss, False, 1.0)
    fit = fit_loss(list(zip(loads, values)))
    assert fit is not None and fit.deviation_pp < 0.05
    again_loads, again_values = sample_curve(fit.loss, False, 1.0)
    assert max(abs(interpolate(again_loads, again_values, x) - interpolate(loads, values, x)) for x in [0.01 + step / 1000 for step in range(990)]) < 1e-3


def test_the_refined_grid_is_stored_whole_when_the_thinned_line_would_miss_the_model(monkeypatch):
    loss = Loss(0.006, 0.01, 0.019)
    dense = refined_grid(loss, False, 1.0)
    monkeypatch.setattr('custom_components.eos_energiezentrale.energy.eos.profile_loss.THIN_LIMIT', 0.0)
    loads, _ = sample_curve(loss, False, 1.0)
    assert loads == dense


def test_the_thinning_measures_exact_model_values_like_the_core_and_rounds_only_what_is_stored():
    loss = Loss(0.006, 0.01, 0.019)
    loads = refined_grid(loss, False, 1.0)
    exact = [loss.efficiency(load) for load in loads]

    def reference(tolerance):
        keep, pending = {0, len(loads) - 1}, [(0, len(loads) - 1)]
        while pending:
            left, right = pending.pop()
            worst, index_worst = 0.0, -1
            for index in range(left + 1, right):
                chord = exact[left] + (exact[right] - exact[left]) * (loads[index] - loads[left]) / (loads[right] - loads[left])
                if abs(chord - exact[index]) > worst:
                    worst, index_worst = abs(chord - exact[index]), index
            if worst > tolerance:
                keep.add(index_worst)
                pending += [(left, index_worst), (index_worst, right)]
        return [loads[index] for index in sorted(keep)]

    assert thinned_grid(loss, loads) == reference(THIN_TOLERANCE)
    # What is stored is rounded to six decimals, but the choice of the points does not depend on that.
    assert sample_curve(loss, False, 1.0)[0] == thinned_grid(loss, loads)


def test_the_uniform_grid_alone_would_miss_the_steep_part_below_five_percent_load():
    xs, ys, _, _ = curve_points(profile('inverter', 'generic-hybrid'), 'dc_to_ac_efficiency')
    loss = fit_loss(list(zip(xs, ys))).loss
    loads = grid_loads(False, 1.0)
    values = [loss.efficiency(load) for load in loads]
    steep = max(abs(interpolate(loads, values, x) - loss.efficiency(x)) for x in [0.01 + step / 2000 for step in range(80)])
    assert steep * 100 > 0.1


# --- the grid and what is shown --------------------------------------------------------------------------------------------

def test_the_grid_of_a_converter_is_one_hundredth_steps_and_ends_at_the_last_breakpoint_like_in_the_core():
    assert grid_loads(False, 1.0) == [step / 100 for step in range(1, 101)]
    # Below 1 the grid is cut off at the last breakpoint, which is its last point: nothing is extrapolated up to 1.0.
    shorter = grid_loads(False, 0.8)
    assert shorter == [step / 100 for step in range(1, 80)] + [0.8] and shorter[-1] == 0.8 and len(shorter) == 80
    between = grid_loads(False, 0.855)
    assert between[-2:] == [0.85, 0.855] and max(between) == 0.855
    longer = grid_loads(False, 1.2)
    assert longer[-2:] == [1.0, 1.2] and len(longer) == 101
    # A last breakpoint at or below the first step has no one-hundredth grid: it gets the hundred steps of a battery.
    tiny = grid_loads(False, 0.01)
    assert len(tiny) == 100 and tiny[-1] == 0.01 and tiny[0] == 0.0001


def test_a_first_breakpoint_below_the_grid_is_a_point_of_it_and_one_above_changes_nothing_like_in_the_core():
    # The grid starts at the first step even if the first breakpoint is higher (the model applies below it) ...
    assert grid_loads(False, 1.0, 0.05) == grid_loads(False, 1.0) and grid_loads(False, 1.0, 0.01) == grid_loads(False, 1.0)
    # ... and a lower first breakpoint is added in front of it.
    assert grid_loads(False, 1.0, 0.004) == [0.004, *grid_loads(False, 1.0)]
    assert grid_loads(True, 0.5, 0.001) == [0.001, *grid_loads(True, 0.5)] and grid_loads(True, 0.5, 0.1) == grid_loads(True, 0.5)
    loads, values = sample_curve(Loss(0.006, 0.01, 0.019), False, 1.0, 0.004)
    assert loads[0] == 0.004 and len(values) == len(loads) and loads[-1] == 1.0
    assert sample_curve(Loss(0.006, 0.01, 0.019), False, 1.0, 0.02)[0][0] == 0.01


def test_a_converter_that_stops_below_full_load_is_drawn_and_sampled_up_to_its_last_load():
    assert full_load(False, 0.8) == 0.8 and full_load(False, 1.0) == 1.0 and full_load(False, 1.4) == 1.0
    assert handle_loads(False, 0.8) == [0.04, 0.08, 0.2, 0.4, 0.8]
    loads, _ = sample_curve(Loss(0.006, 0.01, 0.019), False, 0.8)
    assert loads[-1] == 0.8 and max(loads) <= 0.8


def test_the_grid_of_a_battery_is_a_hundred_steps_up_to_its_highest_c_rate():
    loads = grid_loads(True, 0.22)
    assert len(loads) == 100 and loads[0] == 0.0022 and loads[-1] == 0.22
    assert all(right > left for left, right in zip(loads, loads[1:]))
    # A very small last C-rate cannot make two loads equal.
    tiny = grid_loads(True, 1e-9)
    assert all(right > left for left, right in zip(tiny, tiny[1:])) and tiny[-1] == 1e-9


def test_sampled_efficiencies_are_stored_inside_zero_and_one():
    _, values = sample_curve(Loss(5.0, 0.0, 0.0), False, 1.0)
    assert min(values) >= 1e-6
    _, values = sample_curve(Loss(0.0, 0.0, 0.0), True, 0.5)
    assert set(values) == {1.0}


def test_a_curve_without_any_loss_is_recognised_and_the_start_model_is_never_lossless():
    assert is_lossless(Loss(0.0, 0.0, 0.0)) and not is_lossless(Loss(0.0, 1e-9, 0.0)) and not is_lossless(Loss(0.0, 0.0, 0.1))
    assert is_lossless(fit_loss([(0.1, 1.0), (0.5, 1.0), (1.0, 1.0)]).loss)


def test_the_start_model_is_the_stored_efficiency_as_a_constant():
    # A flat profile of one point and a point at load 0: the efficiency is 88 %, so b = 1 / 0.88 - 1 and nothing else.
    start = start_loss([(0.0, 0.88), (1000.0, 0.88)])
    assert (start.a, start.c) == (0.0, 0.0) and start.b == pytest.approx(1 / 0.88 - 1)
    assert start.efficiency(0.3) == pytest.approx(0.88)
    # Two points with different efficiencies: their mean.
    assert start_loss([(0.2, 0.9), (0.8, 0.94)]).efficiency(0.5) == pytest.approx(0.92)
    # Only a point at load 0 is left: it counts then. Lossless values are held below 100 %.
    assert start_loss([(0.0, 0.9)]).efficiency(0.5) == pytest.approx(0.9)
    assert start_loss([(0.5, 1.0), (0.6, 1.0)]).efficiency(0.5) == pytest.approx(0.999)
    # Nothing usable at all: a proportional loss of 5 %.
    assert start_loss([]).b == 0.05


def test_the_handles_sit_at_five_to_one_hundred_percent_of_the_rated_power_or_of_the_highest_c_rate():
    assert handle_loads(False, 1.0) == [0.05, 0.1, 0.25, 0.5, 1.0]
    assert handle_loads(False, 1.4) == [0.05, 0.1, 0.25, 0.5, 1.0]
    assert handle_loads(True, 0.5) == [0.025, 0.05, 0.125, 0.25, 0.5]
    assert HANDLE_SHARES == (0.05, 0.1, 0.25, 0.5, 1.0)
    assert (full_load(False, 1.4), full_load(True, 0.5)) == (1.0, 0.5)


def test_the_facts_are_the_best_efficiency_the_full_load_and_five_percent():
    loss = Loss(0.006, 0.01, 0.02)
    found = facts(loss, False, 1.0)
    assert found['best']['x'] == pytest.approx((0.006 / 0.02) ** 0.5)
    assert found['best']['y'] == pytest.approx(loss.efficiency((0.006 / 0.02) ** 0.5))
    assert found['full'] == {'x': 1.0, 'y': loss.efficiency(1.0)}
    assert found['low'] == {'x': 0.05, 'y': loss.efficiency(0.05)}
    # With a load loss only the best point is full load, without a no-load loss it is the lowest load.
    assert facts(Loss(0.01, 0.0, 0.0), False, 1.0)['best']['x'] == 1.0
    assert facts(Loss(0.0, 0.02, 0.05), True, 0.5)['best']['x'] == 0.005
    # A maximum outside the range is cut to its end.
    assert facts(Loss(0.5, 0.0, 0.001), False, 1.0)['best']['x'] == 1.0
    assert facts(Loss(0.0001, 0.0, 1.0), False, 1.0)['best']['x'] == 0.01


def test_the_three_values_are_shown_in_watt_and_percent_and_convert_back():
    loss = Loss(0.006, 0.01, 0.02)
    shown = values_shown(loss, False, 1.0, 8000.0)
    assert shown == pytest.approx({'idle': 48.0, 'proportional': 1.0, 'full': 160.0, 'unit': 'w'}) or shown['unit'] == 'w'
    assert (shown['idle'], shown['proportional'], shown['full']) == pytest.approx((48.0, 1.0, 160.0))
    back = loss_from_shown(shown['idle'], shown['proportional'], shown['full'], False, 1.0, 8000.0)
    assert (back.a, back.b, back.c) == pytest.approx((loss.a, loss.b, loss.c))
    # A battery's ohmic loss is given at its highest C-rate, in watt of the capacity.
    battery = values_shown(Loss(0.0, 0.02, 0.1), True, 0.5, 10000.0)
    assert battery['full'] == pytest.approx(0.1 * 0.25 * 10000.0)
    again = loss_from_shown(battery['idle'], battery['proportional'], battery['full'], True, 0.5, 10000.0)
    assert again.c == pytest.approx(0.1)
    # Without a power scale the losses are percent of the rated power.
    relative = values_shown(loss, False, 1.0, None)
    assert (relative['unit'], relative['idle']) == ('percent', pytest.approx(0.6))
