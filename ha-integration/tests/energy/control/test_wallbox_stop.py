"""Wallbox stops right after a start and while a wallbox reading is bridged."""
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock, patch

import pytest

from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
from custom_components.eos_energiezentrale.energy.control.held_wallbox import stop_reason, support_floor_reached
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from custom_components.eos_energiezentrale.energy.sdk import BatteryReading, PendingStart
from custom_components.eos_energiezentrale.energy.sdk.device_io import START_EXPIRY_S, DeviceConfirmationError
from helpers.common import DEFAULTS, NOW, instruction
from helpers.controller import LocalHA, case, definitions, reading, tick  # noqa: F401 (fixture)

SOCKET = {'switch': 'switch.first_enabled', 'power': 'sensor.first_power', 'current': 16, 'phases': '1'}
CLOCK = 'custom_components.eos_energiezentrale.energy.sdk.device_io'
START = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


class Clock:
    """Wall clock of PendingStart, advanced by the test."""

    def __init__(self, at=START):
        self.at = at

    def now(self, tz=None):
        return self.at

    def later(self, seconds):
        self.at += timedelta(seconds=seconds)
        return self.at


@pytest.fixture
def clock():
    clock = Clock()
    with patch(CLOCK + '.datetime', clock):
        yield clock


def off(at):
    return {'state': 'off', 'last_reported': at.isoformat()}


def fleet(tmp_path, rows=None):
    values = {**DEFAULTS, 'vehicles': json.dumps(rows or definitions()), 'heat_entity': '', 'phase_wait_s': 10}
    ha = LocalHA(values)
    app = create_controller(ha, values, tmp_path)
    app.config.eos = Mock()
    app.config.eos.plan.return_value = {'generated_at': NOW.isoformat(), 'instructions': [instruction(NOW, 'NON_EXPORT')] + [
        {**instruction(NOW, 'NON_EXPORT'), 'resource_id': row['resource']} for row in definitions()]}
    app.config.eos.solution.return_value = {}
    app.battery_driver.apply = Mock()
    app.battery_driver.release = Mock()
    return app, ha


def switches(ha):
    return [ha.rows[f'switch.{name}_enabled']['state'] for name in ('first', 'second')]


class TestFleetShutdown:
    def test_switching_off_right_after_the_start_stops_every_wallbox(self, tmp_path):
        app, ha = fleet(tmp_path)
        for key, _, _ in app.controllers:
            app.change_vehicle_settings(key, {'fast': True, 'phase_auto': False})
        app.set_armed(True)
        app.tick(NOW, 0)
        assert switches(ha) == ['on', 'on']
        app.set_armed(False)
        assert switches(ha) == ['off', 'off'] and not app.owned

    def test_a_start_not_reported_yet_is_stopped_too(self, tmp_path, clock):
        app, ha = fleet(tmp_path)
        app.change_vehicle_settings('first', {'fast': True, 'phase_auto': False})
        app.set_armed(True)
        app.tick(NOW, 0)
        # Home Assistant still shows the state from before the command.
        ha.rows['switch.first_enabled']['state'] = 'off'
        ha.writes.clear()
        with patch(CLOCK + '.sleep'), patch(CLOCK + '.monotonic', side_effect=range(0, 100, 3)):
            with pytest.raises(DeviceConfirmationError):
                app.set_armed(False)
        assert ('switch.first_enabled', False) in ha.writes
        # The old "off" confirms nothing: the wallbox stays owned and its stop is repeated.
        assert app.owned and 'release' in app.errors
        ha.rows['switch.first_enabled']['last_reported'] = clock.later(10).isoformat()
        clock.later(1)
        app.tick(NOW + timedelta(seconds=5), 5)
        assert not app.owned and 'release' not in app.errors

    @pytest.mark.parametrize('wallbox', ('entity', 'switched_socket'))
    def test_a_lost_start_expires_and_the_read_off_confirms_the_stop(self, tmp_path, clock, wallbox):
        rows = definitions()
        if wallbox == 'switched_socket':
            rows[0].update(wallbox_type='switched_socket', wallbox_parameters=SOCKET)
        app, ha = fleet(tmp_path, rows)
        app.change_vehicle_settings('first', {'fast': True, 'phase_auto': False})
        app.set_armed(True)
        app.tick(NOW, 0)
        # The start command was lost: HA keeps the unchanged "off" and never reports it again.
        ha.rows['switch.first_enabled']['state'] = 'off'
        clock.later(START_EXPIRY_S - 1)
        with patch(CLOCK + '.sleep'), patch(CLOCK + '.monotonic', side_effect=range(0, 100, 3)):
            with pytest.raises(DeviceConfirmationError):
                app.set_armed(False)
        assert app.owned and 'release' in app.errors
        clock.later(1)
        with patch(CLOCK + '.sleep') as sleep:
            app.tick(NOW + timedelta(seconds=START_EXPIRY_S), START_EXPIRY_S)
        assert not app.owned and 'release' not in app.errors
        sleep.assert_not_called()

    def test_a_switched_socket_is_reserved_with_its_fixed_power(self, tmp_path):
        rows = definitions()
        rows[0].update(wallbox_type='switched_socket', wallbox_parameters=SOCKET)
        app, ha = fleet(tmp_path, rows)
        app.change_vehicle_settings('first', {'fast': True, 'phase_auto': False})
        app.set_armed(True)
        app.tick(NOW, 0)
        assert switches(ha)[0] == 'on' and app.targets['first'] == 16 * 230 and app.armed
        app.set_armed(False)
        assert switches(ha)[0] == 'off' and app.targets['first'] == 0

    def test_a_released_second_socket_is_not_reserved_again(self, tmp_path):
        rows = definitions()
        rows[1].update(wallbox_type='switched_socket', wallbox_parameters={
            **SOCKET, 'switch': 'switch.second_enabled', 'power': 'sensor.second_power'})
        app, ha = fleet(tmp_path, rows)
        app.change_vehicle_settings('second', {'fast': True, 'phase_auto': False})
        app.set_armed(True)
        app.tick(NOW, 0)
        assert switches(ha)[1] == 'on' and app.targets['second'] == 16 * 230
        app.set_armed(False)
        app.tick(NOW + timedelta(seconds=5), 5)
        assert switches(ha)[1] == 'off' and app.targets['second'] == 0

    def test_a_fixed_current_plugin_may_keep_its_current_to_itself(self, tmp_path):
        from custom_components.eos_energiezentrale.energy.control import fleet as fleet_module
        from custom_components.eos_energiezentrale.energy.plugins.switched_socket import SwitchedSocket

        class Private(SwitchedSocket):
            def __init__(self, ha, params):
                super().__init__(ha, params)
                del self.amps, self.phase_count

        drivers = {**fleet_module.WALLBOX_DRIVERS, 'private_socket': Private}
        with patch.object(fleet_module, 'WALLBOX_DRIVERS', drivers):
            adapter = fleet_module.MeteredAdapter(Mock(), {'wallbox_type': 'private_socket',
                                                           'wallbox_parameters': json.dumps(SOCKET)}, 'first', {})
        assert adapter.fixed_w is None


class TestPendingStart:
    """The SDK helper for plugins that switch a wallbox on through a HA switch."""

    def started(self):
        pending = PendingStart()
        pending.begin()
        return pending

    def stop(self, pending, ha):
        with patch(CLOCK + '.sleep'), patch(CLOCK + '.monotonic', side_effect=range(0, 100, 3)):
            pending.stop(ha, 'switch.box')

    def test_without_an_own_start_nothing_is_pending(self, clock):
        assert not PendingStart().active()

    def test_an_old_off_does_not_end_the_start(self, clock):
        pending = self.started()
        pending.observe(off(clock.later(1)))
        assert pending.active()

    def test_on_or_a_later_off_ends_it(self, clock):
        for row in ({'state': 'on'}, off(START + timedelta(seconds=20))):
            clock.at = START
            pending = self.started()
            clock.at = START + timedelta(seconds=21)
            pending.observe(row)
            assert not pending.active()

    def test_an_off_from_the_future_is_no_evidence(self, clock):
        pending = self.started()
        pending.observe(off(START + timedelta(seconds=60)))
        assert pending.active()
        ha = Mock()
        ha.state.return_value = off(START + timedelta(seconds=60))
        with pytest.raises(DeviceConfirmationError):
            self.stop(pending, ha)
        assert pending.active()

    def test_a_stop_needs_an_off_reported_after_it(self, clock):
        pending = self.started()
        ha = Mock()
        ha.state.return_value = off(START)
        clock.later(1)
        with pytest.raises(DeviceConfirmationError):
            self.stop(pending, ha)
        ha.set.assert_called_with('switch.box', False)
        assert pending.active()
        ha.state.return_value = off(clock.later(1))
        clock.later(1)
        self.stop(pending, ha)
        assert not pending.active()

    def test_a_repeated_stop_accepts_the_late_answer_to_the_first(self, clock):
        pending = self.started()
        ha = Mock()
        ha.state.return_value = off(START)
        clock.later(1)
        with pytest.raises(DeviceConfirmationError):
            self.stop(pending, ha)
        # The first stop is confirmed after its timeout, still within 10 s of the start.
        ha.state.return_value = off(START + timedelta(seconds=7))
        clock.at = START + timedelta(seconds=12)
        self.stop(pending, ha)
        assert not pending.active()


    def test_an_unconfirmed_start_still_waits_for_the_stop_before_it_expires(self, clock):
        pending = self.started()
        ha = Mock()
        ha.state.return_value = off(START - timedelta(minutes=5))
        clock.later(START_EXPIRY_S - 1)
        with pytest.raises(DeviceConfirmationError):
            self.stop(pending, ha)
        assert pending.active()

    def test_a_lost_start_expires_and_the_read_off_confirms_the_stop(self, clock):
        pending = self.started()
        ha = Mock()
        # The integration writes no new state for the unchanged "off".
        ha.state.return_value = off(START - timedelta(minutes=5))
        clock.later(START_EXPIRY_S)
        assert not pending.active() and pending.stop_sent is None
        self.stop(pending, ha)
        ha.set.assert_called_with('switch.box', False)
        assert not pending.active()

    def test_an_expired_stop_request_is_forgotten_too(self, clock):
        pending = self.started()
        ha = Mock()
        ha.state.return_value = off(START - timedelta(minutes=5))
        clock.later(1)
        with pytest.raises(DeviceConfirmationError):
            self.stop(pending, ha)
        assert pending.stop_sent is not None
        clock.later(START_EXPIRY_S)
        pending.observe(ha.state.return_value)
        assert pending.since is None and pending.stop_sent is None


class TestStopReason:
    def reason(self, **values):
        return stop_reason(**{'grid': 0, 'grid_limit_w': 10000, 'pending': None, 'vehicle_soc': 50,
                              'wanted': True, **values})

    def test_charging_goes_on_without_a_reason(self):
        assert self.reason() is None
        # Without a grid reading the limit cannot be exceeded knowingly.
        assert self.reason(grid=None) is None

    def test_the_grid_limit_comes_first(self):
        assert self.reason(grid=10001, pending='battery_support_floor', wanted=False) == 'grid_limit_during_wallbox_hold'
        assert self.reason(grid=10000) is None

    def test_an_unconfirmed_stop_stays_due_without_its_trigger(self):
        assert self.reason(pending='battery_support_floor', wanted=False) == 'battery_support_floor'
        assert self.reason(pending='grid_limit_during_wallbox_hold') == 'grid_limit_during_wallbox_hold'

    def test_a_reached_target_needs_a_known_vehicle_soc(self):
        assert self.reason(wanted=False) == 'no_charge_demand'
        assert self.reason(wanted=False, vehicle_soc=None) is None

    def test_the_support_floor(self):
        assert support_floor_reached(30, 30) and support_floor_reached(None, 30)
        assert not support_floor_reached(31, 30)


class TestHeldWallboxReading:
    """The wallbox stops answering right after a start; the last reading still says "off"."""

    def start(self, case, **states):
        case.config.daily = daily_settings({'fast': True, 'target_soc': 70}, 20)
        case.app.set_armed(True)
        tick(case, 0, reading())
        case.box.charge.assert_called()
        case.box.pause.reset_mock()
        now = NOW + timedelta(seconds=5)
        case.ha.states.return_value = case.states(when=now, **states)
        case.box.read.side_effect = TimeoutError()
        case.app.tick(now, 5)

    def test_an_overload_stops_it(self, case):
        self.start(case, grid=19000)
        assert case.box.pause.call_args.args[0].enabled
        assert case.app.car_pause_reason == 'grid_limit_during_wallbox_hold'

    def test_a_reached_target_stops_it(self, case):
        self.start(case, soc=.71)
        case.box.pause.assert_called()
        assert case.app.car_pause_reason == 'no_charge_demand'

    def test_otherwise_it_keeps_charging(self, case):
        self.start(case)
        case.box.pause.assert_not_called()

    def test_storage_support_ends_at_its_lowest_charge_level(self, case):
        self.start(case)
        case.app.pv_support.active = case.app.pv_support.session = True
        case.battery.read.return_value = BatteryReading(10, 0, 0)
        case.box.pause.side_effect = TimeoutError()
        case.app.tick(NOW + timedelta(seconds=10), 10)
        assert not case.app.pv_support.active and case.app.car_pause_reason == 'battery_support_floor'
        # A stop that failed is repeated although the support has ended.
        case.box.pause.side_effect = None
        case.app.tick(NOW + timedelta(seconds=15), 15)
        assert case.box.pause.call_count == 2 and 'wallbox_stop' not in case.app.errors

    def test_a_failed_overload_stop_is_repeated_after_the_overload(self, case):
        case.box.pause.side_effect = TimeoutError()
        self.start(case, grid=19000)
        assert case.app.errors.get('wallbox_stop') == 'StopUnconfirmed'
        case.box.pause.side_effect = None
        case.ha.states.return_value = case.states(when=NOW + timedelta(seconds=10))
        case.app.tick(NOW + timedelta(seconds=10), 10)
        assert case.box.pause.call_count == 2 and 'wallbox_stop' not in case.app.errors

    def test_a_stop_ends_the_storage_support(self, case):
        self.start(case)
        case.app.pv_support.active = case.app.pv_support.session = True
        case.app.pv_session = True
        # Well above the support floor: only the stop itself ends the support.
        case.battery.read.return_value = BatteryReading(90, 0, 0)
        case.ha.states.return_value = case.states(when=NOW + timedelta(seconds=10), grid=19000)
        case.app.tick(NOW + timedelta(seconds=10), 10)
        case.box.pause.assert_called()
        assert not case.app.pv_support.active and not case.app.pv_session
