"""Battery reserve as a margin on the load forecast (``reserve_mode = "load_margin"``).

The energy between the minimum SoC and the reserve of a battery is consumption the forecast may
miss inside the reserve windows. It is added to the load forecast of the windows ahead, spread
evenly over each window; the plan then charges for it before the window as for any other
consumption. A window that has begun carries no margin: the plan follows the forecast and the
battery is free. Without threshold peak shaving the battery has no reserve floor, the objective
no reserve penalty, and a run keeps nothing for the next one (with it, see
``TestLoadMarginWithThreshold`` in ``test_ohmrakel42reserve.py``).

Tests marked "Guard test" protect behaviour that must not change; they also pass without the
mode. All other tests fail without it.
"""

import dataclasses
from typing import Any, Optional

import numpy as np
import pytest
from pydantic import ValidationError
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configabc import TimeWindowSequence, ValueTimeWindowSequence
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.optimization.kernel import simulate
from akkudoktoreos.optimization.objective import Objective
from akkudoktoreos.optimization.planner import run_planning, warm_start_of
from akkudoktoreos.optimization.reserve import (
    default_reserve_time_windows,
    reserve_load_margin_wh,
)
from akkudoktoreos.utils.datetimeutil import to_datetime

# A fixed winter day without a daylight saving change.
DAY = "2026-11-20"
BERLIN = "Europe/Berlin"
CAPACITY_WH = 10_000.0
LOAD_W = 200.0
NIGHT_EUR_PER_WH = 0.000165
DAY_EUR_PER_WH = 0.000265

BATTERY: dict[str, Any] = {
    "min_soc_percentage": 10,
    "charge_rates": [0.0, 0.25, 0.5, 0.75, 1.0],
    "profile_adjustment": {"nominal_capacity_wh": CAPACITY_WH, "max_charge_power_w": 5000},
}
INVERTER: dict[str, Any] = {
    "battery_id": "storage",
    "profile_adjustment": {"nominal_power_w": 10000},
}
# Every variant sets all three reserve settings: the configuration of a test keeps what an
# earlier request of the same test has set.
NO_RESERVE: dict[str, Any] = {
    "reserve_soc_percentage": None,
    "reserve_soc_time_windows": None,
    "reserve_mode": "window",
}
WINDOW: dict[str, Any] = {**NO_RESERVE, "reserve_soc_percentage": 50}
MARGIN: dict[str, Any] = {**WINDOW, "reserve_mode": "load_margin"}

# A cheap night (00:00-05:00) and an expensive day, for five days from local midnight.
NIGHT_PRICES = [NIGHT_EUR_PER_WH if hour % 24 < 5 else DAY_EUR_PER_WH for hour in range(120)]
FLAT_PRICES = [DAY_EUR_PER_WH] * 120
# The terminal value as EOS configures it by default: derived from prices and forecasts, with
# two days of lookahead after the horizon.
AUTO_TERMINAL_VALUE: dict[str, Any] = {
    "prediction": {"hours": 120},
    "optimization": {
        "algorithm": "OHMRAKEL42",
        "genetic": {
            "horizon_hours": 24,
            "tail_horizon_hours": 48,
            "terminal_value_mode": "AUTO",
            "interval_sec": 3600,
        },
    },
}


def _windows(*windows: dict[str, Any]) -> ValueTimeWindowSequence:
    return ValueTimeWindowSequence.model_validate({"windows": list(windows)})


def _margin(
    windows: TimeWindowSequence,
    reserve: Optional[float] = 50.0,
    *,
    start_slot: int = 0,
    end_slot: int = 24,
    slot_seconds: float = 3600,
    day: str = f"{DAY}T00:00:00",
    first_slot_fraction: float = 1.0,
) -> list[float]:
    """Margin of a 10 kWh battery between 10 and 90 % [Wh]."""
    return reserve_load_margin_wh(
        windows=windows,
        reserve_percent=reserve,
        min_soc_percent=10.0,
        max_soc_percent=90.0,
        capacity_wh=CAPACITY_WH,
        slot0_datetime=to_datetime(day, in_timezone=BERLIN),
        start_slot=start_slot,
        end_slot=end_slot,
        slot_seconds=slot_seconds,
        first_slot_fraction=first_slot_fraction,
    )


def _forecasts(prices: list[float], per_hour: int = 1) -> dict[str, Any]:
    """Hourly prices from local midnight on the grid, no PV and a constant load."""
    slots = len(prices) * per_hour
    return {
        "pv_forecast_wh": [0.0] * slots,
        "total_load": [LOAD_W / per_hour] * slots,
        "electricity_price_per_wh": [price for price in prices for _ in range(per_hour)],
        "feed_in_tariff_per_wh": [0.00007] * slots,
    }


async def _task(
    config_eos: ConfigEOS,
    battery: dict[str, Any],
    *,
    soc: float = 10.0,
    start: str = f"{DAY}T00:00:00+01:00",
    interval: int = 3600,
    prices: list[float] = NIGHT_PRICES,
    extra: Optional[dict[str, Any]] = None,
) -> Any:
    devices = {
        "batteries": {"storage": {**BATTERY, **battery}},
        "inverters": {"inverter": INVERTER},
    }
    return await resolve_task(
        config_eos,
        devices,
        {"storage": soc},
        interval=interval,
        horizon=24,
        forecasts=_forecasts(prices, 3600 // interval),
        start=start,
        extra=extra,
    )


class TestReserveLoadMarginWh:
    """The margin per slot (pure function)."""

    def test_the_reserve_energy_is_spread_evenly_over_the_window(self) -> None:
        """50 % with a minimum of 10 % of 10 kWh are 4 kWh; 06:00-22:00 are 16 hours."""
        margin = _margin(default_reserve_time_windows())
        assert margin[:6] == [0.0] * 6 and margin[22:] == [0.0] * 2
        assert margin[6:22] == pytest.approx([250.0] * 16)
        assert sum(margin) == pytest.approx(4000.0)

    def test_a_quarter_hour_slot_carries_a_quarter_of_the_hour(self) -> None:
        margin = _margin(default_reserve_time_windows(), end_slot=96, slot_seconds=900)
        assert margin[24:88] == pytest.approx([62.5] * 64)
        assert sum(margin) == pytest.approx(4000.0)

    def test_a_window_that_has_begun_carries_no_margin(self) -> None:
        """A run at 14:00 for 24 hours: nothing for today, tomorrow's window until 14:00."""
        margin = _margin(default_reserve_time_windows(), start_slot=14, end_slot=38)
        assert margin[:16] == [0.0] * 16
        assert margin[16:] == pytest.approx([250.0] * 8)

    def test_a_window_begins_with_its_first_moment(self) -> None:
        """At 06:00 sharp the window has begun; a minute earlier it is still ahead."""
        window = default_reserve_time_windows()
        assert sum(_margin(window, start_slot=6, end_slot=24)) == 0.0
        before = _margin(window, start_slot=5, end_slot=24, first_slot_fraction=1 / 60)
        assert sum(before) == pytest.approx(4000.0)

    @pytest.mark.parametrize(
        ("start_time", "duration", "expected"),
        [
            # Half of slot 6: the whole reserve in that slot, not twice.
            ("06:00", "30 minutes", {6: 4000.0}),
            # Slot 6 and half of slot 7.
            ("06:00", "90 minutes", {6: 4000.0 * 2 / 3, 7: 4000.0 / 3}),
            # Starts after the slot does.
            ("06:15", "45 minutes", {6: 4000.0}),
            (
                "17:30",
                "210 minutes",
                {17: 4000.0 / 7, 18: 8000.0 / 7, 19: 8000.0 / 7, 20: 8000.0 / 7},
            ),
        ],
    )
    def test_a_slot_carries_the_share_of_the_time_it_overlaps_the_window(
        self, start_time: str, duration: str, expected: dict[int, float]
    ) -> None:
        """A window off the slot boundaries still stands for the reserve exactly once."""
        margin = _margin(_windows({"start_time": start_time, "duration": duration}))
        assert {slot: value for slot, value in enumerate(margin) if value > 0.0} == pytest.approx(
            expected
        )

    def test_a_window_that_begins_inside_the_current_slot(self) -> None:
        """06:30 for 16 hours on hourly slots: ahead at 06:15, begun at 06:45."""
        window = _windows({"start_time": "06:30", "duration": "16 hours"})
        ahead = _margin(window, start_slot=6, end_slot=24, first_slot_fraction=0.75)
        assert ahead[:2] == pytest.approx([125.0, 250.0])
        assert sum(ahead) == pytest.approx(4000.0)
        assert sum(_margin(window, start_slot=6, end_slot=24, first_slot_fraction=0.25)) == 0.0

    def test_a_window_over_midnight_keeps_its_share_per_hour(self) -> None:
        """22:00 for 8 hours: the hours after midnight belong to the window of the day before.

        The night that is running at midnight has begun and carries nothing.
        """
        margin = _margin(_windows({"start_time": "22:00", "duration": "8 hours"}), end_slot=48)
        inside = [slot for slot, value in enumerate(margin) if value > 0.0]
        assert inside == [22, 23, 24, 25, 26, 27, 28, 29, 46, 47]
        assert [margin[slot] for slot in inside] == pytest.approx([500.0] * 10)

    def test_every_occurrence_of_a_window_stands_for_the_reserve_once(self) -> None:
        """Two windows of eight hours plan twice the energy of one window of sixteen."""
        halves = _windows(
            {"start_time": "06:00", "duration": "8 hours"},
            {"start_time": "14:00", "duration": "8 hours"},
        )
        assert _margin(halves)[6:22] == pytest.approx([500.0] * 16)

    def test_the_value_of_a_window_sets_its_own_reserve(self) -> None:
        """The first window that covers a slot applies, as for the reserve itself."""
        windows = _windows(
            {"start_time": "06:00", "duration": "4 hours", "value": 30},
            {"start_time": "06:00", "duration": "16 hours"},
        )
        margin = _margin(windows)
        # 30 % are 2 kWh over 4 hours, 50 % are 4 kWh over 16 hours.
        assert margin[6:10] == pytest.approx([500.0] * 4)
        assert margin[10:22] == pytest.approx([250.0] * 12)

    def test_windows_that_meet_inside_a_slot_keep_their_share_of_it(self) -> None:
        """30 % until 08:30 and 50 % from then on: slot 8 carries half an hour of each."""
        windows = _windows(
            {"start_time": "06:00", "duration": "150 minutes", "value": 30},
            {"start_time": "08:30", "duration": "810 minutes"},
        )
        margin = _margin(windows)
        assert margin[8] == pytest.approx(2000.0 / 2.5 / 2 + 4000.0 / 13.5 / 2)
        assert sum(margin) == pytest.approx(6000.0)

    def test_no_margin_without_a_reserve_or_at_the_minimum_soc(self) -> None:
        assert sum(_margin(default_reserve_time_windows(), None)) == 0.0
        assert sum(_margin(default_reserve_time_windows(), 10.0)) == 0.0
        # A reserve below the minimum SoC of the resolved battery counts as the minimum.
        assert sum(_margin(default_reserve_time_windows(), 5.0)) == 0.0

    def test_the_reserve_is_kept_within_the_soc_range(self) -> None:
        """A reserve above the maximum SoC of 90 % counts as 90 %: 8 kWh over 16 hours."""
        margin = _margin(default_reserve_time_windows(), 98.0)
        assert margin[6:22] == pytest.approx([500.0] * 16)

    def test_the_margin_follows_local_time_across_the_daylight_saving_change(self) -> None:
        """On the 25 h day of the autumn change 06:00 local is 7 h after midnight."""
        margin = _margin(
            default_reserve_time_windows(), end_slot=25, day="2026-10-25T00:00:00+02:00"
        )
        assert [slot for slot, value in enumerate(margin) if value > 0.0] == list(range(7, 23))
        assert sum(margin) == pytest.approx(4000.0)

    @pytest.mark.parametrize(
        ("day", "hours"),
        [("2027-03-27", 7), ("2027-10-30", 9), ("2027-11-20", 8)],
        ids=["spring", "autumn", "no change"],
    )
    def test_a_night_with_a_clock_change_stands_for_the_reserve_once(
        self, day: str, hours: int
    ) -> None:
        """22:00 to 06:00 lasts 7, 9 or 8 hours; the reserve is spread over what it lasts."""
        night = _windows({"start_time": "22:00", "end_time": "06:00", "duration": "0 hours"})
        margin = _margin(night, day=f"{day}T12:00:00")
        inside = [value for value in margin if value > 0.0]
        assert inside == pytest.approx([4000.0 / hours] * hours)


class TestReserveModeSetting:
    """The setting ``reserve_mode``."""

    def test_the_reserve_mode_is_window_by_default(self) -> None:
        """Guard test: the reserve keeps its behaviour unless the mode is set."""
        assert BatteriesCommonSettings(device_id="storage").reserve_mode == "window"

    def test_rejects_an_unknown_reserve_mode(self) -> None:
        with pytest.raises(ValidationError):
            BatteriesCommonSettings.model_validate({"device_id": "storage", "reserve_mode": "x"})


class TestLoadMarginProblem:
    """The planning problem of a request with the mode."""

    @pytest.mark.asyncio
    async def test_the_margin_reaches_the_load_of_the_problem(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        problem = (await _task(config_eos, MARGIN)).problem
        # 200 W of forecast load, and 4 kWh over the 16 hours of the default window on top.
        expected = [200.0] * 6 + [450.0] * 16 + [200.0] * 2
        assert np.asarray(problem.load_wh) == pytest.approx(expected)
        assert np.asarray(problem.load_margin_wh) == pytest.approx(
            [0.0] * 6 + [250.0] * 16 + [0.0] * 2
        )

    @pytest.mark.asyncio
    async def test_the_battery_has_no_floor_and_the_objective_no_reserve(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task = await _task(config_eos, MARGIN)
        assert task.problem.batteries[0].discharge_floor_pct is None
        assert task.objective.reserve_targets == (None,)
        outcome = run_planning(task)
        assert "reserve_penalty_eur" not in outcome.solution.objective

    @pytest.mark.asyncio
    async def test_a_run_before_the_window_reduces_only_the_forecast_of_the_current_slot(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A run at 05:30 on hourly slots: half of the load of slot 0, the window from slot 1."""
        problem = (await _task(config_eos, MARGIN, start=f"{DAY}T05:30:00+01:00")).problem
        assert problem.load_wh[:2] == pytest.approx([100.0, 450.0])
        assert problem.load_margin_wh[:2] == pytest.approx([0.0, 250.0])

    @pytest.mark.asyncio
    async def test_a_run_inside_the_window_plans_the_forecast(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A run at 10:30: today's window has begun; tomorrow's starts in slot 20."""
        problem = (await _task(config_eos, MARGIN, start=f"{DAY}T10:30:00+01:00")).problem
        assert problem.load_wh[:20] == pytest.approx([100.0] + [200.0] * 19)
        assert problem.load_wh[20:] == pytest.approx([450.0] * 4)

    @pytest.mark.asyncio
    async def test_quarter_hour_slots_carry_a_quarter_of_the_hour(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        problem = (await _task(config_eos, MARGIN, interval=900)).problem
        assert problem.load_margin_wh[24:88] == pytest.approx([62.5] * 64)
        assert problem.load_wh[24:88] == pytest.approx([112.5] * 64)

    @pytest.mark.asyncio
    async def test_the_mode_is_ignored_for_a_vehicle(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        devices = {
            "batteries": {"storage": {**BATTERY, **NO_RESERVE}},
            "inverters": {"inverter": INVERTER},
            "electric_vehicles": {"car": {**BATTERY, **MARGIN}},
        }
        task = await resolve_task(
            config_eos,
            devices,
            {"storage": 10, "car": 50},
            forecasts=_forecasts(NIGHT_PRICES),
            start=f"{DAY}T00:00:00+01:00",
        )
        assert len(task.problem.vehicles) == 1
        assert task.problem.load_margin_wh.size == 0

    @pytest.mark.asyncio
    async def test_the_margin_of_two_batteries_adds_up(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        devices = {
            "batteries": {
                "storage": {**BATTERY, **MARGIN},
                "storage2": {**BATTERY, **MARGIN, "reserve_soc_percentage": 30},
            },
            "inverters": {
                "inverter": INVERTER,
                "inverter2": {**INVERTER, "battery_id": "storage2"},
            },
        }
        task = await resolve_task(
            config_eos,
            devices,
            {"storage": 10, "storage2": 10},
            forecasts=_forecasts(NIGHT_PRICES),
            start=f"{DAY}T00:00:00+01:00",
        )
        # 4 kWh and 2 kWh over 16 hours on top of 200 W.
        assert np.asarray(task.problem.load_wh)[6:22] == pytest.approx([575.0] * 16)

    @pytest.mark.asyncio
    async def test_no_margin_without_a_window_in_the_horizon(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        outside = {"windows": [{"start_time": "06:00", "duration": "1 hour", "date": "2027-01-01"}]}
        problem = (await _task(config_eos, {**MARGIN, "reserve_soc_time_windows": outside})).problem
        assert np.asarray(problem.load_wh) == pytest.approx([200.0] * 24)
        assert problem.load_margin_wh.size == 0

    @pytest.mark.asyncio
    async def test_the_window_mode_plans_without_a_margin(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Guard test: the reserve of the default mode stays a floor, the load is the forecast.

        Also after a request with the margin in the same configuration.
        """
        assert (await _task(config_eos, MARGIN)).problem.load_margin_wh.size == 24
        problem = (await _task(config_eos, WINDOW)).problem
        assert np.asarray(problem.load_wh) == pytest.approx([200.0] * 24)
        assert problem.load_margin_wh.size == 0
        assert problem.batteries[0].discharge_floor_pct is not None

    @pytest.mark.asyncio
    async def test_the_terminal_value_follows_the_forecast_without_the_margin(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Without a tail the value of the energy left is derived from the planned horizon.

        The margin is no consumption to expect after the horizon, so the curve is that of the
        forecast.
        """
        no_tail = {
            "optimization": {
                "algorithm": "OHMRAKEL42",
                "genetic": {
                    **AUTO_TERMINAL_VALUE["optimization"]["genetic"],
                    "tail_horizon_hours": 0,
                },
            }
        }
        curves = []
        for battery in (MARGIN, NO_RESERVE):
            task = await _task(config_eos, battery, extra=no_tail)
            curves.append(Objective(task.problem, task.objective).curve)
        with_margin, forecast = curves
        assert not with_margin.empty
        assert with_margin.residual_energy_wh == pytest.approx(forecast.residual_energy_wh)
        assert with_margin.energy_wh == pytest.approx(forecast.energy_wh)
        assert with_margin.value_eur == pytest.approx(forecast.value_eur)

    @pytest.mark.asyncio
    async def test_rejects_a_margin_series_of_another_length_or_below_zero(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        problem = (await _task(config_eos, NO_RESERVE)).problem
        with pytest.raises(ValueError, match="load_margin_wh"):
            dataclasses.replace(problem, load_margin_wh=np.full(23, 100.0))
        with pytest.raises(ValueError, match="load_margin_wh"):
            dataclasses.replace(problem, load_margin_wh=np.full(24, -1.0))


def _grid_charge_wh(outcome: Any, first: int = 0, last: Optional[int] = None) -> float:
    return float(outcome.result.battery_grid_charge_ac_wh[0, first:last].sum())


class TestLoadMarginPlan:
    """The plan of one run with the mode."""

    @pytest.mark.asyncio
    async def test_the_reserve_is_charged_in_the_cheap_night(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The night charge covers the forecast load and the margin of the day."""
        without = run_planning(await _task(config_eos, NO_RESERVE))
        margin = run_planning(await _task(config_eos, MARGIN))
        # About 4 kWh more into the battery, all of it at the night price.
        assert _grid_charge_wh(margin) - _grid_charge_wh(without) > 3500.0
        assert _grid_charge_wh(margin, 5) == 0.0 and _grid_charge_wh(without, 5) == 0.0

    @pytest.mark.asyncio
    async def test_a_flat_price_charges_nothing_for_the_margin(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Buying earlier at the same price only adds the losses."""
        outcome = run_planning(await _task(config_eos, MARGIN, prices=FLAT_PRICES))
        assert _grid_charge_wh(outcome) == 0.0

    @pytest.mark.asyncio
    async def test_no_window_slot_is_held_while_the_battery_covers_load_and_margin(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A reserve of 30 % (2 kWh) and the forecast load of the day fit into the battery.

        The plan holds a battery only where its energy does not last for all slots of a price;
        a reserve it cannot provide for has that effect like any load above the capacity.
        """
        outcome = run_planning(await _task(config_eos, {**MARGIN, "reserve_soc_percentage": 30}))
        soc_pct = outcome.result.soc_wh[0] / CAPACITY_WH * 100.0
        # The night charge covers the day: the battery is not at its minimum in the window.
        assert soc_pct[6] > 60.0 and min(soc_pct[6:22]) > 10.5
        assert all(outcome.plan.battery_discharge_limit[0, 6:22] > 0.0)

    @pytest.mark.asyncio
    async def test_a_battery_short_of_the_margin_is_not_held_in_the_running_window(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """45 % at 10:00 cover the forecast until the night, but not 3 kWh of margin on top.

        The window has begun, so the plan keeps no energy back for it: the battery discharges
        in every slot until 22:00. Tomorrow's window is in the horizon and is charged for in
        the night.
        """
        outcome = run_planning(
            await _task(config_eos, MARGIN, soc=45.0, start=f"{DAY}T10:00:00+01:00")
        )
        assert sum(outcome.task.problem.load_margin_wh) == pytest.approx(1000.0)
        assert all(outcome.plan.battery_discharge_limit[0, :12] > 0.0)
        assert outcome.result.grid_import_wh[:12] == pytest.approx([0.0] * 12, abs=1.0)

    @pytest.mark.asyncio
    async def test_a_used_reserve_is_not_refilled_at_the_day_price(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """A run at 15:00 with an empty battery: nothing is bought at the day price."""
        outcome = run_planning(await _task(config_eos, MARGIN, start=f"{DAY}T15:00:00+01:00"))
        day_slots = 9  # 15:00 ... 24:00 at the day price
        assert _grid_charge_wh(outcome, 0, day_slots) == 0.0


@dataclasses.dataclass
class Day:
    """What a day really cost and how the battery was used."""

    cost_eur: float = 0.0
    final_soc_pct: float = 10.0
    day_price_import_wh: float = 0.0
    day_price_charge_wh: float = 0.0

    @property
    def net_eur(self) -> float:
        """Cost less the energy left above the minimum SoC at the night price [EUR]."""
        left_wh = (self.final_soc_pct - 10.0) / 100.0 * CAPACITY_WH
        return self.cost_eur - left_wh * NIGHT_EUR_PER_WH


async def _day(
    config_eos: ConfigEOS,
    battery: dict[str, Any],
    unexpected_wh: Optional[dict[int, float]] = None,
    *,
    first_hour: int = 0,
    soc: float = 10.0,
) -> Day:
    """Plan every hour until midnight and run the first slot against the real load.

    Each run plans from the state of charge the hour before really ended with. The real load is
    the forecast of 200 W plus the unexpected consumption of that hour.
    """
    midnight = to_datetime(f"{DAY}T00:00:00", in_timezone=BERLIN)
    previous = None
    day = Day()
    for hour in range(first_hour, 24):
        task = await _task(
            config_eos,
            battery,
            soc=soc,
            start=midnight.add(hours=hour).isoformat(),
            extra=AUTO_TERMINAL_VALUE,
        )
        outcome = run_planning(task, previous)
        real = np.asarray(outcome.task.problem.load_wh, dtype=float).copy()
        real[0] = LOAD_W + (unexpected_wh or {}).get(hour, 0.0)
        reality = dataclasses.replace(
            outcome.task.problem, load_wh=real, load_margin_wh=np.zeros(0)
        )
        result = simulate(reality, outcome.plan)
        day.cost_eur += float(result.cost_eur[0] - result.revenue_eur[0])
        if hour >= 5:
            day.day_price_import_wh += float(result.grid_import_wh[0])
            day.day_price_charge_wh += float(result.battery_grid_charge_ac_wh[0, 0])
        previous = warm_start_of(outcome.task, outcome.plan)
        soc = float(result.soc_wh[0, 1] / CAPACITY_WH * 100.0)
    day.final_soc_pct = soc
    return day


class TestLoadMarginDay:
    """A day planned every hour and run against the real load.

    A cheap night until 05:00 and an expensive day, no PV, 200 W of forecast load, a 10 kWh
    battery that starts empty, a reserve of 50 % (4 kWh) from 06:00 to 22:00, the terminal value
    as configured by default. Each day takes 24 planning runs.
    """

    @pytest.mark.asyncio
    async def test_unexpected_consumption_is_covered_from_the_night_charge(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """2 kWh more at 15:00: without a reserve they are missing in the evening."""
        unexpected = {15: 2000.0}
        without = await _day(config_eos, NO_RESERVE, unexpected)
        margin = await _day(config_eos, MARGIN, unexpected)
        # Without a reserve the evening is imported at the day price; with the margin nothing.
        assert without.day_price_import_wh > 1000.0
        assert margin.day_price_import_wh == pytest.approx(0.0, abs=1.0)
        assert margin.day_price_charge_wh == 0.0
        assert margin.net_eur < without.net_eur - 0.05

    @pytest.mark.asyncio
    async def test_a_day_as_forecast_keeps_the_reserve_bought_at_the_night_price(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Nothing unexpected: the battery covers the day and the reserve stays in it."""
        margin = await _day(config_eos, MARGIN)
        assert margin.day_price_import_wh == pytest.approx(0.0, abs=1.0)
        assert margin.day_price_charge_wh == 0.0
        assert margin.final_soc_pct > 45.0

    @pytest.mark.asyncio
    async def test_a_battery_that_enters_the_window_short_is_used_up_as_without_a_reserve(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """40 % at 06:00 are less than the forecast of the day: nothing is kept back.

        Every run inside the window plans the forecast, so the battery covers the consumption
        until it is empty instead of holding energy for a margin.
        """
        margin = await _day(config_eos, MARGIN, first_hour=6, soc=40.0)
        assert margin.final_soc_pct == pytest.approx(10.0, abs=1.0)
        assert margin.day_price_charge_wh == 0.0
