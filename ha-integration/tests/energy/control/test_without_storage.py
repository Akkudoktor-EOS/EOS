"""A site without storage has no storage power; that is no missing measurement."""
from datetime import timedelta
import json
from unittest.mock import Mock

from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
from custom_components.eos_energiezentrale.energy.sdk import BatteryReading
from custom_components.eos_energiezentrale.energy.views.status import view_state
from helpers.common import DEFAULTS, NOW, instruction
from helpers.controller import LocalHA, case, definitions, reading  # noqa: F401 (fixture)


def fleet(tmp_path, **options):
    values = {**DEFAULTS, 'vehicles': json.dumps(definitions()), 'heat_entity': '', 'phase_wait_s': 10, **options}
    ha = LocalHA(values)
    app = create_controller(ha, values, tmp_path)
    app.config.eos = Mock()
    app.config.eos.plan.return_value = {'generated_at': NOW.isoformat(), 'instructions': [
        {**instruction(NOW, 'NON_EXPORT'), 'resource_id': row['resource']} for row in definitions()]}
    app.config.eos.solution.return_value = {}
    return app, ha


def test_vehicles_are_charged(tmp_path):
    app, ha = fleet(tmp_path, devices='[]')
    app.change_vehicle_settings('first', {'fast': True, 'phase_auto': False})
    app.set_armed(True)
    app.tick(NOW, 0)
    assert ha.rows['switch.first_enabled']['state'] == 'on' and not app.restore_pending
    assert 'eos' not in app.errors
    # EOS gets no measurement of a storage that does not exist.
    assert 'battery1' not in str(app.eos_measurement_samples(BatteryReading(None, 0, 0), reading()))


def test_no_storage_limits_go_to_eos(tmp_path):
    app, _ = fleet(tmp_path, devices='[]')
    # Saved by an earlier release; EOS holds no battery for this site.
    app.config.battery_limits_managed = True
    assert not app.battery_sync_managed()
    assert app.config.options['battery_resource'] not in app.eos_resources()


def test_a_plan_is_no_error_while_the_vehicle_is_unplugged(case):
    case.battery.driver.site_summary = {'battery_count': 0}
    case.app.vehicle_connected = False
    plan = {'generated_at': NOW.isoformat(), 'instructions': [{**instruction(NOW, 'IDLE'), 'resource_id': 'ev1'}]}
    case.app.apply_eos_plan(plan, NOW)
    assert case.app.plan == plan and 'eos' not in case.app.errors
    assert case.app.snapshot(NOW)['plan_generated_at'] == NOW.isoformat()
    # A plan from the future would keep every later one out.
    case.app.apply_eos_plan({**plan, 'generated_at': (NOW + timedelta(hours=2)).isoformat()}, NOW)
    assert case.app.plan == plan and 'eos' in case.app.errors


def test_the_fleet_plan_does_not_depend_on_the_name_of_a_vehicle(tmp_path):
    app, _ = fleet(tmp_path, devices='[]')
    # The first vehicle has no instruction, the second one has.
    plan = {'generated_at': NOW.isoformat(), 'instructions': [{**instruction(NOW, 'NON_EXPORT'), 'resource_id': 'ev2'}]}
    app.apply_eos_plan(plan, NOW)
    assert app.snapshot(NOW)['plan_generated_at'] == NOW.isoformat()


def test_a_valid_plan_without_device_instructions_is_shown_as_available(case):
    case.battery.driver.site_summary = {'battery_count': 0}
    case.app.vehicle_connected = False
    case.app.apply_eos_plan({'generated_at': NOW.isoformat(), 'instructions': []}, NOW)
    result = case.app.snapshot(NOW)
    assert result['plan_end'] and view_state(result, NOW)['eos_status'] == 'plan_available'


def test_a_missing_plan_gets_the_update_grace_without_devices(case):
    case.battery.driver.site_summary = {'battery_count': 0}
    case.app.vehicle_connected = False
    finished = {'status': 'alive', 'energy-management': {
        'stage': 'IDLE', 'start_datetime': (NOW - timedelta(minutes=2)).isoformat(),
        'last_run_datetime': (NOW - timedelta(minutes=1)).isoformat()}}
    case.app.apply_eos_health(finished, NOW)
    case.app.apply_eos_plan(None, NOW, TimeoutError())
    assert case.app.eos_run_state(NOW)['state'] == 'updating'
    assert 'eos' not in case.app.snapshot(NOW)['errors']
    # The grace is bounded: a lasting failure becomes visible.
    later = NOW + timedelta(minutes=6)
    case.app.apply_eos_health(finished, later)
    case.app.apply_eos_plan(None, later, TimeoutError())
    assert case.app.snapshot(later)['errors']['eos'] == 'TimeoutError'
