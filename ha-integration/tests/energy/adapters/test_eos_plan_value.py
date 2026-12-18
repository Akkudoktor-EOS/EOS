"""The worth of the battery left at the plan end and the parts of the objective, from a native EOS answer.

The answers are invented: a value curve of five points whose worth rises by less with every kWh, the split of
the credit into the power of the outlook and the charge at its end, and an objective with a few parts. Real
values of an installation are not part of the tests.
"""
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.adapters.native_forecast import plan_value

REQUEST = 'custom_components.eos_energiezentrale.energy.adapters.eos_api.request'
URL = 'http://eos:8503/v1/energy-management/optimization/solution/OHMRAKEL42'


def terminal(**values):
    report = {
        'control_horizon_hours': 48.0, 'requested_tail_hours': 24.0, 'effective_tail_hours': 24.0, 'tail_end_hour': 72.0,
        'continuation_mode': 'AUTO', 'mode': 'TAIL', 'battery_energy_wh': 3200.0, 'credited_euro': -3.2,
        'tail_operating_euro': -6.0, 'continuation_value_euro': 2.8,
        'curve': {'energy_wh': [0.0, 1000.0, 2000.0, 3000.0, 4000.0], 'value_euro': [-8.0, -6.4, -5.1, -4.0, -3.4],
                  'operating_value_euro': [0.0] * 5, 'continuation_value_euro': [0.0] * 5,
                  'marginal_euro_per_kwh': [1.6, 1.3, 1.1, 0.6], 'residual_energy_wh': 0.0, 'window_slots': 96},
        'tail_plan': [{'slot': 0, 'hour_from_start': 48.0, 'action': 'hold'}],
    }
    return {**report, **values}


def native(**values):
    answer = {'algorithm': 'OHMRAKEL42', 'id': 'ohmrakel42@2026-12-18T10:00:00+01:00', 'terminal_value': terminal(),
              'objective': {'balance_eur': 8.3, 'terminal_value_eur': -3.2, 'vehicle_value_eur': 0.0, 'total_eur': 11.5}}
    return {**answer, **values}


def refused(code):
    return HTTPError(URL, code, 'refused', Message(), None)


def test_the_value_curve_the_split_of_the_credit_and_the_objective_are_kept_and_the_tail_plan_stays_behind():
    result = plan_value(native())
    # The value curve is all the diagram needs: the jagged worth per kWh and the credit itself stay behind.
    assert result['terminal'] == {
        'battery_energy_wh': 3200.0,
        'curve': {'energy_wh': [0.0, 1000.0, 2000.0, 3000.0, 4000.0], 'value_euro': [-8.0, -6.4, -5.1, -4.0, -3.4]}}
    assert result['tail'] == {'operating_euro': -6.0, 'continuation_euro': 2.8, 'end_hour': 72.0}
    assert result['objective'] == {'balance_eur': 8.3, 'terminal_value_eur': -3.2, 'vehicle_value_eur': 0.0, 'total_eur': 11.5}


def test_without_a_battery_there_is_no_terminal_value_and_no_split_but_the_objective_stays():
    result = plan_value(native(terminal_value=None))
    assert result == {'terminal': None, 'tail': None, 'objective': {'balance_eur': 8.3, 'terminal_value_eur': -3.2, 'vehicle_value_eur': 0.0, 'total_eur': 11.5}}


def test_the_split_is_left_out_when_a_figure_is_missing_or_no_number_and_does_not_hide_the_curve():
    for broken in ({'tail_operating_euro': None}, {'continuation_value_euro': 'x'}, {'tail_end_hour': float('nan')}):
        result = plan_value(native(terminal_value=terminal(**broken)))
        assert result['tail'] is None
        assert result['terminal']['battery_energy_wh'] == 3200.0


def test_a_fixed_price_without_an_outlook_gives_a_split_of_zeros_that_the_panel_sees_through():
    report = terminal(mode='FIXED', continuation_mode='FIXED', tail_operating_euro=0.0, continuation_value_euro=0.0, credited_euro=1.1, tail_end_hour=48.0)
    assert plan_value(native(terminal_value=report))['tail'] == {'operating_euro': 0.0, 'continuation_euro': 0.0, 'end_hour': 48.0}


def test_an_answer_with_neither_gives_none():
    assert plan_value(native(terminal_value=None, objective={})) is None
    assert plan_value(native(terminal_value=None, objective=None)) is None


@pytest.mark.parametrize('answer', [None, [], 'text', {'algorithm': 'GENETIC', 'objective': {'balance_eur': 1.0}}])
def test_an_answer_of_another_shape_or_optimizer_gives_none(answer):
    assert plan_value(answer) is None


@pytest.mark.parametrize('broken', [
    {'curve': None},
    {'curve': {'energy_wh': [0.0, 1000.0], 'value_euro': [0.0]}},                          # one value per breakpoint
    {'curve': {'energy_wh': [0.0, 1000.0]}},                                               # no values
    {'curve': {'energy_wh': [0.0], 'value_euro': [0.0]}},                                  # no interval
    {'curve': {'energy_wh': [1000.0, 0.0], 'value_euro': [0.0, 1.0]}},                    # breakpoints not ascending
    {'curve': {'energy_wh': [0.0, 'x'], 'value_euro': [0.0, 1.0]}},                        # not a number
    {'curve': {'energy_wh': [0.0, 1000.0], 'value_euro': [0.0, float('nan')]}},            # not finite
    {'curve': {'energy_wh': [0.0, 1000.0], 'value_euro': [0.0, True]}},                    # a flag is no number
    {'curve': {'energy_wh': list(range(1001)), 'value_euro': [0.1] * 1001}},               # longer than EOS sends
    {'battery_energy_wh': None},
])
def test_a_terminal_value_that_cannot_be_drawn_is_left_out_and_does_not_hide_the_objective(broken):
    result = plan_value(native(terminal_value=terminal(**broken)))
    assert result['terminal'] is None
    assert result['objective']['balance_eur'] == 8.3


def test_only_numbers_under_plain_names_are_taken_from_the_objective():
    result = plan_value(native(terminal_value=None, objective={
        'balance_eur': 2.0, 'comfort_penalty_eur': '3', 'bad': 'text', 'flag': True, 'Odd Key': 1.0, 'nan_eur': float('nan'), 'heat_terminal_eur': -0.5}))
    assert result['objective'] == {'balance_eur': 2.0, 'comfort_penalty_eur': 3.0, 'heat_terminal_eur': -0.5}


def test_the_client_reads_the_native_answer_of_the_latest_run():
    with patch(REQUEST, return_value=native()) as read:
        result = EOS('http://eos:8503').plan_value()
    assert read.call_args.args[0] == URL
    assert result['terminal']['battery_energy_wh'] == 3200.0


@pytest.mark.parametrize('code', [404, 422])
def test_an_eos_without_the_optimizer_or_without_a_run_gives_none(code):
    with patch(REQUEST, side_effect=refused(code)):
        assert EOS('http://eos:8503').plan_value() is None


def test_other_read_errors_are_raised():
    with patch(REQUEST, side_effect=refused(500)):
        with pytest.raises(HTTPError):
            EOS('http://eos:8503').plan_value()
