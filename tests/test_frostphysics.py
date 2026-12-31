"""Defrost mode ``frost_physics``: rule, both planning paths, flags, plan output, linear program."""

import math
from typing import Any, Optional

import numpy as np
import pytest
import test_searchscenarios as sc

from akkudoktoreos.devices.heatpump import (
    HeatPumpDefrostSettings,
    HeatPumpProfile,
    evaluate_heat_pump,
    frost_defrost_rate_per_hour,
    get_heat_pump_operating_points,
)
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.thermal import ThermalParams
from akkudoktoreos.optimization.kernel import PlanningProblem
from akkudoktoreos.optimization.objective import Objective, ObjectiveSettings
from akkudoktoreos.optimization.search import (
    DeviceSearch,
    SearchResult,
    SearchSettings,
    check_plan,
)
from akkudoktoreos.prediction.weatherabc import WeatherDataRecord
from akkudoktoreos.thermal.planninginput import build_thermal_device
from akkudoktoreos.thermal.thermaldistribution import DirectDistributionSettings
from akkudoktoreos.thermal.thermalmodels import ThermalComfortBand, ThermalPlan

FROST = HeatPumpDefrostSettings(mode="frost_physics", frost_energy_per_defrost_kwh=0.29)
BAND = ThermalComfortBand(min_temperature_c=20.0, target_temperature_c=21.0, max_temperature_c=23.0)
SEARCH = SearchSettings(thermal_order="first", max_passes=4)


def operating_profile(cop_includes_defrost: Optional[bool] = False) -> HeatPumpProfile:
    """Return a split air conditioner with paired points like the live profile (shortened)."""
    rows = {
        -7.0: [(2800, 460), (4500, 961), (7888, 2340)],
        -3.0: [(3087, 460), (4500, 849), (8509, 2340)],
        0.0: [(3331, 460), (4500, 771), (9008, 2340)],
        2.0: [(3459, 460), (4500, 721), (9356, 2340)],
        6.0: [(2891, 340), (4500, 566), (10094, 2340)],
    }
    return HeatPumpProfile.model_validate(
        {
            "profile_id": "split",
            "heat_pump_type": "air_to_air",
            "thermal_max_points": [
                {
                    "outdoor_temperature_c": t,
                    "delivery_temperature_c": 20.0,
                    "thermal_power_w": r[-1][0],
                }
                for t, r in rows.items()
            ],
            "operating_points": [
                {
                    "outdoor_temperature_c": t,
                    "delivery_temperature_c": 20.0,
                    "thermal_power_w": q,
                    "electric_power_w": e,
                    "point_id": f"p{t}-{q}",
                    "source": "test",
                }
                for t, r in rows.items()
                for q, e in r
            ],
            "operating_point_interpolation": "linear_common_heat",
            "cop_includes_defrost": cop_includes_defrost,
            "provenance": {
                "source": "test",
                "quality": "user_supplied",
                "electric_power_basis": "total_system",
            },
        }
    )


def device(
    profile: HeatPumpProfile,
    outdoor: Any,
    humidity: Any,
    defrost: Optional[HeatPumpDefrostSettings] = FROST,
    **kwargs: Any,
) -> Any:
    outdoor_c = np.asarray(outdoor, dtype=float)
    return build_thermal_device(
        sc.HEAT_BUILDING,
        DirectDistributionSettings(kind="direct"),
        profile,
        outdoor_c=outdoor_c,
        comfort_bands=[BAND] * len(outdoor_c),
        initial_temperature_c=[21.0, 21.0],
        delivery_temperature_c=20.0,
        relative_humidity=None if humidity is None else np.asarray(humidity, dtype=float),
        defrost=defrost,
        **kwargs,
    )


class TestRule:
    @pytest.mark.parametrize("humidity", [80.0, 95.0, 100.0])
    @pytest.mark.parametrize("outdoor_c", [5.0, 6.0, 8.0, 12.0])
    def test_no_defrost_from_five_degrees(self, outdoor_c: float, humidity: float) -> None:
        assert frost_defrost_rate_per_hour(outdoor_c, humidity, FROST) == 0.0

    def test_reference_values(self) -> None:
        # Zone 1 below 1 C, 0 at 5 C; gate 0 at 80 %, 1 at 100 %; lambda0 0.58 per run hour.
        assert frost_defrost_rate_per_hour(-2.0, 100.0, FROST) == pytest.approx(0.58)
        assert frost_defrost_rate_per_hour(3.0, 100.0, FROST) == pytest.approx(0.29)
        assert frost_defrost_rate_per_hour(-2.0, 90.0, FROST) == pytest.approx(0.29)
        assert frost_defrost_rate_per_hour(3.0, 90.0, FROST) == pytest.approx(0.145)

    def test_maximum_between_minus_three_and_zero_at_saturation(self) -> None:
        temperatures = np.arange(-10.0, 10.01, 0.25)
        rates = np.array([frost_defrost_rate_per_hour(t, 100.0, FROST) for t in temperatures])
        band = (temperatures >= -3.0) & (temperatures <= 0.0)
        assert np.all(rates[band] == rates.max())
        assert rates.max() == pytest.approx(0.58)
        assert np.all(np.diff(rates) <= 0.0)  # never rises with the temperature

    def test_monotone_in_humidity(self) -> None:
        for outdoor in (-5.0, -2.0, 0.0, 2.0, 4.0):
            rates = [
                frost_defrost_rate_per_hour(outdoor, rh, FROST)
                for rh in np.arange(50.0, 100.01, 1.0)
            ]
            assert np.all(np.diff(rates) >= 0.0)
            assert rates[-1] > 0.0

    def test_dry_air_does_not_frost(self) -> None:
        assert frost_defrost_rate_per_hour(-2.0, 60.0, FROST) == 0.0
        assert frost_defrost_rate_per_hour(-2.0, 80.0, FROST) == 0.0

    def test_ramps_must_ascend(self) -> None:
        with pytest.raises(ValueError, match="frost_zone_end_c"):
            HeatPumpDefrostSettings(frost_zone_full_below_c=5.0, frost_zone_end_c=5.0)
        with pytest.raises(ValueError, match="gate"):
            HeatPumpDefrostSettings(
                frost_humidity_gate_start_percent=97.0, frost_humidity_gate_full_percent=90.0
            )


class TestOperatingPoints:
    def test_extra_electricity_is_rate_times_energy(self) -> None:
        profile = operating_profile()
        unit = device(profile, [0.0] * 4, [100.0] * 4)
        off = device(profile, [0.0] * 4, [100.0] * 4, defrost=None)
        table = get_heat_pump_operating_points(
            profile, WeatherDataRecord(weather_temp_air=0.0), 20.0
        )
        count = int(unit.operating_count[0])
        assert count == len(table)
        assert unit.defrost_flags == ("defrost_frost_physics_expected_count_not_event_prediction",)
        for index, point in enumerate(table):
            # The same rate at every load: the load does not cause the frost.
            rate = frost_defrost_rate_per_hour(0.0, 100.0, FROST)
            assert rate > 0.0
            assert unit.defrost_rate_per_hour[0, index] == pytest.approx(rate)
            extra = unit.operating_electric_w[0, index] - off.operating_electric_w[0, index]
            assert extra == pytest.approx(rate * 0.29 * 1000.0)
            assert unit.defrost_electric_w[0, index] == pytest.approx(extra)
        # The heat is unchanged; the electricity still rises with the heat.
        assert unit.operating_heat_w.tobytes() == off.operating_heat_w.tobytes()
        assert np.all(np.diff(unit.operating_electric_w[0, :count]) > 0.0)

    def test_default_energy_per_defrost_scales_with_the_largest_heat(self) -> None:
        profile = operating_profile()
        unit = device(
            profile, [0.0], [100.0], defrost=HeatPumpDefrostSettings(mode="frost_physics")
        )
        rate = unit.defrost_rate_per_hour[0, 0]
        largest = 10094.0
        assert unit.defrost_electric_w[0, 0] == pytest.approx(rate * 0.08 * largest)

    def test_cop_with_defrost_is_unchanged(self) -> None:
        profile = operating_profile(cop_includes_defrost=True)
        unit = device(profile, [-2.0] * 3, [100.0] * 3)
        off = device(profile, [-2.0] * 3, [100.0] * 3, defrost=None)
        assert unit.operating_electric_w.tobytes() == off.operating_electric_w.tobytes()
        assert unit.defrost_rate_per_hour is None
        assert "defrost_correction_skipped_already_in_cop" in unit.defrost_flags
        assert unit.defrost_at(0, 4000.0) is None

    def test_unknown_basis_needs_consent(self) -> None:
        profile = operating_profile(cop_includes_defrost=None)
        unit = device(profile, [-2.0], [100.0])
        off = device(profile, [-2.0], [100.0], defrost=None)
        assert unit.operating_electric_w.tobytes() == off.operating_electric_w.tobytes()
        assert "defrost_correction_skipped_unknown_cop_basis" in unit.defrost_flags
        allowed = device(
            profile,
            [-2.0],
            [100.0],
            defrost=FROST.model_copy(update={"allow_unknown_cop_basis": True}),
        )
        assert np.all(allowed.operating_electric_w[0] > off.operating_electric_w[0])

    @pytest.mark.parametrize("humidity", [None, [100.0, math.nan, 100.0]])
    def test_missing_humidity_adds_nothing_and_flags(self, humidity: Any) -> None:
        profile = operating_profile()
        unit = device(profile, [-2.0] * 3, humidity)
        off = device(profile, [-2.0] * 3, None, defrost=None)
        assert unit.operating_electric_w.tobytes() == off.operating_electric_w.tobytes()
        assert "defrost_correction_skipped_missing_humidity" in unit.defrost_flags
        assert unit.defrost_rate_per_hour is None

    def test_mode_off_is_bit_identical(self) -> None:
        profile = operating_profile()
        outdoor = np.linspace(-6.0, 5.0, 24)
        default = device(profile, outdoor, [100.0] * 24, defrost=None)
        off = device(profile, outdoor, [100.0] * 24, defrost=HeatPumpDefrostSettings())
        heuristic = device(
            profile, outdoor, [100.0] * 24, defrost=HeatPumpDefrostSettings(mode="html_heuristic")
        )
        for unit in (off, heuristic):
            assert unit.defrost_rate_per_hour is None and unit.defrost_flags == ()
            for name in ("operating_heat_w", "operating_electric_w", "operating_count"):
                assert getattr(unit, name).tobytes() == getattr(default, name).tobytes()
        # And identical to the paired points of the profile itself.
        for slot, outdoor_c in enumerate(outdoor):
            table = get_heat_pump_operating_points(
                profile, WeatherDataRecord(weather_temp_air=float(outdoor_c)), 20.0
            )
            expected = np.array([p.electric_power_w for p in table])
            assert default.operating_electric_w[slot, : len(table)].tobytes() == expected.tobytes()

    def test_electric_limit_cuts_rates_with_the_table(self) -> None:
        profile = operating_profile()
        unit = device(profile, [0.0], [100.0], max_electric_power_w=1500.0)
        count = int(unit.operating_count[0])
        assert unit.operating_electric_w[0, count - 1] == pytest.approx(1500.0)
        assert unit.defrost_rate_per_hour[0, :count] == pytest.approx(0.58)
        assert unit.defrost_electric_w[0, :count] == pytest.approx(0.58 * 290.0)

    def test_water_source_is_rejected(self) -> None:
        profile = HeatPumpProfile.model_validate(
            operating_profile().model_dump() | {"heat_pump_type": "brine_to_water"}
        )
        with pytest.raises(ValueError, match="frost"):
            device(profile, [0.0], [100.0], source_temperature_c=[5.0])


class TestFixedCop:
    def test_multiplier_folds_rate_times_energy_into_the_cop(self) -> None:
        profile = sc.HEAT_PROFILE.model_copy(update={"cop_includes_defrost": False})
        weather = WeatherDataRecord(weather_temp_air=-2.0, weather_relative_humidity=100.0)
        plain = evaluate_heat_pump(profile, weather, 20.0, thermal_load_w=3000.0)
        frost = evaluate_heat_pump(profile, weather, 20.0, thermal_load_w=3000.0, defrost=FROST)
        rate = frost_defrost_rate_per_hour(-2.0, 100.0, FROST)
        electric = 3000.0 / plain.cop
        assert frost.defrost_rate_per_hour == pytest.approx(rate)
        assert frost.defrost_multiplier == pytest.approx(electric / (electric + rate * 290.0))
        assert 3000.0 / frost.cop == pytest.approx(electric + rate * 290.0)
        assert "defrost_frost_physics_electricity_added" in frost.quality_flags

    def test_fixed_path_device_records_rates(self) -> None:
        profile = sc.HEAT_PROFILE.model_copy(update={"cop_includes_defrost": False})
        unit = device(profile, [-2.0, 12.0], [100.0, 100.0])
        off = device(profile, [-2.0, 12.0], [100.0, 100.0], defrost=None)
        assert unit.defrost_rate_per_hour[0, 0] > 0.0
        assert np.all(unit.operating_electric_w[0] > off.operating_electric_w[0])
        assert unit.operating_electric_w[1].tobytes() == off.operating_electric_w[1].tobytes()
        extra = unit.operating_electric_w[0] - off.operating_electric_w[0]
        assert unit.defrost_electric_w[0] == pytest.approx(extra)


class TestPlanOutput:
    def test_defrost_at_planned_heat(self) -> None:
        unit = device(operating_profile(), [0.0] * 2, [100.0] * 2)
        first = float(unit.operating_heat_w[0, 0])
        rate0 = float(unit.defrost_rate_per_hour[0, 0])
        # Time sharing below the first point: the rate of that point, the extra scaled by the
        # run share, the probability with the run hours.
        rate, extra, probability = unit.defrost_at(0, first / 2)
        assert rate == pytest.approx(rate0)
        assert extra == pytest.approx(unit.defrost_electric_w[0, 0] / 2)
        assert probability == pytest.approx(1.0 - math.exp(-rate0 * 0.5 * 0.25))
        # Above the first point: full run share.
        rate, extra, probability = unit.defrost_at(0, 4500.0)
        assert rate == pytest.approx(rate0)
        assert extra == pytest.approx(rate * 290.0)
        assert probability == pytest.approx(1.0 - math.exp(-rate * 0.25))
        # Without heat nothing runs.
        assert unit.defrost_at(1, 0.0) == (pytest.approx(rate0), 0.0, 0.0)


def small_house(
    humidity: np.ndarray, defrost: Optional[HeatPumpDefrostSettings]
) -> tuple[PlanningProblem, Objective, SearchResult]:
    slots = len(humidity)
    unit = build_thermal_device(
        sc.HEAT_BUILDING,
        DirectDistributionSettings(kind="direct"),
        operating_profile(),
        outdoor_c=np.full(slots, -2.0),
        comfort_bands=[BAND] * slots,
        initial_temperature_c=[21.0, 21.0],
        delivery_temperature_c=20.0,
        electrical=sc.HEAT_ELECTRICAL,
        relative_humidity=humidity,
        defrost=defrost,
        reference_room_c=BAND.target_temperature_c,
    )
    problem = PlanningProblem(
        slot_duration_h=0.25,
        pv_wh=np.zeros(slots),
        load_wh=np.full(slots, 60.0),
        import_price_per_wh=np.full(slots, 0.0003),
        feed_in_tariff_per_wh=np.zeros(slots),
        inverters=(InverterParams(max_power_w=8000.0, battery_index=None),),
        thermal=(unit,),
    )
    objective = Objective(problem, ObjectiveSettings())
    result = DeviceSearch(problem, objective, settings=SEARCH).solve()
    return problem, objective, result


class TestLinearProgram:
    def test_run_time_moves_into_dry_slots_at_equal_comfort(self) -> None:
        # Alternating humid (100 %) and dry (60 %) hours at -2 C, flat price.
        humidity = np.tile(np.repeat([100.0, 60.0], 4), 6)
        dry = humidity < 90.0
        off_problem, off_objective, off = small_house(humidity, None)
        problem, objective, frost = small_house(humidity, FROST)
        for p, r in ((off_problem, off), (problem, frost)):
            assert check_plan(p, r.plan) == []
            assert np.all(np.isfinite(r.plan.thermal_heat_w))
        off_heat = off.plan.thermal_heat_w[0]
        heat = frost.plan.thermal_heat_w[0]
        assert heat[dry].sum() / heat.sum() > off_heat[dry].sum() / off_heat.sum() + 0.05
        # Same comfort: the room stays in the band in both plans.
        assert frost.objective.comfort_penalty_eur == pytest.approx(
            off.objective.comfort_penalty_eur, abs=0.01
        )
        assert frost.objective.protection_penalty_eur == pytest.approx(0.0, abs=1e-9)


class TestThermalPlanOutput:
    def plans(
        self, defrost: Optional[HeatPumpDefrostSettings]
    ) -> tuple[ThermalParams, ThermalPlan]:
        from akkudoktoreos.optimization.kernel import simulate
        from akkudoktoreos.optimization.request.grid import Forecasts, build_time_grid
        from akkudoktoreos.optimization.request.task import PlanningTask
        from akkudoktoreos.optimization.request.thermal import ThermalDeviceInfo
        from akkudoktoreos.optimization.search import SearchSpace
        from akkudoktoreos.optimization.solution import thermal_plans_of
        from akkudoktoreos.utils.datetimeutil import to_datetime

        humidity = np.array([100.0, 100.0, 60.0, 100.0])
        problem, objective, result = small_house(humidity, defrost)
        plan = result.plan
        plan.thermal_heat_w[0] = [0.0, 1500.0, 4000.0, 4500.0]
        start = to_datetime("2026-12-07T22:00:00+01:00", in_timezone="Europe/Berlin")
        grid = build_time_grid(
            interval_seconds=900,
            horizon_hours=1,
            tail_horizon_hours=0,
            prediction_hours=1,
            start=start,
            observation=start,
        )
        info = ThermalDeviceInfo(
            zone_id="living",
            source_id="ac",
            params=problem.thermal[0],
            bands=(BAND,) * problem.slots,
            comfort_eur_per_kh=0.0,
            protection_eur_per_kh=0.0,
        )
        task = PlanningTask(
            problem=problem,
            objective=objective.settings,
            search=SEARCH,
            space=SearchSpace(),
            grid=grid,
            forecasts=Forecasts(
                pv_wh=problem.pv_wh,
                load_wh=problem.load_wh,
                price_per_wh=problem.import_price_per_wh,
                tariff_per_wh=problem.feed_in_tariff_per_wh,
                control_slots=problem.slots,
            ),
            thermal=(info,),
        )
        (control,) = thermal_plans_of(task, plan, simulate(problem, plan), 600)
        return problem.thermal[0], control

    def test_fields_per_interval(self) -> None:
        unit, control = self.plans(FROST)
        assert control.defrost_flags == (
            "defrost_frost_physics_expected_count_not_event_prediction",
        )
        values = [
            (i.defrost_rate_per_run_hour, i.defrost_extra_electric_w, i.defrost_probability)
            for i in control.intervals
        ]
        assert values[0][1:] == (0.0, 0.0)  # no heat planned
        for slot, heat in ((1, 1500.0), (3, 4500.0)):
            expected = unit.defrost_at(slot, heat)
            assert values[slot] == pytest.approx(expected)
            probability = values[slot][2]
            assert probability is not None and probability > 0.0
        assert values[2] == (0.0, 0.0, 0.0)  # dry slot
        dumped = control.model_dump(mode="json")
        assert dumped["intervals"][3]["defrost_probability"] == pytest.approx(values[3][2])

    def test_fields_are_none_without_the_mode(self) -> None:
        _, control = self.plans(None)
        assert control.defrost_flags == ()
        assert all(
            i.defrost_rate_per_run_hour is None
            and i.defrost_extra_electric_w is None
            and i.defrost_probability is None
            for i in control.intervals
        )
