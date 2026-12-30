"""The forecast tail after the control horizon and the value it gives to stored energy.

The lookahead values every state of charge at the end of the control horizon: free capacity and
stored energy both have a worth, within the power limits and losses of battery and inverter. Only
the gapless part of the forecasts is used, nothing is filled in. Daily appliances keep running in
the tail. The plan itself covers the control horizon only.
"""

from dataclasses import replace
from typing import Any, Optional
from unittest.mock import AsyncMock, Mock

import numpy as np
import pandas as pd
import pytest
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    INVERTER,
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS, SettingsEOSDefaults
from akkudoktoreos.devices.appliancescheduling import (
    ApplianceTimes,
    estimate_daily_load,
    plan_appliance,
)
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.optimization.forecast import (
    ForecastCoverageError,
    ForecastCoverageWindow,
    bounded_forecast_array,
)
from akkudoktoreos.optimization.kernel import (
    GridConnection,
    Plan,
    PlanningProblem,
    simulate,
)
from akkudoktoreos.optimization.objective import (
    Objective,
    ObjectiveSettings,
    TerminalValueSettings,
)
from akkudoktoreos.optimization.planner import run_planning
from akkudoktoreos.optimization.request.grid import (
    Forecasts,
    build_time_grid,
    slice_forecasts,
)
from akkudoktoreos.optimization.request.task import PlanningTask
from akkudoktoreos.optimization.search import DeviceSearch
from akkudoktoreos.optimization.solution import build_outcome, terminal_value_of
from akkudoktoreos.optimization.tailvalue import build_tail_value_curve, tail_plan
from akkudoktoreos.optimization.terminalvalue import ValueCurve, combine_batteries
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration

BERLIN = "Europe/Berlin"
START = "2026-09-05T00:00:00+02:00"


def battery(power_w: float = 1000.0, efficiency: float = 1.0, lcos: float = 0.0) -> StorageParams:
    """Return a half full battery of 1 kWh."""
    return StorageParams(
        capacity_wh=1000.0,
        initial_soc_pct=50.0,
        charging_efficiency=efficiency,
        discharging_efficiency=efficiency,
        max_charge_power_w=power_w,
        max_discharge_power_w=power_w,
        lcos_per_kwh=lcos,
        charge_rates=(0.0, 0.5, 1.0),
    )


def tail_curve(
    prices: tuple[float, ...] = (-0.1, 0.3),
    tariffs: tuple[float, ...] = (0.0, 0.3),
    *,
    direct: bool = True,
    load: Optional[list[float]] = None,
    pv: Optional[list[float]] = None,
    continuation: Optional[ValueCurve] = None,
    inverter: Optional[InverterParams] = None,
    options: Optional[dict[str, Any]] = None,
    **battery_settings: float,
) -> ValueCurve:
    """Return the curve of a tail of hourly slots with prices in EUR/kWh."""
    levels = {"charge_rates": [0.5, 1.0], "export_rates": [1.0], "direct_marketing": direct}
    return build_tail_value_curve(
        battery=battery(**battery_settings),
        inverter=inverter or InverterParams(max_power_w=5000.0),
        slot_duration_h=1.0,
        prices_per_wh=np.array(prices) / 1000,
        load_wh=np.zeros(len(prices)) if load is None else np.array(load),
        pv_wh=np.zeros(len(prices)) if pv is None else np.array(pv),
        feed_in_per_wh=np.array(tariffs) / 1000,
        continuation=continuation or ValueCurve(),
        **{**levels, **(options or {})},
    )


def test_combined_efficiency_requires_matching_interpolation_per_direction() -> None:
    """The first battery must not decide how a mixed pool interpolates a shared curve."""
    curve = ((0.0, 0.8), (0.1, 0.94), (1.0, 0.98))
    mapped = replace(
        battery(efficiency=0.9),
        charging_efficiency_curve=curve,
        discharging_efficiency_curve=curve,
        interpolate_charge_efficiency=True,
        interpolate_discharge_efficiency=True,
    )
    inverters = tuple(InverterParams(max_power_w=1000.0, battery_index=i) for i in range(2))
    for mixed_charge in (True, False):
        other = replace(
            mapped,
            interpolate_charge_efficiency=not mixed_charge,
            interpolate_discharge_efficiency=mixed_charge,
        )
        for pair in ((mapped, other), (other, mapped)):
            combined, _ = combine_batteries(pair, inverters)
            assert combined.charging_efficiency_curve == (None if mixed_charge else curve)
            assert combined.discharging_efficiency_curve == (curve if mixed_charge else None)
            assert combined.interpolate_charge_efficiency is not mixed_charge
            assert combined.interpolate_discharge_efficiency is mixed_charge


class TestValueOfStoredEnergy:
    """The value per state of charge at the start of the tail."""

    def test_passive_losses_continue_below_the_discharge_floor(self) -> None:
        curve = build_tail_value_curve(
            battery=replace(battery(), min_soc_pct=20.0, standby_power_w=50.0),
            inverter=InverterParams(max_power_w=5000.0),
            slot_duration_h=1.0,
            prices_per_wh=np.full(2, 0.0003),
            load_wh=np.zeros(2),
            pv_wh=np.zeros(2),
            feed_in_per_wh=np.zeros(2),
            continuation=ValueCurve(),
            charge_rates=[],
            export_rates=[],
            direct_marketing=False,
        )
        first, second = tail_plan(curve, 0.0, 24.0)
        assert first.soc_start_percentage == pytest.approx(20.0)
        assert second.soc_start_percentage == pytest.approx(15.0)
        assert second.soc_end_percentage == pytest.approx(10.0)

    def test_an_empty_battery_can_earn(self) -> None:
        """Charging 1 kWh earns 0.10 EUR, selling it one hour later 0.30 EUR."""
        curve = tail_curve()
        assert curve.value(0) == pytest.approx(0.4)
        assert curve.operating_eur[0] == pytest.approx(0.4)
        assert curve.continuation_eur[0] == pytest.approx(0.0)
        # Every stored kWh takes the place of one that is paid for being charged.
        assert curve.value(500) == pytest.approx(0.35)
        assert curve.value(1000) == pytest.approx(0.3)

    def test_the_order_of_the_prices_counts(self) -> None:
        """First expensive, then negative: only the charging in the second hour earns."""
        reverse = tail_curve(prices=(0.3, -0.1), tariffs=(0.3, 0.0))
        assert reverse.value(0) == pytest.approx(0.1)
        assert tail_curve().value(0) > reverse.value(0)

    def test_power_limits_bound_the_earnings(self) -> None:
        # 100 W of the battery or 50 W of the inverter for one hour at 1 EUR/kWh.
        sale: dict[str, Any] = {"prices": (1.0,), "tariffs": (1.0,)}
        assert tail_curve(**sale, power_w=100.0).value(1000) == pytest.approx(0.1)
        narrow = InverterParams(max_power_w=50.0)
        assert tail_curve(**sale, inverter=narrow).value(1000) == pytest.approx(0.05)
        # 100 Wh instead of 1000 Wh from the grid: 0.01 EUR and then 0.03 EUR.
        limited = InverterParams(max_power_w=5000.0, max_ac_charge_power_w=100.0)
        assert tail_curve(inverter=limited).value(0) == pytest.approx(0.04)

    def test_losses_and_storage_cost_reduce_the_earnings(self) -> None:
        ideal = tail_curve(prices=(0.1, 0.3))
        assert ideal.value(0) == pytest.approx(0.2)
        # 1 kWh for 0.10 EUR gives 0.8 * 0.8 kWh, sold for 0.192 EUR.
        lossy = tail_curve(prices=(0.1, 0.3), efficiency=0.8)
        assert lossy.value(0) == pytest.approx(0.092)
        # A price difference of 0.20 EUR/kWh does not pay for 0.25 EUR/kWh.
        assert tail_curve(prices=(0.1, 0.3), lcos=0.25).value(0) == pytest.approx(0.0)

    def test_without_direct_marketing_the_battery_does_not_export(self) -> None:
        assert tail_curve(prices=(0.1, 0.3), direct=False).value(0) == pytest.approx(0.0)

    def test_without_grid_charging_negative_prices_earn_nothing(self) -> None:
        unit = InverterParams(max_power_w=5000.0, ac_to_dc_efficiency=0.0)
        curve = tail_curve(prices=(-1.0, 1.0), tariffs=(0.0, 1.0), inverter=unit)
        assert curve.value(0) == pytest.approx(0.0)

    def test_pv_surplus_serves_the_later_load(self) -> None:
        series: dict[str, Any] = {
            "prices": (0.2, 0.3),
            "tariffs": (0.0, 0.0),
            "load": [0.0, 1000.0],
            "direct": False,
        }
        assert tail_curve(**series, pv=[1000.0, 0.0]).value(0) == pytest.approx(0.0)
        # Without PV the energy has to be bought, at best for 0.20 EUR.
        assert tail_curve(**series).value(0) == pytest.approx(-0.2)

    def test_the_value_after_the_tail_is_kept(self) -> None:
        after = ValueCurve(energy_wh=np.array([0.0, 1000.0]), value_eur=np.array([0.0, 0.2]))
        curve = tail_curve(prices=(0.5,), tariffs=(0.0,), continuation=after)
        assert curve.value(1000) == pytest.approx(0.2)
        assert curve.operating_eur[-1] == pytest.approx(0.0)
        assert curve.continuation_eur[-1] == pytest.approx(0.2)

    def test_the_import_limit_also_holds_in_the_tail(self) -> None:
        """A refill for the expensive hour would import 2 kW where only 1 kW is allowed."""
        series: dict[str, Any] = {
            "prices": (0.01, 0.6),
            "tariffs": (0.0, 0.0),
            "load": [1000.0, 1000.0],
            "direct": False,
        }
        free = tail_curve(**series)
        assert free.value(1000) - free.value(0) == pytest.approx(0.01)
        limit = {"grid_import_limit_w": 1000.0, "import_excess_eur_per_wh": 0.01}
        limited = tail_curve(**series, options=limit)
        assert limited.value(1000) == pytest.approx(-0.01)
        assert limited.value(1000) - limited.value(0) == pytest.approx(0.6)
        plan = tail_plan(limited, 1000.0, 24.0)
        assert [slot.grid_import_wh for slot in plan] == pytest.approx([1000.0, 0.0])
        assert [slot.slot_value_euro for slot in plan] == pytest.approx([-0.01, 0.0])

    @pytest.mark.parametrize(("limit_w", "imported"), [(None, 0.0), (1000.0, 1000.0)])
    def test_the_plan_keeps_energy_that_the_limit_would_not_let_it_refill(
        self, limit_w: Optional[float], imported: float
    ) -> None:
        """1 kWh serves the load now (0.20 EUR/kWh) or the hour after the next (0.60 EUR/kWh)."""
        full = replace(battery(), initial_soc_pct=100.0)
        problem = PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.zeros(1),
            load_wh=np.array([1000.0]),
            import_price_per_wh=np.array([2e-4]),
            feed_in_tariff_per_wh=np.zeros(1),
            batteries=(full,),
            inverters=(InverterParams(5000.0, 0, max_ac_charge_power_w=5000.0),),
            grid=GridConnection(import_limit_w=limit_w),
            tail_pv_wh=np.zeros(2),
            tail_load_wh=np.full(2, 1000.0),
            tail_import_price_per_wh=np.array([1e-5, 6e-4]),
            tail_feed_in_tariff_per_wh=np.zeros(2),
        )
        terminal = TerminalValueSettings(mode="AUTO", lookahead=True, window_slots=1)
        objective = Objective(problem, ObjectiveSettings(terminal_value=terminal))
        plan = DeviceSearch(problem, objective).solve().plan
        assert simulate(problem, plan).grid_import_wh == pytest.approx([imported], abs=1e-6)

    @pytest.mark.parametrize(("ceiling", "value"), [(1.0, 0.3), (0.5, 0.15), (0.0, 0.0)])
    def test_the_tail_discharges_at_the_highest_ceiling_of_the_battery(
        self, ceiling: float, value: float
    ) -> None:
        curve = tail_curve(
            prices=(0.3,),
            tariffs=(0.0,),
            load=[1000.0],
            direct=False,
            options={"discharge_limit": ceiling, "charge_rates": []},
        )
        assert curve.value(1000) - curve.value(0) == pytest.approx(value)
        (slot,) = tail_plan(curve, 1000.0, 24.0)
        assert slot.battery_discharge_wh == pytest.approx(1000.0 * ceiling)
        assert slot.discharge_allowed == int(ceiling > 0.0)

    @pytest.mark.parametrize("split", [False, True])
    def test_an_inverter_without_battery_carries_pv_in_the_tail(self, split: bool) -> None:
        """5 kW of PV reach house and grid through the 4 kW beside the 1 kW of the battery."""
        inverters = (InverterParams(1000.0, 0), InverterParams(4000.0, None))
        problem = PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.zeros(1),
            load_wh=np.zeros(1),
            import_price_per_wh=np.full(1, 3e-4),
            feed_in_tariff_per_wh=np.full(1, 1e-4),
            batteries=(battery(),),
            inverters=inverters if split else (InverterParams(5000.0, 0),),
            tail_pv_wh=np.array([5000.0]),
            tail_load_wh=np.zeros(1),
            tail_import_price_per_wh=np.full(1, 3e-4),
            tail_feed_in_tariff_per_wh=np.full(1, 1e-4),
        )
        terminal = TerminalValueSettings(mode="AUTO", lookahead=True, window_slots=1)
        curve = Objective(problem, ObjectiveSettings(terminal_value=terminal)).curve
        assert curve.operating_eur[-1] == pytest.approx(0.5)
        (slot,) = tail_plan(curve, 1000.0, 24.0)
        assert slot.grid_export_wh == pytest.approx(5000.0)

    def test_the_tail_plan_explains_the_value(self) -> None:
        """From empty: charge 1 kWh at -0.10 EUR, then export it at 0.30 EUR."""
        curve = tail_curve()
        plan = tail_plan(curve, 0.0, 24.0)
        assert [slot.hour_from_start for slot in plan] == [24.0, 25.0]
        assert [slot.action for slot in plan] == ["GRID_CHARGE", "BATTERY_EXPORT"]
        assert [slot.soc_start_percentage for slot in plan] == pytest.approx([0.0, 100.0])
        assert [slot.soc_end_percentage for slot in plan] == pytest.approx([100.0, 0.0])
        assert [slot.grid_import_wh for slot in plan] == pytest.approx([1000.0, 0.0])
        assert [slot.grid_export_wh for slot in plan] == pytest.approx([0.0, 1000.0])
        assert [slot.slot_value_euro for slot in plan] == pytest.approx([0.1, 0.3])


class TestForecastCoverage:
    """Control horizon of 24 h and a requested tail of 48 h; forecasts count from midnight."""

    @staticmethod
    def cut(
        series: dict[str, np.ndarray], interval: int = 3600, prediction_hours: int = 72
    ) -> Forecasts:
        """Cut the series to the control horizon and the effective tail."""
        start = to_datetime(START, in_timezone=BERLIN)
        grid = build_time_grid(
            interval_seconds=interval,
            horizon_hours=24,
            tail_horizon_hours=48,
            prediction_hours=prediction_hours,
            start=start,
            observation=start,
        )
        return slice_forecasts(
            grid, series["pv"], series["load"], series["prices"], series["tariffs"]
        )

    @staticmethod
    def series(count: int) -> dict[str, np.ndarray]:
        """Return four series of distinct values."""
        return {
            name: 1000.0 * number + np.arange(count)
            for number, name in enumerate(("pv", "load", "prices", "tariffs"), start=1)
        }

    def test_coverage_counts_each_series_from_the_run_start(self) -> None:
        start = to_datetime("2026-09-05T02:00:00+02:00", in_timezone=BERLIN)
        grid = build_time_grid(
            interval_seconds=3600,
            horizon_hours=4,
            tail_horizon_hours=2,
            prediction_hours=6,
            start=start,
            observation=start,
        )
        pv = np.array([np.nan, np.nan, 10, np.nan, 10, 10, 10, 10])
        load = np.array([np.nan, np.nan, 20, 20, 20, -1, np.inf])
        prices = np.full(8, -0.01)
        tariffs = np.full(6, -0.02)

        with pytest.raises(ForecastCoverageError, match="Missing or invalid PV") as caught:
            slice_forecasts(grid, pv, load, prices, tariffs)

        assert caught.value.coverage.control == ForecastCoverageWindow(4, 3, 3, 4, 4)
        assert caught.value.coverage.tail == ForecastCoverageWindow(2, 2, 0, 2, 0)

    @pytest.mark.parametrize(
        ("interval", "count", "prediction_hours", "tail_hours"),
        [
            (3600, 72, 72, 48),
            (3600, 52, 72, 28),
            (900, 52 * 4, 72, 28),
            # The forecast duration of the configuration ends before the requested tail.
            (3600, 36, 36, 12),
            (3600, 72, 36, 12),
        ],
    )
    def test_the_tail_ends_with_the_forecasts(
        self, interval: int, count: int, prediction_hours: int, tail_hours: int
    ) -> None:
        forecasts = self.cut(self.series(count), interval, prediction_hours)
        assert forecasts.control_slots == 24 * 3600 // interval
        assert forecasts.tail_slots == tail_hours * 3600 // interval

    @pytest.mark.parametrize("name", ["pv", "load", "prices", "tariffs"])
    def test_the_shortest_series_ends_the_tail(
        self, name: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        series = self.series(72)
        series[name] = series[name][:52]
        assert self.cut(series).tail_slots == 28
        assert "Tail forecast shortened" in caplog.text

    @pytest.mark.parametrize(
        ("name", "label"),
        [
            ("pv", "pv"),
            ("load", "load"),
            ("prices", "import price"),
            ("tariffs", "feed-in tariff"),
        ],
    )
    def test_the_tail_ends_at_the_first_gap(
        self, name: str, label: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Values after the gap are not used and the gap is not filled."""
        series = self.series(72)
        series[name][30] = np.nan
        forecasts = self.cut(series)
        assert forecasts.tail_slots == 6
        assert f"limited by {label}." in caplog.text
        for number, values in enumerate(
            (
                forecasts.pv_wh,
                forecasts.load_wh,
                forecasts.price_per_wh,
                forecasts.tariff_per_wh,
            ),
            start=1,
        ):
            np.testing.assert_array_equal(values, 1000.0 * number + np.arange(30))

    @pytest.mark.parametrize(("name", "label"), [("pv", "pv"), ("load", "load")])
    def test_the_tail_ends_before_negative_energy(
        self, name: str, label: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        series = self.series(72)
        series[name][30] = -1000.0
        assert self.cut(series).tail_slots == 6
        assert f"limited by {label}." in caplog.text

    @pytest.mark.parametrize("name", ["prices", "tariffs"])
    def test_negative_prices_are_valid_in_the_tail(self, name: str) -> None:
        series = self.series(72)
        series[name][30] = -1000.0
        assert self.cut(series).tail_slots == 48

    @pytest.mark.asyncio
    async def test_provider_values_are_not_extrapolated(self) -> None:
        """Two hourly values cover eight of twelve slots of 15 minutes."""
        start = to_datetime("2026-09-05T00:00:00Z")
        series = pd.Series([1.0, 2.0], index=pd.date_range(start=start, periods=2, freq="h"))
        values = await bounded_forecast_array(
            Mock(key_to_raw_series=AsyncMock(return_value=series)),
            key="price",
            start_datetime=start,
            end_datetime=start.add(hours=3),
            interval=to_duration("15 minutes"),
        )
        np.testing.assert_array_equal(values, [1.0] * 4 + [2.0] * 4 + [np.nan] * 4)

    @pytest.mark.asyncio
    async def test_a_key_without_provider_stays_missing(self) -> None:
        start = to_datetime("2026-09-05T00:00:00Z")
        values = await bounded_forecast_array(
            Mock(key_to_raw_series=AsyncMock(side_effect=KeyError("price unavailable"))),
            key="price",
            start_datetime=start,
            end_datetime=start.add(hours=2),
            interval=to_duration("1 hour"),
        )
        np.testing.assert_array_equal(values, [np.nan, np.nan])

    @pytest.mark.parametrize(("prediction", "horizon"), [(48, 24), (48, 72)])
    def test_the_settings_accept_horizons_beyond_the_forecasts(
        self, prediction: int, horizon: int
    ) -> None:
        """The planning shortens the tail or names the missing forecast instead."""
        settings = SettingsEOSDefaults.model_validate(
            {
                "prediction": {"hours": prediction},
                "optimization": {"horizon_hours": horizon, "tail_horizon_hours": 48},
            }
        )
        settings.validate_optimization_horizons()
        assert settings.prediction.hours == prediction
        assert settings.optimization.horizon_hours == horizon
        assert settings.optimization.tail_horizon_hours == 48

    def test_the_default_horizons(self) -> None:
        settings = SettingsEOSDefaults()
        assert settings.prediction.hours == 48
        assert settings.optimization.tail_horizon_hours == 48

    def test_a_rejected_setting_leaves_the_configuration_unchanged(
        self, config_eos: ConfigEOS
    ) -> None:
        before = config_eos.model_dump_json()
        with pytest.raises(ValueError, match="hours"):
            config_eos.merge_settings_from_dict({"prediction": {"hours": -1}})
        assert config_eos.model_dump_json() == before


async def task_with_tail(
    config_eos: ConfigEOS,
    *,
    start: str = START,
    interval: int = 3600,
    horizon: int = 24,
    tail: int = 48,
    direct: bool = False,
    forecasts: Optional[dict[str, list[float]]] = None,
    devices: Optional[dict[str, Any]] = None,
    soc: Optional[dict[str, float]] = None,
    prediction_hours: Optional[int] = None,
) -> PlanningTask:
    """Resolve a task with the half full 1 kWh battery without losses.

    Without given forecasts the import price is 0.20 EUR/kWh and all other series are 0.
    """
    per_hour = 3600 // interval
    if forecasts is None:
        count = (horizon + tail + 24) * per_hour
        forecasts = {
            "pv_forecast_wh": [0.0] * count,
            "total_load": [0.0] * count,
            "electricity_price_per_wh": [0.0002] * count,
            "feed_in_tariff_per_wh": [0.0] * count,
        }
    task = await resolve_task(
        config_eos,
        {
            "batteries": {
                "bat1": {
                    "profile_adjustment": {"nominal_capacity_wh": 1000, "max_charge_power_w": 1000}
                }
            },
            "inverters": {"inv1": INVERTER},
            **(devices or {}),
        },
        {"bat1": 50, **(soc or {})},
        interval=interval,
        forecasts=forecasts,
        start=start,
        extra={
            "prediction": {"hours": prediction_hours or horizon + tail},
            "optimization": {
                "interval_sec": interval,
                "horizon_hours": horizon,
                "tail_horizon_hours": tail,
                "terminal_value_mode": "AUTO",
            },
            "feedintariff": {"direct_marketing_enabled": direct},
        },
    )
    problem = replace(
        task.problem,
        batteries=(battery(),),
        inverters=(InverterParams(max_power_w=5000.0),),
    )
    return replace(task, problem=problem)


def heater(**settings: Any) -> dict[str, Any]:
    """Return a daily water heater."""
    return {"home_appliances": {"heater": {"schedule_mode": "DAILY", **settings}}}


def night(start: str = "00:00", duration: str = "5 hours") -> dict[str, Any]:
    """Return the window of the only cycle of a day."""
    return {"windows": [{"start_time": start, "duration": duration, "value": 0}]}


class TestPlanWithTail:
    """The tail changes what the stored energy is worth, not the length of the plan."""

    def test_energy_below_one_floor_is_not_usable_by_another_battery(self) -> None:
        unit = replace(battery(), min_soc_pct=20.0, standby_power_w=1.0)
        problem = PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.zeros(4),
            load_wh=np.zeros(4),
            import_price_per_wh=np.full(4, 0.0003),
            feed_in_tariff_per_wh=np.zeros(4),
            batteries=(unit, unit),
            inverters=tuple(InverterParams(max_power_w=1000.0, battery_index=i) for i in range(2)),
            tail_pv_wh=np.zeros(4),
            tail_load_wh=np.full(4, 300.0),
            tail_import_price_per_wh=np.full(4, 0.0003),
            tail_feed_in_tariff_per_wh=np.zeros(4),
        )
        objective = Objective(
            problem,
            ObjectiveSettings(
                terminal_value=TerminalValueSettings(mode="AUTO", lookahead=True, window_slots=4)
            ),
        )
        floor = unit.min_soc_pct / 100.0 * unit.capacity_wh
        empty, split = (
            objective.terminal_credit(np.array(state))
            for state in ([floor, floor], [floor / 2, floor * 1.5])
        )
        assert split > empty

    @pytest.mark.asyncio
    async def test_control_handoff_preserves_energy_below_the_floor(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task = await task_with_tail(
            config_eos,
            horizon=1,
            tail=3,
            forecasts={
                "pv_forecast_wh": [0.0] * 4,
                "total_load": [0.0, 0.0, 1000.0, 0.0],
                "electricity_price_per_wh": [0.001, 0.0001, 0.0003, 0.0],
                "feed_in_tariff_per_wh": [0.0] * 4,
            },
        )
        problem = replace(
            task.problem,
            batteries=(
                replace(battery(), initial_soc_pct=20.0, min_soc_pct=20.0, standby_power_w=50.0),
            ),
        )
        settings = replace(
            task.objective,
            terminal_value=replace(
                task.objective.terminal_value,
                window_slots=1,
                tail_charge_rates=(0.5, 1.0),
            ),
        )
        task = replace(task, problem=problem, objective=settings)
        objective = Objective(problem, settings)
        plan = Plan.idle(problem)
        result = simulate(problem, plan)
        assert result.final_soc_wh == pytest.approx([150.0])
        assert objective.terminal_energy_wh(result.final_soc_wh) == 0.0
        credit = objective.terminal_credit(result.final_soc_wh)
        credit_at_floor = objective.terminal_credit(np.array([200.0]))
        assert credit_at_floor - credit == pytest.approx(0.015)
        assert objective.terminal_credit_many(np.array([[150.0], [200.0]])) == pytest.approx(
            [credit, credit_at_floor]
        )
        assert objective.evaluate(plan, result).terminal_value_eur == pytest.approx(credit)
        assert objective.evaluate_batch([plan]).terminal_value_eur == pytest.approx([credit])

        report = run_planning(task).solution.terminal_value
        assert report is not None
        assert report.battery_energy_wh == 0.0
        assert report.curve is not None and report.curve.energy_wh[0] == 0.0
        assert report.tail_plan[0].soc_start_percentage == pytest.approx(15.0)
        assert report.tail_plan[0].battery_charge_wh > 0.0
        assert report.credited_euro == pytest.approx(credit)
        assert report.tail_operating_euro + report.continuation_value_euro == pytest.approx(credit)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("battery_settings", "charge_rates", "ceiling"),
        [
            ({}, (1.0,), 1.0),
            (
                {"discharge_rates": [0.25, 0.5], "adapter_supports_discharge_limit": True},
                (1.0,),
                0.5,
            ),
            # No level of the 1 kW battery reaches its minimum power: no grid charging.
            (
                {
                    "profile_adjustment": {
                        "nominal_capacity_wh": 1000,
                        "max_charge_power_w": 1000,
                    },
                    "charge_rates": [0.1, 0.2],
                    "min_charge_power_w": 500,
                },
                (),
                1.0,
            ),
        ],
    )
    async def test_the_tail_has_the_levels_of_the_battery(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        battery_settings: dict[str, Any],
        charge_rates: tuple[float, ...],
        ceiling: float,
    ) -> None:
        adjustment = {"nominal_capacity_wh": 1000, "max_charge_power_w": 1000}
        devices = {"batteries": {"bat1": {"profile_adjustment": adjustment, **battery_settings}}}
        task = await task_with_tail(config_eos, devices=devices)
        terminal = task.objective.terminal_value
        assert terminal.tail_charge_rates[-1:] == charge_rates
        assert terminal.tail_discharge_limit == ceiling

    @pytest.mark.asyncio
    @pytest.mark.parametrize("interval", [3600, 900])
    @pytest.mark.parametrize("hour", [0, 10])
    async def test_controls_end_with_the_control_horizon(
        self, config_eos: ConfigEOS, fake_measurement: Any, interval: int, hour: int
    ) -> None:
        """Only the last control slot exports; the energy left after that slot is credited."""
        per_hour = 3600 // interval
        count = (hour + 72) * per_hour
        task = await task_with_tail(
            config_eos,
            start=f"2026-09-05T{hour:02}:00:00+02:00",
            interval=interval,
            direct=True,
            forecasts={
                "pv_forecast_wh": [0.0] * count,
                "total_load": [0.0] * count,
                "electricity_price_per_wh": [0.0002] * count,
                "feed_in_tariff_per_wh": [0.0001] * count,
            },
            devices={
                "electric_vehicles": {
                    "ev1": {
                        "profile_adjustment": {
                            "nominal_capacity_wh": 5000,
                            "max_charge_power_w": 1000,
                        }
                    }
                }
            },
            soc={"ev1": 0},
        )
        slots = 24 * per_hour
        assert task.problem.slots == slots
        plan = Plan.idle(task.problem)
        plan.battery_export[0, -1] = 1.0
        plan.battery_pv_charge[0, -1] = 0.0

        objective = Objective(task.problem, task.objective)
        result = simulate(task.problem, plan)
        breakdown = objective.evaluate(plan, result)
        report = terminal_value_of(
            task, breakdown, objective.terminal_energy_wh(result.final_soc_wh), objective.curve
        )
        outcome = build_outcome(
            task,
            plan,
            result,
            breakdown,
            breakdown,
            {},
            warm_started=False,
            terminal_value=report,
        )

        assert {name: len(values) for name, values in outcome.solution.controls.items()} == {
            "bat1_grid_charge": slots,
            "bat1_discharge_limit": slots,
            "bat1_pv_charge": slots,
            "bat1_export": slots,
            "ev1_charge": slots,
        }
        assert len(result.cost_eur) == slots
        assert len(outcome.optimization_solution.solution.to_dataframe()) == slots
        assert report is not None and report.mode == "TAIL"
        # 500 Wh less one slot of 1000 W.
        assert report.battery_energy_wh == pytest.approx(0.0 if interval == 3600 else 250.0)
        assert report.effective_tail_hours == 48
        assert report.credited_euro == pytest.approx(
            report.tail_operating_euro + report.continuation_value_euro
        )
        assert report.credited_euro == pytest.approx(breakdown.terminal_value_eur)
        assert report.tail_diagnostics is not None
        assert report.tail_diagnostics.slots == len(report.tail_plan) == 48 * per_hour
        assert report.tail_diagnostics.soc_grid_points == 101
        assert report.tail_plan[0].hour_from_start == 24
        assert report.curve is not None
        assert len(report.curve.operating_value_euro) == 101
        assert len(report.curve.continuation_value_euro) == 101

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("price", "energy_wh"), [(0.5, 500.0), (-1.0, 0.0)])
    async def test_the_tail_decides_the_final_state_of_charge(
        self, config_eos: ConfigEOS, fake_measurement: Any, price: float, energy_wh: float
    ) -> None:
        """One control hour with a tariff of 0.02 EUR/kWh, then two hours of tail.

        At 0.50 EUR/kWh the stored energy is kept for the last hour, which pays 0.30 EUR/kWh.
        At -1 EUR/kWh an empty battery earns 1 EUR per kWh it charges, so it is emptied first.
        """
        task = await task_with_tail(
            config_eos,
            horizon=1,
            tail=2,
            direct=True,
            forecasts={
                "pv_forecast_wh": [0.0] * 3,
                "total_load": [0.0] * 3,
                "electricity_price_per_wh": [0.0005, price / 1000, 0.0003],
                "feed_in_tariff_per_wh": [0.00002, 0.0, 0.0003],
            },
        )
        report = run_planning(task).solution.terminal_value
        assert report is not None
        assert report.battery_energy_wh == pytest.approx(energy_wh)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("horizon", [24, 48])
    async def test_the_energy_is_kept_for_a_load_after_the_control_horizon(
        self, config_eos: ConfigEOS, fake_measurement: Any, horizon: int
    ) -> None:
        """The only load, 1000 Wh at 0.20 EUR/kWh in hour 60, is in the tail of both horizons."""
        load = [0.0] * 96
        load[60] = 1000.0
        task = await task_with_tail(
            config_eos,
            horizon=horizon,
            forecasts={
                "pv_forecast_wh": [0.0] * 96,
                "total_load": load,
                "electricity_price_per_wh": [0.0002] * 96,
                "feed_in_tariff_per_wh": [0.0] * 96,
            },
        )
        objective = Objective(task.problem, task.objective)
        assert objective.curve.value(500) - objective.curve.value(0) == pytest.approx(0.1)
        discharge = Plan.idle(task.problem)
        hold = discharge.copy()
        hold.battery_discharge_limit[:] = 0.0
        costs = objective.evaluate_batch([hold, discharge]).total_eur
        assert costs[0] <= costs[1]
        report = run_planning(task).solution.terminal_value
        assert report is not None
        assert report.battery_energy_wh == pytest.approx(500.0)
        assert report.continuation_mode == "AUTO"


class TestTailReport:
    """The report names the configured tail and what shortened it, without changing the plan."""

    @staticmethod
    def forecasts(prices: int = 72, tariffs: int = 72) -> dict[str, list[float]]:
        """Return hourly series of 72 h, the prices and tariffs as long as given."""
        return {
            "pv_forecast_wh": [0.0] * 72,
            "total_load": [0.0] * 72,
            "electricity_price_per_wh": [0.0002] * prices,
            "feed_in_tariff_per_wh": [0.0001] * tariffs,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("prediction_hours", "effective_h", "lookahead"), [(36, 12.0, True), (24, 0.0, False)]
    )
    async def test_the_forecast_duration_shortens_the_tail(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        prediction_hours: int,
        effective_h: float,
        lookahead: bool,
    ) -> None:
        task = await task_with_tail(
            config_eos, forecasts=self.forecasts(), prediction_hours=prediction_hours
        )
        # The planning still uses the tail the forecast duration allows.
        assert task.grid.requested_tail_slots == effective_h
        assert task.objective.terminal_value.lookahead is lookahead
        report = run_planning(task).solution.terminal_value
        assert report is not None
        assert (report.requested_tail_hours, report.effective_tail_hours) == (48.0, effective_h)
        assert "requested 48 h" in report.reason
        assert "limited by prediction.hours" in report.reason

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("lengths", "cause"),
        [
            ({"prices": 52}, "import price"),
            ({"tariffs": 52}, "feed-in tariff"),
            ({"prices": 52, "tariffs": 60}, "import price, feed-in tariff"),
        ],
    )
    async def test_only_the_series_that_end_too_early_are_named(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        caplog: pytest.LogCaptureFixture,
        lengths: dict[str, int],
        cause: str,
    ) -> None:
        task = await task_with_tail(config_eos, forecasts=self.forecasts(**lengths))
        assert task.forecasts.tail_slots == 28
        assert f"requested 48 h, effective 28 h; limited by {cause}." in caplog.text
        report = run_planning(task).solution.terminal_value
        assert report is not None
        assert (report.requested_tail_hours, report.effective_tail_hours) == (48.0, 28.0)
        assert f"limited by {cause}" in report.reason

    @pytest.mark.asyncio
    async def test_a_battery_without_usable_energy_reports_numeric_marginal_values(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """With equal minimum and maximum state of charge every breakpoint lies at 0 Wh."""
        task = await task_with_tail(config_eos, forecasts=self.forecasts())
        fixed = replace(battery(), min_soc_pct=50.0, max_soc_pct=50.0)
        task = replace(task, problem=replace(task.problem, batteries=(fixed,)))
        assert task.objective.terminal_value.lookahead
        report = run_planning(task).solution.terminal_value
        assert report is not None
        assert report.curve is not None
        assert set(report.curve.energy_wh) == {0.0}
        marginal = report.curve.marginal_euro_per_kwh
        assert len(marginal) == len(report.curve.energy_wh) - 1
        assert np.isfinite(marginal).all()


class TestDailyAppliancesInTheTail:
    """Daily appliances run once per day after the control horizon too."""

    @staticmethod
    def tail_load(task: PlanningTask) -> np.ndarray:
        """Return the appliance load expected in the tail [Wh per slot]."""
        estimate = task.objective.terminal_value.appliance_estimate_tail_wh
        assert estimate is not None
        return estimate

    @pytest.mark.asyncio
    async def test_their_load_gives_stored_energy_a_value(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Stored energy replaces grid energy for 0.20 EUR/kWh only if there is a load."""
        plain = await task_with_tail(config_eos)
        assert Objective(plain.problem, plain.objective).curve.value(500) == pytest.approx(0.0)

        task = await task_with_tail(
            config_eos,
            devices=heater(consumption_wh=6000, duration_h=3, cycle_time_windows=night()),
        )
        curve = Objective(task.problem, task.objective).curve
        # The value includes the cost of the load: 6 kWh in each of the two nights of the tail.
        # Charging does not lower it, as the energy costs and saves 0.20 EUR/kWh.
        assert curve.value(0) == pytest.approx(-2.4)
        assert curve.value(500) - curve.value(0) == pytest.approx(0.10, abs=0.005)
        marginal = 1000 * np.diff(curve.value_eur) / np.diff(curve.energy_wh)
        inside = (curve.energy_wh[1:] >= 150) & (curve.energy_wh[1:] <= 500)
        assert inside.any()
        np.testing.assert_allclose(marginal[inside], 0.2, atol=0.01)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("hour", "window", "duration_h", "expected"),
        [
            # The control horizon ends on 6 September at 15:00, after the run from 14:00 on.
            # The tail has the runs at 14:00 of the next two days.
            (15, ("14:00", "4 hours"), 1, {23: 3000.0, 47: 3000.0}),
            # It ends at 02:00, after the run from midnight on; the same for the next two nights.
            (2, ("00:00", "5 hours"), 2, {22: 1500.0, 23: 1500.0, 46: 1500.0, 47: 1500.0}),
        ],
    )
    async def test_a_day_planned_in_the_control_horizon_is_not_counted_again(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        hour: int,
        window: tuple[str, str],
        duration_h: int,
        expected: dict[int, float],
    ) -> None:
        task = await task_with_tail(
            config_eos,
            start=f"2026-09-05T{hour:02}:00:00+02:00",
            devices=heater(
                consumption_wh=3000, duration_h=duration_h, cycle_time_windows=night(*window)
            ),
        )
        planned = {str(run.date) for run in task.appliance_inputs[0].runs}
        assert planned == {"2026-09-05", "2026-09-06"}
        load = self.tail_load(task)
        assert len(load) == 48
        assert {slot: load[slot] for slot in np.flatnonzero(load)} == pytest.approx(expected)

    @pytest.mark.parametrize("duration", ["5 hours", "12 hours"])
    @pytest.mark.parametrize(("running", "first_day_wh"), [(False, 3000.0), (True, 0.0)])
    def test_a_run_in_progress_is_the_run_of_its_day(
        self, duration: str, running: bool, first_day_wh: float
    ) -> None:
        """It started at 01:30; slots 0 to 21 are the rest of the day from 02:00 on.

        Only the longer window still has room for a second run after the run in progress.
        """
        slot0 = to_datetime("2026-09-05T02:00:00+02:00", in_timezone=BERLIN)
        settings = HomeApplianceCommonSettings.model_validate(
            {
                "device_id": "heater",
                "consumption_wh": 3000,
                "duration_h": 2,
                "schedule_mode": "DAILY",
                "cycle_time_windows": night(duration=duration),
            }
        )
        times = ApplianceTimes(
            settings, 1.0, 24, run_started=slot0.subtract(minutes=30) if running else None
        )
        times.pin_run_in_progress(slot0, slot0)
        inputs = [plan_appliance(times, slot0)]
        assert estimate_daily_load(inputs, slot0, 0, 22).sum() == pytest.approx(first_day_wh)
        assert estimate_daily_load(inputs, slot0, 0, 46).sum() == pytest.approx(
            first_day_wh + 3000.0
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["BEST_EFFORT", "STRICT"])
    async def test_a_deadline_does_not_end_the_daily_runs(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        caplog: pytest.LogCaptureFixture,
        policy: str,
    ) -> None:
        """From 22:00 on: one night before the deadline, the next two nights in the tail."""
        task = await task_with_tail(
            config_eos,
            start="2026-09-05T22:00:00+02:00",
            devices=heater(
                consumption_wh=3000,
                duration_h=2,
                cycle_time_windows=night(),
                deadline_datetime="2026-09-06T08:00:00+02:00",
                deadline_policy=policy,
            ),
        )
        assert [str(run.date) for run in task.appliance_inputs[0].runs] == ["2026-09-06"]
        load = self.tail_load(task)
        # The tail starts on 6 September at 22:00, midnight is slot 2.
        assert {slot: load[slot] for slot in np.flatnonzero(load)} == pytest.approx(
            {2: 1500.0, 3: 1500.0, 26: 1500.0, 27: 1500.0}
        )
        assert "can not be met" not in caplog.text
