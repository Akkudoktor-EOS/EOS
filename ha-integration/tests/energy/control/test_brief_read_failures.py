"""A brief device communication problem does not change control, notices or the log."""
from dataclasses import replace
from datetime import timedelta
import logging

import pytest

from custom_components.eos_energiezentrale.energy.sdk.contracts import (
    BatteryReading, PluginInfo, WallboxDriver, WallboxFeatures, WallboxReading,
)
from custom_components.eos_energiezentrale.energy.control.controller import READ_HOLD_S, WALLBOX_READ_HOLD_S
from custom_components.eos_energiezentrale.energy.sdk.issues import DEVICE_READ_GRACE_S
from helpers.common import NOW
from helpers.controller import case, plan_charging, reading, tick  # noqa: F401 (fixture)

FAILED = WallboxReading(None, 'unavailable', False, None, None, None, None, None)


def fail(case, seconds, error=None):
    """A control cycle in which the wallbox does not answer."""
    now = NOW + timedelta(seconds=seconds)
    case.ha.states.return_value = case.states(when=now)
    if error is None:
        case.box.read.return_value = FAILED
    else:
        case.box.read.side_effect = error
    case.app.tick(now, seconds)


@pytest.mark.parametrize('error', [None, TimeoutError('timed out')])
def test_a_brief_wallbox_outage_keeps_charging_and_the_eos_goal(case, error):
    charging = plan_charging(case)
    case.box.pause.reset_mock()
    for seconds in (145, 150, 140 + WALLBOX_READ_HOLD_S):
        fail(case, seconds, error)
    # The last valid reading stands in: no stop, no new command, goal and plan stay.
    case.box.pause.assert_not_called()
    case.box.charge.assert_not_called()
    case.eos.set_vehicle_goal.assert_not_called()
    assert case.app.armed and case.app.vehicle_connected is True
    assert 'wallbox_stop' not in case.app.errors and 'runtime' not in case.app.errors
    assert case.app.live['car'] == charging.watts
    case.box.read.side_effect = None
    tick(case, 141 + WALLBOX_READ_HOLD_S, charging)
    assert 'wallbox_read' not in case.app.read_hold
    case.box.pause.assert_not_called()


def test_a_lasting_wallbox_outage_still_stops_charging(case):
    plan_charging(case)
    case.box.pause.reset_mock()
    fail(case, 145)
    case.box.pause.assert_not_called()
    fail(case, 141 + WALLBOX_READ_HOLD_S)
    case.box.pause.assert_called()
    assert case.app.live['car'] is None


def test_a_brief_storage_outage_keeps_the_storage_command_and_control(case):
    plan_charging(case)
    assert case.app.battery_control_mode is not None
    case.battery.apply.reset_mock()
    case.battery.release.reset_mock()
    case.battery.read.side_effect = TimeoutError('timed out')
    tick(case, 145, replace(reading(), enabled=True, watts=4000, status='charging'))
    assert case.app.armed and 'runtime' not in case.app.errors
    assert 'battery_read' in case.app.read_hold
    case.battery.apply.assert_not_called()
    case.battery.release.assert_not_called()
    # A longer outage acts as before: the control cycle fails.
    with pytest.raises(TimeoutError):
        tick(case, 141 + READ_HOLD_S, reading())


def test_no_reading_is_held_without_a_valid_one_or_during_a_backup_pause(case):
    case.box.read.return_value = FAILED
    assert case.app.read_control_input(case.box, {}, NOW, 'wallbox_read') is FAILED
    valid = reading()
    case.box.read.return_value = valid
    case.app.read_control_input(case.box, {}, NOW, 'wallbox_read')
    case.box.read.return_value = FAILED
    assert case.app.read_control_input(case.box, {}, NOW + timedelta(seconds=5), 'wallbox_read') is valid
    case.app.backup_paused = True
    assert case.app.read_control_input(case.box, {}, NOW + timedelta(seconds=6), 'wallbox_read') is FAILED
    case.battery.read.side_effect = TimeoutError('timed out')
    assert case.app.read_control_input(case.battery, {}, NOW, 'battery_read') == BatteryReading(None, None, None)


class Unreliable(WallboxDriver):
    info = PluginInfo('unreliable_test', 'Unreliable test wallbox', 'wallbox')
    configuration = ()
    features = WallboxFeatures()
    ids = {}

    def __init__(self):
        self.error = None
        self.watts = 0
        self.status = 'connected'

    def _read(self, states, now):
        if self.error is not None:
            raise self.error
        return WallboxReading(self.watts, self.status, False, 3, 6, 1, 16, now)

    def _pause(self, state): pass
    def _phase(self, phases, state): return False
    def _charge(self, amps, state): pass


def codes(driver):
    return [item['code'] for item in getattr(driver, 'telemetry_status', [])]


def test_a_brief_timeout_is_neither_a_notice_nor_a_log_entry(caplog):
    caplog.set_level(logging.INFO)
    driver = Unreliable()
    driver.read({}, NOW)
    driver.error = TimeoutError('private-host')
    for seconds in (0, DEVICE_READ_GRACE_S - 1):
        with pytest.raises(TimeoutError):
            driver.read({}, NOW + timedelta(seconds=seconds))
        assert codes(driver) == [] and 'plugin_read_failed' not in caplog.text
    with pytest.raises(TimeoutError):
        driver.read({}, NOW + timedelta(seconds=DEVICE_READ_GRACE_S))
    assert codes(driver) == ['plugin_read_failed'] and 'plugin_read_failed' in caplog.text
    assert 'private-host' not in caplog.text
    driver.error = None
    driver.read({}, NOW + timedelta(seconds=DEVICE_READ_GRACE_S + 5))
    assert codes(driver) == [] and 'resolved' in caplog.text


def test_any_other_read_failure_is_shown_at_once():
    driver = Unreliable()
    driver.error = ValueError('invalid answer')
    with pytest.raises(ValueError):
        driver.read({}, NOW)
    assert codes(driver) == ['plugin_read_failed']


def test_control_is_not_taken_over_on_a_held_reading(case):
    plan_charging(case)
    case.app.restore_pending = True
    for mock in (case.box.pause, case.box.charge, case.battery.apply, case.battery.release):
        mock.reset_mock()
    fail(case, 145)
    for mock in (case.box.pause, case.box.charge, case.battery.apply, case.battery.release):
        mock.assert_not_called()
    assert case.app.restore_pending


def test_a_fleet_keeps_its_storage_command_through_a_brief_storage_outage():
    import json
    from unittest.mock import Mock
    from helpers.common import DEFAULTS
    from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
    from helpers.common import instruction, temporary_project_directory
    from helpers.controller import LocalHA, definitions
    with temporary_project_directory() as directory:
        opts = {**DEFAULTS, 'vehicles': json.dumps(definitions()), 'heat_entity': '', 'phase_wait_s': 10}
        app = create_controller(LocalHA(opts), opts, directory)
        app.config.eos = Mock()
        app.config.eos.plan.return_value = {'generated_at': NOW.isoformat(), 'instructions': [
            instruction(NOW, 'NON_EXPORT')] + [{**instruction(NOW, 'NON_EXPORT'), 'resource_id': row['resource']}
                                               for row in definitions()]}
        app.config.eos.solution.return_value = {}
        app.battery_driver.apply = Mock()
        app.battery_driver.release = Mock()
        app.set_armed(True)
        app.tick(NOW, 0)
        assert app.battery_driver.apply.called or app.battery_driver.release.called
        app.battery_driver.apply.reset_mock()
        app.battery_driver.release.reset_mock()
        app.battery_driver.read = Mock(side_effect=TimeoutError('timed out'))
        app.tick(NOW + timedelta(seconds=5), 5)
        assert app.armed and 'battery_read' in app.read_hold
        app.battery_driver.apply.assert_not_called()
        app.battery_driver.release.assert_not_called()


def test_a_wallbox_briefly_answering_without_power_keeps_charging(case):
    charging = plan_charging(case)
    case.box.pause.reset_mock()
    no_power = replace(charging, watts=None, sample=None)
    for seconds in (145, 140 + WALLBOX_READ_HOLD_S):
        now = NOW + timedelta(seconds=seconds)
        case.ha.states.return_value = case.states(when=now)
        case.box.read.return_value = no_power
        case.app.tick(now, seconds)
    case.box.pause.assert_not_called()
    case.box.charge.assert_not_called()
    assert 'wallbox_read' in case.app.read_hold and case.app.live['car'] == charging.watts
    # Lasting without power, control stops as before.
    now = NOW + timedelta(seconds=141 + WALLBOX_READ_HOLD_S)
    case.ha.states.return_value = case.states(when=now)
    case.app.tick(now, 141 + WALLBOX_READ_HOLD_S)
    case.box.pause.assert_called()


@pytest.mark.parametrize('status', ['disconnected', 'error', 'connected'])
def test_a_reading_without_power_is_held_only_while_charging(case, status):
    case.box.read.return_value = reading()
    case.app.read_control_input(case.box, {}, NOW, 'wallbox_read')
    unplugged = WallboxReading(None, status, False, None, None, None, None, None)
    case.box.read.return_value = unplugged
    later = NOW + timedelta(seconds=5)
    assert case.app.read_control_input(case.box, {}, later, 'wallbox_read') is unplugged


def test_missing_power_of_a_charging_wallbox_is_a_notice_only_once_it_lasts():
    driver = Unreliable()
    driver.status = 'charging'
    driver.read({}, NOW)
    driver.watts = None
    for seconds in (1, DEVICE_READ_GRACE_S):
        driver.read({}, NOW + timedelta(seconds=seconds))
        assert codes(driver) == []
    driver.read({}, NOW + timedelta(seconds=DEVICE_READ_GRACE_S + 1))
    assert codes(driver) == ['plugin_measurements_incomplete']
    driver.watts = 0
    driver.read({}, NOW + timedelta(seconds=DEVICE_READ_GRACE_S + 5))
    assert codes(driver) == []


def test_missing_power_of_an_idle_wallbox_is_shown_at_once():
    driver = Unreliable()
    driver.watts = None
    driver.read({}, NOW)
    assert codes(driver) == ['plugin_measurements_incomplete']


@pytest.mark.parametrize('status', ['connected', 'charging'])
def test_a_plugged_wallbox_answering_without_power_keeps_its_command_also_on_a_status_change(case, status):
    # A charger whose vehicle reports "complete" or starts again may drop its power value.
    charging = plan_charging(case)
    case.box.pause.reset_mock()
    for seconds in (145, 150, 140 + WALLBOX_READ_HOLD_S):
        tick(case, seconds, replace(charging, watts=None, status=status))
    case.box.pause.assert_not_called()
    case.box.charge.assert_not_called()
    assert 'wallbox_read' in case.app.read_hold and case.app.live['car'] == charging.watts
    # Other changes are never hidden: a changed permission is no brief gap.
    tick(case, 141 + WALLBOX_READ_HOLD_S - 30, replace(charging, watts=None, status=status, enabled=False))
    assert 'wallbox_read' not in case.app.read_hold


def test_a_failed_read_before_a_charge_command_keeps_the_last_command(case):
    from custom_components.eos_energiezentrale.energy.sdk.failures import DeviceReadError
    charging = plan_charging(case)
    case.box.pause.reset_mock()
    case.box.charge.side_effect = DeviceReadError('charger state unreadable')
    # A new target makes control send a command; the charger cannot be read for it.
    case.eos.plan.return_value = case.plan(NOW + timedelta(seconds=170), factor=1.)
    tick(case, 170, charging)
    case.box.charge.assert_called()
    case.box.pause.assert_not_called()
    assert 'wallbox_read' in case.app.read_hold and 'wallbox' not in case.app.errors
    # Without a valid reading for longer than the hold, control pauses as before.
    fail(case, 171 + WALLBOX_READ_HOLD_S)
    case.box.pause.assert_called()


def test_the_grid_limit_still_stops_a_held_wallbox(case, caplog):
    charging = plan_charging(case)
    case.box.pause.reset_mock()
    limit = case.config.options['grid_limit_w']
    now = NOW + timedelta(seconds=150)
    case.ha.states.return_value = case.states(grid=limit + 500, when=now)
    case.box.read.return_value = replace(charging, watts=None)
    with caplog.at_level(logging.WARNING):
        case.app.tick(now, 150)
    assert 'wallbox_read' in case.app.read_hold
    case.box.pause.assert_called_once()
    case.box.charge.assert_not_called()
    assert 'reason=grid_limit_during_wallbox_hold' in caplog.text
    # Within the limit, a held wallbox is left alone.
    case.box.pause.reset_mock()
    fail(case, 155)
    case.box.pause.assert_not_called()


def test_a_bridged_wallbox_reading_is_only_a_debug_entry_with_its_start_and_end(case, caplog):
    charging = plan_charging(case)
    caplog.set_level(logging.DEBUG, 'custom_components.eos_energiezentrale')
    for seconds in (145, 150, 155):
        fail(case, seconds)
    case.box.read.side_effect = None
    tick(case, 160, charging)
    held = [record.getMessage() for record in caplog.records if 'Device reading' in record.getMessage()]
    assert [message.split(';')[0] for message in held] == [
        'Device reading held: area=wallbox_read', 'Device reading hold ended: area=wallbox_read reason=valid_reading']
    assert all(record.levelno == logging.DEBUG for record in caplog.records if 'Device reading' in record.getMessage())
