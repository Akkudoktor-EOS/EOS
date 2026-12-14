"""Real EOS answers as fixtures, so format changes of EOS are caught by the tests (#146).

``tests/fixtures/eos`` holds anonymized answers of EOS 0.4.0-Dev in Europe/Madrid (contributed by
@rafasalsa75): the health check with UTC times (``Z``), an hourly GENETIC solution without
``start_solution_datetime`` and with ``start_hour`` as the local hour, and the price prediction
series. EOS 0.4.0 elsewhere answers the health check with the local offset (``+01:00``); that
variant is derived from the same answer. Values are rounded or replaced; structure and times are
original.
"""
from datetime import datetime, timedelta, timezone
from email.message import Message
import json
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.adapters.history import forecast_rows
from custom_components.eos_energiezentrale.energy.eos.prices import price_intervals
from custom_components.eos_energiezentrale.energy.sdk.failures import SolutionStartUnknown

FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'eos'
REQUEST = 'custom_components.eos_energiezentrale.energy.adapters.eos_api.request'
SOLUTION_PATH = 'v1/energy-management/optimization/solution/GENETIC'
# The run started at 00:00 UTC, which is 01:00 in Madrid; it ran until 00:18:48 UTC.
START = datetime(2026, 12, 14, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 14, 0, 18, 48, tzinfo=timezone.utc)


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


def fetch(health, timezone_name='Europe/Madrid'):
    answers = {SOLUTION_PATH: load('solution_GENETIC.json'), 'v1/health': health,
               'v1/config': {'general': {'timezone': timezone_name}} if timezone_name else {}}

    def answer(url, **_):
        if url.endswith('/OHMRAKEL42'):
            raise HTTPError(url, 404, 'unknown', Message(), None)  # Only the GENETIC format is recorded.
        return answers[url.split('://', 1)[1].split('/', 1)[1]]

    with patch(REQUEST, side_effect=answer):
        return EOS('http://eos:8503').solution()


def local_health():
    """The same run as EOS 0.4.0 reports it with the local offset instead of UTC."""
    health = load('health.json')
    health['energy-management']['start_datetime'] = '2026-12-14T01:00:00+01:00'
    return health


def test_the_real_answers_keep_their_format():
    # Guards the fixtures themselves: the formats the tests below rely on.
    health, solution = load('health.json'), load('solution_GENETIC.json')
    assert health['energy-management']['start_datetime'].endswith('Z')
    assert solution['start_solution_datetime'] is None
    assert (solution['start_hour'], solution['interval_seconds']) == (1, 3600)
    assert 0 < solution['first_slot_fraction'] < 1


@pytest.mark.parametrize('health', [load('health.json'), local_health()], ids=['utc', 'local_offset'])
def test_the_forecast_of_a_real_hourly_solution_starts_at_the_run(health):
    solution = fetch(health)
    assert datetime.fromisoformat(solution['start_solution_datetime']) == START

    rows = forecast_rows(solution, NOW)
    inputs, result = solution['parameters']['ems'], solution['result']
    # Inputs are indexed from local midnight (23:00 UTC): the run starts at index 1.
    assert len(rows) == len(inputs['total_load']) - 1
    # Times keep the offset EOS used; the instants are the same.
    assert (datetime.fromisoformat(rows[0]['time']), datetime.fromisoformat(rows[0]['end'])) == (
        NOW, START + timedelta(hours=1))
    assert [row['house_total'] for row in rows[:3]] == inputs['total_load'][1:4]
    assert rows[0]['price'] == pytest.approx(inputs['electricity_price_per_wh'][1] * 100000)
    # The first slot only covers part of the hour: its energy is shown as power over that part.
    covered_h = solution['first_slot_fraction']
    assert rows[0]['grid'] == pytest.approx(result['grid_consumption_wh_per_hour'][0] / covered_h)
    assert rows[1]['grid'] == pytest.approx(result['grid_consumption_wh_per_hour'][1])
    # Past the planned results only the inputs remain.
    planned = len(result['grid_consumption_wh_per_hour'])
    assert rows[planned - 1]['grid'] is not None and rows[planned]['grid'] is None


def test_utc_times_without_the_eos_timezone_do_not_match_the_local_start_hour():
    # The case that slipped through before: UTC health time against a local start hour.
    with pytest.raises(SolutionStartUnknown):
        fetch(load('health.json'), timezone_name=None)


def test_the_real_price_prediction_gives_quarter_hours_and_keeps_zero_prices():
    rows = price_intervals(load('prediction_elecprice_marketprice_wh.json'), NOW)
    series = load('prediction_elecprice_marketprice_wh.json')['data']
    # The last point only closes the previous interval.
    assert len(rows) == len(series) - 1
    assert rows[0] == {'time': '2026-12-13T23:00:00+00:00', 'end': '2026-12-13T23:15:00+00:00', 'price_ct': 0.0}
    assert all(row['price_ct'] == 0.0 for row in rows)
