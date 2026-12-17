"""The optional vehicle range sensor yields a range per SoC percent for display."""
import json
from datetime import timedelta
from unittest.mock import Mock

import pytest

from custom_components.eos_energiezentrale.energy.control.fleet import vehicle_options
from custom_components.eos_energiezentrale.energy.measurements.diagnostics import source_diagnostics
from custom_components.eos_energiezentrale.energy.vehicles.projection import car_range_view
from helpers.common import NOW
import helpers.controller as requirements
from helpers.controller import definitions


@pytest.fixture
def control():
    fixture = requirements.ControllerCase()
    fixture.setUp()
    fixture.config.options['car_range_entity'] = 'sensor.range'
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def poll(control, second, soc, distance, unit='km'):
    now = NOW + timedelta(seconds=second)
    rows = control.states(soc=soc, when=now)
    if distance is not None:
        rows['sensor.range'] = requirements.state(distance, unit, now)
    control.ha.states.return_value = rows
    control.app.tick(now, second)
    return control.app.snapshot(now)


def test_range_per_soc_is_learned_from_a_measured_soc_and_range(control):
    snapshot = poll(control, 0, .4, 200)
    live = snapshot['live']
    assert live['car_range'] == 200 and live['car_range_source'] == 'vehicle'
    assert live['car_range_per_soc'] == pytest.approx(5)
    rows = {row['key']: row for row in source_diagnostics(snapshot, NOW)['sources']}
    assert rows['car_range']['value'] == 200 and rows['car_range']['unit'] == 'km'
    # Without a current range report, the range follows the SoC with the learned factor.
    live = poll(control, 30, .5, None)['live']
    assert live['car_range'] == pytest.approx(250) and live['car_range_source'] == 'estimate'


def test_miles_are_converted_and_a_low_soc_keeps_the_last_factor(control):
    assert poll(control, 0, .5, 100, 'mi')['live']['car_range_per_soc'] == pytest.approx(3.218688)
    # 5 % with 30 km would give 6 km/% from heavily rounded values.
    live = poll(control, 30, .05, 30)['live']
    assert live['car_range'] == 30 and live['car_range_per_soc'] == pytest.approx(3.218688)


def test_invalid_range_reports_are_ignored(control):
    for value, unit in ((-5, 'km'), (100, 'm'), ('unknown', 'km')):
        live = poll(control, 0, .4, value, unit)['live']
        assert live['car_range'] is None and live['car_range_per_soc'] is None


def test_without_range_sensor_no_range_is_shown():
    assert car_range_view(None, 40, None) == {'car_range': None, 'car_range_source': None, 'car_range_per_soc': None}
    assert car_range_view(None, None, 4)['car_range'] is None


def test_each_vehicle_maps_its_own_range_sensor():
    rows = definitions()
    rows[0]['range_entity'] = 'sensor.range_first'
    values = dict(vehicle_options({**requirements.OPTIONS, 'vehicles': json.dumps(rows)}))
    assert values['first']['car_range_entity'] == 'sensor.range_first'
    assert values['second']['car_range_entity'] == ''
    # The source-sensor setting applies to a single listed vehicle, never to several.
    shared = {**requirements.OPTIONS, 'car_range_entity': 'sensor.range'}
    assert dict(vehicle_options({**shared, 'vehicles': json.dumps(definitions()[:1])}))['first']['car_range_entity'] == 'sensor.range'
    values = dict(vehicle_options({**shared, 'vehicles': json.dumps(definitions())}))
    assert values['first']['car_range_entity'] == values['second']['car_range_entity'] == ''


def test_single_listed_vehicle_uses_the_source_sensor_end_to_end(tmp_path):
    from custom_components.eos_energiezentrale.const import DEFAULTS
    from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
    from helpers.controller import LocalHA
    options = {**DEFAULTS, 'vehicles': json.dumps(definitions()[:1]), 'heat_entity': '', 'car_range_entity': 'sensor.range'}
    ha = LocalHA(options)
    ha.rows['sensor.range'] = {'state': '160', 'attributes': {'unit_of_measurement': 'km'},
                               'last_reported': NOW.isoformat(), 'last_updated': NOW.isoformat()}
    app = create_controller(ha, options, tmp_path)
    app.config.eos = Mock()
    app.config.eos.plan.return_value = {'generated_at': NOW.isoformat(), 'instructions': []}
    app.config.eos.solution.return_value = {}
    app.tick(NOW, 0)
    snapshot = app.snapshot(NOW)
    live = snapshot['vehicles'][0]['live']
    assert live['car_range'] == 160 and live['car_range_per_soc'] == pytest.approx(4)
    rows = {row['key']: row for row in source_diagnostics(snapshot, NOW)['sources']}
    assert rows['car_range']['value'] == 160


def test_a_restart_keeps_the_learned_factor_while_the_soc_is_low(control):
    from custom_components.eos_energiezentrale.energy.control.controller import Controller
    assert poll(control, 0, .4, 200)['live']['car_range_per_soc'] == pytest.approx(5)
    stored = json.loads((control.directory / 'range_factors.json').read_text(encoding='utf-8'))
    assert stored == {'vehicle': pytest.approx(5)}
    control.app = Controller(control.ha, control.config)
    # 8 % is below RANGE_MIN_SOC: nothing is learned, the stored factor is shown.
    live = poll(control, 30, .08, 23)['live']
    assert live['car_range'] == 23 and live['car_range_per_soc'] == pytest.approx(5)


def test_range_factors_are_kept_per_vehicle_and_small_drifts_are_not_written(tmp_path):
    from custom_components.eos_energiezentrale.energy.vehicles.projection import RangeFactors
    factors = RangeFactors(tmp_path)
    factors.learn('first', 5.0)
    factors.learn('second', 4.0)
    path = tmp_path / 'range_factors.json'
    written = path.stat().st_mtime_ns
    factors.learn('first', 5.05)
    assert json.loads(path.read_text(encoding='utf-8')) == {'first': 5.0, 'second': 4.0}
    assert path.stat().st_mtime_ns == written and factors.get('first') == 5.05
    factors.learn('first', 5.5)
    reloaded = RangeFactors(tmp_path)
    assert (reloaded.get('first'), reloaded.get('second'), reloaded.get('third')) == (5.5, 4.0, None)
    # A guest or unknown vehicle and implausible values are never stored.
    for vehicle, value in ((None, 5.0), ('first', 0), ('first', 600), ('first', float('nan'))):
        factors.learn(vehicle, value)
    assert RangeFactors(tmp_path).values == {'first': 5.5, 'second': 4.0}


def test_unreadable_or_invalid_range_factors_are_ignored_and_logged(tmp_path, caplog):
    from custom_components.eos_energiezentrale.energy.vehicles.projection import RangeFactors
    path = tmp_path / 'range_factors.json'
    path.write_text('{"first": -1, "second": "4", "third": 3.5, "4": true}', encoding='utf-8')
    assert RangeFactors(tmp_path).values == {'third': 3.5}
    path.write_text('{broken', encoding='utf-8')
    with caplog.at_level('WARNING'):
        assert RangeFactors(tmp_path).values == {}
    assert 'Vehicle range factors could not be read: JSONDecodeError' in caplog.text
    assert RangeFactors(None).get('first') is None


def test_a_failed_save_keeps_the_factor_and_is_logged_once(tmp_path, caplog):
    from unittest.mock import patch
    from custom_components.eos_energiezentrale.energy.vehicles.projection import RangeFactors
    factors = RangeFactors(tmp_path)
    with caplog.at_level('INFO'):
        with patch('pathlib.Path.replace', side_effect=PermissionError()):
            factors.learn('first', 5.0)
            factors.learn('first', 6.0)
        assert factors.get('first') == 6.0
        assert caplog.text.count('Vehicle range factors could not be saved: PermissionError') == 1
        factors.learn('first', 6.0)
    assert 'Vehicle range factors saved again' in caplog.text
    assert RangeFactors(tmp_path).get('first') == 6.0
