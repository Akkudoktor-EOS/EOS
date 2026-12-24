"""Integration checks for AC vehicle charging and idle inverter energy."""

from dataclasses import replace

import numpy as np
import pytest
from pydantic import ValidationError

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.devices import DevicesCommonSettings
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.profile.inverterprofile import InverterProfileSettings
from akkudoktoreos.devices.profile.profilecurve import PrecomputedCurve
from akkudoktoreos.devices.profile.profilestore import get_profile_store
from akkudoktoreos.devices.settings.batteryresolution import BatteryOperatingPoint
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.devices.settings.inverterresolution import InverterOperatingPoint
from akkudoktoreos.devices.settings.invertersettings import InverterCommonSettings
from akkudoktoreos.optimization.kernel import (
    GridConnection,
    Plan,
    PlanningProblem,
    simulate,
)


def problem_for(inverter: InverterParams, slots: int = 1) -> PlanningProblem:
    """Return quarter-hour slots at 30 ct/kWh with no external demand."""
    return PlanningProblem(
        slot_duration_h=0.25,
        pv_wh=np.zeros(slots),
        load_wh=np.zeros(slots),
        import_price_per_wh=np.full(slots, 0.0003),
        feed_in_tariff_per_wh=np.zeros(slots),
        inverters=(inverter,),
    )


class TestVehicleEfficiency:
    """Use AC watts at the wallbox regardless of the pack size."""

    @pytest.mark.parametrize("capacity", [40000, 80000])
    def test_ac_to_pack_once(self, config_eos: ConfigEOS, capacity: int) -> None:
        devices = DevicesCommonSettings.model_validate(
            {
                "batteries": {"house": {}},
                "electric_vehicles": {
                    "car": {
                        "profile_adjustment": {
                            "nominal_capacity_wh": capacity,
                            "max_charge_power_w": 11000,
                        }
                    }
                },
            }
        )
        assert devices.batteries and devices.batteries["house"].battery_profile == "generic-lfp"
        assert devices.electric_vehicles
        car = devices.electric_vehicles["car"]
        assert car.battery_profile == "generic-ev"
        vehicle = car.to_storage_params(None, True, initial_soc_percentage=50, is_vehicle=True)
        assert vehicle.capacity_wh == capacity
        assert vehicle.charging_efficiency == pytest.approx(0.931)
        problem = replace(
            problem_for(InverterParams(10000, battery_index=None, ac_to_dc_efficiency=0.7), 4),
            vehicles=(vehicle,),
        )
        plan = Plan.idle(problem)
        power = np.array([0, 2300, 4100, 11000])
        plan.vehicle_charge[0] = power / 11000
        result = simulate(problem, plan)
        assert result.grid_import_wh == pytest.approx(power / 4)
        # One percent power grid in the compiled storage model.
        assert result.charge_stored_wh[0] == pytest.approx(
            power / 4 * [0, 0.858, 0.906, 0.931], abs=2
        )
        assert result.vehicle_loss_wh == pytest.approx(power / 4 - result.charge_stored_wh[0])
        assert result.energy_balance_residual_wh == pytest.approx(np.zeros(4), abs=1e-8)

    def test_explicit_profiles_and_constants_win(self, config_eos: ConfigEOS) -> None:
        preset = BatteriesCommonSettings(device_id="typed")
        devices = DevicesCommonSettings.model_validate(
            {
                "electric_vehicles": {
                    "typed": preset,
                    "custom": {"battery_profile": "custom"},
                    "legacy": {"battery_profile": "legacy-flat"},
                    "manual": {
                        "battery_profile": "legacy-flat",
                        "profile_adjustment": {
                            "nominal_capacity_wh": 62000,
                            "charge_efficiency": 0.83,
                        },
                    },
                }
            }
        )
        cars = devices.electric_vehicles
        assert cars and cars["typed"].battery_profile == "generic-ev"
        assert preset.battery_profile == "generic-lfp"
        update = devices.model_dump(exclude_unset=True, exclude_computed_fields=True)
        assert "battery_profile" not in update["electric_vehicles"]["typed"]
        assert update["electric_vehicles"]["custom"]["battery_profile"] == "custom"

        assert cars["custom"].battery_profile == "custom"
        fallback, _ = cars["custom"].resolve_operating_parameters_or_defaults(report=False)
        assert fallback.profile is not None
        assert fallback.profile.efficiency_reference_capacity_wh == 50000
        assert cars["legacy"].battery_profile == "legacy-flat"
        unit = cars["manual"].to_storage_params(
            None, True, initial_soc_percentage=10, is_vehicle=True
        )
        assert unit.charging_efficiency == 0.83
        assert unit.charging_efficiency_curve is None


class TestEfficiencyCalibration:
    """Check that the configured power sets the reference for each direction."""

    @pytest.mark.parametrize("capacity", [40000, 80000])
    def test_vehicle_known_at_wallbox_limit(self, config_eos: ConfigEOS, capacity: int) -> None:
        car = BatteriesCommonSettings.model_validate(
            {
                "device_id": "car",
                "battery_profile": "generic-ev",
                "profile_adjustment": {
                    "nominal_capacity_wh": capacity,
                    "max_charge_power_w": 11000,
                    "charge_efficiency": 0.94,
                },
            }
        )
        partial = car.resolve_operating_parameters(BatteryOperatingPoint(charge_power_w=2300))
        expected = 1 - (1 - 0.858) * (1 - 0.94) / (1 - 0.931)
        assert partial.charging_efficiency == pytest.approx(expected)
        unit = car.to_storage_params(None, True, initial_soc_percentage=50, is_vehicle=True)
        assert unit.charging_efficiency == pytest.approx(0.94)
        assert unit.charging_efficiency_curve is not None
        assert unit.charging_efficiency_curve[-1][1] == pytest.approx(0.94)
        problem = replace(
            problem_for(InverterParams(5000, battery_index=None), 2), vehicles=(unit,)
        )
        plan = Plan.idle(problem)
        plan.vehicle_charge[0] = [2300 / 11000, 1]
        result = simulate(problem, plan)
        assert result.charge_stored_wh[0] == pytest.approx([575 * expected, 2750 * 0.94], abs=1)
        assert result.energy_balance_residual_wh == pytest.approx(np.zeros(2), abs=1e-8)
        # Another vehicle sharing the same cached profile retains the original curve.
        assert partial.profile is not None
        assert partial.profile.charge_efficiency_at(0.22) == pytest.approx(0.931)

    def test_limited_wallbox(self, config_eos: ConfigEOS) -> None:
        car = BatteriesCommonSettings.model_validate(
            {
                "device_id": "car",
                "battery_profile": "generic-ev",
                "profile_adjustment": {
                    "nominal_capacity_wh": 72000,
                    "max_charge_power_w": 4100,
                    "charge_efficiency": 0.9,
                },
            }
        )
        unit = car.to_storage_params(None, True, initial_soc_percentage=50, is_vehicle=True)
        assert unit.charging_efficiency == pytest.approx(0.9)
        assert unit.charging_efficiency_curve
        assert unit.charging_efficiency_curve[0][1] == pytest.approx(1 - 0.2 * 0.1 / 0.094)
        assert unit.charging_efficiency_curve[-1][1] == pytest.approx(0.9)

    def test_battery_direction_and_temperature(self, config_eos: ConfigEOS) -> None:
        battery = BatteriesCommonSettings.model_validate(
            {
                "device_id": "house",
                "profile_adjustment": {
                    "nominal_capacity_wh": 10000,
                    "max_charge_power_w": 5000,
                    "max_discharge_power_w": 2500,
                    "charge_efficiency": 0.92,
                    "discharge_efficiency": 0.94,
                },
            }
        )
        unit = battery.to_storage_params(None, True, initial_soc_percentage=40)
        assert unit.charging_efficiency_curve and unit.discharging_efficiency_curve
        assert unit.charging_efficiency_curve[-1][1] == pytest.approx(0.92)
        assert unit.discharging_efficiency_curve[-1][1] == pytest.approx(0.94)
        assert unit.charging_efficiency_curve[0][1] == pytest.approx(0.95)
        assert unit.discharging_efficiency_curve[0][1] == pytest.approx(0.95)
        cold = battery.resolve_operating_parameters(BatteryOperatingPoint(temperature_degC=5))
        assert cold.max_charge_power_w == pytest.approx(1000)
        assert cold.charging_efficiency == pytest.approx(0.95)

    def test_inverter_caps_and_explicit_curve(self, config_eos: ConfigEOS) -> None:
        settings = InverterCommonSettings.model_validate(
            {
                "device_id": "hybrid",
                "profile_adjustment": {
                    "nominal_power_w": 10000,
                    "max_power_w": 5000,
                    "max_ac_charge_power_w": 3000,
                    "dc_to_ac_efficiency": 0.96,
                    "ac_to_dc_efficiency": 0.95,
                },
            }
        )
        unit = settings.to_inverter_params()
        assert unit.dc_to_ac_efficiency_curve and unit.ac_to_dc_efficiency_curve
        assert unit.dc_to_ac_efficiency_curve[-1][1] == pytest.approx(0.96)
        assert unit.dc_to_ac_efficiency_curve[0][1] == pytest.approx(0.84)
        assert unit.ac_to_dc_efficiency == pytest.approx(0.95)
        assert unit.ac_to_dc_efficiency_curve[0][1] == pytest.approx(0.825)
        hot = settings.resolve_operating_parameters(InverterOperatingPoint(temperature_degC=63))
        assert hot.max_ac_charge_power_w == pytest.approx(2400)
        assert hot.ac_to_dc_efficiency == pytest.approx(1 - (1 - 0.954) * 0.05 / 0.04)
        settings.profile_adjustment.dc_to_ac_efficiency_curve = [(0.0, 0.77), (1.0, 0.97)]
        settings.profile_adjustment.ac_to_dc_efficiency = 0
        override = settings.to_inverter_params()
        assert override.dc_to_ac_efficiency_curve
        assert override.dc_to_ac_efficiency_curve[0][1] == pytest.approx(0.77)
        assert override.dc_to_ac_efficiency_curve[-1][1] == pytest.approx(0.87)
        assert override.max_ac_charge_power_w == 0

    def test_invalid_fits_are_constant(self) -> None:
        curve = PrecomputedCurve.from_points([0.0, 1.0], [0.8, 0.99])
        assert curve.with_efficiency_at(1, 0.4).y == (0.4, 0.4)
        assert curve.with_efficiency_at(1, 1).y == (1, 1)
        flat = PrecomputedCurve.from_points([0.0, 1.0], [1, 1])
        assert flat.with_efficiency_at(1, 0.95).y == (0.95, 0.95)
        with pytest.raises(ValueError):
            curve.with_efficiency_at(1, 0)


class TestInverterStandby:
    """Check actual transfer, partial slots, independent units and the energy balance."""

    def test_generic_and_partial_slot(self, config_eos: ConfigEOS) -> None:
        inverter = InverterCommonSettings.model_validate(
            {"device_id": "hybrid", "profile_adjustment": {"nominal_power_w": 6000}}
        ).to_inverter_params()
        assert inverter.standby_power_w == 13
        problem = replace(
            problem_for(inverter, 3), first_slot_fraction=0.5, pv_wh=np.array([0.0, 0.0, 100.0])
        )
        result = simulate(problem, Plan.idle(problem))
        assert result.grid_import_wh == pytest.approx([1.625, 3.25, 0])
        assert result.losses_wh == pytest.approx([1.625, 3.25, 0])
        assert result.total_balance_eur == pytest.approx(4.875 * 0.0003)
        assert result.energy_balance_residual_wh == pytest.approx(np.zeros(3), abs=1e-8)

    def test_full_battery_stays_idle_despite_charge_request(self) -> None:
        battery = StorageParams(capacity_wh=10000, initial_soc_pct=100)
        idle = InverterParams(5000, battery_index=None)
        problem = replace(
            problem_for(idle),
            batteries=(battery,),
            inverters=(InverterParams(5000, standby_power_w=12),),
        )
        plan = Plan.idle(problem)
        plan.battery_grid_charge[0, 0] = 1.0
        result = simulate(problem, plan)
        assert result.grid_import_wh[0] == pytest.approx(3)
        assert result.battery_grid_charge_ac_wh[0, 0] == 0
        assert result.energy_balance_residual_wh[0] == pytest.approx(0)

    def test_profile_compatibility(self, config_eos: ConfigEOS) -> None:
        document = get_profile_store().load(InverterProfileSettings, "generic-hybrid").model_dump()
        document.pop("standby_power_w")
        assert (
            InverterProfileSettings.model_validate(document).compile_profile().standby_power_w == 0
        )
        for invalid in [-1, float("inf"), float("nan")]:
            with pytest.raises(ValidationError):
                InverterProfileSettings.model_validate({**document, "standby_power_w": invalid})

    def test_active_and_idle_siblings(self) -> None:
        battery = StorageParams(
            capacity_wh=10000,
            initial_soc_pct=50,
            charging_efficiency=1.0,
            discharging_efficiency=1.0,
            max_charge_power_w=4000,
            max_discharge_power_w=4000,
        )
        idle = InverterParams(5000, battery_index=None, standby_power_w=12)
        active = InverterParams(5000, battery_index=0, standby_power_w=20)
        problem = replace(
            problem_for(idle, 3),
            batteries=(battery,),
            inverters=(idle, active),
            load_wh=np.array([0.0, 500.0, 0.0]),
        )
        plan = Plan.idle(problem)
        plan.battery_grid_charge[0, 0] = 1.0
        result = simulate(problem, plan)
        assert result.grid_import_wh == pytest.approx([1003, 3, 8])
        assert result.losses_wh == pytest.approx([3, 3, 8])
        assert result.energy_balance_residual_wh == pytest.approx(np.zeros(3), abs=1e-8)

    @pytest.mark.parametrize("limit_w", [1000.0, 10.0])
    def test_standby_takes_its_part_of_the_import_limit(self, limit_w: float) -> None:
        """A held battery shaves the load, then charges, up to the limit minus the standby."""
        battery = StorageParams(
            capacity_wh=10000,
            initial_soc_pct=50,
            max_charge_power_w=4000,
            max_discharge_power_w=4000,
            peak_shaving=True,
            charge_power_step_w=50,
        )
        idle = InverterParams(5000, battery_index=None, standby_power_w=20)
        problem = replace(
            problem_for(idle, 2),
            batteries=(battery,),
            inverters=(InverterParams(5000, battery_index=0, standby_power_w=13), idle),
            load_wh=np.array([500.0, 0.0]),
            grid=GridConnection(import_limit_w=limit_w),
        )
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[:] = 0
        plan.battery_grid_charge[0, 1] = 1.0
        result = simulate(problem, plan)
        # The standby alone may exceed the limit; the battery does not give more than the load.
        first = max(limit_w * 0.25, 5.0)
        assert result.grid_import_wh[0] == pytest.approx(first)
        assert result.battery_discharge_ac_wh[0, 0] == pytest.approx(505.0 - first)
        if limit_w == 1000.0:
            assert result.grid_import_wh[1] == pytest.approx(250.0)
            assert result.total_import_excess_wh == 0.0
        assert result.energy_balance_residual_wh == pytest.approx(np.zeros(2), abs=1e-8)

    @pytest.mark.parametrize("count", [1, 2])
    def test_held_batteries_shave_what_their_own_standby_adds(self, count: int) -> None:
        """Load above, just below and well below the limit of 4 kW; idle inverters draw 13 W.

        A battery that discharges ends the standby of its inverter, the second one stays idle.
        """
        battery = StorageParams(capacity_wh=10000, initial_soc_pct=50, peak_shaving=True)
        problem = replace(
            problem_for(InverterParams(5000, battery_index=None), 3),
            slot_duration_h=1.0,
            batteries=(battery,) * count,
            inverters=tuple(
                InverterParams(5000, battery_index=index, standby_power_w=13)
                for index in range(count)
            ),
            load_wh=np.array([5000.0, 3995.0, 3900.0]),
            grid=GridConnection(import_limit_w=4000.0),
        )
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[:] = 0
        result = simulate(problem, plan)
        idle_wh = 13.0 * (count - 1)
        assert result.total_import_excess_wh == 0.0
        assert result.grid_import_wh == pytest.approx([4000.0, 3987.0 + idle_wh, 3913.0 + idle_wh])
        assert result.battery_discharge_ac_wh[0] == pytest.approx([1000.0 + idle_wh, 8.0, 0.0])
        assert np.all(result.battery_discharge_ac_wh[1:] == 0.0)
        assert result.energy_balance_residual_wh == pytest.approx(np.zeros(3), abs=1e-8)
