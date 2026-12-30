"""Periodic full charge of a battery from the configuration to the plan.

The settings and the deadline from the history are tested in ``test_fullcharge.py``. Here the
planning request decides whether the full charge is due within the horizon, and the objective
and the search work with its target. A battery that may not charge or an inverter that is
derated to zero at its temperature must not cancel the request.
"""

import dataclasses
from typing import Any, Literal, Optional

import numpy as np
import pytest
from test_requestfixtures import START, FakeMeasurement, resolve_task

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.profile.batteryprofile import BatteryProfileSettings
from akkudoktoreos.devices.profile.profilestore import get_profile_store
from akkudoktoreos.devices.settings.batteryresolution import BatteryOperatingPoint
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.devices.settings.inverterresolution import InverterOperatingPoint
from akkudoktoreos.devices.settings.invertersettings import InverterCommonSettings
from akkudoktoreos.optimization.fullcharge import FULL_CHARGE_MIN_LEAD_HOURS
from akkudoktoreos.optimization.kernel import Plan, PlanningProblem, simulate
from akkudoktoreos.optimization.objective import (
    FullChargeTarget,
    Objective,
    ObjectiveSettings,
    TerminalValueSettings,
    held_full_charge_soc,
)
from akkudoktoreos.optimization.request.devices import (
    INVERTER_NO_POWER,
    DeviceResolver,
)
from akkudoktoreos.optimization.search import (
    DeviceSearch,
    SearchSettings,
    check_plan,
    repair_plan,
)
from akkudoktoreos.optimization.search.moves import MoveContext
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime

NOW = to_datetime(START, in_timezone="Europe/Berlin")
KEY = "storage-soc-factor"
INTERVAL_HOURS = 21 * 24


class RecordingMeasurement(FakeMeasurement):
    """Measurement store that records which histories are read."""

    def __init__(self) -> None:
        super().__init__({})
        self.calls: list[tuple[str, DateTime]] = []

    async def key_to_lists(
        self, key: str, start_datetime: Any, end_datetime: Any, dropna: bool = True
    ) -> tuple[list[Any], list[Any]]:
        """Record the key and the start of the range, then return the values."""
        self.calls.append((key, start_datetime))
        return await super().key_to_lists(key, start_datetime, end_datetime, dropna)


@pytest.fixture
def measurement(monkeypatch: pytest.MonkeyPatch) -> RecordingMeasurement:
    """Replace the measurement of the planning request by an empty recording one."""
    recording = RecordingMeasurement()
    monkeypatch.setattr(DeviceResolver, "measurement", recording)
    return recording


def history(full_hours_ago: Optional[float] = None) -> list[tuple[DateTime, float]]:
    """Return 30 days of hourly samples at 40 %, full once ``full_hours_ago`` (if given)."""
    samples = [(NOW.subtract(hours=hour), 0.4) for hour in range(30 * 24, 0, -1)]
    if full_hours_ago is not None:
        samples.append((NOW.subtract(minutes=round(full_hours_ago * 60)), 1.0))
    return samples


def devices(interval_days: Optional[float] = 21, allow_grid: bool = False) -> dict[str, Any]:
    """Return a 10 kWh battery up to 90 % with a periodic full charge, and its inverter."""
    return {
        "batteries": {
            "storage": {
                "max_soc_percentage": 90,
                "full_charge_allow_grid": allow_grid,
                "profile_adjustment": {
                    "nominal_capacity_wh": 10000,
                    "max_charge_power_w": 5000,
                    "full_charge_interval_days": interval_days,
                },
            }
        },
        "inverters": {
            "inverter": {
                "battery_id": "storage",
                "profile_adjustment": {"nominal_power_w": 5000},
            }
        },
    }


async def resolve(
    config_eos: ConfigEOS, interval: int = 900, horizon: int = 30, **settings: Any
) -> tuple[float, Optional[FullChargeTarget]]:
    """Resolve a request; return the upper limit [%] and the full charge target."""
    task = await resolve_task(
        config_eos, devices(**settings), {"storage": 40}, interval=interval, horizon=horizon
    )
    (target,) = task.objective.full_charge_targets
    return task.problem.batteries[0].max_soc_pct, target


def use_profile(monkeypatch: pytest.MonkeyPatch, **changes: Any) -> None:
    """Let the battery use the generic LFP profile with changed fields."""
    profile = dataclasses.replace(
        get_profile_store().get(BatteryProfileSettings, "generic-lfp"), **changes
    )
    monkeypatch.setattr(BatteriesCommonSettings, "get_battery_profile", lambda self: profile)


class TestRequest:
    """Whether the full charge is due, and the limit and the target of the problem."""

    @pytest.mark.asyncio
    async def test_disabled_reads_no_history(
        self, config_eos: ConfigEOS, measurement: RecordingMeasurement
    ) -> None:
        assert await resolve(config_eos, interval_days=None) == (90.0, None)
        assert measurement.calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("allow_grid", [False, True])
    async def test_not_due_within_the_horizon_changes_nothing(
        self, config_eos: ConfigEOS, measurement: RecordingMeasurement, allow_grid: bool
    ) -> None:
        measurement.histories[KEY] = history(full_hours_ago=5 * 24)
        assert await resolve(config_eos, allow_grid=allow_grid) == (90.0, None)
        # The history covers the whole interval.
        assert measurement.calls == [(KEY, NOW.subtract(days=21))]

    @pytest.mark.asyncio
    async def test_due_without_grid_only_raises_the_maximum(
        self, config_eos: ConfigEOS, measurement: RecordingMeasurement
    ) -> None:
        measurement.histories[KEY] = history(full_hours_ago=20.5 * 24)
        assert await resolve(config_eos) == (100.0, None)

    @pytest.mark.asyncio
    async def test_due_with_grid_gets_the_lead_time(
        self, config_eos: ConfigEOS, measurement: RecordingMeasurement
    ) -> None:
        """Overdue: 24 h lead time are 96 slots of 15 min."""
        assert FULL_CHARGE_MIN_LEAD_HOURS == 24
        measurement.histories[KEY] = history()
        expected = (100.0, FullChargeTarget(100.0, 96))
        assert await resolve(config_eos, allow_grid=True) == expected

    @pytest.mark.asyncio
    async def test_overdue_is_due_with_a_horizon_shorter_than_the_lead_time(
        self, config_eos: ConfigEOS, measurement: RecordingMeasurement
    ) -> None:
        """The deadline after the lead time is moved to the end of the 12 h horizon."""
        measurement.histories[KEY] = history()
        expected = (100.0, FullChargeTarget(100.0, 48))
        assert await resolve(config_eos, horizon=12, allow_grid=True) == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("due_in_hours", "slot"),
        [
            (10.0, 24),  # not before the lead time
            (30.0, 30),
            (29.75, 29),  # only charges that end before the deadline count
            (36.0, 36),  # the end of the horizon
            (36.25, None),  # not due
        ],
    )
    async def test_the_deadline_slot_of_an_hourly_plan(
        self,
        config_eos: ConfigEOS,
        measurement: RecordingMeasurement,
        due_in_hours: float,
        slot: Optional[int],
    ) -> None:
        measurement.histories[KEY] = history(full_hours_ago=INTERVAL_HOURS - due_in_hours)
        resolved = await resolve(config_eos, interval=3600, horizon=36, allow_grid=True)
        expected = (90.0, None) if slot is None else (100.0, FullChargeTarget(100.0, slot))
        assert resolved == expected

    @pytest.mark.asyncio
    async def test_missing_history_schedules_nothing(
        self, config_eos: ConfigEOS, measurement: RecordingMeasurement
    ) -> None:
        assert await resolve(config_eos, allow_grid=True) == (90.0, None)
        assert measurement.calls == [(KEY, NOW.subtract(days=21))]

    @pytest.mark.asyncio
    async def test_the_interval_of_the_profile_applies(
        self,
        config_eos: ConfigEOS,
        measurement: RecordingMeasurement,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        use_profile(monkeypatch, full_charge_interval_days=21.0)
        measurement.histories[KEY] = history()
        resolved = await resolve(config_eos, interval_days=None, allow_grid=True)
        assert resolved == (100.0, FullChargeTarget(100.0, 96))

    @pytest.mark.asyncio
    async def test_the_target_stays_within_the_technical_bounds(
        self,
        config_eos: ConfigEOS,
        measurement: RecordingMeasurement,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        use_profile(monkeypatch, technical_max_soc_percent=95.0)
        measurement.histories[KEY] = history()
        resolved = await resolve(config_eos, allow_grid=True)
        assert resolved == (95.0, FullChargeTarget(95.0, 96))


class TestOperatingPoint:
    """A device that has no power at its temperature does not cancel the request."""

    @pytest.mark.asyncio
    async def test_cold_battery(
        self,
        config_eos: ConfigEOS,
        measurement: RecordingMeasurement,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The profile allows no charging at -5 degC, but discharging."""

        async def cold(
            self: BatteriesCommonSettings, target_datetime: Optional[DateTime] = None
        ) -> BatteryOperatingPoint:
            return BatteryOperatingPoint(temperature_degC=-5.0)

        monkeypatch.setattr(BatteriesCommonSettings, "measure_operating_point", cold)
        task = await resolve_task(config_eos, devices(interval_days=None), {"storage": 40})
        unit = task.problem.batteries[0]
        assert unit.max_charge_power_w == 0.0
        assert unit.max_discharge_power_w > 0.0
        # Such a battery can be simulated and takes nothing.
        plan = Plan.idle(task.problem)
        plan.battery_grid_charge[:] = 1.0
        result = simulate(task.problem, plan)
        assert not result.charge_raw_wh.any()
        assert result.discharge_raw_wh.any()
        assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-9

    @pytest.mark.asyncio
    async def test_hot_inverter(
        self,
        config_eos: ConfigEOS,
        measurement: RecordingMeasurement,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The profile derates the inverter to 0 W at 70 degC."""

        async def hot(
            self: InverterCommonSettings, target_datetime: Optional[DateTime] = None
        ) -> InverterOperatingPoint:
            return InverterOperatingPoint(temperature_degC=70.0)

        monkeypatch.setattr(InverterCommonSettings, "measure_operating_point", hot)
        task = await resolve_task(config_eos, devices(interval_days=None), {"storage": 40})
        inverter = task.problem.inverters[0]
        assert (inverter.max_power_w, inverter.max_ac_charge_power_w) == (0.0, 0.0)
        assert INVERTER_NO_POWER in {warning.code for warning in task.warnings}


def expensive_problem(
    slots: int, load_wh: Optional[list[float]] = None, **update: Any
) -> PlanningProblem:
    """Return a lossless 10 kWh battery at 30 % without PV and with expensive energy."""
    values: dict[str, Any] = {
        "capacity_wh": 10_000.0,
        "initial_soc_pct": 30.0,
        "charging_efficiency": 1.0,
        "discharging_efficiency": 1.0,
        "max_charge_power_w": 5_000.0,
    }
    return PlanningProblem(
        slot_duration_h=1.0,
        pv_wh=np.zeros(slots),
        load_wh=np.full(slots, 200.0) if load_wh is None else np.array(load_wh),
        import_price_per_wh=np.full(slots, 4e-4),
        feed_in_tariff_per_wh=np.full(slots, 7e-5),
        batteries=(StorageParams(**{**values, **update}),),
        inverters=(InverterParams(10_000.0, 0, max_ac_charge_power_w=10_000.0),),
    )


def objective_with(problem: PlanningProblem, target: Optional[FullChargeTarget]) -> Objective:
    """Return the objective with the given full charge target."""
    return Objective(problem, ObjectiveSettings(full_charge_targets=(target,)))


@pytest.mark.parametrize(
    ("deadline_slot", "reached"),
    [
        (11, 100.0),  # full at the start of slot 11, after the charge in slot 10
        (10, 30.0),  # the charge in slot 10 ends too late
        (None, None),
    ],
)
def test_the_highest_soc_before_the_deadline_counts(
    deadline_slot: Optional[int], reached: Optional[float]
) -> None:
    """The battery has 30, 100, 60 and 50 % at the start of slots 10 to 13."""
    load_wh = [0.0] * 11 + [4_000.0, 1_000.0, 1_000.0]
    problem = expensive_problem(14, load_wh, max_charge_power_w=7_000.0)
    plan = Plan.idle(problem)
    plan.battery_grid_charge[0, 10] = 1.0
    result = simulate(problem, plan, 10, np.array([3_000.0]))
    assert result.soc_pct[0] == pytest.approx([30.0, 100.0, 60.0, 50.0])
    target = None if deadline_slot is None else FullChargeTarget(100.0, deadline_slot)
    penalty = objective_with(problem, target).evaluate(plan, result).full_charge_penalty_eur
    # A percent point of the shortfall costs 10 EUR.
    assert penalty == pytest.approx(0.0 if reached is None else 10.0 * (100.0 - reached))


@pytest.mark.parametrize(
    ("deadline_slot", "reached"),
    [(99, 95.0), (12, 95.0), (11, 30.0)],
)
def test_a_deadline_at_the_end_counts_the_soc_after_the_last_slot(
    deadline_slot: int, reached: float
) -> None:
    """The battery has 30 and 20 % at the start of slots 10 and 11, and 95 % at the end."""
    problem = expensive_problem(12, [0.0] * 10 + [1_000.0, 0.0], max_charge_power_w=7_500.0)
    plan = Plan.idle(problem)
    plan.battery_grid_charge[0, 11] = 1.0
    result = simulate(problem, plan, 10, np.array([3_000.0]))
    assert result.soc_pct[0] == pytest.approx([30.0, 20.0])
    assert result.final_soc_wh[0] == pytest.approx(9_500.0)
    objective = objective_with(problem, FullChargeTarget(100.0, deadline_slot))
    penalty = objective.evaluate(plan, result).full_charge_penalty_eur
    assert penalty == pytest.approx(10.0 * (100.0 - reached))


def test_the_search_reaches_a_due_full_charge_before_the_deadline() -> None:
    """Without a target nothing would be charged: there is no PV and energy is expensive."""
    problem = expensive_problem(24)
    without = DeviceSearch(problem, objective_with(problem, None)).solve()
    assert simulate(problem, without.plan).soc_pct[0].max() < 99.0

    objective = objective_with(problem, FullChargeTarget(100.0, 12))
    result = DeviceSearch(problem, objective).solve()
    assert result.violations == []
    # The state at the start of slot 12 includes every charge that finished in time.
    assert simulate(problem, result.plan).soc_pct[0, :13].max() >= 99.0


COUNTER_KEY = "storage-full-charge-completed"


def counter_history(increase_days_ago: Optional[float]) -> list[tuple[DateTime, float]]:
    """Daily counter readings over 30 days, increased once ``increase_days_ago``."""
    return [
        (
            NOW.subtract(days=day),
            1 if increase_days_ago is not None and day <= increase_days_ago else 0,
        )
        for day in range(30, -1, -1)
    ]


def soc_history(full_hours: Optional[float]) -> list[tuple[DateTime, float]]:
    """15 min SoC samples over 30 days, the last ``full_hours`` at 100 %, else 40 %."""
    return [
        (
            NOW.subtract(minutes=15 * step),
            1.0 if full_hours is not None and step * 15 <= full_hours * 60 else 0.4,
        )
        for step in range(30 * 96, -1, -1)
    ]


class TestCompletionCounter:
    """``full_charge_completion`` "measurement": deadline from the counter, hold while pending."""

    @staticmethod
    async def resolve_counter(
        config_eos: ConfigEOS, soc: float, hold_hours: Optional[float] = 4
    ) -> Any:
        settings = devices(allow_grid=True)
        storage = settings["batteries"]["storage"]
        storage["full_charge_completion"] = "measurement"
        storage["full_charge_hold_hours"] = hold_hours
        return await resolve_task(config_eos, settings, {"storage": soc}, interval=900, horizon=30)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("increase_days_ago", "full_hours", "held_slots", "window_slots", "logged"),
        [
            # Counter went up recently: not due, no hold.
            (5, 3, None, None, None),
            # Pending and full for 1 h of an estimated 4 h: hold the remaining 3 h (12 slots).
            (None, 1, 12, 12, "Holding the full charge"),
            # Pending but not full yet: no hold, the estimate (16 slots) is the planning window.
            (None, None, 0, 16, None),
            # Full for longer than the safety limit: stop holding, log an error.
            (None, 13, 0, 0, "no longer holding"),
        ],
    )
    async def test_counter_decides_due_and_hold(
        self,
        config_eos: ConfigEOS,
        measurement: RecordingMeasurement,
        caplog: pytest.LogCaptureFixture,
        increase_days_ago: Optional[float],
        full_hours: Optional[float],
        held_slots: Optional[int],
        window_slots: Optional[int],
        logged: Optional[str],
    ) -> None:
        measurement.histories[COUNTER_KEY] = counter_history(increase_days_ago)
        measurement.histories[KEY] = soc_history(full_hours)
        task = await self.resolve_counter(config_eos, soc=100 if full_hours else 40)
        (target,) = task.objective.full_charge_targets
        battery = task.problem.batteries[0]
        if held_slots is None:
            assert target is None
            assert battery.full_charge_hold_slots == 0
            return
        assert target is not None
        assert target.hold_slots == window_slots
        assert battery.full_charge_hold_slots == held_slots
        if logged:
            assert logged in caplog.text

    @pytest.mark.asyncio
    async def test_a_full_soc_does_not_count_in_measurement_mode(
        self, config_eos: ConfigEOS, measurement: RecordingMeasurement
    ) -> None:
        """Full two days ago, but the counter never went up: due."""
        measurement.histories[COUNTER_KEY] = counter_history(None)
        measurement.histories[KEY] = history(full_hours_ago=48)
        task = await self.resolve_counter(config_eos, soc=40)
        assert task.objective.full_charge_targets[0] is not None

    @pytest.mark.asyncio
    async def test_without_readings_counts_from_the_oldest_soc(
        self,
        config_eos: ConfigEOS,
        measurement: RecordingMeasurement,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        measurement.histories[KEY] = history(full_hours_ago=48)
        task = await self.resolve_counter(config_eos, soc=40)
        assert task.objective.full_charge_targets[0] is not None
        assert "No readings of the full charge completion counter" in caplog.text

    @pytest.mark.asyncio
    async def test_soc_mode_never_holds(
        self, config_eos: ConfigEOS, measurement: RecordingMeasurement
    ) -> None:
        """Default mode: the same full battery is neither held nor given a window."""
        measurement.histories[KEY] = history()
        settings = devices(allow_grid=True)
        settings["batteries"]["storage"]["full_charge_hold_hours"] = 4
        task = await resolve_task(config_eos, settings, {"storage": 100}, interval=900, horizon=30)
        (target,) = task.objective.full_charge_targets
        assert target is not None and target.hold_slots == 0
        assert task.problem.batteries[0].full_charge_hold_slots == 0
        assert measurement.calls == [(KEY, NOW.subtract(days=21))]


@pytest.mark.parametrize(
    ("window", "expected"),
    [(0, 100.0), (1, 100.0), (2, 100.0), (3, 60.0), (20, 30.0)],
)
def test_held_full_charge_soc_counts_the_window(window: int, expected: float) -> None:
    earlier = np.array([30.0, 100.0])
    current = np.array([60.0, 100.0, 100.0, 100.0, 50.0, 100.0])
    # The last value is after the deadline: only the first five count.
    assert held_full_charge_soc(earlier, current, 5, np.nan, window) == expected
    assert held_full_charge_soc(np.empty(0), current, 0, np.nan, window) == -np.inf


@pytest.mark.parametrize("window", [0, 1, 2, 3])
def test_a_partial_run_sees_the_window_like_a_full_run(window: int) -> None:
    """A move that simulates from slot 11 on still sees the states before it."""
    load_wh = [0.0] * 10 + [0.0, 0.0, 0.0, 4_000.0, 1_000.0, 0.0]
    problem = expensive_problem(16, load_wh, max_charge_power_w=7_000.0)
    plan = Plan.idle(problem)
    plan.battery_grid_charge[0, 10] = 1.0
    plan.battery_discharge_limit[0, 11:13] = 0.0
    full = simulate(problem, plan)
    assert full.soc_pct[0, 10:15] == pytest.approx([30.0, 100.0, 100.0, 100.0, 60.0])
    objective = objective_with(problem, FullChargeTarget(100.0, 15, window))
    expected = objective.evaluate(plan, full).full_charge_penalty_eur
    assert expected == pytest.approx(0.0 if window <= 2 else 400.0)
    partial = simulate(problem, plan, 12, full.soc_wh[:, 12])
    earlier = full.soc_pct[:, :12]
    assert objective.evaluate(plan, partial, earlier).full_charge_penalty_eur == pytest.approx(
        expected
    )


def test_the_search_holds_the_full_charge_for_the_window() -> None:
    """Reaching 100 % once is not enough: the battery has to stay there for four slots."""
    problem = expensive_problem(24, load_wh=[500.0] * 24)
    objective = objective_with(problem, FullChargeTarget(100.0, 12, 4))
    result = DeviceSearch(problem, objective).solve()
    assert result.violations == []
    assert result.objective.full_charge_penalty_eur == pytest.approx(0.0)
    soc = simulate(problem, result.plan).soc_pct[0, :13]
    held = max(soc[begin : begin + 5].min() for begin in range(len(soc) - 4))
    assert held >= 99.9


def held_problem(hold_slots: int) -> PlanningProblem:
    """A full battery, no PV and expensive energy: without a hold it discharges at once."""
    return expensive_problem(
        24, load_wh=[800.0] * 24, initial_soc_pct=100.0, full_charge_hold_slots=hold_slots
    )


def test_a_held_full_charge_keeps_charging_in_the_first_slots() -> None:
    problem = held_problem(3)
    objective = objective_with(problem, FullChargeTarget(100.0, 24))
    result = DeviceSearch(problem, objective).solve()
    assert result.violations == []
    plan = result.plan
    assert plan.battery_grid_charge[0, :3] == pytest.approx([1.0] * 3)
    assert plan.battery_discharge_limit[0, :3] == pytest.approx([0.0] * 3)
    assert plan.battery_pv_charge[0, :3] == pytest.approx([1.0] * 3)
    soc = simulate(problem, plan).soc_pct[0]
    assert soc[:4] == pytest.approx([100.0] * 4)
    assert soc.min() < 99.0  # discharges once the hold is over

    free = held_problem(0)
    unheld = DeviceSearch(free, objective_with(free, FullChargeTarget(100.0, 24))).solve()
    assert unheld.plan.battery_discharge_limit[0, 0] > 0.0


@pytest.mark.parametrize("mode", ["FIXED", "AUTO"])
def test_the_hold_of_a_full_battery_does_not_cancel_the_planning(
    mode: Literal["FIXED", "AUTO"],
) -> None:
    """Grid charging changes nothing in a full battery, but the hold still asks for it.

    The charging penalty makes every plan without the hold look cheaper.
    """
    problem = expensive_problem(
        24,
        load_wh=[800.0] * 24,
        initial_soc_pct=100.0,
        full_charge_hold_slots=1,
        charging_efficiency=0.9,
        discharging_efficiency=0.9,
    )
    objective = Objective(
        problem,
        ObjectiveSettings(terminal_value=TerminalValueSettings(mode=mode, window_slots=24)),
    )
    assert objective.break_even_cost_per_level(0)[0] > 0.0
    result = DeviceSearch(problem, objective).solve()
    assert result.violations == []
    assert result.plan.battery_grid_charge[0, 0] == 1.0
    assert result.plan.battery_discharge_limit[0, 0] == 0.0


def test_the_hold_survives_an_improvement_of_the_later_slots() -> None:
    """A battery at 100 % has no room to charge, but the held action stays its only one."""
    problem = held_problem(3)
    price = np.array(problem.import_price_per_wh)
    price[5:8] *= 0.05  # a cheap hour after the hold: a better plan than the start exists
    problem = dataclasses.replace(problem, import_price_per_wh=price)
    objective = objective_with(problem, FullChargeTarget(100.0, 24))
    result = DeviceSearch(problem, objective).solve()
    assert result.violations == []
    assert result.objective.total_eur < result.start_objective.total_eur
    assert result.plan.battery_grid_charge[0, :3] == pytest.approx([1.0] * 3)
    assert simulate(problem, result.plan).soc_pct[0, :4] == pytest.approx([100.0] * 4)


def test_a_reserve_does_not_release_the_hold() -> None:
    """Without grid charging and load the hold simulates like a discharge, but stays a hold."""
    problem = held_problem(3)
    problem = dataclasses.replace(
        problem,
        load_wh=np.concatenate([np.zeros(6), problem.load_wh[6:]]),
        batteries=(dataclasses.replace(problem.batteries[0], discharge_floor_pct=(30.0,) * 24),),
        inverters=(dataclasses.replace(problem.inverters[0], max_ac_charge_power_w=0.0),),
    )
    settings = SearchSettings(pv_charge_switchable=False)
    objective = objective_with(problem, FullChargeTarget(100.0, 24))
    result = DeviceSearch(problem, objective, settings=settings).solve()
    assert result.violations == []
    assert result.plan.battery_discharge_limit[0, :3] == pytest.approx([0.0] * 3)


def test_the_pair_search_keeps_the_hold() -> None:
    """Two storages planned together: the held one is full, the other may do anything."""
    problem = held_problem(3)
    free = dataclasses.replace(
        problem.batteries[0], initial_soc_pct=50.0, full_charge_hold_slots=0
    )
    problem = dataclasses.replace(
        problem,
        batteries=(problem.batteries[0], free),
        inverters=(
            problem.inverters[0],
            dataclasses.replace(problem.inverters[0], battery_index=1),
        ),
    )
    targets = (FullChargeTarget(100.0, 24), None)
    objective = Objective(problem, ObjectiveSettings(full_charge_targets=targets))
    settings = SearchSettings()
    start = repair_plan(problem, Plan.idle(problem))
    moves = MoveContext(problem, objective, settings)
    pair = moves.plan_pair(start, simulate(problem, start), 0, 1)
    assert pair is not None
    assert pair.battery_grid_charge[0, :3] == pytest.approx([1.0] * 3)


def test_check_and_repair_keep_the_hold() -> None:
    problem = held_problem(2)
    plan = Plan.idle(problem)  # discharges in every slot
    reasons = {(v.slot, v.reason) for v in check_plan(problem, plan)}
    assert reasons == {(0, "full charge hold not kept"), (1, "full charge hold not kept")}
    repaired = repair_plan(problem, plan)
    assert check_plan(problem, repaired) == []
    assert repaired.battery_grid_charge[0, :3] == pytest.approx([1.0, 1.0, 0.0])
    assert repaired.battery_discharge_limit[0, :3] == pytest.approx([0.0, 0.0, 1.0])
