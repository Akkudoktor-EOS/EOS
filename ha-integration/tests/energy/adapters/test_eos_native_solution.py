"""The native answers of EOS 0.4.0 (OHMRAKEL42): several batteries and vehicles, partial discharge limit.

``tests/fixtures/eos`` holds the answers of one real run of EOS 0.4.0-Dev with an invented
installation (two batteries, two vehicles, imported predictions). For the same run EOS answers
the GENETIC format with HTTP 409. Columns of unused operation modes and ``terminal_value`` are
left out; structure, times and values are original.
"""
from datetime import datetime, timedelta
from email.message import Message
from http.client import IncompleteRead
import json
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.adapters.history import forecast_rows, vehicle_forecast
from custom_components.eos_energiezentrale.energy.adapters.native_forecast import outlook_rows, planned_discharge_w
from custom_components.eos_energiezentrale.energy.model.domain import battery_command, current_instruction
from custom_components.eos_energiezentrale.energy.sdk.failures import SolutionStartUnknown
from helpers.common import FIXTURES, LIMITS

REQUEST = 'custom_components.eos_energiezentrale.energy.adapters.eos_api.request'
SOLUTION = '/v1/energy-management/optimization/solution'
START = datetime.fromisoformat('2026-12-14T16:00:00+01:00')
NOW = datetime.fromisoformat('2026-12-14T17:05:00+01:00')


def load(name):
    return json.loads((FIXTURES / 'eos' / name).read_text(encoding='utf-8'))


def refused(url, code):
    return HTTPError(url, code, 'refused', Message(), None)


class NativeEOS:
    """Answers like the recorded EOS; ``general`` may hold several answers given one after the other."""

    def __init__(self, native=None, general=None, outlook=None):
        self.native = native if native is not None else load('solution_OHMRAKEL42.json')
        self.general = general if general is not None else [load('solution.json')]
        self.outlook = outlook if outlook is not None else load('prediction_outlook.json')
        self.paths = []

    def __call__(self, url, **_):
        parts = urlsplit(url)
        self.paths.append(parts.path)
        if parts.path == SOLUTION + '/OHMRAKEL42':
            return self.native
        if parts.path == SOLUTION:
            return self.general.pop(0) if len(self.general) > 1 else self.general[0]
        if parts.path == '/v1/prediction/series':
            if isinstance(self.outlook, Exception):
                raise self.outlook
            query = parse_qs(parts.query)
            assert query['processing'] == ['raw']
            return self.outlook[query['key'][0]]
        raise refused(url, 409)


def rows(eos=None, battery='battery1', now=NOW):
    with patch(REQUEST, side_effect=eos or NativeEOS()):
        return forecast_rows(EOS('http://eos:8503').solution(), now, battery)


def test_the_charts_show_a_plan_the_genetic_format_cannot_express():
    eos = NativeEOS()
    result = rows(eos)
    assert SOLUTION + '/GENETIC' not in eos.paths
    planned = load('solution.json')['solution']['data']['2026-12-14T17:00:00+01:00']
    known = load('solution.json')['prediction']['data']['2026-12-14T17:00:00+01:00']
    first = result[0]
    assert (first['time'], first['end']) == (NOW.isoformat(), '2026-12-14T18:00:00+01:00')
    assert first['grid'] == pytest.approx(planned['grid_consumption_energy_wh'] - planned['grid_feedin_energy_wh'])
    assert first['house_total'] == known['loadforecast_energy_wh']
    assert first['price'] == pytest.approx(known['elec_price_amt_kwh'] * 100)
    assert first['battery_soc'] == pytest.approx(planned['battery1_soc_factor'] * 100)


def test_the_storage_curve_belongs_to_the_configured_battery():
    one, two, unknown = (rows(battery=name) for name in ('battery1', 'battery2', 'other'))
    assert one[0]['battery_soc'] != two[0]['battery_soc']
    # Half of 4000 W at the cells, less 4 % losses.
    assert one[0]['battery'] == pytest.approx(-2000 * .96)
    assert all(row.get('battery') is None and row.get('battery_soc') is None for row in unknown)


def test_every_vehicle_gets_its_own_curve():
    result = rows()
    first, second, foreign = (vehicle_forecast(result, None, name) for name in ('ev1', 'ev2', 'ev3'))
    assert first[0]['car_soc'] == pytest.approx(30)
    assert second[0]['car'] == pytest.approx(11000)
    assert second[1]['car_soc'] > second[0]['car_soc'] > 20
    assert all('car' not in row and 'car_soc' not in row for row in foreign)
    assert all('vehicles' not in row for row in first)


def test_the_started_first_slot_is_shown_as_power_over_its_rest():
    now = datetime.fromisoformat('2026-12-14T16:59:50+01:00')
    native, general = load('solution_OHMRAKEL42.json'), load('solution.json')
    native['generated_at'] = now.isoformat()
    first = rows(NativeEOS(native), now=now)[0]
    planned = general['solution']['data'][START.isoformat()]
    assert first['grid'] == pytest.approx(planned['grid_consumption_energy_wh'] / native['first_slot_fraction'])
    # Predictions describe the whole slot.
    assert first['house_total'] == general['prediction']['data'][START.isoformat()]['loadforecast_energy_wh']


def test_predictions_continue_after_the_plan_only_as_far_as_eos_knows_them():
    result = rows()
    planned_until = datetime.fromisoformat(load('solution.json')['valid_until'])
    after = [row for row in result if datetime.fromisoformat(row['time']) >= planned_until]
    assert after and all({'solar', 'house_total', 'price'} <= set(row) and 'grid' not in row for row in after)
    last = max(datetime.fromisoformat(stamp) for stamp in load('prediction_outlook.json')['pvforecast_ac_power']['data'])
    assert max(datetime.fromisoformat(row['end']) for row in after) <= last + timedelta(hours=1)
    # Without gaps between plan and outlook.
    assert all(one['end'] == two['time'] for one, two in zip(result, result[1:]))


def test_predictions_after_the_plan_are_the_mean_of_their_slot():
    points = {'data': {(START + timedelta(minutes=15 * index)).isoformat(): 1000 * index for index in range(4)}}
    row, = outlook_rows({'pvforecast_ac_power': points}, START, START, timedelta(hours=1))
    assert row['solar'] == 1500


def test_predictions_after_the_plan_end_with_the_last_known_interval():
    # Quarter-hourly points up to 00:45 say nothing about the time after 01:00.
    points = {'data': {(START + timedelta(minutes=15 * index)).isoformat(): 100 for index in range(4)}}
    quarters = outlook_rows({'pvforecast_ac_power': points}, START, START + timedelta(hours=3), timedelta(minutes=15))
    assert [row['time'] for row in quarters] == [START + timedelta(minutes=15 * index) for index in range(4)]
    # A slot known only in part is left out instead of extrapolated.
    del points['data'][(START + timedelta(minutes=45)).isoformat()]
    assert outlook_rows({'pvforecast_ac_power': points}, START, START, timedelta(hours=1)) == []


def test_an_incomplete_solution_is_read_again_with_the_next_poll():
    good = load('solution.json')
    eos = NativeEOS(general=[{**good, 'solution': None}, good])
    with patch(REQUEST, side_effect=eos):
        client = EOS('http://eos:8503')
        with pytest.raises(ValueError):
            client.solution()
        assert forecast_rows(client.solution(), NOW, 'battery1')


@pytest.mark.parametrize('failure', [TimeoutError('busy'), IncompleteRead(b'')])
def test_a_busy_eos_is_asked_again_for_the_outlook_only(failure):
    eos = NativeEOS(outlook=failure)
    with patch(REQUEST, side_effect=eos):
        client = EOS('http://eos:8503')
        planned = forecast_rows(client.solution(), NOW, 'battery1')
        # One attempt only, so that optional data never holds up the poll.
        assert eos.paths.count('/v1/prediction/series') == 1
        eos.outlook = load('prediction_outlook.json')
        eos.paths.clear()
        complete = forecast_rows(client.solution(), NOW, 'battery1')
    assert planned and len(complete) > len(planned)
    assert SOLUTION not in eos.paths


def test_predictions_eos_does_not_have_are_not_requested_again():
    eos = NativeEOS(outlook=refused('http://eos:8503', 404))
    with patch(REQUEST, side_effect=eos):
        client = EOS('http://eos:8503')
        assert forecast_rows(client.solution(), NOW, 'battery1')
        eos.paths.clear()
        client.solution()
    assert eos.paths == [SOLUTION + '/OHMRAKEL42']


def test_a_native_answer_without_a_run_id_is_invalid():
    with pytest.raises(ValueError):
        rows(NativeEOS({**load('solution_OHMRAKEL42.json'), 'optimization_solution_id': None}))


def test_an_unchanged_run_is_not_downloaded_again_but_a_new_one_is():
    eos = NativeEOS()
    with patch(REQUEST, side_effect=eos):
        client = EOS('http://eos:8503')
        client.solution()
        eos.paths.clear()
        client.solution()
        assert eos.paths == [SOLUTION + '/OHMRAKEL42']
        identity = 'optimization-ohmrakel42@new'
        eos.native = {**eos.native, 'optimization_solution_id': identity}
        eos.general = [{**eos.general[0], 'id': identity}]
        client.solution()
    assert SOLUTION in eos.paths


def test_answers_of_two_different_runs_are_never_mixed():
    older = {**load('solution.json'), 'id': 'optimization-ohmrakel42@older'}
    # The run was published between the two requests: the second attempt fits.
    assert rows(NativeEOS(general=[older, load('solution.json')]))
    with pytest.raises(SolutionStartUnknown):
        rows(NativeEOS(general=[older]))


def test_an_outdated_native_solution_is_not_shown():
    assert rows(now=NOW + timedelta(hours=1)) == []


@pytest.mark.parametrize('change', [{'start_datetime': None}, {'interval_seconds': 0}, {'generated_at': 'x'},
                                    {'start_datetime': '2026-12-14T15:00:00+01:00'}])
def test_an_incomplete_native_solution_is_a_forecast_failure(change):
    with pytest.raises(ValueError):
        rows(NativeEOS({**load('solution_OHMRAKEL42.json'), **change}))


@pytest.mark.parametrize('code', [404, 422])
def test_an_eos_without_the_native_optimizer_is_read_in_the_genetic_format(code):
    genetic = {'start_solution_datetime': START.isoformat()}

    def answer(url, **_):
        if url.endswith('/GENETIC'):
            return genetic
        raise refused(url, code)

    with patch(REQUEST, side_effect=answer):
        assert EOS('http://eos:8503').solution() == genetic


def test_a_server_error_of_the_native_answer_is_reported_and_not_hidden_by_the_old_format():
    with patch(REQUEST, side_effect=lambda url, **_: (_ for _ in ()).throw(refused(url, 500))):
        with pytest.raises(HTTPError) as error:
            EOS('http://eos:8503').solution()
    assert error.value.code == 500 and error.value.filename.endswith('/OHMRAKEL42')


def test_the_storage_discharges_at_most_with_the_share_eos_planned():
    plan, solution = load('plan_OHMRAKEL42.json'), {'algorithm': 'OHMRAKEL42', 'native': load('solution_OHMRAKEL42.json')}

    def command(resource, **settings):
        order = current_instruction(plan, resource, NOW)
        planned = planned_discharge_w(solution, resource)
        return battery_command(order, 60, {**LIMITS, 'eos_discharge_w': planned, **settings}, False, 0, 0, 0)

    # EOS planned half of its 4000 W, not half of the 4760 W set here.
    assert command('battery1').discharge_w == 2000
    # The local limit and the lowest SoC stay in force.
    assert command('battery1', battery_discharge_w=1500).discharge_w == 1500
    assert command('battery1', battery_min_soc=60).discharge_w == 0
    # Without the EOS figure the share of the local setting is the best estimate.
    assert command('battery1', eos_discharge_w=None).discharge_w == 2380
    # A full share does not limit, and charging from surplus never is.
    assert command('battery2').discharge_w == 4760
    assert command('battery1').charge_w == 4760


def test_the_factor_of_older_optimizers_never_limits_the_discharge():
    # GENETIC used the same factor for charging from PV.
    plan = {**load('plan_OHMRAKEL42.json'), 'id': 'plan-genetic@2026-12-14T17:00:00+01:00'}
    order = current_instruction(plan, 'battery1', NOW)
    assert battery_command(order, 60, LIMITS, False, 0, 0, 0).discharge_w == 4760
