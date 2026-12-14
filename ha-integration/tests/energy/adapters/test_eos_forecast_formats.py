"""The forecast shown in the panel charts, for the GENETIC answer of older and newer EOS versions.

EOS 0.4.0rc4 answers GENETIC without ``start_solution_datetime``, indexes the forecast inputs
from local midnight and lets the first result slot cover only ``first_slot_fraction`` of it.
"""
from datetime import datetime, timedelta, timezone
from time import monotonic
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS, TIMEZONE_MAX_AGE_S
from custom_components.eos_energiezentrale.energy.adapters.history import forecast_rows
from custom_components.eos_energiezentrale.energy.sdk.failures import SolutionStartUnknown

REQUEST = 'custom_components.eos_energiezentrale.energy.adapters.eos_api.request'
LOCAL = timezone(timedelta(hours=1))
START = datetime(2026, 12, 9, 10, 30, tzinfo=LOCAL)
NOW = START + timedelta(minutes=10)
STEP = 900
SLOT_H = STEP / 3600
FIRST = 42  # 10:30 is quarter hour 42 since local midnight


def prices(count, first=0):
    return [(first + index) / 1e6 for index in range(count)]


def rc4_solution(offset=FIRST, fraction=1 / 3):
    """A GENETIC answer in the 0.4.0rc4 layout: inputs from midnight, results from slot 0."""
    forecast = offset + 96
    return {
        'start_solution_datetime': None, 'interval_seconds': STEP, 'start_hour': 10,
        'first_slot_fraction': fraction,
        'parameters': {
            'ems': {'pv_forecast_wh': [float(index) for index in range(forecast)],
                    'total_load': [100.0] * forecast,
                    'electricity_price_per_wh': prices(forecast)},
            'pv_battery': {'capacity_wh': 10000, 'charging_efficiency': 1, 'discharging_efficiency': 1},
            'ev': {'device_id': 'ev1', 'capacity_wh': 50000, 'charging_efficiency': 1},
        },
        'result': {
            # Slot 0 covers a third of a quarter hour: its energy is a third of a full slot.
            'grid_consumption_wh_per_hour': [100.0 * fraction] + [100.0] * 95,
            'grid_feed_in_wh_per_hour': [0.0] * 96,
            'battery_soc_per_hour': [50.0, 51.0] + [51.0] * 94,
            'ev_soc_per_hour': [40.0] * 96,
            'electricity_price': prices(96, FIRST),
        },
    }


def health(start=START):
    return {'status': 'alive', 'energy-management': {'start_datetime': start.isoformat()}}


MADRID = {'general': {'timezone': 'Europe/Madrid'}}


class FakeEOS:
    def __init__(self, solution, health_answer, config=MADRID):
        self.solution, self.health, self.config, self.paths = solution, health_answer, config, []

    def __call__(self, url, **_):
        path = url.split('://', 1)[1].split('/', 1)[1]
        if path == 'v1/energy-management/optimization/solution/OHMRAKEL42':
            raise HTTPError(url, 404, 'unknown', Message(), None)  # These versions are read as GENETIC.
        self.paths.append(path)
        if path == 'v1/energy-management/optimization/solution/GENETIC':
            return self.solution
        if path == 'v1/health':
            if isinstance(self.health, Exception):
                raise self.health
            return self.health
        if path == 'v1/config':
            if isinstance(self.config, Exception):
                raise self.config
            return self.config
        raise AssertionError(path)


def fetch(solution, health_answer=None, config=MADRID):
    eos = FakeEOS(solution, health(START) if health_answer is None else health_answer, config)
    with patch(REQUEST, side_effect=eos):
        return EOS('http://eos:8503').solution(), eos.paths


def test_the_charts_show_the_forecast_of_eos_0_4_0rc4():
    solution, _ = fetch(rc4_solution())
    rows = forecast_rows(solution, NOW)

    assert len(rows) == 96
    assert rows[0]['time'] == NOW.isoformat()
    assert rows[0]['end'] == (START + timedelta(seconds=STEP)).isoformat()
    # Inputs are read from 10:30 onwards, not from midnight.
    assert rows[0]['solar'] == FIRST / SLOT_H
    assert rows[1]['solar'] == (FIRST + 1) / SLOT_H
    assert rows[0]['price'] == pytest.approx(FIRST / 10)
    # The partial first slot is shown as power over the time it covers.
    assert rows[0]['grid'] == pytest.approx(100 / SLOT_H)
    assert rows[1]['grid'] == pytest.approx(100 / SLOT_H)
    assert rows[0]['battery'] == pytest.approx(100 / SLOT_H * 3)
    assert rows[1]['battery'] == 0
    assert rows[0]['battery_soc'] == 50


def test_older_eos_keeps_its_own_start_and_needs_no_health_request():
    old = {'start_solution_datetime': START.isoformat(), 'interval_seconds': STEP,
           'parameters': {'ems': {'pv_forecast_wh': [10.0, 20.0], 'electricity_price_per_wh': [.0003, .0003]}},
           'result': {'grid_consumption_wh_per_hour': [100.0, 100.0], 'grid_feed_in_wh_per_hour': [0.0, 0.0]}}
    solution, paths = fetch(old)

    assert paths == ['v1/energy-management/optimization/solution/GENETIC']
    rows = forecast_rows(solution, NOW)
    assert rows[0]['solar'] == 10 / SLOT_H
    assert rows[0]['grid'] == 100 / SLOT_H


def test_on_a_daylight_saving_day_the_inputs_still_match_the_planned_prices():
    # After a clock change the quarter hours since midnight differ from the wall clock by one hour.
    solution, _ = fetch(rc4_solution(offset=FIRST + 4))
    solution['result']['electricity_price'] = prices(96, FIRST + 4)

    rows = forecast_rows(solution, NOW)
    assert rows[0]['solar'] == (FIRST + 4) / SLOT_H


@pytest.mark.parametrize('answer', [
    {'status': 'alive'}, {'energy-management': {'start_datetime': None}}, [],
    # A newer run started in another hour than the fetched solution.
    health(START + timedelta(hours=1)),
])
def test_a_solution_without_a_known_start_is_not_shown(answer):
    with pytest.raises(ValueError):
        fetch(rc4_solution(), answer)


def test_an_unreachable_health_endpoint_is_reported_as_a_forecast_failure():
    with pytest.raises(TimeoutError):
        fetch(rc4_solution(), TimeoutError('busy'))


def test_the_solution_start_hour_is_compared_in_the_configured_timezone():
    # Real EOS health timestamps are UTC (Z) while start_hour is the local hour
    # in the timezone configured in EOS (Europe/Madrid here, UTC+1 in the fixture).
    start_utc = START.astimezone(timezone.utc)
    solution, _ = fetch(rc4_solution(), health(start_utc))

    assert solution['start_solution_datetime'] == start_utc.isoformat()
    rows = forecast_rows(solution, NOW)
    assert rows[0]['solar'] == FIRST / SLOT_H


def test_the_eos_timezone_is_read_once_and_again_only_after_an_hour():
    eos = FakeEOS(rc4_solution(), health(START.astimezone(timezone.utc)))
    with patch(REQUEST, side_effect=eos):
        client = EOS('http://eos:8503')
        client.solution()
        client.solution()
        assert eos.paths.count('v1/config') == 1
        with patch(f'{EOS.__module__}.monotonic', return_value=monotonic() + TIMEZONE_MAX_AGE_S + 1):
            client.solution()
    assert eos.paths.count('v1/config') == 2


def test_an_unreadable_eos_configuration_keeps_its_cause_and_is_read_again():
    eos = FakeEOS(rc4_solution(), health(START), TimeoutError('busy'))
    with patch(REQUEST, side_effect=eos):
        client = EOS('http://eos:8503')
        with pytest.raises(TimeoutError):
            client.solution()
        eos.config = MADRID
        assert client.solution()['start_solution_datetime'] == START.isoformat()
    assert eos.paths.count('v1/config') == 2


@pytest.mark.parametrize('config', [{}, {'general': {}}, {'general': {'timezone': ''}},
                                    {'general': {'timezone': 'Mars/Base'}}, {'general': {'timezone': '../etc'}}])
def test_without_a_usable_eos_timezone_the_start_keeps_its_own_offset(config):
    solution, _ = fetch(rc4_solution(), health(START), config)
    assert solution['start_solution_datetime'] == START.isoformat()
    with pytest.raises(SolutionStartUnknown, match='start is unknown'):
        fetch(rc4_solution(), health(START.astimezone(timezone.utc)), config)


@pytest.mark.parametrize('start', [START, START.astimezone(timezone.utc)])
def test_the_offset_of_the_start_does_not_choose_other_forecast_slots(start):
    solution = rc4_solution()
    # Equal prices cannot show the first slot; only the timezone of EOS can.
    solution['parameters']['ems']['electricity_price_per_wh'] = [.0003] * (FIRST + 96)
    solution['result']['electricity_price'] = [.0003] * 96
    rows = forecast_rows(fetch(solution, health(start))[0], NOW)
    assert rows[0]['solar'] == FIRST / SLOT_H


def test_the_forecast_inputs_count_the_real_time_since_midnight_on_a_clock_change_day():
    start = datetime(2026, 10, 25, 9, 30, tzinfo=timezone.utc)  # 10:30 in Madrid, after a repeated hour
    solution = rc4_solution(offset=FIRST + 4)
    solution['parameters']['ems']['electricity_price_per_wh'] = [.0003] * (FIRST + 100)
    solution['result']['electricity_price'] = [.0003] * 96
    rows = forecast_rows(fetch(solution, health(start))[0], start + timedelta(minutes=10))
    assert rows[0]['solar'] == (FIRST + 4) / SLOT_H
