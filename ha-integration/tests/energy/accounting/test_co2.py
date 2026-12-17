from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.eos_energiezentrale.energy.accounting.ledger import co2
from custom_components.eos_energiezentrale.energy.accounting.ledger import Accounting
from custom_components.eos_energiezentrale.energy.sdk.states import reading
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from custom_components.eos_energiezentrale.energy.views.overview_layout import tile_values

HOUR = 1_765_000_800  # a full hour (epoch seconds)


def amount(pv=0., battery=0., grid_charged=0., grid=0.):
    return {'kwh': pv + battery + grid, 'sources': {'pv': {'kwh': pv}, 'battery': {'kwh': battery, 'grid_kwh': grid_charged},
                                                    'grid': {'kwh': grid}}}


def test_only_pv_and_pv_charged_battery_energy_avoids_grid_electricity():
    assert co2.own_kwh(amount(pv=1.5, battery=1., grid_charged=.4, grid=2.)) == pytest.approx(2.1)
    assert co2.own_kwh(amount(battery=.3, grid_charged=.5)) == 0
    assert co2.own_kwh({}) == 0


def test_measured_hours_use_their_intensity_and_all_others_the_fixed_factor():
    result = co2.summary({HOUR: 2., HOUR + 3600: 1., HOUR + 7200: 0.}, {HOUR: 200.}, 380.)
    assert result['avoided_kwh'] == pytest.approx(3.)
    assert result['avoided_kg'] == pytest.approx((2 * 200 + 1 * 380) / 1000)
    assert result['measured_share'] == pytest.approx(2 / 3) and result['average_g'] == pytest.approx(780 / 3)
    assert co2.summary({}, {}, 380.) == {'avoided_kwh': 0., 'avoided_kg': 0., 'factor_g': 380., 'measured_share': None, 'average_g': None}
    for value, expected in ((350, 350.), ('412.5', 412.5), (-1, None), (5000, None), ('unknown', None)):
        assert co2.intensity(value) == expected


def test_the_ledger_keeps_the_hourly_mean_and_the_factor_is_a_cost_setting(tmp_path):
    ledger = Accounting(tmp_path, ZoneInfo('Europe/Berlin'))
    start = datetime.fromtimestamp(HOUR, timezone.utc)
    for minutes, value in ((0, 300), (20, 'x'), (40, 340)):
        ledger.record_co2(start + timedelta(minutes=minutes), value)
    ledger.record_co2(start + timedelta(hours=1), 9999)
    report = ledger.co2_report({HOUR: 1., HOUR + 3600: 2.})
    assert report['avoided_kg'] == pytest.approx((1 * 320 + 2 * 380) / 1000)
    assert report['measured_share'] == pytest.approx(1 / 3)
    ledger.configure({'co2_factor_g': 250})
    assert Accounting(tmp_path, ZoneInfo('Europe/Berlin')).co2_report({HOUR + 3600: 2.})['avoided_kg'] == pytest.approx(.5)
    with pytest.raises(BackendError):
        ledger.configure({'co2_factor_g': 2500})


def test_sensor_units_of_electricity_maps_and_kilograms_are_converted():
    now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
    state = lambda value, unit: {'sensor.co2': {'state': value, 'attributes': {'unit_of_measurement': unit}, 'last_reported': now.isoformat()}}
    assert reading(state('312', 'gCO2eq/kWh'), 'sensor.co2', now, 'co2', 7200) == 312
    assert reading(state('0.31', 'kg/kWh'), 'sensor.co2', now, 'co2', 7200) == pytest.approx(310)
    assert reading(state('31', '%'), 'sensor.co2', now, 'co2', 7200) is None
    stale = {'sensor.co2': {'state': '312', 'attributes': {'unit_of_measurement': 'g/kWh'}, 'last_reported': (now - timedelta(hours=3)).isoformat()}}
    assert reading(stale, 'sensor.co2', now, 'co2', 7200) is None


def test_the_tile_shows_the_avoided_co2_of_the_report():
    report = {'co2': {'avoided_kwh': 12.5, 'avoided_kg': 4.4, 'factor_g': 380., 'measured_share': .5, 'average_g': 352.}}
    values = tile_values([{'id': 'co2_savings', 'period': 'month'}, {'id': 'co2_savings', 'period': 'day'}], {'month': report, 'day': {}})
    assert values['co2_savings:month:'] == {'available': True, 'kg': 4.4, 'kwh': 12.5, 'measured_share': .5, 'average_g': 352., 'factor_g': 380.}
    assert values['co2_savings:day:']['available'] is False
