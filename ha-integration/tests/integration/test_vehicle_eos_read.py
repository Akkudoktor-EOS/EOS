"""The vehicle step reads the vehicles EOS already has: with the waiting time set for EOS, and never as an empty list."""
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.flow.subentry_flows import _eos_vehicles

REQUEST = 'custom_components.eos_energiezentrale.energy.sdk.http.request'
OPTIONS = {'eos_url': 'http://eos.local:8503'}


def test_the_read_waits_as_long_as_the_waiting_time_set_for_eos():
    """EOS answers late while it plans: a fixed five seconds missed the vehicles it already had."""
    answer = {'devices': {'electric_vehicles': {'e-auto': {}}}}
    with patch(REQUEST, return_value=answer) as request:
        assert _eos_vehicles(OPTIONS) == ['e-auto']
        assert request.call_args.args == ('http://eos.local:8503/v1/config',)
        assert request.call_args.kwargs['timeout'] == 10.0
        assert _eos_vehicles({**OPTIONS, 'eos_timeout_s': 30}) == ['e-auto']
        assert request.call_args.kwargs['timeout'] == 30.0


@pytest.mark.parametrize('invalid', [1000, 0, 'slow', None, True])
def test_a_waiting_time_that_is_not_valid_falls_back_to_the_default(invalid):
    with patch(REQUEST, return_value={'devices': {}}) as request:
        assert _eos_vehicles({**OPTIONS, 'eos_timeout_s': invalid}) == []
    assert request.call_args.kwargs['timeout'] == 10.0


@pytest.mark.parametrize('failure', [TimeoutError('timed out'), OSError('offline'), ConnectionRefusedError(), ValueError('Antwort zu groß')])
def test_an_eos_that_cannot_be_read_is_not_an_empty_list(failure):
    """An empty list would let a new resource be created although EOS has the car's."""
    with patch(REQUEST, side_effect=failure):
        assert _eos_vehicles(OPTIONS) is None


@pytest.mark.parametrize('answer', [None, [], 'text', 7])
def test_an_answer_that_is_no_configuration_is_not_an_empty_list(answer):
    with patch(REQUEST, return_value=answer):
        assert _eos_vehicles(OPTIONS) is None


@pytest.mark.parametrize('answer,expected', [
    ({}, []), ({'devices': {}}, []), ({'devices': {'electric_vehicles': None}}, []),
    ({'devices': {'electric_vehicles': {'ev1': {}, 'garage_ev': {}, 'bad/id': {}, 'x' * 40: {}}}}, ['ev1', 'garage_ev'])])
def test_an_eos_without_vehicles_has_none_and_foreign_names_are_dropped(answer, expected):
    with patch(REQUEST, return_value=answer):
        assert _eos_vehicles(OPTIONS) == expected
