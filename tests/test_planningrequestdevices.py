"""The planning request takes over every configured battery, vehicle, inverter and appliance.

Several of each are resolved at once; the inverter belongs to its battery by ``battery_id``;
the grid connection limits, the search levels per battery, the vehicle targets and the plug-in
times reach the task. The task runs through the search without a violation. Incomplete or
inconsistent configurations and forecasts are errors that name the cause.
"""

from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    BATTERY,
    DISHWASHER,
    VEHICLE,
    ems_eos,
    fake_measurement_fixture,
    forecast_series,
    resolve_task,
)

import akkudoktoreos
from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.emplan import PlanningRejection
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.profile.batteryprofile import BatteryProfileSettings
from akkudoktoreos.devices.profile.profilestore import get_profile_store
from akkudoktoreos.devices.settings import batterymeasurement
from akkudoktoreos.devices.settings.batteryresolution import BatterySocRangeError
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.optimization.kernel import Plan, simulate
from akkudoktoreos.optimization.objective import Objective
from akkudoktoreos.optimization.planner import run_planning, warm_start_of
from akkudoktoreos.optimization.request import PlanningRequest, RuntimeForecasts
from akkudoktoreos.optimization.request import request as request_module
from akkudoktoreos.optimization.request.devices import pooled_charge_rates
from akkudoktoreos.optimization.search import DeviceSearch, check_plan
from akkudoktoreos.server.rest.optimizecompat import (
    ConfiguredCompatibilityPlanningRequest,
)
from akkudoktoreos.utils.datetimeutil import to_datetime

MANY_DEVICES: dict[str, Any] = {
    "batteries": {
        "bat1": {
            **BATTERY,
            "discharge_rates": [0.5, 1.0],
            "adapter_supports_discharge_limit": True,
            "grid_export_rates": [],
            "pv_charge_switchable": True,
            "levelized_cost_of_storage_amt_kwh": 0.02,
        },
        "bat2": {
            "profile_adjustment": {"nominal_capacity_wh": 5000, "max_charge_power_w": 3000},
            "charge_rates": [0.0, 0.5, 1.0],
            "discharge_rates": [],
            "levelized_cost_of_storage_amt_kwh": 0.05,
        },
    },
    "electric_vehicles": {
        "ev1": {**VEHICLE, "min_soc_max_duration_h": 6.0},
        "ev2": {
            "profile_adjustment": {"nominal_capacity_wh": 40000, "max_charge_power_w": 11000},
            "charge_rates": [0.0, 0.5, 1.0],
            "min_soc_percentage": 60,
        },
    },
    "inverters": {
        "inv1": {"battery_id": "bat1", "profile_adjustment": {"nominal_power_w": 8000}},
        "inv2": {"battery_id": "bat2", "profile_adjustment": {"nominal_power_w": 5000}},
        "inv3": {"profile_adjustment": {"nominal_power_w": 3000}},
    },
    "home_appliances": {
        "dishwasher": DISHWASHER,
        "washer": {"consumption_wh": 900, "duration_h": 1},
    },
    "grid_connection": {
        "import_limit_w": 9000,
        "export_limit_w": 6000,
        "import_limit_penalty_eur_per_kwh": 20.0,
    },
}
SOC = {"bat1": 40, "bat2": 70, "ev1": 20, "ev2": 30}
SOC_BATTERIES = {"bat1": 40, "bat2": 70}


@pytest.mark.asyncio
async def test_all_batteries_vehicles_and_inverters_are_taken_over(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task = await resolve_task(config_eos, MANY_DEVICES, SOC)
    problem = task.problem
    assert task.battery_ids == ("bat1", "bat2")
    assert task.vehicle_ids == ("ev1", "ev2")
    assert task.inverter_ids == ("inv1", "inv2", "inv3")
    assert task.appliance_ids == ("dishwasher", "washer")
    assert [b.capacity_wh for b in problem.batteries] == [8000.0, 5000.0]
    assert [b.max_charge_power_w for b in problem.batteries] == [5000.0, 3000.0]
    assert [b.initial_soc_pct for b in problem.batteries] == [40.0, 70.0]
    assert [b.lcos_per_kwh for b in problem.batteries] == [0.02, 0.05]
    assert [v.capacity_wh for v in problem.vehicles] == [60000.0, 40000.0]
    assert [v.initial_soc_pct for v in problem.vehicles] == [20.0, 30.0]
    assert all(v.is_vehicle and v.min_soc_pct == 0.0 for v in problem.vehicles)
    assert [i.battery_index for i in problem.inverters] == [0, 1, None]
    assert [i.max_power_w for i in problem.inverters] == [8000.0, 5000.0, 3000.0]
    assert len(problem.appliances) == 2
    # Targets and deadlines: 6 h from now for the first vehicle, the horizon end for the second.
    targets = task.objective.vehicle_targets
    assert [(t.target_soc_pct, t.deadline_slot) for t in targets] == [(80.0, 6), (60.0, None)]
    # The grid connection and the price of exceeding the import limit.
    assert problem.grid.import_limit_w == 9000.0 and problem.grid.export_limit_w == 6000.0
    assert task.objective.import_limit_eur_per_kwh == 20.0
    # Discharge levels and PV switching per battery.
    assert task.search.battery_discharge_levels == ((0.5, 1.0), (1.0,))
    assert task.search.battery_pv_switchable == (True, False)
    assert task.search.discharge_levels_of(0) == (0.5, 1.0)
    assert task.search.export_levels_of(0) == ()
    assert task.search.export_levels_of(1) == (0.25, 0.5, 0.75, 1.0)
    assert task.search.discharge_levels_of(1) == (1.0,)
    assert task.search.pv_switchable_of(0) and not task.search.pv_switchable_of(1)


@pytest.mark.asyncio
async def test_the_task_runs_through_the_search_without_a_violation(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task = await resolve_task(config_eos, MANY_DEVICES, SOC)
    problem = task.problem
    search = DeviceSearch(problem, Objective(problem, task.objective), task.space, task.search)
    result = search.solve()
    assert result.violations == []
    assert check_plan(problem, result.plan, task.space, task.search) == []
    assert result.objective.total_eur <= result.start_objective.total_eur
    assert np.isfinite(simulate(problem, Plan.idle(problem)).total_balance_eur)
    # Every appliance cycle that has to run is placed in one of its allowed slots.
    for index, schedule in enumerate(task.space.appliances):
        starts = [int(s) for s in result.plan.appliance_starts[index] if s >= 0]
        assert len(starts) == len(schedule.allowed_starts)
        for start, allowed in zip(starts, schedule.allowed_starts):
            assert start in allowed


@pytest.mark.asyncio
async def test_vehicle_plug_in_times_are_taken_from_the_request(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = {k: MANY_DEVICES[k] for k in ("batteries", "electric_vehicles", "inverters")}
    window = [slot < 10 for slot in range(24)]
    series = forecast_series("optimize_input_1.json", 3600)
    config_eos.merge_settings_from_dict(
        {
            "prediction": {"hours": 48},
            "devices": devices,
            "optimization": {"genetic": {"horizon_hours": 24, "tail_horizon_hours": 0}},
        }
    )
    ems_eos.set_start_datetime(
        to_datetime("2026-09-16T10:00:00+02:00", in_timezone="Europe/Berlin"), 3600
    )
    task = await PlanningRequest(
        soc={"bat1": 50, "bat2": 50},
        forecasts=RuntimeForecasts(**series),
        vehicle_available={"ev2": window},
    ).resolve()
    assert task.problem.vehicles[0].available is None
    assert task.problem.vehicles[1].available == tuple(window)
    with pytest.raises(ValueError, match="need 24 values"):
        await PlanningRequest(
            soc={"bat1": 50, "bat2": 50},
            forecasts=RuntimeForecasts(**series),
            vehicle_available={"ev2": [True] * 5},
        ).resolve()


@pytest.mark.parametrize("modes", [None, ["IDLE", "SELF_CONSUMPTION"]])
@pytest.mark.asyncio
async def test_a_battery_that_is_too_cold_to_discharge_is_planned(
    config_eos: ConfigEOS,
    fake_measurement: Any,
    monkeypatch: pytest.MonkeyPatch,
    modes: list[str] | None,
) -> None:
    """With three batteries, of which one can not discharge now, the further starts win."""

    async def measured(key: str, when: Any) -> float | None:
        return -10.0 if key == "cold-temperature-degc" else None

    monkeypatch.setattr(batterymeasurement, "get_measured_value", measured)
    battery = {
        "profile_adjustment": {
            "nominal_capacity_wh": 4000,
            "max_charge_power_w": 2000,
            "max_discharge_power_w": 2000,
        },
        "min_soc_percentage": 0,
        "pv_charge_switchable": True,
        "charge_rates": [0.0, 1.0],
        "levelized_cost_of_storage_amt_kwh": 0.0,
    }
    batteries = {
        "one": battery,
        "two": battery,
        "cold": {**battery, "supported_operation_modes": modes},
    }
    pv, load, tariff = np.zeros(48), np.zeros(48), np.full(48, 2e-5)
    load[10], pv[11], tariff[11] = 1000.0, 2000.0, 10e-5
    forecasts = {
        "pv_forecast_wh": pv.tolist(),
        "total_load": load.tolist(),
        "electricity_price_per_wh": [30e-5] * 48,
        "feed_in_tariff_per_wh": tariff.tolist(),
    }
    task = await resolve_task(
        config_eos,
        {
            "batteries": batteries,
            "electric_vehicles": {},
            "home_appliances": {},
            "inverters": {
                f"inverter-{name}": {
                    "battery_id": name,
                    "profile_adjustment": {"nominal_power_w": 5000},
                }
                for name in batteries
            },
        },
        {name: 100 for name in batteries},
        horizon=12,
        forecasts=forecasts,
    )
    assert task.problem.batteries[2].max_discharge_power_w == 0.0

    outcome = run_planning(task)

    assert (outcome.plan.battery_discharge_limit[2] == 0.0).all()
    assert (outcome.plan.battery_discharge_limit[:2] > 0.0).any()


def configuration_error(name: str) -> Any:
    """Return ``(devices, soc, expected message)`` of a configuration that must be rejected."""
    devices = {k: dict(v) for k, v in MANY_DEVICES.items()}
    if name == "unknown_battery":
        devices["inverters"] = {
            **devices["inverters"],
            "inv1": {"battery_id": "nobattery", "profile_adjustment": {"nominal_power_w": 8000}},
        }
        return devices, SOC, "refers to battery 'nobattery'"
    if name == "battery_without_inverter":
        devices["inverters"] = {"inv1": devices["inverters"]["inv1"]}
        return devices, SOC, "Battery bat2 has no inverter"
    if name == "two_inverters_one_battery":
        devices["inverters"] = {
            **devices["inverters"],
            "inv4": {"battery_id": "bat1", "profile_adjustment": {"nominal_power_w": 2000}},
        }
        return devices, SOC, "more than one inverter. See"
    if name == "no_inverter":
        devices["batteries"] = {}
        devices["electric_vehicles"] = {}
        devices["inverters"] = {}
        return devices, {}, "Configure an inverter"
    if name == "soc_for_unknown_device":
        return devices, {**SOC, "ghost": 50}, "SoC supplied for unconfigured devices"
    if name == "duplicate_ids":
        devices["home_appliances"] = {"bat1": DISHWASHER}
        return devices, SOC, "must be unique"
    raise KeyError(name)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "unknown_battery",
        "battery_without_inverter",
        "two_inverters_one_battery",
        "no_inverter",
        "soc_for_unknown_device",
        "duplicate_ids",
    ],
)
async def test_configuration_errors_are_named(
    name: str, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices, soc, message = configuration_error(name)
    with pytest.raises(ValueError, match=message):
        await resolve_task(config_eos, devices, soc)


@pytest.mark.asyncio
async def test_missing_or_short_forecasts_are_errors(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = {k: MANY_DEVICES[k] for k in ("batteries", "inverters")}
    soc = {"bat1": 40, "bat2": 70}
    series = forecast_series("optimize_input_1.json", 3600)
    short = {key: values[:20] for key, values in series.items()}
    with pytest.raises(ValueError, match="does not cover"):
        await resolve_task(config_eos, devices, soc, forecasts=short)
    with_gap = {key: list(values) for key, values in series.items()}
    with_gap["pv_forecast_wh"][14] = float("nan")
    with pytest.raises(ValueError, match="Missing or invalid PV within the control horizon"):
        await resolve_task(config_eos, devices, soc, forecasts=with_gap)
    negative = {key: list(values) for key, values in series.items()}
    negative["total_load"][12] = -5.0
    with pytest.raises(ValueError, match="nonnegative"):
        await resolve_task(config_eos, devices, soc, forecasts=negative)


class TestFeedInTariffWithoutProvider:
    """Without a feed-in tariff provider the planning has no remuneration; a failing one is an error."""

    DEVICES = {key: MANY_DEVICES[key] for key in ("batteries", "inverters")}
    SOC = {"bat1": 40, "bat2": 70}

    @staticmethod
    def forecasts(tariff: bool = False) -> dict[str, list[float]]:
        """Return the forecasts of the test input, without the feed-in tariff unless asked for."""
        series = forecast_series("optimize_input_1.json", 3600)
        if not tariff:
            series.pop("feed_in_tariff_per_wh")
        return series

    @pytest.fixture(autouse=True)
    def warn_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Let each test see the first warning of the process."""
        monkeypatch.setattr(request_module, "_feed_in_default_warned", False)

    @pytest.mark.asyncio
    async def test_plans_with_a_tariff_of_zero_and_warns_once(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        from loguru import logger

        assert config_eos.feedintariff.provider is None
        levels: list[str] = []
        sink_id = logger.add(
            lambda message: levels.append(message.record["level"].name)
            if "No feed-in tariff provider is configured" in message.record["message"]
            else None,
            level="DEBUG",
        )
        try:
            for _ in range(2):
                task = await resolve_task(
                    config_eos, self.DEVICES, self.SOC, forecasts=self.forecasts()
                )
                assert len(task.forecasts.tariff_per_wh) >= task.forecasts.control_slots > 0
                assert np.all(task.forecasts.tariff_per_wh == 0.0)
                assert np.all(task.problem.feed_in_tariff_per_wh == 0.0)
        finally:
            logger.remove(sink_id)
        assert levels == ["WARNING", "DEBUG"]

    @pytest.mark.asyncio
    async def test_keeps_the_values_the_prediction_holds(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        series = self.forecasts()
        held = np.full(len(series["electricity_price_per_wh"]), np.nan)
        held[:30] = 0.0003

        async def read_series(
            prediction: Any, grid: Any, key: str, *, energy: bool = False, supplied: Any = None
        ) -> np.ndarray:
            return held.copy() if key == "feed_in_tariff_wh" else np.asarray(supplied, dtype=float)

        monkeypatch.setattr(request_module, "read_series", read_series)

        task = await resolve_task(config_eos, self.DEVICES, self.SOC, forecasts=series)

        tariffs = task.forecasts.tariff_per_wh
        assert tariffs[0] == pytest.approx(0.0003)
        assert tariffs[-1] == 0.0
        assert "No feed-in tariff provider is configured" in caplog.text

    @pytest.mark.asyncio
    async def test_keeps_the_tariff_of_the_request(
        self, config_eos: ConfigEOS, fake_measurement: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        series = self.forecasts(tariff=True)
        series["feed_in_tariff_per_wh"] = [0.0002] * len(series["feed_in_tariff_per_wh"])

        task = await resolve_task(config_eos, self.DEVICES, self.SOC, forecasts=series)

        assert np.all(task.forecasts.tariff_per_wh == pytest.approx(0.0002))
        assert "No feed-in tariff provider is configured" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_provider_without_values_is_an_error(
        self, config_eos: ConfigEOS, fake_measurement: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        with pytest.raises(
            ValueError, match="Missing or invalid feed-in tariff within the control horizon"
        ):
            await resolve_task(
                config_eos,
                self.DEVICES,
                self.SOC,
                forecasts=self.forecasts(),
                extra={"feedintariff": {"provider": "FeedInTariffImport"}},
            )

        assert "No feed-in tariff provider is configured" not in caplog.text


@pytest.mark.asyncio
async def test_an_unknown_soc_starts_at_zero_percent(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = {k: MANY_DEVICES[k] for k in ("batteries", "inverters")}
    task = await resolve_task(config_eos, devices, {"bat1": 33.125})
    assert [b.initial_soc_pct for b in task.problem.batteries] == [33.125, 0.0]
    # A fresh measurement is used, a stale one is not.
    now = ems_eos.observation_datetime
    fake_measurement.histories["bat2-soc-factor"] = [(now.subtract(seconds=60), 0.615125)]
    task = await resolve_task(config_eos, devices, {"bat1": 33})
    assert task.problem.batteries[1].initial_soc_pct == pytest.approx(61.5125)
    fake_measurement.histories["bat2-soc-factor"] = [(now.subtract(seconds=3000), 0.61)]
    task = await resolve_task(config_eos, devices, {"bat1": 33})
    assert task.problem.batteries[1].initial_soc_pct == 0.0
    # Each fallback is reported, a supplied or measured state of charge is not.
    assert [(w.code, w.devices) for w in task.warnings] == [("battery_soc_missing", ["bat2"])]
    message = task.warnings[0].message
    assert "0 %" in message
    assert "3000 s old" in message and "optimization.measurement_max_age_seconds = 900 s" in message
    assert run_planning(task).solution.warnings == list(task.warnings)
    fake_measurement.histories["bat2-soc-factor"] = [(now.subtract(seconds=60), 0.5)]
    assert (await resolve_task(config_eos, devices, {"bat1": 33})).warnings == ()
    # Just above the limit, the age is rounded up: it never reads as "900 s old, limit 900 s".
    fake_measurement.histories["bat2-soc-factor"] = [(now.subtract(microseconds=900400000), 0.61)]
    task = await resolve_task(config_eos, devices, {"bat1": 33})
    assert "901 s old" in task.warnings[0].message
    # Exactly at the limit the value still counts, and so do an empty and a full battery.
    for factor in (0.0, 1.0):
        fake_measurement.histories["bat2-soc-factor"] = [(now.subtract(seconds=900), factor)]
        task = await resolve_task(config_eos, devices, {"bat1": 33})
        assert task.problem.batteries[1].initial_soc_pct == 100 * factor
        assert task.warnings == ()
    # The age is also named with a limit of a day, which a migrated GENETIC0 configuration has.
    day = {"optimization": {"measurement_max_age_seconds": 86400}}
    for age_seconds, cause in (
        (86500, "86500 s old"),
        (172800, "172800 s old"),
        (172801, "no measurement in the last 172800 s"),
    ):
        history = [(now.subtract(seconds=age_seconds), 0.61)]
        fake_measurement.histories["bat2-soc-factor"] = history
        task = await resolve_task(config_eos, devices, {"bat1": 33}, extra=day)
        assert cause in task.warnings[0].message
    # A percentage instead of a factor is named as such, not as an old value.
    fake_measurement.histories["bat2-soc-factor"] = [(now.subtract(seconds=60), 83.0)]
    task = await resolve_task(config_eos, devices, {"bat1": 33})
    assert "83.0 is not a factor from 0 to 1" in task.warnings[0].message


@pytest.mark.asyncio
async def test_a_failed_lookup_of_the_soc_age_does_not_stop_the_planning(
    config_eos: ConfigEOS, fake_measurement: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def read(key: str, start_datetime: Any, end_datetime: Any, dropna: bool = True) -> Any:
        if ems_eos.observation_datetime.timestamp() - start_datetime.timestamp() > 900:
            raise OSError("database is locked")
        return [], []

    monkeypatch.setattr(fake_measurement, "key_to_lists", read)
    devices = {k: {i: MANY_DEVICES[k][i]} for k, i in (("batteries", "bat1"), ("inverters", "inv1"))}
    task = await resolve_task(config_eos, devices, {})
    assert task.problem.batteries[0].initial_soc_pct == 0.0
    assert "no measurement in the last 900 s" in task.warnings[0].message


@pytest.mark.asyncio
async def test_a_single_run_without_soc_uses_the_soc_of_the_run_before(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """With the default settings; a run starts ``ems.interval`` after the end of the last one."""
    devices = {k: MANY_DEVICES[k] for k in ("batteries", "inverters")}
    await resolve_task(config_eos, devices, {"bat1": 33, "bat2": 50})
    read_at = ems_eos.observation_datetime.subtract(seconds=2 * config_eos.ems.interval + 60)
    fake_measurement.histories["bat2-soc-factor"] = [(read_at, 0.8)]
    task = await resolve_task(config_eos, devices, {"bat1": 33})
    assert task.problem.batteries[1].initial_soc_pct == pytest.approx(80.0)
    assert task.warnings == ()


class TestApplianceThatDoesNotFit:
    """Only the appliance is affected, the warnings name it and the other devices are planned."""

    # The planning starts at 10:00 and has 24 hourly slots.
    PAST_DEADLINE = {"deadline_datetime": "2020-01-01T00:00:00Z", "deadline_policy": "STRICT"}
    WINDOWS = [
        {"start_time": "06:00", "duration": "6 hours", "value": 0},
        {"start_time": "16:00", "duration": "1 hour", "value": 1},
    ]
    NO_VALUE = {"start_time": "12:00", "duration": "5 hours"}

    @staticmethod
    def devices(**washer: Any) -> dict[str, Any]:
        """Return the battery devices with a dishwasher that fits and the given washer."""
        return {
            **{key: MANY_DEVICES[key] for key in ("batteries", "inverters")},
            "home_appliances": {
                "dishwasher": DISHWASHER,
                "washer": {"consumption_wh": 900, "duration_h": 2, **washer},
            },
        }

    @pytest.mark.asyncio
    async def test_is_left_out(
        self, config_eos: ConfigEOS, fake_measurement: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        task = await resolve_task(config_eos, self.devices(**self.PAST_DEADLINE), SOC_BATTERIES)
        assert task.appliance_ids == ("dishwasher",)
        assert len(task.problem.appliances) == len(task.space.appliances) == 1
        assert [(w.code, w.devices) for w in task.warnings] == [
            ("appliance_not_planned", ["washer"])
        ]
        message = task.warnings[0].message
        assert "no valid start" in message
        assert message.endswith("See devices/home_appliances/washer/deadline_datetime.")
        assert "2020" not in message  # no configuration values
        assert "washer is left out" in caplog.text

        outcome = run_planning(task)
        assert task.warnings[0] in outcome.solution.warnings
        assert outcome.solution.appliance_ids == ["dishwasher"]
        resources = {
            getattr(instruction, "resource_id", "")
            for instruction in outcome.energy_management_plan.instructions
        }
        assert any("dishwasher" in name for name in resources)
        assert not any("washer" in name.replace("dishwasher", "") for name in resources)
        # An event on the appliance does not cancel the run either.
        run_planning(task, changed_devices=["washer"])
        with pytest.raises(ValueError, match="Unknown devices"):
            run_planning(task, changed_devices=["dryer"])

    @pytest.mark.asyncio
    async def test_runs_the_cycles_that_fit(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        devices = self.devices(cycle_time_windows={"windows": self.WINDOWS})
        task = await resolve_task(config_eos, devices, SOC_BATTERIES)
        assert task.appliance_ids == ("dishwasher", "washer")
        assert task.problem.appliance_cycles[1] == 1
        assert [(w.code, w.devices) for w in task.warnings] == [
            ("appliance_cycles_reduced", ["washer"])
        ]
        assert "1 of 2 cycles" in task.warnings[0].message
        # The windows and the duration share the cause.
        assert task.warnings[0].message.endswith("See devices/home_appliances/washer.")
        start = int(run_planning(task).plan.appliance_starts[1, 0])
        assert start in task.space.appliances[1].allowed_starts[0]

    @pytest.mark.asyncio
    async def test_window_without_value_is_only_logged_if_another_has_one(
        self, config_eos: ConfigEOS, fake_measurement: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        windows = [{**self.NO_VALUE, "value": 0}, self.NO_VALUE]
        devices = self.devices(cycle_time_windows={"windows": windows})
        task = await resolve_task(config_eos, devices, SOC_BATTERIES)
        assert task.warnings == ()
        assert len(task.appliance_inputs[1].runs) == 1
        message = "1 of 2 cycle windows of home appliance washer have no value"
        assert {r.levelname for r in caplog.records if message in r.getMessage()} == {"WARNING"}

        devices = self.devices(cycle_time_windows={"windows": [self.NO_VALUE]})
        task = await resolve_task(config_eos, devices, SOC_BATTERIES)
        assert [w.code for w in task.warnings] == ["appliance_not_planned"]
        assert task.warnings[0].message in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("count", "codes"),
        [
            # Any run is above the 0 cycles: the second warning names the cause.
            (1, ["appliance_count_invalid", "appliance_not_planned"]),
            ("two", ["appliance_count_invalid"]),
        ],
    )
    async def test_window_without_value_and_an_invalid_count(
        self, config_eos: ConfigEOS, fake_measurement: Any, count: Any, codes: list[str]
    ) -> None:
        devices = self.devices(cycle_time_windows={"windows": [self.NO_VALUE]})
        await resolve_task(config_eos, devices, SOC_BATTERIES)  # sets the run start
        reported = ems_eos.observation_datetime.subtract(seconds=60)
        fake_measurement.histories["washer.cycles_completed"] = [(reported, count)]
        task = await resolve_task(config_eos, devices, SOC_BATTERIES)
        assert [w.code for w in task.warnings] == codes

    @pytest.mark.asyncio
    async def test_gap_that_prevents_a_cycle_is_reported(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The search leaves such a cycle out, which was not reported."""
        devices = self.devices(num_cycles=2, min_cycle_gap_h=23)
        task = await resolve_task(config_eos, devices, SOC_BATTERIES)
        assert [(w.code, w.devices) for w in task.warnings] == [
            ("appliance_cycles_reduced", ["washer"])
        ]
        assert task.warnings[0].message.endswith(
            "minimum gap. See devices/home_appliances/washer/min_cycle_gap_h."
        )
        assert sum(run_planning(task).plan.appliance_starts[1] >= 0) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extra",
        [
            {"num_cycles": 2, **PAST_DEADLINE},
            # The window is too short for a run on any day.
            {
                "schedule_mode": "DAILY",
                "time_windows": {"windows": [{"start_time": "00:00", "duration": "1 hour"}]},
            },
            {"cycle_time_windows": {"windows": [NO_VALUE]}},
        ],
        ids=["once", "daily", "no-value"],
    )
    async def test_run_in_progress_is_kept(
        self, config_eos: ConfigEOS, fake_measurement: Any, extra: dict[str, Any]
    ) -> None:
        await resolve_task(config_eos, self.devices(), SOC_BATTERIES)  # sets the run start
        now = ems_eos.observation_datetime
        fake_measurement.histories["washer.run_started_at"] = [
            (now.subtract(seconds=60), now.subtract(minutes=30).timestamp())
        ]
        task = await resolve_task(config_eos, self.devices(**extra), SOC_BATTERIES)
        assert task.appliance_ids == ("dishwasher", "washer")
        assert task.appliance_pinned_end_slots[1] > 0
        assert sum(task.problem.appliances[1].pinned_load_wh or ()) > 0.0
        assert [(w.code, w.devices) for w in task.warnings] == [
            ("appliance_cycles_reduced", ["washer"])
        ]
        assert task.warnings[0].message.startswith("Only the run in progress")
        assert run_planning(task).solution.appliance_ids == ["dishwasher", "washer"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("extra", "path"),
        [
            (
                {"time_windows": {"windows": [{"start_time": "12:00", "duration": "1 hour"}]}},
                "devices/home_appliances/washer.",
            ),
            (PAST_DEADLINE, "devices/home_appliances/washer/deadline_datetime."),
            (
                {"cycle_time_windows": {"windows": [NO_VALUE]}},
                "devices/home_appliances/washer/cycle_time_windows.",
            ),
            ({"cycle_time_windows": {"windows": []}}, None),
            ({"earliest_start_datetime": "2100-01-01T00:00:00Z"}, None),
            ({}, None),
        ],
        ids=[
            "short-window",
            "past-strict-deadline",
            "no-value",
            "no-window",
            "not-open-yet",
            "fits",
        ],
    )
    async def test_daily_without_room_is_reported_but_not_a_closed_window(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        extra: dict[str, Any],
        path: str | None,
    ) -> None:
        devices = self.devices(schedule_mode="DAILY", **extra)
        task = await resolve_task(config_eos, devices, SOC_BATTERIES)
        assert task.appliance_ids == ("dishwasher", "washer")
        assert [w.code for w in task.warnings] == (
            [] if path is None else ["appliance_not_planned"]
        )
        assert all(w.message.endswith(f"See {path}") for w in task.warnings)

    @pytest.mark.asyncio
    async def test_v1_optimize_plans_a_run_in_progress(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """Further cycles that do not fit do not keep the other devices without a plan."""
        devices = self.devices(num_cycles=2, **self.PAST_DEADLINE)
        devices["batteries"] = {"bat1": MANY_DEVICES["batteries"]["bat1"]}
        devices["inverters"] = {"inv1": MANY_DEVICES["inverters"]["inv1"]}
        await resolve_task(config_eos, devices, {"bat1": 40})  # sets the run start
        now = ems_eos.observation_datetime
        fake_measurement.histories["washer.run_started_at"] = [
            (now.subtract(seconds=60), now.subtract(minutes=30).timestamp())
        ]
        task = await ConfiguredCompatibilityPlanningRequest(
            soc={"bat1": 40},
            forecasts=RuntimeForecasts(**forecast_series("optimize_input_1.json", 3600)),
        ).resolve()
        assert task.appliance_pinned_end_slots[1] > 0
        assert [w.code for w in task.warnings] == ["appliance_cycles_reduced"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("washer", "error"),
        [
            (PAST_DEADLINE, "washer is left out"),
            ({"cycle_time_windows": {"windows": WINDOWS}}, "1 of 2 cycles"),
            ({"num_cycles": 2, "min_cycle_gap_h": 23}, "minimum gap"),
            ({"schedule_mode": "DAILY", **PAST_DEADLINE}, None),
            ({"cycle_time_windows": {"windows": [NO_VALUE]}}, None),
            ({}, None),
        ],
    )
    async def test_v1_optimize_fails_as_its_response_has_no_warnings(
        self,
        config_eos: ConfigEOS,
        fake_measurement: Any,
        washer: dict[str, Any],
        error: str | None,
    ) -> None:
        devices = self.devices(**washer)
        devices["batteries"] = {"bat1": MANY_DEVICES["batteries"]["bat1"]}
        devices["inverters"] = {"inv1": MANY_DEVICES["inverters"]["inv1"]}
        await resolve_task(config_eos, devices, {"bat1": 40})  # configures the devices
        request = ConfiguredCompatibilityPlanningRequest(
            soc={"bat1": 40},
            forecasts=RuntimeForecasts(**forecast_series("optimize_input_1.json", 3600)),
        )
        if error is None:
            assert (await request.resolve()).appliance_ids == ("dishwasher", "washer")
        else:
            with pytest.raises(ValueError, match=error):
                await request.resolve()


@pytest.mark.asyncio
async def test_an_unknown_vehicle_soc_is_reported_like_a_battery_soc(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = vehicle_devices(CHARGER_11KW)
    task = await resolve_task(config_eos, devices, {"bat1": 50})
    assert task.problem.vehicles[0].initial_soc_pct == 0.0
    assert [(w.code, w.devices) for w in task.warnings] == [("vehicle_soc_missing", ["ev1"])]
    task = await resolve_task(config_eos, devices, {"bat1": 50, "ev1": 30})
    assert task.warnings == ()


@pytest.mark.asyncio
async def test_model_limits_identify_the_reference_for_control_factors(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = {k: MANY_DEVICES[k] for k in ("batteries", "electric_vehicles", "inverters")}
    task = await resolve_task(config_eos, devices, {**SOC, "ev1": 47.90643})
    limits = run_planning(task).solution.storage_limits

    assert set(limits) == set(task.battery_ids + task.vehicle_ids)
    assert limits["ev1"].initial_soc_percentage == 47.90643
    assert limits["ev1"].max_discharge_power_w == 0
    assert limits["ev1"].max_charge_power_w == task.problem.vehicles[0].max_charge_power_w
    assert limits["bat1"].max_discharge_power_w == task.problem.batteries[0].max_discharge_power_w
    assert limits["bat1"].min_soc_percentage == task.problem.batteries[0].min_soc_pct


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start", "duration_h", "expected"),
    [
        ("2026-09-16T10:45:00+02:00", 1.5, 2),  # 12:15
        ("2026-09-16T10:45:00+02:00", 1.25, 2),  # 12:00
        ("2026-09-16T10:45:00+02:00", 1.0, 1),  # 11:45
        ("2026-09-16T10:00:00+02:00", 1.5, 1),  # 11:30
    ],
)
async def test_a_duration_until_departure_counts_from_the_planning_time(
    config_eos: ConfigEOS, fake_measurement: Any, start: str, duration_h: float, expected: int
) -> None:
    devices = {
        "batteries": {"bat1": BATTERY},
        "electric_vehicles": {"ev1": {**VEHICLE, "min_soc_max_duration_h": duration_h}},
        "inverters": {
            "inv1": {"battery_id": "bat1", "profile_adjustment": {"nominal_power_w": 8000}}
        },
    }
    task = await resolve_task(config_eos, devices, {"bat1": 50, "ev1": 30}, start=start)
    target = task.objective.vehicle_targets[0]
    assert target is not None and target.deadline_slot == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("deadline", "expected", "warned"),
    [
        ({"min_soc_deadline_datetime": "2026-09-16T10:20:00+02:00"}, 1, False),  # in slot 0
        ({"min_soc_deadline_datetime": "2026-09-16T08:00:00+02:00"}, 1, True),  # passed
        ({"min_soc_max_duration_h": 0.5}, 1, True),  # less than a slot (3600 s)
        ({"min_soc_max_duration_h": 1.5}, 1, False),
        ({"min_soc_deadline_datetime": "2026-09-16T13:00:00+02:00"}, 3, False),
        ({"min_soc_max_duration_h": 24.0}, None, False),  # at the horizon end
    ],
)
async def test_a_deadline_in_the_first_slot_is_judged_at_the_end_of_that_slot(
    deadline: dict[str, Any],
    expected: Any,
    warned: bool,
    config_eos: ConfigEOS,
    fake_measurement: Any,
) -> None:
    """The state at the start of slot 0 cannot change, so such a deadline moves to slot 1."""
    devices = {
        "batteries": {"bat1": BATTERY},
        "electric_vehicles": {"ev1": {**VEHICLE, **deadline}},
        "inverters": {
            "inv1": {"battery_id": "bat1", "profile_adjustment": {"nominal_power_w": 8000}}
        },
    }
    messages: list[str] = []

    async def resolve() -> Any:
        return await resolve_task(config_eos, devices, {"bat1": 50, "ev1": 30})

    from loguru import logger

    handler = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    try:
        task = await resolve()
    finally:
        logger.remove(handler)
    target = task.objective.vehicle_targets[0]
    assert target is not None and target.deadline_slot == expected
    assert any("ev1" in m and "as early as possible" in m for m in messages) is warned
    adjusted = [w for w in task.warnings if w.code == "vehicle_deadline_adjusted"]
    assert [w.devices for w in adjusted] == ([["ev1"]] if warned else [])
    assert all("as early as possible" in w.message for w in adjusted)


@pytest.mark.asyncio
async def test_a_vehicle_with_its_deadline_in_the_first_slot_charges_at_once(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Minimal case of the review: 60 kWh, 30 % to 80 %, 11 kW, departure within slot 0."""
    vehicle = {
        **VEHICLE,
        "profile_adjustment": {"nominal_capacity_wh": 60000, "max_charge_power_w": 11000},
        "charge_rates": [0.0, 1.0],
        "min_soc_deadline_datetime": "2026-09-16T10:20:00+02:00",
    }
    devices = {
        "batteries": {"bat1": BATTERY},
        "electric_vehicles": {"ev1": vehicle},
        "inverters": {
            "inv1": {"battery_id": "bat1", "profile_adjustment": {"nominal_power_w": 8000}}
        },
    }
    task = await resolve_task(config_eos, devices, {"bat1": 50, "ev1": 30})
    outcome = run_planning(task)
    assert outcome.plan.vehicle_charge[0, 0] > 0.0  # it charges in slot 0 instead of not at all


CHARGER_11KW = {
    **VEHICLE,
    "profile_adjustment": {"nominal_capacity_wh": 60000, "max_charge_power_w": 11000},
    "charge_rates": [0.0, 1.0],
}


def vehicle_devices(vehicle: dict[str, Any]) -> dict[str, Any]:
    """A house battery and one vehicle."""
    return {
        "batteries": {"bat1": BATTERY},
        "electric_vehicles": {"ev1": vehicle},
        "inverters": {
            "inv1": {"battery_id": "bat1", "profile_adjustment": {"nominal_power_w": 8000}}
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "deadline",
    [
        {"min_soc_max_duration_h": 2.0},  # 30 kWh needed, two slots of 11 kW at most
        {"min_soc_deadline_datetime": "2026-09-16T08:00:00+02:00"},  # passed
        {"min_soc_max_duration_h": 0.5},  # shorter than a slot
    ],
)
async def test_a_vehicle_target_out_of_reach_is_charged_as_far_as_possible_and_reported(
    deadline: dict[str, Any], config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = vehicle_devices({**CHARGER_11KW, **deadline})
    task = await resolve_task(config_eos, devices, {"bat1": 50, "ev1": 30})
    outcome = run_planning(task)
    assert outcome.plan.vehicle_charge[0, 0] > 0.0  # it still charges, as early as it can
    target = task.objective.vehicle_targets[0]
    assert target is not None and target.deadline_slot is not None
    reached = float(outcome.result.vehicle_soc_pct[0, target.deadline_slot])
    assert reached < 80.0 - 1.0
    unreachable = [w for w in outcome.solution.warnings if w.code == "vehicle_target_unreachable"]
    assert len(unreachable) == 1
    assert unreachable[0].devices == ["ev1"]
    assert f"reaches {reached:.1f} %" in unreachable[0].message
    assert f"short by {80.0 - reached:.1f} percentage points" in unreachable[0].message
    assert outcome.solution.objective["vehicle_target_penalty_eur"] > 0.0


@pytest.mark.asyncio
async def test_a_target_without_deadline_that_the_horizon_cannot_deliver_is_reported(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    slow = {
        **CHARGER_11KW,
        "profile_adjustment": {"nominal_capacity_wh": 60000, "max_charge_power_w": 500},
    }
    task = await resolve_task(config_eos, vehicle_devices(slow), {"bat1": 50, "ev1": 30})
    warnings = run_planning(task).solution.warnings
    assert [w.code for w in warnings] == ["vehicle_target_unreachable"]
    assert "by the end of the horizon" in warnings[0].message


@pytest.mark.asyncio
async def test_a_reachable_target_gives_no_warning(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    for deadline in ({}, {"min_soc_max_duration_h": 6.0}):
        devices = vehicle_devices({**CHARGER_11KW, **deadline})
        task = await resolve_task(config_eos, devices, {"bat1": 50, "ev1": 30})
        assert run_planning(task).solution.warnings == []
    # A target at or below the state of charge is not open at all.
    task = await resolve_task(
        config_eos,
        vehicle_devices({**CHARGER_11KW, "min_soc_percentage": 20}),
        {"bat1": 50, "ev1": 30},
    )
    assert run_planning(task).solution.warnings == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("interval", "start", "charge_start", "first"),
    [
        # A slot that begins before the charge start is not used, one that begins at it is.
        (3600, "2026-09-16T10:00:00+02:00", "2026-09-16T14:00:00+02:00", 4),
        (3600, "2026-09-16T10:00:00+02:00", "2026-09-16T14:00:01+02:00", 5),
        (900, "2026-09-16T10:00:00+02:00", "2026-09-16T14:00:00+02:00", 16),
        (900, "2026-09-16T10:00:00+02:00", "2026-09-16T14:08:00+02:00", 17),
        # The same moment in another timezone, and a naive time, which is local.
        (900, "2026-09-16T10:00:00+02:00", "2026-09-16T12:08:00+00:00", 17),
        (900, "2026-09-16T10:00:00+02:00", "2026-09-16T14:08:00", 17),
        # A moment already reached is no limit, also within the slot that runs.
        (900, "2026-09-16T10:08:00+02:00", "2026-09-16T09:00:00+02:00", 0),
        (900, "2026-09-16T10:08:00+02:00", "2026-09-16T10:05:00+02:00", 0),
        (900, "2026-09-16T10:08:00+02:00", "2026-09-16T10:08:00+02:00", 0),
        # A moment ahead within the slot that runs: the slot is not used.
        (900, "2026-09-16T10:08:00+02:00", "2026-09-16T10:10:00+02:00", 1),
        (3600, "2026-09-16T10:08:00+02:00", "2026-09-16T10:59:00+02:00", 1),
        # After the horizon: the vehicle cannot charge at all.
        (3600, "2026-09-16T10:00:00+02:00", "2026-09-17T10:00:00+02:00", 24),
        (3600, "2026-09-16T10:00:00+02:00", "2026-09-19T10:00:00+02:00", 24),
    ],
)
async def test_a_vehicle_does_not_charge_before_its_charge_start(
    interval: int,
    start: str,
    charge_start: str,
    first: int,
    config_eos: ConfigEOS,
    fake_measurement: Any,
    set_other_timezone: Any,
) -> None:
    """The charge start limits the slots of the vehicle, never those of a stationary battery."""
    set_other_timezone("Europe/Berlin")
    devices = vehicle_devices({**VEHICLE, "charge_start_datetime": charge_start})
    devices["batteries"]["bat1"] = {**BATTERY, "charge_start_datetime": charge_start}
    task = await resolve_task(
        config_eos, devices, {"bat1": 50, "ev1": 70}, interval=interval, start=start
    )
    available = task.problem.vehicles[0].available
    if first == 0:
        assert available is None
    else:
        assert available == tuple(slot >= first for slot in range(task.problem.slots))
    assert task.problem.batteries[0].available is None
    # The target still applies at the end of the horizon.
    assert task.objective.vehicle_targets[0].deadline_slot is None
    assert task.warnings == ()


@pytest.mark.asyncio
async def test_the_search_keeps_the_charge_start_also_with_an_older_plan(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Neither a search from scratch nor the plan of a run without the limit charges before it."""
    soc = {"bat1": 50, "ev1": 60}
    free = await resolve_task(config_eos, vehicle_devices({**VEHICLE}), soc)
    before = run_planning(free)
    assert before.plan.vehicle_charge[0, :8].any()  # it would charge in the early hours
    limited = {**VEHICLE, "charge_start_datetime": "2026-09-16T18:00:00+02:00"}
    task = await resolve_task(config_eos, vehicle_devices(limited), soc)
    cold = run_planning(task)
    warm = run_planning(task, warm_start_of(free, before.plan), ("ev1",))
    for outcome in (cold, warm):
        assert not outcome.plan.vehicle_charge[0, :8].any()
        assert outcome.plan.vehicle_charge[0, 8:].any()
        assert outcome.result.vehicle_soc_pct[0, 8] == pytest.approx(60.0)
        assert outcome.breakdown.vehicle_target_penalty_eur == 0.0
        assert outcome.solution.warnings == []


@pytest.mark.asyncio
async def test_the_charge_start_and_the_plug_in_times_both_limit_a_vehicle(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = vehicle_devices({**VEHICLE, "charge_start_datetime": "2026-09-16T13:00:00+02:00"})
    for window, expected in (
        ([slot < 10 for slot in range(24)], [3 <= slot < 10 for slot in range(24)]),
        ([slot >= 6 for slot in range(24)], [slot >= 6 for slot in range(24)]),
        ([slot < 2 for slot in range(24)], [False] * 24),  # gone before the charge start
        ([False] * 24, [False] * 24),
    ):
        task = await resolve_task(
            config_eos,
            devices,
            {"bat1": 50, "ev1": 70},
            request_extra={"vehicle_available": {"ev1": window}},
        )
        assert task.problem.vehicles[0].available == tuple(expected)
        if not any(expected):
            assert not run_planning(task).plan.vehicle_charge.any()
    with pytest.raises(ValueError, match="need 24 values"):
        await resolve_task(
            config_eos,
            devices,
            {"bat1": 50, "ev1": 70},
            request_extra={"vehicle_available": {"ev1": [True] * 5}},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limits", "deadline", "warned"),
    [
        # Not after the charge start: no plan can meet it, the target applies at the end.
        ({"min_soc_deadline_datetime": "2026-09-16T12:00:00+02:00"}, None, True),
        ({"min_soc_deadline_datetime": "2026-09-16T14:00:00+02:00"}, None, True),
        ({"min_soc_deadline_datetime": "2026-09-16T08:00:00+02:00"}, None, True),
        ({"min_soc_max_duration_h": 3.0}, None, True),
        # The earlier one counts.
        (
            {
                "min_soc_deadline_datetime": "2026-09-16T18:00:00+02:00",
                "min_soc_max_duration_h": 2.0,
            },
            None,
            True,
        ),
        # After it: kept, even where no whole slot is left.
        ({"min_soc_deadline_datetime": "2026-09-16T14:30:00+02:00"}, 4, False),
        ({"min_soc_deadline_datetime": "2026-09-16T18:00:00+02:00"}, 8, False),
        ({"min_soc_max_duration_h": 9.0}, 9, False),
        # Beyond the last possible date: no limit, and no error.
        ({"min_soc_max_duration_h": 1e8}, None, False),
        (
            {
                "min_soc_deadline_datetime": "2026-09-16T14:00:00+02:00",
                "min_soc_max_duration_h": 1e8,
            },
            None,
            True,
        ),
    ],
)
async def test_a_deadline_before_the_charge_start_moves_to_the_end_of_the_horizon(
    limits: dict[str, Any],
    deadline: Any,
    warned: bool,
    config_eos: ConfigEOS,
    fake_measurement: Any,
) -> None:
    vehicle = {**VEHICLE, **limits, "charge_start_datetime": "2026-09-16T14:00:00+02:00"}
    task = await resolve_task(config_eos, vehicle_devices(vehicle), {"bat1": 50, "ev1": 70})
    assert task.objective.vehicle_targets[0].deadline_slot == deadline
    adjusted = [w for w in task.warnings if w.code == "vehicle_deadline_adjusted"]
    assert [w.devices for w in adjusted] == ([["ev1"]] if warned else [])
    assert all("applies at the end of the horizon" in w.message for w in adjusted)
    assert all("not after its charge start" in w.message for w in adjusted)
    outcome = run_planning(task)
    assert not outcome.plan.vehicle_charge[0, :4].any()
    if deadline == 4:  # no slot between the charge start and the departure
        codes = [w.code for w in outcome.solution.warnings]
        assert codes == ["vehicle_target_unreachable"]
    else:
        assert outcome.breakdown.vehicle_target_penalty_eur == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("duration_h", "warned"),
    [(1.1, True), (1.1 + 1.0 / 3600.0, False), (1.1 - 1.0 / 3600.0, True)],
)
async def test_a_duration_that_ends_at_the_charge_start_is_not_after_it(
    duration_h: float, warned: bool, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """1.1 h are slightly more than 3960 s as a float, but the same moment as 11:06."""
    assert 1.1 * 3600 > 3960.0
    vehicle = {
        **VEHICLE,
        "min_soc_max_duration_h": duration_h,
        "charge_start_datetime": "2026-09-16T11:06:00+02:00",
    }
    task = await resolve_task(config_eos, vehicle_devices(vehicle), {"bat1": 50, "ev1": 70})
    codes = [warning.code for warning in task.warnings]
    assert codes == (["vehicle_deadline_adjusted"] if warned else [])
    assert task.objective.vehicle_targets[0].deadline_slot == (None if warned else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [900, 3600])
@pytest.mark.parametrize("plugged_in", [True, False])
async def test_a_vehicle_above_its_target_charges_only_for_the_value_steps(
    interval: int, plugged_in: bool, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """80 % now, target 50 %, maximum 90 %: cheap energy is worth it up to the maximum."""
    per_hour = 3600 // interval
    vehicle = {
        **CHARGER_11KW,
        "charge_rates": [0.0, 0.25, 0.5, 0.75, 1.0],
        "min_soc_percentage": 50,
        "max_soc_percentage": 90,
    }
    series = forecast_series("optimize_input_1.json", interval)
    count = len(series["total_load"])
    series["electricity_price_per_wh"] = [1e-4] * count
    series["feed_in_tariff_per_wh"] = [8e-5] * count
    series["pv_forecast_wh"] = [0.0] * count
    window = [plugged_in] * (24 * per_hour)

    async def plan(steps: Any) -> Any:
        devices = vehicle_devices({**vehicle, "soc_value_steps": steps})
        del devices["batteries"]
        del devices["inverters"]["inv1"]["battery_id"]
        task = await resolve_task(
            config_eos,
            devices,
            {"ev1": 80},
            interval=interval,
            forecasts=series,
            request_extra={"vehicle_available": {"ev1": window}},
        )
        return run_planning(task)

    for steps in (None, [], [[90, 0.05]]):  # no value, or less than the energy costs
        outcome = await plan(steps)
        assert not outcome.plan.vehicle_charge.any()
    outcome = await plan([[90, 0.25]])
    reached = outcome.result.final_soc_wh[0] / outcome.task.problem.vehicles[0].capacity_wh * 100.0
    if plugged_in:
        assert reached == pytest.approx(90.0)
        credit = 0.4 * 60.0 * 0.25  # 24 kWh between the target and 90 %, all worth 0.25 EUR
        assert outcome.solution.objective["vehicle_value_eur"] == pytest.approx(credit)
    else:
        assert not outcome.plan.vehicle_charge.any()
        assert reached == pytest.approx(80.0)
    assert outcome.solution.warnings == []


@pytest.mark.asyncio
async def test_the_target_comes_first_and_the_value_never_replaces_it(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """A target out of reach is still charged as far as possible and reported, with any value."""
    steps = [[90, 0.0], [100, 0.0]], [[90, 0.9], [100, 0.5]]
    for value_steps in steps:
        vehicle = {**CHARGER_11KW, "min_soc_max_duration_h": 2.0, "soc_value_steps": value_steps}
        task = await resolve_task(config_eos, vehicle_devices(vehicle), {"bat1": 50, "ev1": 30})
        assert task.objective.vehicle_targets[0].value_steps == tuple(map(tuple, value_steps))
        outcome = run_planning(task)
        assert outcome.plan.vehicle_charge[0, :2].all()
        assert not outcome.plan.vehicle_charge[0, 2:].any()
        assert [w.code for w in outcome.solution.warnings] == ["vehicle_target_unreachable"]
        assert outcome.solution.objective["vehicle_value_eur"] == 0.0


def valued_vehicle(amount: float, capacity_wh: float = 60_000) -> dict[str, Any]:
    adjustment = {"nominal_capacity_wh": capacity_wh, "max_charge_power_w": 11000}
    return {
        **CHARGER_11KW,
        "min_soc_percentage": 0,
        "profile_adjustment": adjustment,
        "soc_value_steps": [[100, amount]],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("amount", "capacity_wh", "vehicles"),
    [(2e306, 60_000, 2), (1e303, 100_000_000, 2), (1e12, 10**300, 1)],
)
async def test_the_value_of_all_vehicles_has_to_be_finite(
    amount: float,
    capacity_wh: int,
    vehicles: int,
    config_eos: ConfigEOS,
    fake_measurement: Any,
) -> None:
    """Two values that are finite on their own can be infinite together."""
    devices = vehicle_devices(valued_vehicle(amount, capacity_wh))
    if vehicles == 2:
        devices["electric_vehicles"]["ev2"] = valued_vehicle(amount, capacity_wh)
    path = r"devices\.electric_vehicles\."
    names = ", ".join(f"{path}ev{n}.soc_value_steps" for n in range(1, vehicles + 1))
    cause = f"^{names}: the amounts are too large .*profile_adjustment.nominal_capacity_wh"
    soc = {f"ev{n}": 80 for n in range(1, vehicles + 1)}
    with pytest.raises(ValueError, match=cause) as error:
        await resolve_task(config_eos, devices, {"bat1": 50, **soc})
    assert "inf" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [0.3, 100_000.0])
async def test_vehicles_with_normal_and_high_values_are_planned(
    amount: float, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    devices = vehicle_devices(valued_vehicle(amount))
    devices["electric_vehicles"]["ev2"] = valued_vehicle(amount)
    task = await resolve_task(config_eos, devices, {"bat1": 50, "ev1": 80, "ev2": 80})
    outcome = run_planning(task)
    assert outcome.breakdown.vehicle_value_eur >= 2 * 48 * amount  # at least the first 80 %
    assert np.isfinite(outcome.breakdown.total_eur)


@pytest.mark.asyncio
async def test_an_objective_that_is_only_infinite_with_the_other_costs_is_an_error(
    config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """The value of the vehicle and the revenue are finite, but not their sum."""
    soc = {"bat1": 50, "ev1": 99}

    async def task_with(amount: float, tariff: float) -> Any:
        series = forecast_series("optimize_input_1.json", 3600)
        series["feed_in_tariff_per_wh"] = [tariff] * len(series["feed_in_tariff_per_wh"])
        devices = vehicle_devices(valued_vehicle(amount))
        return await resolve_task(config_eos, devices, soc, forecasts=series)

    value = run_planning(await task_with(2.9e306, 7e-5)).breakdown
    assert np.isfinite(value.total_eur) and value.vehicle_value_eur > 1.7e308
    revenue = run_planning(await task_with(0.3, 1e303))
    assert np.isfinite(revenue.breakdown.total_eur) and revenue.result.total_revenue_eur > 1e307
    task = await task_with(2.9e306, 1e303)
    with pytest.raises(PlanningRejection, match="^The objective of the plan is not finite"):
        run_planning(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("capacity_wh", "amount"),
    [(1_000_000, 10.0), (5_000_000, 0.5), (5_000_000, 2000.0), (100_000_000, 10.0)],
)
async def test_very_large_storages_with_realistic_values_are_never_rejected(
    capacity_wh: int, amount: float, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """Up to 100 MWh at the highest price of the European intraday markets, about 10 EUR."""
    adjustment = {"nominal_capacity_wh": capacity_wh, "max_charge_power_w": 500_000}
    vehicle = {
        **CHARGER_11KW,
        "profile_adjustment": adjustment,
        "soc_value_steps": [[100, amount]],
    }
    task = await resolve_task(config_eos, vehicle_devices(vehicle), {"bat1": 50, "ev1": 30})
    assert task.objective.vehicle_targets[0].value_steps == ((100.0, amount),)


# ------------------------------------------------------------------------- the SoC range

# Every packaged profile, so a new one is covered as well.
PROFILES = sorted(
    path.stem
    for path in (Path(akkudoktoreos.__file__).parent / "data/profile/battery").glob("*.json")
)
ONE_BATTERY: dict[str, Any] = {
    "batteries": {"bat1": BATTERY},
    "inverters": {"inv1": {"battery_id": "bat1", "profile_adjustment": {"nominal_power_w": 8000}}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("limits", [(0, 0), (5, 5), (0, 5), (10, 90), (0, 100), (100, 100)])
async def test_every_valid_soc_range_reaches_the_planner_unchanged(
    limits: tuple[int, int], config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """The planner gets the SoC range of the configuration."""
    low, high = limits
    battery = {**BATTERY, "min_soc_percentage": low, "max_soc_percentage": high}
    task = await resolve_task(
        config_eos, {**ONE_BATTERY, "batteries": {"bat1": battery}}, {"bat1": 50}
    )
    unit = task.problem.batteries[0]
    assert (unit.min_soc_pct, unit.max_soc_pct) == (low, high)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", PROFILES)
async def test_no_packaged_profile_narrows_the_soc_range(
    profile: str, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    """The widest SoC range reaches the planner unchanged, whatever the battery profile."""
    battery = {
        **BATTERY,
        "battery_profile": profile,
        "min_soc_percentage": 0,
        "max_soc_percentage": 100,
    }
    task = await resolve_task(
        config_eos, {**ONE_BATTERY, "batteries": {"bat1": battery}}, {"bat1": 50}
    )
    unit = task.problem.batteries[0]
    assert (unit.min_soc_pct, unit.max_soc_pct) == (0, 100)


def narrow_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let every battery use the generic profile with the technical bounds 10 ... 95 %."""
    generic = get_profile_store().get(BatteryProfileSettings, "generic-lfp")
    narrow = replace(generic, technical_min_soc_percent=10.0, technical_max_soc_percent=95.0)
    monkeypatch.setattr(BatteriesCommonSettings, "_load_battery_profile", lambda self: narrow)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limits", "expected"),
    [((0, 100), (10, 95)), ((5, 50), (10, 50)), ((0, 10), (10, 10)), ((95, 100), (95, 95))],
)
async def test_a_range_partly_outside_the_profile_is_narrowed(
    limits: tuple[int, int],
    expected: tuple[int, int],
    config_eos: ConfigEOS,
    fake_measurement: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    narrow_profile(monkeypatch)
    battery = {**BATTERY, "min_soc_percentage": limits[0], "max_soc_percentage": limits[1]}
    task = await resolve_task(
        config_eos, {**ONE_BATTERY, "batteries": {"bat1": battery}}, {"bat1": 50}
    )
    unit = task.problem.batteries[0]
    assert (unit.min_soc_pct, unit.max_soc_pct) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("limits", [(0, 5), (96, 100)])
async def test_a_range_outside_the_profile_gives_no_planning_task(
    limits: tuple[int, int],
    config_eos: ConfigEOS,
    fake_measurement: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A valid setting that the profile excludes: the planner never gets wider limits."""
    narrow_profile(monkeypatch)
    battery = {**BATTERY, "min_soc_percentage": limits[0], "max_soc_percentage": limits[1]}
    with pytest.raises(BatterySocRangeError, match="'bat1'.*technical SoC bounds"):
        await resolve_task(
            config_eos, {**ONE_BATTERY, "batteries": {"bat1": battery}}, {"bat1": 50}
        )


@pytest.mark.asyncio
async def test_the_empty_range_of_a_vehicle_does_not_cancel_the_run(
    config_eos: ConfigEOS, fake_measurement: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Today's values of a vehicle: the target falls to the lower bound of the profile."""
    narrow_profile(monkeypatch)
    vehicle = {**VEHICLE, "min_soc_percentage": 98, "max_soc_percentage": 100}
    task = await resolve_task(
        config_eos, {**ONE_BATTERY, "electric_vehicles": {"ev1": vehicle}}, {"bat1": 50, "ev1": 20}
    )
    assert task.objective.vehicle_targets[0].target_soc_pct == 10.0
    assert task.problem.vehicles[0].max_soc_pct == 95.0


class TestPooledChargeRates:
    """The grid charge levels of the tail, where the batteries are one."""

    @staticmethod
    def unit(power_w: float, *rates: float) -> StorageParams:
        """Return a battery with a charge power and its levels."""
        return StorageParams(capacity_wh=1000.0, max_charge_power_w=power_w, charge_rates=rates)

    @pytest.mark.parametrize(
        ("units", "expected"),
        [
            ([(1000.0, 0.0, 0.5, 1.0), (3000.0, 0.0, 0.5, 1.0)], (0.5, 1.0)),
            # The larger battery may not charge from the grid: 1 of 4 kW.
            ([(1000.0, 0.0, 1.0), (3000.0, 0.0)], (0.25,)),
            # At 0.5 only the first, at 1.0 the first with 0.5 and the second with 1.0.
            ([(1000.0, 0.0, 0.5), (3000.0, 0.0, 1.0)], (0.125, 0.875)),
            ([(1000.0, 0.0), (3000.0, 0.0)], ()),
            ([], ()),
        ],
    )
    def test_no_battery_charges_above_its_own_levels(
        self, units: list[tuple[float, ...]], expected: tuple[float, ...]
    ) -> None:
        pooled = pooled_charge_rates([self.unit(*values) for values in units])
        assert pooled == pytest.approx(expected)
