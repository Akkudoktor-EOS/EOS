"""InfluxDB 1.x history: only allow-listed queries, and unusable answers are errors, not empty history."""
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.energy.adapters.influx import Influx

REQUEST = 'custom_components.eos_energiezentrale.energy.adapters.influx.request'


def client():
    return Influx('http://influx:8086', 'homeassistant', 'reader', 'test-password')


@pytest.mark.parametrize('answer', [
    {'results': [{'statement_id': 0, 'error': 'database not found: homeassistant'}]},
    {'error': 'authorization failed'}, {'results': []}, {}, [], None,
    {'results': [{'series': [{'values': 'none'}]}]}, {'results': [{'series': [{'values': [[1]]}]}]}])
def test_an_error_or_malformed_answer_is_reported_instead_of_an_empty_history(answer):
    with patch(REQUEST, return_value=answer), pytest.raises(ValueError):
        client().history('sensor.house_power', [('W', None)])


def test_an_answer_without_samples_is_an_empty_history():
    with patch(REQUEST, return_value={'results': [{'statement_id': 0}]}):
        assert client().history('sensor.house_power', [('W', None)]) == []


@pytest.mark.parametrize('call', [
    dict(entity='sensor.house_power', measurements=[('W"; DROP DATABASE x', None)]),
    dict(entity='sensor.house_power', measurements=[('W', None)], field='value" OR 1=1'),
    dict(entity='sensor.house_power', measurements=[('W', None)], reducer='sum'),
    dict(entity='sensor.house_power', measurements=[('W', None)], start='2026-01-01T00:00:00+00:00',
         end='2028-01-01T00:00:00+00:00')])
def test_queries_outside_the_allow_lists_never_reach_influxdb(call):
    with patch(REQUEST) as request, pytest.raises(ValueError):
        client().history(**call)
    request.assert_not_called()


def test_an_unsafe_entity_id_is_not_queried():
    with patch(REQUEST) as request:
        assert client().history("sensor.x' OR '1'='1", [('W', None)]) == []
    request.assert_not_called()


def test_the_credentials_go_into_the_header_and_never_into_the_query():
    with patch(REQUEST, return_value={'results': [{'series': [{'values': [['t', 2.0]]}]}]}) as request:
        assert client().history('sensor.house_power', [('kW', 1000)]) == [['t', 2000.0]]
    url, = request.call_args.args
    assert 'test-password' not in url and 'reader' not in url
    assert request.call_args.kwargs['headers']['Authorization'].startswith('Basic ')
