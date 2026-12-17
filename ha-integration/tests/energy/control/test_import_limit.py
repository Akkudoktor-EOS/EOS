"""The grid import limit holds for storage charging and vehicles together."""
from datetime import timedelta
from random import Random
from unittest.mock import Mock, patch

import pytest

from custom_components.eos_energiezentrale.energy.control.fleet import MeterOnlyBattery
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from custom_components.eos_energiezentrale.energy.control.storage_power import StoragePower
from custom_components.eos_energiezentrale.energy.model.domain import (
    GRID_CHARGE_HOLD_S, GRID_CHARGE_STEP_W, within_import_limit,
)
from custom_components.eos_energiezentrale.energy.sdk import BatteryReading
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand, WallboxDriver
from helpers.common import NOW, instruction
from helpers.controller import case, reading  # noqa: F401 (fixture)

MONOTONIC = 'custom_components.eos_energiezentrale.energy.control.controller.monotonic'
# Without the hold time between changes only the meter readings decide on a rise.
NO_HOLD = patch('custom_components.eos_energiezentrale.energy.model.domain.GRID_CHARGE_HOLD_S', 0)


@pytest.mark.parametrize('grid, charge, reserved, expected', [
    (12000, 0, 0, BatteryCommand('grid_charge', 4760)),
    (16000, 0, 0, BatteryCommand('grid_charge', 1200)),
    # What the storage already draws is its own and stays available to it.
    (17000, 3000, 0, BatteryCommand('grid_charge', 3200)),
    (12000, 0, 3680, BatteryCommand('grid_charge', 1500)),
    # Too little for a start that is worth its commands.
    (17000, 0, 0, BatteryCommand('limits')),
    (17240, 0, 0, BatteryCommand('limits')),
    (None, 0, 0, BatteryCommand('limits')),
])
def test_grid_charging_only_uses_what_other_loads_leave(grid, charge, reserved, expected):
    assert within_import_limit(BatteryCommand('grid_charge', 4760), 17250, grid, 0, charge, reserved) == expected


def test_grid_charging_does_not_follow_small_load_changes_near_the_limit():
    """House load near the limit varies by a few hundred watts from cycle to cycle."""
    plan, current, sent = BatteryCommand('grid_charge', 4760), 0, []
    for house in (15000, 15150, 14950, 15100, 15000, 14900, 15150, 15050) * 3:
        command = within_import_limit(plan, 17250, house + current, 0, current, 0, current=current)
        sent.append(command)
        current = command.charge_w if command.mode == 'grid_charge' else 0
    # One start, then only the cuts the limit requires: no rise by 100 W, no return to limits.
    assert len({(command.mode, command.charge_w) for command in sent}) <= 3
    assert all(command.mode == 'grid_charge' for command in sent)
    assert sum(left != right for left, right in zip(sent, sent[1:])) <= 2
    assert all(house + command.charge_w <= 17250 for house, command in
               zip((15000, 15150, 14950, 15100, 15000, 14900, 15150, 15050) * 3, sent))


def test_grid_charging_is_cut_at_once_when_the_limit_requires_it():
    plan = BatteryCommand('grid_charge', 4760)
    # 50 W over the limit: no hysteresis delays the cut.
    assert within_import_limit(plan, 17250, 17300, 0, 2000, current=2000) == BatteryCommand('grid_charge', 1900)
    assert within_import_limit(plan, 17250, 17400, 0, 100, current=100) == BatteryCommand('limits')


@pytest.mark.parametrize('free, current, expected', [
    # Below a full step and close to the limit: unchanged.
    (2350, 2000, 2000),
    # A full step, or enough import left above the new power: it follows.
    (2550, 2000, 2500),
    (9000, 4500, 4760),
    # The planned power itself is followed once there is room above it.
    (5300, 4500, 4760),
    (4900, 4500, 4500),
])
def test_grid_charging_rises_only_by_a_step_worth_a_command(free, current, expected):
    command = within_import_limit(BatteryCommand('grid_charge', 4760), 17250, 17250 - free + current, 0,
                                  current, current=current)
    assert command.charge_w == expected
    assert GRID_CHARGE_STEP_W == 500


@pytest.mark.parametrize('changed_s, expected', [
    (0, 2000), (GRID_CHARGE_HOLD_S - 1, 2000), (GRID_CHARGE_HOLD_S, 4760), (None, 4760),
])
def test_grid_charging_rises_only_a_hold_time_after_the_last_change(changed_s, expected):
    command = within_import_limit(BatteryCommand('grid_charge', 4760), 17250, 12000, 0, 2000,
                                  current=2000, changed_s=changed_s)
    assert command.charge_w == expected
    assert GRID_CHARGE_HOLD_S == 300


def test_the_hold_time_delays_a_start_but_never_a_cut():
    plan = BatteryCommand('grid_charge', 4760)
    assert within_import_limit(plan, 17250, 17300, 0, 2000, current=2000, changed_s=0) == BatteryCommand('grid_charge', 1900)
    assert within_import_limit(plan, 17250, 12000, 0, 0, current=0, changed_s=60) == BatteryCommand('limits')


def simulated_changes_per_hour(seed, amplitude, hours=4, interval_s=20):
    """Planned 5 kW, 4.8 kW left below the limit, house load varies uniformly by ``amplitude``."""
    random, plan, limit = Random(seed), BatteryCommand('grid_charge', 5000), 10000
    current, changed_at, changes = 0, None, 0
    for cycle in range(hours * 3600 // interval_s):
        now, house = cycle * interval_s, 5200 + random.uniform(-amplitude, amplitude)
        command = within_import_limit(plan, limit, house + current, 0, current, current=current,
                                      changed_s=None if changed_at is None else now - changed_at)
        power = command.charge_w if command.mode == 'grid_charge' else 0
        assert house + power <= limit
        if power != current:
            current, changed_at, changes = power, now, changes + 1
    return changes / hours


@pytest.mark.parametrize('amplitude', [300, 800])
def test_fluctuating_house_load_changes_grid_charging_only_a_few_times_per_hour(amplitude):
    # Without the hold time about 45 (±300 W) and 110 (±800 W) changes per hour.
    assert max(simulated_changes_per_hour(seed, amplitude) for seed in range(5)) <= 30


def test_other_commands_do_not_depend_on_the_import_limit():
    command = BatteryCommand('limits', 4760, 4760)
    assert within_import_limit(command, 17250, 20000, 0, 0) == command


def storage_cycle(case, seconds, grid, charge=0, sample=None):
    now = NOW + timedelta(seconds=seconds)
    case.ha.states.return_value = case.states(grid=grid, when=now)
    case.box.read.return_value = reading(sample=now)
    case.battery.read.return_value = BatteryReading(50, charge, 0, charge_sample=sample)
    case.eos.plan.return_value = {'generated_at': now.isoformat(), 'instructions': [
        instruction(NOW - timedelta(minutes=5), 'FORCED_CHARGE', 1.),
        {**instruction(NOW - timedelta(minutes=5), 'IDLE'), 'resource_id': 'ev1'}]}
    case.app.tick(now, seconds)
    return case.battery.apply.call_args.args[0]


def test_the_controller_keeps_storage_charging_within_the_import_limit(case):
    case.app.set_armed(True)
    assert storage_cycle(case, 0, 16000) == BatteryCommand('grid_charge', 1200)
    # A load switched on meanwhile takes its power from the same limit.
    assert storage_cycle(case, 20, 18500, charge=1200) == BatteryCommand('limits')


@NO_HOLD
def test_storage_charging_only_rises_after_the_meter_shows_the_last_rise(case):
    case.app.set_armed(True)
    assert storage_cycle(case, 0, 16000).charge_w == 1200
    # The storage already reports its power, the grid reading cannot contain it yet.
    assert storage_cycle(case, 5, 16000, charge=1200).charge_w == 1200
    assert storage_cycle(case, 10, 15000, charge=1200).charge_w == 3400


def test_the_controller_keeps_grid_charging_steady_near_the_limit(case):
    """Each changed power is a storage command; near the limit the house load varies."""
    case.app.set_armed(True)
    charge, commands = 0, []
    for index, house in enumerate((15000, 15150, 14950, 15100, 15000, 14900, 15150, 15050)):
        command = storage_cycle(case, 20 * index, house + charge, charge=charge,
                                sample=NOW + timedelta(seconds=20 * index))
        commands.append(command)
        charge = command.charge_w if command.mode == 'grid_charge' else 0
    assert all(command.mode == 'grid_charge' for command in commands)
    assert len({command.charge_w for command in commands}) <= 2


def test_after_a_cut_grid_charging_rises_only_after_the_hold_time(case):
    case.app.set_armed(True)
    charge, commands = 0, {}
    for seconds, house in ((0, 15000), (20, 15800), (40, 14000), (60, 16200), (340, 14000), (380, 14000)):
        command = storage_cycle(case, seconds, house + charge, charge=charge, sample=NOW + timedelta(seconds=seconds))
        commands[seconds] = command.charge_w
        charge = command.charge_w
    assert commands == {
        0: 2200,
        20: 1400,  # A load peak cuts at once.
        40: 1400,  # Lower load: kept during the hold time.
        60: 1000,  # A further cut acts at once and starts the hold time again.
        340: 1000,
        380: 3200,  # Once the hold time has passed it rises.
    }


def test_a_vehicle_leaves_room_for_storage_charging_under_way(case):
    case.config.options['grid_limit_w'] = 6000
    case.app.set_armed(True)
    assert storage_cycle(case, 0, 1000).charge_w == 4760
    case.config.daily = daily_settings({'fast': True, 'target_soc': 70}, 20)
    # The storage reports its power before the grid meter does.
    assert storage_cycle(case, 5, 1000, charge=4760).charge_w == 4760
    case.box.charge.assert_not_called()
    # Once the meter shows it, the vehicle gets what the storage leaves.
    case.config.options['grid_limit_w'] = 12000
    storage_cycle(case, 15, 5760, charge=4760)
    case.box.charge.assert_called()


def test_a_discharge_just_stopped_still_lowers_the_grid_reading():
    power, later = StoragePower(), NOW + timedelta(seconds=5)
    power.sending(BatteryCommand('grid_charge', 1000), NOW, NOW, 0, 4000)
    assert power.metered_discharge(0, later) == 4000
    assert power.metered_discharge(0, NOW + timedelta(seconds=10)) == 0


def test_a_discharge_the_storage_no_longer_provides_returns_as_import():
    power, later = StoragePower(), NOW + timedelta(seconds=5)
    power.sending(BatteryCommand('grid_charge', 1000), NOW, NOW, 0, 4000)
    assert power.withdrawn(0, later) == 4000
    assert power.withdrawn(0, NOW + timedelta(seconds=10)) == 0
    # Without a command the storage decides itself.
    power.confirmed(None)
    assert power.withdrawn(3000, later) == 0


def test_storage_charging_leaves_room_for_an_appliance_about_to_start(case):
    case.app.set_armed(True)
    case.app.appliance_reserve_w = 3000
    assert storage_cycle(case, 0, 12000) == BatteryCommand('grid_charge', 2200)
    # A further start cuts at once.
    case.app.appliance_reserve_w = 4500
    assert storage_cycle(case, 20, 14200, charge=2200) == BatteryCommand('grid_charge', 700)


def test_an_appliance_started_on_pv_surplus_takes_it_from_the_others(case):
    case.app.appliance_reserve_w = 20000
    command = case.app.limit_import(BatteryCommand('grid_charge', 4000), -2000, 0, 0, 0, NOW)
    assert command == BatteryCommand('limits')
    assert case.app.held_charge_unsafe(-2000) is False
    case.app.storage_power.charge_w = 4000
    assert case.app.held_charge_unsafe(-2000) is True


def test_a_vehicle_leaves_room_for_an_appliance_about_to_start(case):
    case.config.options['grid_limit_w'] = 6000
    case.config.daily = daily_settings({'fast': True, 'target_soc': 70}, 20)
    case.app.set_armed(True)
    case.app.appliance_reserve_w = 4500
    storage_cycle(case, 0, 1000)
    case.box.charge.assert_not_called()
    case.app.appliance_reserve_w = 0
    storage_cycle(case, 20, 1000)
    case.box.charge.assert_called()


def test_a_command_stays_reserved_until_the_meter_shows_it(case):
    case.config.options['command_settle_s'] = 5
    case.app.begin_cycle(NOW)
    case.app.source_configuration['sources']['grid'] = {'sample': NOW.isoformat()}
    case.app.battery_call(Mock(), BatteryCommand('grid_charge', 4000), {})
    assert case.app.storage_increase(4000, NOW + timedelta(seconds=30)) == 4000
    case.app.source_configuration['sources']['grid'] = {'sample': (NOW + timedelta(seconds=30)).isoformat()}
    assert case.app.storage_increase(3000, NOW + timedelta(seconds=30)) == 0


@pytest.mark.parametrize('grid, expected', [(9000, BatteryCommand('limits')), (4000, None)])
def test_an_overload_ends_grid_charging_also_during_a_held_storage_reading(case, grid, expected):
    case.config.options['grid_limit_w'] = 5000
    case.app.set_armed(True)
    assert storage_cycle(case, 0, 1000).mode == 'grid_charge'
    case.battery.apply.reset_mock()
    case.battery.read.side_effect = TimeoutError()
    case.ha.states.return_value = case.states(grid=grid, when=NOW + timedelta(seconds=15))
    case.app.tick(NOW + timedelta(seconds=15), 15)
    assert 'battery_read' in case.app.read_hold
    assert [call.args[0] for call in case.battery.apply.call_args_list] == ([expected] if expected else [])


def test_a_storage_command_counts_from_when_it_was_sent(case):
    """Wallbox confirmations may take longer than the delay of the grid meter."""
    with patch(MONOTONIC, return_value=100.):
        case.app.begin_cycle(NOW)
    with patch(MONOTONIC, return_value=120.):
        case.app.battery_call(Mock(), BatteryCommand('grid_charge', 4000), {})
    case.app.source_configuration['sources']['grid'] = {'sample': (NOW + timedelta(seconds=15)).isoformat()}
    assert case.app.storage_increase(4000, NOW + timedelta(seconds=25)) == 4000


def test_a_storage_reading_from_before_a_reduction_frees_no_import():
    power, stop = StoragePower(), NOW + timedelta(seconds=60)
    power.sending(BatteryCommand('grid_charge', 4000), NOW, NOW, 0, 0)
    power.confirmed(BatteryCommand('grid_charge', 4000), NOW)
    power.confirmed(BatteryCommand('limits'), stop)
    power.measured_at = stop
    # However new the grid reading is: the storage still shows its power from before.
    assert power.metered_charge(4000, stop + timedelta(seconds=90)) == 0
    power.measured_at = stop + timedelta(seconds=15)
    assert power.metered_charge(4000, stop + timedelta(seconds=15)) == 4000


@pytest.mark.parametrize('sample, expected', [(60, BatteryCommand('grid_charge', 4200)), (20, BatteryCommand('grid_charge', 1200))])
@NO_HOLD
def test_storage_power_is_free_again_with_a_new_reading_of_the_storage(case, sample, expected):
    case.app.set_armed(True)
    storage_cycle(case, 0, 16000)
    assert storage_cycle(case, 20, 18500, charge=1200) == BatteryCommand('limits')
    # Still reported from before the stop, the storage power frees no import.
    command = storage_cycle(case, 60, 16000, charge=3000, sample=NOW + timedelta(seconds=sample))
    assert command == expected


def test_a_repeated_storage_command_counts_from_its_confirmation(case):
    case.app.begin_cycle(NOW)
    command = BatteryCommand('grid_charge', 4000)
    with pytest.raises(TimeoutError):
        case.app.battery_call(Mock(side_effect=TimeoutError()), command, {})
    later = NOW + timedelta(seconds=20)
    case.app.begin_cycle(later)
    case.app.battery_call(Mock(), command, {})
    # A grid reading between both attempts cannot contain the charging power.
    assert case.app.storage_power.metered_charge(4000, later) == 0
    assert case.app.storage_power.metered_charge(4000, later + timedelta(seconds=10)) == 4000


def test_a_repeated_command_counts_with_the_power_before_its_last_attempt():
    power, retry = StoragePower(), NOW + timedelta(seconds=15)
    for now, charge, discharge in ((NOW, 2000, 0), (retry, 500, 4000)):
        power.sending(BatteryCommand('grid_charge', 3000, 0), now, now, charge, discharge)
    power.confirmed(BatteryCommand('grid_charge', 3000, 0), retry)
    assert power.metered_charge(3000, retry) == 500
    assert power.metered_discharge(0, retry) == 4000


def test_a_wallbox_reading_from_before_a_stop_frees_no_import(case):
    case.app.begin_cycle(NOW)
    case.app.release_car(7000)
    case.app.begin_cycle(stop := NOW + timedelta(seconds=60))
    case.app.release_car(0)
    later = stop + timedelta(seconds=15)
    assert case.app.metered_car(reading(watts=7000, sample=stop), later) == 0
    assert case.app.metered_car(reading(watts=7000, sample=later), later) == 7000


def test_wallbox_drivers_count_restarts_from_zero():
    """Plugin contract: control compares ``restarts`` around each ``hold``."""
    assert WallboxDriver.restarts == 0


def test_a_restarted_vehicle_is_reserved_like_a_new_release(case):
    case.config.daily = daily_settings({'fast': True, 'target_soc': 70}, 20)
    case.box.restarts = 0
    case.app.set_armed(True)
    storage_cycle(case, 0, 0)
    released = case.app.commanded_car_w
    assert released > 10000

    def cycle(seconds):
        now = NOW + timedelta(seconds=seconds)
        case.ha.states.return_value = case.states(grid=0, when=now)
        box = reading(enabled=True, amps=16, sample=now)
        case.box.read.return_value = box
        case.app.tick(now, seconds)
        return case.app.vehicle_increase(box, now)

    assert cycle(100) == 0
    def restart(*args):
        case.box.restarts += 1
        raise TimeoutError

    # Even unconfirmed, and also when control took over a wallbox that was already released.
    case.box.hold.side_effect, case.box.pause.side_effect = restart, TimeoutError()
    case.app.commanded_car_w = None
    assert cycle(120) == released


def test_a_start_without_an_answer_stays_reserved(case):
    case.config.daily = daily_settings({'fast': True, 'target_soc': 70}, 20)
    case.box.charge.side_effect = case.box.pause.side_effect = TimeoutError()
    case.app.set_armed(True)
    storage_cycle(case, 0, 0)
    assert case.app.errors['wallbox_stop'] == 'StopUnconfirmed'
    assert case.app.vehicle_increase(reading(), NOW + timedelta(seconds=5)) > 10000


def test_a_vehicle_command_counts_from_when_it_was_sent(case):
    """Home Assistant captures its states a little after the cycle began."""
    with patch(MONOTONIC, return_value=100.):
        case.app.begin_cycle(NOW)
    with patch(MONOTONIC, return_value=120.):
        assert case.app.command_time(NOW + timedelta(seconds=1)) == NOW + timedelta(seconds=20)


def test_a_vehicle_of_a_fleet_does_not_confirm_the_shared_storage(case):
    case.app.begin_cycle(NOW)
    case.app.battery_call(Mock(), BatteryCommand('grid_charge', 4000), {})
    case.app.battery_call(MeterOnlyBattery(Mock()).apply, BatteryCommand('grid_charge', 1000), {})
    assert case.app.storage_increase(0, NOW) == 4000


def test_a_rise_after_a_reduction_counts_as_not_measured_yet(case):
    for seconds, watts in ((0, 4000), (75, 1000), (90, 3000)):
        case.app.begin_cycle(NOW + timedelta(seconds=seconds))
        case.app.source_configuration['sources']['grid'] = {'sample': case.app.cycle_at.isoformat()}
        case.app.live = {'battery_charge': 1000}
        case.app.battery_call(Mock(), BatteryCommand('grid_charge', watts), {})
    assert case.app.storage_increase(1000, NOW + timedelta(seconds=90)) == 2000


def test_a_reduction_without_confirmation_keeps_its_reservation(case):
    case.app.begin_cycle(NOW)
    case.app.battery_call(Mock(), BatteryCommand('grid_charge', 4000), {})
    with pytest.raises(TimeoutError):
        case.app.battery_call(Mock(side_effect=TimeoutError()), BatteryCommand('limits'), {})
    assert case.app.storage_increase(0, NOW) == 4000
    case.app.battery_call(Mock(), BatteryCommand('limits'), {})
    assert case.app.storage_increase(0, NOW) == 0


# Readings that arrive in an order the command times do not predict ---------------------------

def test_a_rise_reported_after_the_grid_reading_is_not_in_it():
    """A vehicle may start well after the feedback delay; the grid reading before it lacks it."""
    power, start = StoragePower(), NOW
    power.sending(BatteryCommand('grid_charge', 3000), start, start, 0, 0, grid=10000)
    power.confirmed(BatteryCommand('grid_charge', 3000), start)
    power.observe(0, start + timedelta(seconds=11))
    power.measured_at = start + timedelta(seconds=15)
    # The grid reading at 11 s is after the feedback delay, but the storage only drew at 15 s.
    assert power.metered_charge(3000, start + timedelta(seconds=11)) == 0


def test_a_vehicle_that_starts_after_the_grid_reading_is_not_credited(case):
    case.app.begin_cycle(NOW)
    case.app.release_car(6900, 0, NOW)
    case.app.note_car_reading(reading(watts=0, sample=NOW + timedelta(seconds=11)))
    late = reading(watts=6900, sample=NOW + timedelta(seconds=15))
    assert case.app.metered_car(late, NOW + timedelta(seconds=11)) == 0
    # A grid reading from after the start contains it.
    assert case.app.metered_car(late, NOW + timedelta(seconds=16)) == 6900


def test_a_grid_reading_that_already_rose_by_the_new_power_contains_it():
    """Fast meters: both report the new charging power within the feedback delay."""
    power = StoragePower()
    power.sending(BatteryCommand('grid_charge', 1200), NOW, NOW, 0, 0, grid=16000)
    power.confirmed(BatteryCommand('grid_charge', 1200), NOW)
    power.measured_at = NOW + timedelta(seconds=5)
    assert power.metered_charge(1200, NOW + timedelta(seconds=5), grid=17200) == 1200
    # A grid reading that has not risen does not contain it yet.
    assert power.metered_charge(1200, NOW + timedelta(seconds=5), grid=16000) == 0


def test_fast_meters_do_not_stop_and_restart_grid_charging(case):
    case.app.set_armed(True)
    charge, commands = 0, []
    for seconds in (0, 5, 10, 15, 20, 25):
        command = storage_cycle(case, seconds, 16000 + charge, charge=charge, sample=NOW + timedelta(seconds=seconds))
        commands.append(command)
        charge = command.charge_w if command.mode == 'grid_charge' else 0
    assert commands == [BatteryCommand('grid_charge', 1200)] * 6


def test_a_reduction_ceiling_survives_a_later_rise():
    power = StoragePower()
    power.sending(BatteryCommand('grid_charge', 4000), NOW, NOW, 0, 0)
    power.confirmed(BatteryCommand('grid_charge', 4000), NOW)
    power.confirmed(BatteryCommand('limits'), NOW + timedelta(seconds=60))
    power.sending(BatteryCommand('grid_charge', 2000), NOW + timedelta(seconds=75), NOW + timedelta(seconds=75), 0, 0)
    power.confirmed(BatteryCommand('grid_charge', 2000), NOW + timedelta(seconds=75))
    # Still the reading from before the stop: the restarted storage may draw nothing yet.
    power.measured_at = NOW + timedelta(seconds=55)
    assert power.metered_charge(4000, NOW + timedelta(seconds=90)) == 0


def test_a_wallbox_reduction_ceiling_survives_a_later_rise(case):
    case.app.release_car(4000, 0, NOW)
    case.app.release_car(0, at=NOW + timedelta(seconds=60))
    case.app.release_car(2000, 0, NOW + timedelta(seconds=75))
    stale = reading(watts=4000, sample=NOW + timedelta(seconds=55))
    assert case.app.metered_car(stale, NOW + timedelta(seconds=90)) == 0


def test_releasing_the_storage_keeps_its_former_power_from_freeing_import(case):
    case.app.begin_cycle(NOW)
    case.app.battery_call(Mock(), BatteryCommand('grid_charge', 4000), {})
    case.app.begin_cycle(NOW + timedelta(seconds=60))
    case.app.release_battery({})
    # A storage reading from before the release still shows 4000 W.
    case.app.storage_power.measured_at = NOW + timedelta(seconds=55)
    assert case.app.storage_power.metered_charge(4000, NOW + timedelta(seconds=90)) == 0


def test_a_wallbox_command_that_was_not_sent_reserves_nothing(case):
    from custom_components.eos_energiezentrale.energy.sdk.failures import DeviceReadError
    case.config.daily = daily_settings({'fast': True, 'target_soc': 70}, 20)
    case.box.charge.side_effect = DeviceReadError('charger state unreadable')
    case.app.set_armed(True)
    storage_cycle(case, 0, 0)
    case.box.charge.assert_called()
    assert case.app.commanded_car_w in (None, 0) and case.app.last_write is None
    assert case.app.vehicle_increase(reading(), NOW + timedelta(seconds=5)) == 0
