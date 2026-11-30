"""Periodic full charge of a battery from the configuration to the plan.

The settings and the deadline from the history are tested in ``test_fullcharge.py``. Here the
planning request decides whether the full charge is due within the horizon, and the objective
and the search work with its target. A battery that may not charge or an inverter that is
derated to zero at its temperature must not cancel the request.
"""

import dataclasses
from typing import Any, Optional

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
)
from akkudoktoreos.optimization.request.devices import (
    INVERTER_NO_POWER,
    DeviceResolver,
)
from akkudoktoreos.optimization.search import DeviceSearch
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
