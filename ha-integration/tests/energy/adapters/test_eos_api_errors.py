"""EOS answers that do not fit: missing devices, unready series, wrong types and invalid inputs.

Every case fails with a clear error before anything is written to EOS.
"""
from datetime import timedelta
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from helpers.common import NOW

REQUEST = 'custom_components.eos_energiezentrale.energy.adapters.eos_api.request'


class FakeEOS:
    """Answers GET /v1/config and the series endpoints; records every write."""

    def __init__(self, configuration=None, series=None, keys=None):
        self.configuration = configuration if configuration is not None else {}
        self.series = series
        self.keys = keys
        self.writes = []

    def __call__(self, url, method='GET', payload=None, **_):
        path = url.split('://', 1)[1].split('/', 1)[1].split('?')[0]
        if method != 'GET':
            self.writes.append((method, path))
            return {}
        if path == 'v1/config':
            return self.configuration
        if path == 'v1/prediction/series':
            return self.series
        if path == 'v1/measurement/keys':
            if isinstance(self.keys, Exception):
                raise self.keys
            return self.keys
        raise AssertionError(path)


MISSING_VEHICLE = [{}, [], {'devices': None}, {'devices': {}}, {'devices': {'electric_vehicles': None}},
                   {'devices': {'electric_vehicles': {'ev2': {'capacity_wh': 50000}}}},
                   {'devices': {'electric_vehicles': {'ev1': None}}}]


@pytest.mark.parametrize('configuration', MISSING_VEHICLE)
def test_a_vehicle_eos_does_not_know_is_reported_as_missing_for_its_goal(configuration):
    eos = FakeEOS(configuration)
    with patch(REQUEST, side_effect=eos), pytest.raises(BackendError) as failure:
        EOS('http://eos').set_vehicle_goal('ev1', 80, NOW + timedelta(hours=4))
    assert failure.value.reason == 'resource_missing'
    assert eos.writes == []


@pytest.mark.parametrize('configuration', MISSING_VEHICLE)
def test_a_vehicle_eos_does_not_know_is_reported_as_missing_for_its_limits(configuration):
    eos = FakeEOS(configuration)
    with patch(REQUEST, side_effect=eos), pytest.raises(BackendError) as failure:
        EOS('http://eos').set_vehicle_charging_limits('ev1', 11000, 1380, (0., 1.), True)
    assert failure.value.reason == 'resource_missing'
    assert eos.writes == []


@pytest.mark.parametrize('limits', [
    (11000, 1380, (), True), (11000, 1380, (0., 1.5), True), (11000, 1380, (True,), True),
    (30000, 1380, (1.,), True), (11000, 12000, (1.,), True), (None, None, (1.,), True), (11000, 1380, (1.,), 1)])
def test_invalid_vehicle_charging_limits_never_reach_eos(limits):
    eos = FakeEOS()
    with patch(REQUEST, side_effect=eos), pytest.raises(ValueError):
        EOS('http://eos').set_vehicle_charging_limits('ev1', *limits)
    assert eos.writes == []


@pytest.mark.parametrize('change', [{'capacity_wh': 10}, {'capacity_wh': float('nan')}, {'charge_w': -1},
                                    {'discharge_w': '4000'}, {'minimum': 50, 'maximum': 50}, {'minimum': 20.5}])
def test_invalid_battery_limits_never_reach_eos(change):
    values = {'minimum': 20, 'maximum': 100, **change}
    minimum, maximum = values.pop('minimum'), values.pop('maximum')
    eos = FakeEOS()
    with patch(REQUEST, side_effect=eos), pytest.raises(ValueError):
        EOS('http://eos').set_battery_limits('battery1', minimum, maximum, **values)
    assert eos.writes == []


def test_a_missing_stationary_battery_is_no_basis_for_accounting():
    with patch(REQUEST, side_effect=FakeEOS({'devices': {'batteries': {'other': {}}}})), \
            pytest.raises(ValueError, match='battery configuration missing'):
        EOS('http://eos').battery_accounting('battery1')


@pytest.mark.parametrize('series, message', [
    (None, 'not ready'), ({'data': []}, 'not ready'),
    ({'data': {(NOW - timedelta(days=2)).isoformat(): 0.00008}}, 'No current feed-in tariff'),
    ({'data': {NOW.isoformat(): 'n/a'}}, 'No current feed-in tariff')])
def test_a_feed_in_tariff_series_without_a_current_value_is_not_used(series, message):
    eos = FakeEOS({'feedintariff': {'provider': 'FeedInTariffImport'}}, series=series)
    with patch(REQUEST, side_effect=eos), pytest.raises(ValueError, match=message):
        EOS('http://eos').feedin_accounting(NOW)


def test_measurement_keys_distinguish_an_older_eos_from_an_invalid_answer():
    eos = FakeEOS(keys=HTTPError('http://eos', 404, 'missing', {}, None))
    with patch(REQUEST, side_effect=eos):
        assert EOS('http://eos').measurement_keys() is None
    for keys in ({'pv': 1}, ['pv', 3], None):
        with patch(REQUEST, side_effect=FakeEOS(keys=keys)), pytest.raises(ValueError):
            EOS('http://eos').measurement_keys()
    with patch(REQUEST, side_effect=FakeEOS(keys=HTTPError('http://eos', 500, 'busy', {}, None))), \
            pytest.raises(HTTPError):
        EOS('http://eos').measurement_keys()
