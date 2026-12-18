"""A storage command that briefly lacks its confirmation is retried instead of ending control."""
from datetime import timedelta
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.energy.sdk import diagnostics as plugin_diagnostics
from custom_components.eos_energiezentrale.energy.plugins._transport.modbus_tcp import ModbusError
from custom_components.eos_energiezentrale.energy.control.controller import COMMAND_RETRY_S
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.sdk.failures import brief_device_failure
from custom_components.eos_energiezentrale.energy.sdk.issues import failure_details
from custom_components.eos_energiezentrale.energy.views.status import view_state
from helpers.common import NOW
from helpers.huawei_modbus import huawei
from helpers.controller import case, plan_charging, reading, tick  # noqa: F401 (fixture)


@pytest.mark.parametrize('failure', [TimeoutError('timed out'), ConnectionResetError(),
                                     ModbusError('late', reason='readback_mismatch'),
                                     # An overloaded SDongle: a wrong write echo or a busy answer.
                                     ModbusError('ack', reason='not_acknowledged'),
                                     ModbusError('busy', exception_code=6, reason='rejected')])
def test_a_brief_storage_command_failure_is_retried_within_the_limit(case, failure):
    plan_charging(case)
    case.battery.apply.side_effect = failure
    case.battery.release.side_effect = failure
    with pytest.raises(type(failure)) as raised:
        tick(case, 145, reading())
    assert case.app.failed_command is raised.value
    assert case.app.retry_command(raised.value, 1000)
    assert case.app.retry_command(raised.value, 1000 + COMMAND_RETRY_S - 1)
    assert not case.app.retry_command(raised.value, 1000 + COMMAND_RETRY_S)


def test_only_a_brief_failure_of_the_storage_command_is_retried(case):
    plan_charging(case)
    refused = ModbusError('refused', exception_code=3, reason='rejected')
    case.battery.apply.side_effect = refused
    case.battery.release.side_effect = refused
    with pytest.raises(ModbusError) as raised:
        tick(case, 145, reading())
    assert not case.app.retry_command(raised.value, 1000)
    # A read or any other failure in the same cycle is not the storage command's.
    assert not case.app.retry_command(TimeoutError('read'), 1000)
    case.app.armed = False
    assert not case.app.retry_command(case.app.failed_command, 1000)


def test_a_confirmed_command_ends_the_retry(case):
    plan_charging(case)
    case.app.command_retry_since = 1000
    case.battery.apply.side_effect = case.battery.release.side_effect = None
    tick(case, 145, reading())
    assert case.app.command_retry_since is None and case.app.failed_command is None


def test_brief_device_failures():
    assert brief_device_failure(TimeoutError())
    assert brief_device_failure(ModbusError('late', reason='readback_mismatch'))
    assert brief_device_failure(ModbusError('ack', reason='not_acknowledged'))
    for code in (5, 6):
        assert brief_device_failure(ModbusError('busy', exception_code=code, reason='rejected'))
    for error in (ModbusError('no', exception_code=3, reason='rejected'),
                  ModbusError('no', reason='rejected'), ModbusError('bad', reason='invalid_response'),
                  ModbusError('mode', reason='storage_mode'),
                  ValueError('invalid')):
        assert not brief_device_failure(error)


@pytest.mark.parametrize('error,reason,message', [
    (ModbusError('ack', reason='not_acknowledged'), 'not_acknowledged', 'notice.runtime_not_acknowledged'),
    (ModbusError('busy', exception_code=6, reason='rejected'), 'rejected', 'notice.runtime_device_busy'),
    (ModbusError('no', exception_code=3, reason='rejected'), 'rejected', 'notice.runtime_rejected'),
    (ModbusError('late', reason='readback_mismatch'), 'readback_mismatch', 'notice.runtime_readback_mismatch'),
    (ModbusError('bad', reason='invalid_response'), 'invalid_response', 'notice.runtime_invalid_response'),
    (ModbusError('mode', reason='storage_mode'), 'storage_mode', 'notice.runtime_storage_mode'),
    (ModbusError('foreign', reason='forcible_foreign'), 'forcible_foreign', 'notice.runtime_forcible_foreign'),
    (ModbusError('stale', reason='telemetry_missing'), 'telemetry_missing', 'notice.runtime_telemetry_missing'),
    (ModbusError('model', reason='device_identity'), 'device_identity', 'notice.runtime_device_identity'),
    (ModbusError('caps', reason='power_limits_invalid'), 'power_limits_invalid',
     'notice.runtime_power_limits_invalid'),
    (ValueError('other'), None, 'notice.runtime'),
])
def test_a_failed_command_names_its_cause_in_diagnostics_and_notice(error, reason, message):
    details = failure_details(error)
    assert details.get('reason') == reason
    assert details.get('exception_code') == getattr(error, 'exception_code', None)
    view = view_state({'errors': {'runtime': type(error).__name__}, 'error_details': {'runtime': details}}, NOW)
    assert next(row for row in view['notices'] if row['code'] == 'runtime')['message'] == message


def test_a_failed_huawei_write_is_kept_in_the_diagnostics_without_values():
    with huawei() as (driver, _server, _params):
        driver.read({}, NOW)
        with patch.object(driver.client, 'write', side_effect=ModbusError('ack', reason='not_acknowledged')):
            with pytest.raises(ModbusError):
                driver.apply(BatteryCommand('grid_charge', 2500), {})
        failure = driver.read_diagnostics['failure']
        assert (failure['type'], failure['reason']) == ('ModbusError', 'not_acknowledged')
        assert set(failure) <= {'stage', 'unit', 'address', 'count', 'type', 'reason', 'exception_code'}


def test_a_brief_command_failure_is_a_notice_only_once_it_lasts():
    with huawei() as (driver, server, _):
        driver.client.confirm_timeout, driver.client.confirm_interval = .05, .01
        server.ignore_writes = True
        command = BatteryCommand('limits', 1000, 1000)
        with pytest.raises(ModbusError):
            driver.apply(command, {})
        assert not getattr(driver, 'telemetry_status', [])
        later = plugin_diagnostics.datetime.now(plugin_diagnostics.timezone.utc) + timedelta(seconds=31)
        with patch.object(plugin_diagnostics, 'datetime') as clock, pytest.raises(ModbusError):
            clock.now.return_value = later
            driver.apply(command, {})
        assert [item['code'] for item in driver.telemetry_status] == ['plugin_operation_failed']
        # A refusal is shown at once.
        server.ignore_writes = False
        server.reject = True
        with pytest.raises(ModbusError):
            driver.release({})
        assert any(item['scope'].endswith('/release') for item in driver.telemetry_status)


def test_a_fleet_sends_its_storage_command_through_the_retry():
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
        failure = TimeoutError('timed out')
        app.battery_driver.apply = Mock(side_effect=failure)
        app.battery_driver.release = Mock(side_effect=failure)
        app.set_armed(True)
        with pytest.raises(TimeoutError) as raised:
            app.tick(NOW, 0)
        assert app.failed_command is raised.value and app.retry_command(raised.value, 0)


def test_an_isolated_timeout_after_a_quiet_spell_starts_a_new_grace():
    with huawei() as (driver, server, _):
        driver.client.confirm_timeout, driver.client.confirm_interval = .05, .01
        server.ignore_writes = True
        command = BatteryCommand('limits', 1000, 1000)
        start = plugin_diagnostics.datetime.now(plugin_diagnostics.timezone.utc)
        with patch.object(plugin_diagnostics, 'datetime') as clock:
            # One timeout, then the command is not sent for hours (e.g. control released).
            for elapsed in (0, 2 * 3600):
                clock.now.return_value = start + timedelta(seconds=elapsed)
                with pytest.raises(ModbusError):
                    driver.apply(command, {})
                assert not getattr(driver, 'telemetry_status', [])
            # Recurring within the regulation interval, it is shown once it lasts.
            for elapsed in (2 * 3600 + 120, 2 * 3600 + 121):
                clock.now.return_value = start + timedelta(seconds=elapsed)
                with pytest.raises(ModbusError):
                    driver.apply(command, {})
        assert [item['code'] for item in driver.telemetry_status] == ['plugin_operation_failed']


def test_transient_grace_gap():
    from custom_components.eos_energiezentrale.energy.sdk.issues import (
        DEVICE_FAILURE_GAP_S, DEVICE_READ_GRACE_S, TransientGrace,
    )
    grace, timeout = TransientGrace(DEVICE_READ_GRACE_S, DEVICE_FAILURE_GAP_S), {'exception': 'TimeoutError'}
    at = lambda seconds: NOW + timedelta(seconds=seconds)  # noqa: E731
    assert not grace.visible('apply', timeout, at(0))
    assert not grace.visible('apply', timeout, at(DEVICE_FAILURE_GAP_S + 1))
    assert grace.visible('apply', timeout, at(DEVICE_FAILURE_GAP_S + 1 + DEVICE_READ_GRACE_S))
    # A visible failure stays visible while it recurs, and a new one after a quiet spell is hidden again.
    assert grace.visible('apply', timeout, at(2 * DEVICE_FAILURE_GAP_S))
    assert not grace.visible('apply', timeout, at(4 * DEVICE_FAILURE_GAP_S))
    # Without a gap (EOS requests), the first failure still counts.
    eos = TransientGrace(DEVICE_READ_GRACE_S)
    assert not eos.visible('eos', timeout, at(0))
    assert eos.visible('eos', timeout, at(3600))
