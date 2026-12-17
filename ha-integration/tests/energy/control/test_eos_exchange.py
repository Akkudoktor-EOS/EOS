"""The exchange with EOS neither delays control nor outlasts an outage of EOS."""
from datetime import timedelta
from math import floor
from unittest.mock import Mock

import pytest

from custom_components.eos_energiezentrale.energy.control.controller import EOS_RUN_HOLD_S
from custom_components.eos_energiezentrale.energy.model.domain import current_for_power
from custom_components.eos_energiezentrale.energy.sdk import BatteryReading
from custom_components.eos_energiezentrale.energy.vehicles.limits import current_steps, plan_power, vehicle_phases
from helpers.common import NOW, instruction
from helpers.controller import FleetCase, case, plan_charging, reading, tick  # noqa: F401 (fixture)

CALCULATING = {'status': 'alive', 'energy-management': {'stage': 'OPTIMIZATION', 'start_datetime': NOW.isoformat()}}
IDLE = {'status': 'alive', 'energy-management': {'stage': 'IDLE'}}


def storage_cycle(case, seconds, grid):
    now = NOW + timedelta(seconds=seconds)
    case.ha.states.return_value = case.states(grid=grid, when=now)
    case.box.read.return_value = reading(sample=now)
    case.battery.read.return_value = BatteryReading(50, 0, 0)
    case.eos.plan.return_value = {'generated_at': now.isoformat(), 'instructions': [
        instruction(NOW - timedelta(minutes=5), 'FORCED_CHARGE', 1.),
        {**instruction(NOW - timedelta(minutes=5), 'IDLE'), 'resource_id': 'ev1'}]}
    case.app.tick(now, seconds)


def test_measurements_are_sent_to_eos_only_after_control(case):
    steps = []
    case.battery.apply.side_effect = lambda *_: steps.append('control')
    case.app.sync_eos_measurements = Mock(side_effect=lambda *_: steps.append('eos'))
    case.app.set_armed(True)
    storage_cycle(case, 0, 0)
    assert steps == ['control', 'eos']


def test_charging_by_plan_ends_with_the_outage_allowance_of_eos(case):
    charging = plan_charging(case)
    case.box.pause.reset_mock()
    case.eos.plan.side_effect = TimeoutError()
    for seconds in range(150, 450, 15):
        tick(case, seconds, charging)
    case.box.pause.assert_not_called()
    for seconds in range(450, 500, 15):
        tick(case, seconds, charging)
    case.box.pause.assert_called()
    assert case.app.plan_hold_since is None


def test_asking_whether_the_forecast_is_due_changes_nothing(case):
    app = case.app
    app.apply_eos_health(CALCULATING, NOW)
    before = dict(vars(app))
    for _ in range(3):
        assert app.forecast_due(NOW + timedelta(seconds=30), True) is False
    assert app.forecast_due(NOW + timedelta(seconds=EOS_RUN_HOLD_S), False) is True
    assert {key: value for key, value in vars(app).items() if before.get(key) is not value} == {}


def test_the_forecast_is_read_once_right_after_the_calculation(case):
    app = case.app
    app.forecast = [{'time': NOW.isoformat()}]
    app.apply_eos_health(CALCULATING, NOW)
    later = NOW + timedelta(minutes=2)
    app.apply_eos_health(IDLE, later)
    assert app.forecast_due(later, False) is True
    app.apply_eos_forecast({}, later)
    assert app.forecast_due(later, False) is False
    # A failed read is not repeated in every cycle either.
    app.apply_eos_health(CALCULATING, later)
    app.apply_eos_health(IDLE, later + timedelta(minutes=1))
    app.apply_eos_forecast(None, later + timedelta(minutes=1), TimeoutError())
    assert app.forecast_due(later + timedelta(minutes=1), False) is False


class FleetExchange(FleetCase):
    def test_a_fleet_sends_the_measurements_of_every_vehicle_after_all_control(self):
        app, _, _, _ = self.setup_fleet()
        steps = []
        app.battery_driver.apply.side_effect = lambda *_: steps.append('control')
        for _, controller, _ in app.controllers:
            controller.config.eos.measurement_keys = Mock(return_value=frozenset({'ev1-soc-factor', 'ev2-soc-factor'}))
            controller.config.eos.put_measurement = Mock(side_effect=lambda *_: steps.append('eos'))
        app.set_armed(True)
        app.tick(NOW, 0)
        assert 'control' in steps and steps.count('eos') == 2
        assert steps.index('eos') > max(index for index, step in enumerate(steps) if step == 'control')


@pytest.mark.parametrize('options', [{'max_current_a': 16}, {'max_current_a': 13}, {'max_current_a': 32},
                                     {'max_current_a': 16, 'max_phases': 1}, {'max_current_a': 7, 'max_phases': 1}])
def test_every_charging_step_of_the_wizard_becomes_its_current(options):
    phases = vehicle_phases(options)
    for rate in current_steps(options)[1:]:
        amps = current_for_power(rate * plan_power(options), phases, 1, options['max_current_a'])
        assert amps is not None and amps >= 6
        assert amps == min(options['max_current_a'], floor(rate * plan_power(options) / phases / 230 + 1e-9))



@pytest.mark.parametrize('highest', [16, 7])
def test_a_single_phase_vehicle_gets_each_current_of_the_wizard_up_to_a_full_charge_rate(highest):
    options = {'max_current_a': highest, 'max_phases': 1}
    steps = current_steps(options)
    assert plan_power(options) == highest * 230 and steps[-1] == 1.
    currents = [current_for_power(rate * plan_power(options), 1, 1, highest) for rate in steps[1:]]
    assert currents == list(range(6, highest + 1))

def test_a_solution_read_while_eos_calculates_keeps_the_finished_forecast(case):
    app = case.app
    app.forecast = finished = [{'time': NOW.isoformat()}]
    app.apply_eos_health(CALCULATING, NOW)
    # The request was already under way when the calculation began; its answer is in flux.
    app.apply_eos_forecast({}, NOW + timedelta(seconds=5))
    assert app.forecast is finished
    app.apply_eos_health(IDLE, NOW + timedelta(minutes=2))
    assert app.forecast_due(NOW + timedelta(minutes=2), False) is True
