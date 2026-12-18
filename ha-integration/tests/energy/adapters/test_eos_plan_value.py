"""The worth of the battery left at the plan end and the parts of the objective, from a native EOS answer.

The answers are invented: a value curve of five points with a falling worth per kWh and an objective with
a few parts. Real values of an installation are not part of the tests.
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
        'continuation_mode': 'lookahead', 'mode': 'lookahead', 'battery_energy_wh': 3200.0, 'credited_euro': 0.9,
        'curve': {'energy_wh': [0.0, 1000.0, 2000.0, 3000.0, 4000.0], 'value_euro': [0.0, 0.4, 0.7, 0.9, 1.0],
                  'operating_value_euro': [0.0] * 5, 'continuation_value_euro': [0.0] * 5,
                  'marginal_euro_per_kwh': [0.4, 0.3, 0.2, 0.1], 'residual_energy_wh': 0.0, 'window_slots': 96},
        'tail_plan': [{'slot': 0, 'hour_from_start': 48.0, 'action': 'hold'}],
    }
    return {**report, **values}


def native(**values):
    answer = {'algorithm': 'OHMRAKEL42', 'id': 'ohmrakel42@2026-12-18T10:00:00+01:00', 'terminal_value': terminal(),
              'objective': {'balance_eur': 1.25, 'terminal_value_eur': 0.9, 'vehicle_value_eur': 0.0, 'total_eur': 0.35}}
    return {**answer, **values}


def refused(code):
    return HTTPError(URL, code, 'refused', Message(), None)


def test_the_curve_and_the_figures_are_kept_and_the_tail_plan_stays_behind():
    result = plan_value(native())
    assert result['terminal'] == {
        'battery_energy_wh': 3200.0, 'credited_euro': 0.9, 'control_horizon_hours': 48.0,
        'curve': {'energy_wh': [0.0, 1000.0, 2000.0, 3000.0, 4000.0], 'marginal_euro_per_kwh': [0.4, 0.3, 0.2, 0.1]}}
    assert result['objective'] == {'balance_eur': 1.25, 'terminal_value_eur': 0.9, 'vehicle_value_eur': 0.0, 'total_eur': 0.35}


def test_without_a_battery_there_is_no_terminal_value_but_the_objective_stays():
    result = plan_value(native(terminal_value=None))
    assert result == {'terminal': None, 'objective': {'balance_eur': 1.25, 'terminal_value_eur': 0.9, 'vehicle_value_eur': 0.0, 'total_eur': 0.35}}


def test_an_answer_with_neither_gives_none():
    assert plan_value(native(terminal_value=None, objective={})) is None
    assert plan_value(native(terminal_value=None, objective=None)) is None


@pytest.mark.parametrize('answer', [None, [], 'text', {'algorithm': 'GENETIC', 'objective': {'balance_eur': 1.0}}])
def test_an_answer_of_another_shape_or_optimizer_gives_none(answer):
    assert plan_value(answer) is None


@pytest.mark.parametrize('broken', [
    {'curve': None},
    {'curve': {'energy_wh': [0.0, 1000.0], 'marginal_euro_per_kwh': [0.4, 0.3]}},        # one value per interval, not per point
    {'curve': {'energy_wh': [0.0], 'marginal_euro_per_kwh': []}},                          # no interval
    {'curve': {'energy_wh': [1000.0, 0.0], 'marginal_euro_per_kwh': [0.4]}},              # breakpoints not ascending
    {'curve': {'energy_wh': [0.0, 'x'], 'marginal_euro_per_kwh': [0.4]}},                  # not a number
    {'curve': {'energy_wh': [0.0, 1000.0], 'marginal_euro_per_kwh': [float('nan')]}},      # not finite
    {'curve': {'energy_wh': [0.0, 1000.0], 'marginal_euro_per_kwh': [True]}},              # a flag is no number
    {'curve': {'energy_wh': list(range(1001)), 'marginal_euro_per_kwh': [0.1] * 1000}},    # longer than EOS sends
    {'battery_energy_wh': None},
    {'credited_euro': 'much'},
])
def test_a_terminal_value_that_cannot_be_drawn_is_left_out_and_does_not_hide_the_objective(broken):
    result = plan_value(native(terminal_value=terminal(**broken)))
    assert result['terminal'] is None
    assert result['objective']['balance_eur'] == 1.25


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
