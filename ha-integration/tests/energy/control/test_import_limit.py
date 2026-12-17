"""The grid import limit holds for storage charging and vehicles together."""
from datetime import timedelta
from random import Random
from unittest.mock import Mock, patch

import pytest

from custom_components.eos_energiezentrale.energy.adapters.native_forecast import planned_powers
from custom_components.eos_energiezentrale.energy.control.fleet import MeterOnlyBattery
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from custom_components.eos_energiezentrale.energy.control.storage_power import StoragePower
from custom_components.eos_energiezentrale.energy.model.domain import (
    GRID_CHARGE_HOLD_S, GRID_CHARGE_STEP_W, Instruction, battery_command, plan_series, within_import_limit,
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


# EOS 0.4.0 (OHMRAKEL42): shares of the planned power and peak shaving -----------------------
SETTINGS = {'battery_min_soc': 10, 'battery_max_soc': 90, 'battery_charge_w': 4760, 'battery_discharge_w': 4760,
            'grid_limit_w': 17250, 'allow_battery_export': True}


def order(mode, factor=1., **values):
    return Instruction(NOW, mode, factor, **values)


def native_cycle(case, seconds, grid, charge=0, **values):
    """A control cycle with a native plan whose storage instruction carries ``values``."""
    now = NOW + timedelta(seconds=seconds)
    case.ha.states.return_value = case.states(grid=grid, when=now)
    case.box.read.return_value = reading(sample=now)
    case.battery.read.return_value = BatteryReading(50, charge, 0)
    case.eos.plan.return_value = {'id': 'plan-ohmrakel42@1', 'generated_at': now.isoformat(), 'instructions': [
        {**instruction(NOW - timedelta(minutes=5), 'FORCED_CHARGE', 1.), **values},
        {**instruction(NOW - timedelta(minutes=5), 'IDLE'), 'resource_id': 'ev1'}]}
    case.app.tick(now, seconds)
    return case.battery.apply.call_args.args[0]


def test_a_native_plan_names_its_peak_shaving_threshold():
    plan = {'id': 'plan-ohmrakel42@1', 'instructions': [
        {**instruction(NOW, 'NON_EXPORT'), 'peak_shaving_threshold_w': 3000}]}
    assert plan_series(plan, 'battery1')[0].peak_shaving_w == 3000
    assert plan_series(plan, 'battery1')[0].native
    # Older optimizers and invalid values name none.
    assert plan_series({**plan, 'id': 'plan-genetic@1'}, 'battery1')[0].peak_shaving_w is None
    plan['instructions'][0]['peak_shaving_threshold_w'] = -1
    assert plan_series(plan, 'battery1')[0].peak_shaving_w is None


def test_the_controller_keeps_the_peak_shaving_threshold(case):
    case.app.set_armed(True)
    shaving = {'peak_shaving_threshold_w': 3000}
    assert native_cycle(case, 0, 1000, **shaving).charge_w == 2000
    # The storage reports its power before the grid meter does: it is not counted twice.
    assert native_cycle(case, 5, 1000, charge=2000, **shaving).charge_w == 2000


class TestPeakShaving:
    """EOS names an import limit that the storage has to keep in every mode."""

    def command(self, mode, grid, charge=0, soc=50, factor=1., **values):
        return battery_command(order(mode, factor, native=True, peak_shaving_w=3000, **values), soc, SETTINGS,
                               False, grid, 0, charge)

    def test_a_held_storage_covers_the_import_above_the_threshold(self):
        assert self.command('NON_EXPORT', 4900) == BatteryCommand('limits', 4760, 1900)

    def test_below_the_threshold_the_mode_applies_unchanged(self):
        assert self.command('NON_EXPORT', 2000).mode == 'block_discharge'

    def test_grid_charging_is_reduced_to_the_threshold(self):
        assert self.command('FORCED_CHARGE', 2000, 1000) == BatteryCommand('grid_charge', 2000)

    def test_loads_under_way_count_against_the_threshold(self):
        command = battery_command(order('FORCED_CHARGE', native=True, peak_shaving_w=5000), 50,
                                  {**SETTINGS, 'import_reserve_w': 3680}, False, 1000, 0, 0)
        assert command == BatteryCommand('grid_charge', 300)

    def test_a_planned_discharge_into_the_grid_covers_at_least_the_peak(self):
        assert self.command('GRID_SUPPORT_EXPORT', 7000, factor=.1) == BatteryCommand('grid_discharge', 0, 4000)

    def test_the_lowest_charge_level_is_kept(self):
        assert self.command('NON_EXPORT', 4900, soc=10).discharge_w == 0

    def test_a_partial_discharge_limit_yields_to_the_peak(self):
        assert self.command('SELF_CONSUMPTION', 7000, discharge_ceiling=.1).discharge_w == 4000


def test_an_appliance_about_to_start_counts_against_the_peak_shaving_threshold(case):
    case.app.appliance_reserve_w = 1500
    assert case.app.import_reserve(500) == 2000


def test_a_native_factor_refers_to_the_charging_power_eos_planned_with():
    half = order('FORCED_CHARGE', .5, native=True)
    planned = {**SETTINGS, 'eos_charge_w': 2000}
    assert battery_command(half, 50, planned, False, 0, 0, 0).charge_w == 1000
    # The local power stays the maximum and older plans keep their meaning.
    assert battery_command(half, 50, {**planned, 'eos_charge_w': 20000}, False, 0, 0, 0).charge_w == 4760
    assert battery_command(order('FORCED_CHARGE', .5), 50, planned, False, 0, 0, 0).charge_w == 2380


def test_a_native_factor_refers_to_the_discharge_power_eos_planned_with():
    export = order('FORCED_DISCHARGE', .5, native=True)
    assert battery_command(export, 50, {**SETTINGS, 'eos_discharge_w': 2000}, False, 0, 0, 0).discharge_w == 1000
    assert battery_command(order('FORCED_DISCHARGE', .5), 50, SETTINGS, False, 0, 0, 0).discharge_w == 2380


def test_grid_charging_stays_within_the_inverter_power_eos_planned_with():
    planned = {**SETTINGS, 'eos_charge_w': 4000, 'eos_grid_charge_w': 1500}
    forced = order('FORCED_CHARGE', .75, native=True)
    assert battery_command(forced, 50, planned, False, 0, 0, 0).charge_w == 1500
    assert battery_command(forced, 50, {**planned, 'eos_grid_charge_w': 0}, False, 0, 0, 0) == BatteryCommand('limits')


def test_the_planned_powers_come_from_the_native_solution():
    solution = {'algorithm': 'OHMRAKEL42', 'native': {
        'energy_management_plan_id': 'plan-ohmrakel42@1', 'vehicle_ids': ['ev1'], 'storage_limits': {
            'battery1': {'max_charge_power_w': 3000, 'max_discharge_power_w': 2500, 'max_grid_charge_power_dc_w': 0},
            'ev1': {'max_charge_power_w': 7360}}}}
    assert planned_powers(solution, 'battery1') == {
        'plan': 'plan-ohmrakel42@1', 'vehicles': {'ev1': 7360}, 'eos_charge_w': 3000, 'eos_discharge_w': 2500,
        'eos_grid_charge_w': 0}
    assert planned_powers({'algorithm': 'GENETIC'}, 'battery1') == {}


def test_powers_of_an_older_solution_never_raise_the_base_of_a_newer_plan(case):
    case.app.eos_powers = {'plan': 'a', 'eos_charge_w': 20000, 'eos_discharge_w': None, 'eos_grid_charge_w': None}
    case.app.plan = {'id': 'a'}
    assert case.app.planned_powers()['eos_charge_w'] == 20000
    case.app.plan = {'id': 'b'}
    assert case.app.planned_powers()['eos_charge_w'] == case.config.options['battery_charge_w']


def test_a_new_plan_reads_the_solution_with_its_powers_at_once(case):
    case.app.apply_eos_plan({'id': 'a', 'generated_at': NOW.isoformat(), 'instructions': [
        instruction(NOW - timedelta(minutes=5), 'IDLE'), {**instruction(NOW - timedelta(minutes=5), 'IDLE'),
                                                          'resource_id': 'ev1'}]}, NOW)
    assert case.app.forecast_due(NOW, False)
    case.app.apply_eos_forecast({'algorithm': 'OHMRAKEL42', 'native': {}}, NOW)
    assert not case.app.forecast_due(NOW, False)


def test_the_vehicle_factor_refers_to_the_power_eos_planned_with(case):
    assert case.app.planned_vehicle_w(11040) is None
    case.app.eos_powers = planned_powers({'algorithm': 'OHMRAKEL42', 'native': {
        'vehicle_ids': ['ev1'], 'storage_limits': {'ev1': {'max_charge_power_w': 22080}}}}, 'battery1')
    assert case.app.planned_vehicle_w(11040) == 22080
    # The solution of another plan never raises the power.
    case.app.plan = {'id': 'newer'}
    assert case.app.planned_vehicle_w(11040) == 11040
    assert case.app.planned_vehicle_w(22080) == 22080
