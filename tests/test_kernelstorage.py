"""Physics of one battery or vehicle: SoC limits, power budget of a slot, efficiencies.

Two levels are tested. ``Unit`` calls the step functions of the storage model for several
charges or discharges within one slot. ``run`` simulates a plan in the kernel, for what spans
several slots. Unless a test says otherwise the storage is lossless and a slot lasts one hour,
so a power in W and an energy in Wh have the same value. All expected values are derived by
hand, not taken from a simulation.
"""

from dataclasses import replace
from typing import Any, Optional

import numpy as np
import pytest
from pydantic import ValidationError
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    INVERTER,
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.models import storage as sto
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.settings.batterysettings import (
    BatteriesCommonSettings,
    BatteryProfileAdjustment,
)
from akkudoktoreos.optimization.kernel import (
    Plan,
    PlanningProblem,
    SimulationResult,
    simulate,
)
from akkudoktoreos.optimization.objective import (
    Objective,
    ObjectiveSettings,
    TerminalValueSettings,
)
from akkudoktoreos.optimization.search import DeviceSearch, check_plan, repair_plan
from akkudoktoreos.server.rest.optimizecompat import hourly_task
from akkudoktoreos.server.rest.optimizecompatmodels import (
    HourlyBattery,
    HourlyOptimizationRequest,
)
from akkudoktoreos.utils.datetimeutil import to_datetime


def battery(**update: Any) -> StorageParams:
    """Return a lossless 10 kWh battery at 50 %, with the changed fields."""
    values: dict[str, Any] = {
        "capacity_wh": 10_000.0,
        "initial_soc_pct": 50.0,
        "charging_efficiency": 1.0,
        "discharging_efficiency": 1.0,
        "max_charge_power_w": 10_000.0,
        "max_discharge_power_w": 10_000.0,
    }
    return StorageParams(**{**values, **update})


def lossy_battery(**update: Any) -> StorageParams:
    """Return a 10 kWh battery at 50 % that uses 20 % to 80 %, with 88 % efficiencies and 8 kW."""
    values: dict[str, Any] = {
        "min_soc_pct": 20.0,
        "max_soc_pct": 80.0,
        "charging_efficiency": 0.88,
        "discharging_efficiency": 0.88,
        "max_charge_power_w": 8_000.0,
        "max_discharge_power_w": 8_000.0,
    }
    return battery(**{**values, **update})


class Unit:
    """One storage within one slot: state of charge and the energy moved so far."""

    def __init__(self, params: StorageParams, slot_h: float = 1.0, scale: float = 1.0) -> None:
        """Prepare the storage at its initial state of charge.

        Args:
            params: The storage.
            slot_h: Slot duration [h].
            scale: Simulated part of the slot.
        """
        self.fields, self.tables, self.rates, _ = sto.pack_storages((params,), slot_h, 1)
        self.slot_h = slot_h
        self.scale = scale
        self.soc = np.array([params.initial_soc_pct / 100 * params.capacity_wh])
        self.charged_raw = np.zeros(1)
        self.charged_stored = np.zeros(1)
        self.discharged_raw = np.zeros(1)
        self.discharged_dc = np.zeros(1)

    def charge(self, energy_wh: float = 0.0, level: Optional[float] = None) -> tuple[float, float]:
        """Charge an offered raw energy or at a level; return the stored energy and the losses."""
        return sto.charge(
            self.fields,
            self.tables,
            self.rates,
            self.soc,
            self.charged_raw,
            self.charged_stored,
            np.array([np.inf]),
            0,
            energy_wh,
            0.0 if level is None else level,
            level is not None,
            self.slot_h,
            self.scale,
        )

    def discharge(self, request_wh: float) -> tuple[float, float]:
        """Discharge without a ceiling of the plan; return the delivered energy and the losses."""
        return sto.discharge(
            self.fields,
            self.tables,
            self.soc,
            self.discharged_raw,
            self.discharged_dc,
            0,
            request_wh,
            self.slot_h,
            self.scale,
            1.0,
        )

    def remaining(self) -> float:
        """Return the energy still deliverable within the slot [Wh]."""
        return sto.remaining_discharge_energy_dc_wh(
            self.fields,
            self.tables,
            self.soc[0],
            self.discharged_raw[0],
            0,
            self.slot_h,
            self.scale,
        )

    def rated(self) -> float:
        """Return the energy a full power discharge delivers in the slot [Wh]."""
        return sto.rated_discharge_energy_dc_wh(self.fields, self.tables, 0, self.scale)


def make_problem(
    unit: StorageParams,
    pv_wh: list[float],
    load_wh: Optional[list[float]] = None,
    slot_h: float = 1.0,
    **update: Any,
) -> PlanningProblem:
    """Return a problem of one storage behind a large lossless inverter.

    A battery gets the inverter, a vehicle is planned next to an inverter without battery.
    """
    slots = len(pv_wh)
    vehicle = unit.is_vehicle
    values: dict[str, Any] = {
        "slot_duration_h": slot_h,
        "pv_wh": np.array(pv_wh),
        "load_wh": np.zeros(slots) if load_wh is None else np.array(load_wh),
        "import_price_per_wh": np.full(slots, 3e-4),
        "feed_in_tariff_per_wh": np.full(slots, 8e-5),
        "batteries": () if vehicle else (unit,),
        "vehicles": (unit,) if vehicle else (),
        "inverters": (InverterParams(1e6, None if vehicle else 0),),
    }
    return PlanningProblem(**{**values, **update})


def run(
    problem: PlanningProblem,
    *,
    grid: Optional[list[float]] = None,
    vehicle: Optional[list[float]] = None,
    export: float = 0.0,
    pv_charge: float = 1.0,
) -> SimulationResult:
    """Simulate the plan with the given grid, vehicle, export and PV charge controls."""
    plan = Plan.idle(problem)
    if grid is not None:
        plan.battery_grid_charge[0] = grid
    if vehicle is not None:
        plan.vehicle_charge[0] = vehicle
    plan.battery_export[:] = export
    plan.battery_pv_charge[:] = pv_charge
    return simulate(problem, plan)


class TestSocLimits:
    """The state of charge stays within its limits and keeps a value below the minimum."""

    def test_simulation_starts_from_the_initial_state_every_time(self) -> None:
        problem = make_problem(lossy_battery(), [1_000.0, 0.0], [0.0, 500.0])
        first = run(problem)
        second = run(problem)
        assert first.soc_pct[0, 0] == 50.0
        assert first.final_soc_wh[0] != 5_000.0
        assert second.soc_pct[0, 0] == 50.0
        np.testing.assert_array_equal(first.soc_wh, second.soc_wh)

    def test_discharge_stops_at_the_minimum(self) -> None:
        unit = Unit(lossy_battery())
        delivered, losses = unit.discharge(5_000.0)
        # 5000 Wh stored, 2000 Wh reserve: 3000 Wh * 0.88.
        assert delivered == 2_640.0
        assert losses == pytest.approx(360.0)
        assert unit.soc[0] == 2_000.0

    @pytest.mark.parametrize("offered_wh", [4_000.0, 5_000.0, 20_000.0])
    def test_charge_stops_at_the_maximum(self, offered_wh: float) -> None:
        unit = Unit(lossy_battery())
        stored, losses = unit.charge(offered_wh)
        # 3000 Wh of room need 3000 / 0.88 Wh of input.
        assert stored == 3_000.0
        assert losses == pytest.approx(3_000.0 / 0.88 - 3_000.0)
        assert unit.soc[0] == 8_000.0

    @pytest.mark.parametrize("offered_wh", [1_000.0, 5_000.0])
    def test_full_battery_takes_nothing(self, offered_wh: float) -> None:
        unit = Unit(lossy_battery(initial_soc_pct=80.0))
        assert unit.charge(offered_wh) == (0.0, 0.0)
        assert unit.soc[0] == 8_000.0

    @pytest.mark.parametrize("request_wh", [1_000.0, 5_000.0])
    def test_battery_at_the_minimum_delivers_nothing(self, request_wh: float) -> None:
        unit = Unit(lossy_battery(initial_soc_pct=20.0))
        assert unit.discharge(request_wh) == (0.0, 0.0)
        assert unit.soc[0] == 2_000.0

    @pytest.mark.parametrize("slot_h", [0.25, 1.0])
    @pytest.mark.parametrize("initial_soc", [0.0, 5.0, 6.0])
    @pytest.mark.parametrize("load_wh", [0.0, 280.0])
    def test_discharge_preserves_energy_at_or_below_the_minimum(
        self, slot_h: float, initial_soc: float, load_wh: float
    ) -> None:
        """Neither the load nor an export raises a measured state below the reserve."""
        params = battery(capacity_wh=26_400.0, initial_soc_pct=initial_soc, min_soc_pct=6.0)
        initial_wh = initial_soc / 100 * 26_400.0
        unit = Unit(params, slot_h)
        for _ in range(2):
            assert unit.discharge(load_wh) == (0.0, 0.0)
        assert unit.discharged_dc[0] == 0.0
        assert unit.soc[0] == initial_wh

        problem = make_problem(params, [0.0] * 2, [load_wh] * 2, slot_h, direct_marketing=True)
        result = run(problem, export=1.0)
        assert result.soc_wh[0].tolist() == [initial_wh] * 2
        assert result.final_soc_wh[0] == initial_wh
        assert not result.discharge_dc_wh.any()
        assert result.grid_import_wh.tolist() == [load_wh] * 2

    def test_no_charge_where_the_plan_forbids_it(self) -> None:
        problem = make_problem(lossy_battery(), [0.0, 4_000.0])
        result = run(problem, pv_charge=0.0)
        assert not result.charge_stored_wh.any()
        assert not result.losses_wh.any()
        assert result.final_soc_wh[0] == 5_000.0
        assert result.grid_export_wh[1] == 4_000.0


class TestMappedTransfers:
    """A mapped efficiency applies at the power that is really used."""

    def test_vehicle_that_gets_full_uses_the_efficiency_of_its_input(self) -> None:
        params = battery(
            initial_soc_pct=97.5,
            is_vehicle=True,
            max_charge_power_w=1_000.0,
            charging_efficiency_curve=((0.0, 0.5), (1.0, 1.0)),
            interpolate_charge_efficiency=True,
        )
        # x * (0.5 + 0.5 * x / 1000) = 250
        raw = 500.0 * (np.sqrt(3.0) - 1.0)
        assert Unit(params).charge(level=1.0) == pytest.approx((250.0, raw - 250.0))

    def test_export_level_withdraws_its_share_of_the_rated_power(self) -> None:
        params = battery(
            initial_soc_pct=100.0,
            discharging_efficiency_curve=((0.0, 0.7), (0.5, 0.7), (1.0, 0.95)),
            interpolate_discharge_efficiency=True,
        )
        problem = make_problem(params, [0.0], direct_marketing=True)
        result = run(problem, export=0.5)
        assert result.discharge_raw_wh[0, 0] == pytest.approx(5_000.0)
        assert result.grid_export_wh[0] == pytest.approx(3_500.0)


class TestPassiveBatteryLosses:
    """Standby and self-discharge reduce the stored energy during simulation."""

    def test_partial_slot_and_inverter_standby(self) -> None:
        params = battery(initial_soc_pct=0.1, min_soc_pct=6.0, standby_power_w=32.0)
        problem = make_problem(
            params,
            [0.0] * 3,
            slot_h=0.25,
            first_slot_fraction=0.5,
            inverters=(InverterParams(10_000.0, 0, standby_power_w=16.0),),
        )
        result = run(problem)
        # Battery loses 4 Wh in the half slot, then the remaining 6 Wh. Inverter
        # standby is supplied by the grid independently, including while the battery is empty.
        assert result.soc_wh[0] == pytest.approx([10.0, 6.0, 0.0])
        assert result.final_soc_wh[0] == 0.0
        assert result.grid_import_wh == pytest.approx([2.0, 4.0, 4.0])
        assert result.losses_wh == pytest.approx([6.0, 10.0, 4.0])
        assert not result.discharge_dc_wh.any()
        assert result.energy_balance_residual_wh == pytest.approx([0.0] * 3)

    def test_charging_supplies_remaining_standby(self) -> None:
        problem = make_problem(battery(initial_soc_pct=0.1, standby_power_w=80.0), [100.0])
        result = run(problem)
        assert result.charge_stored_wh[0, 0] == pytest.approx(100.0)
        assert result.final_soc_wh[0] == pytest.approx(30.0)
        assert result.losses_wh[0] == pytest.approx(80.0)
        assert result.grid_import_wh[0] == 0.0
        assert result.energy_balance_residual_wh[0] == pytest.approx(0.0)

    def test_self_discharge_scales_exponentially(self) -> None:
        problem = make_problem(
            battery(self_discharge_per_day=0.1),
            [0.0, 0.0],
            slot_h=16.0,
            first_slot_fraction=0.5,
        )
        result = run(problem)
        after_eight_hours = 5_000.0 * 0.9 ** (1 / 3)
        assert result.soc_wh[0] == pytest.approx([5_000.0, after_eight_hours])
        assert result.final_soc_wh[0] == pytest.approx(4_500.0)
        assert sum(result.losses_wh) == pytest.approx(500.0)
        assert result.energy_balance_residual_wh == pytest.approx([0.0, 0.0])

    @pytest.mark.parametrize(
        ("parameters", "message"),
        [
            ({"standby_power_w": -1.0}, "standby power"),
            ({"standby_power_w": np.inf}, "standby power"),
            ({"self_discharge_per_day": 1.0}, "self-discharge"),
            ({"self_discharge_per_day": np.nan}, "self-discharge"),
        ],
    )
    def test_rejects_invalid_losses(self, parameters: dict[str, float], message: str) -> None:
        with pytest.raises(ValueError, match=message):
            sto.pack_storages((battery(**parameters),), 1.0, 1)


class TestChargeLevels:
    """A battery falls back to a lower level, a vehicle finishes at its level."""

    @pytest.mark.parametrize("level", [0.5, 1.0, 2.0])
    def test_battery_falls_back_to_the_highest_level_that_fits(self, level: float) -> None:
        """Room for 3000 / 0.88 = 3409 Wh: of the steps of 800 Wh, 3200 Wh (40 %) fit."""
        unit = Unit(lossy_battery())
        stored, losses = unit.charge(level=level)
        assert stored == pytest.approx(3_200.0 * 0.88)
        assert losses == pytest.approx(3_200.0 * 0.12)

    def test_offered_energy_is_taken_without_levels(self) -> None:
        stored, losses = Unit(lossy_battery()).charge(1_000.0)
        assert (stored, losses) == pytest.approx((880.0, 120.0))

    # An 11 kW charger with 6 A to 16 A, in slots of 15 min.
    RATES = (0.0, *(amps / 16 for amps in range(6, 17)))

    def charger(self, soc: float, maximum: float = 100.0, vehicle: bool = True) -> StorageParams:
        """Return a 60 kWh storage at the charger."""
        return battery(
            capacity_wh=60_000.0,
            initial_soc_pct=soc,
            max_soc_pct=maximum,
            charging_efficiency=0.95,
            max_charge_power_w=11_040.0,
            max_discharge_power_w=0.0 if vehicle else 11_040.0,
            charge_rates=self.RATES,
            is_vehicle=vehicle,
        )

    @pytest.mark.parametrize("soc", [98.5, 99.0, 99.9])
    @pytest.mark.parametrize("amps", range(6, 17))
    def test_vehicle_finishes_in_the_last_slot_at_its_level(self, soc: float, amps: int) -> None:
        """The level stays in the plan, only the energy ends at full."""
        level = amps / 16
        missing_wh = 60_000.0 * (1 - soc / 100)
        problem = make_problem(self.charger(soc), [0.0] * 4, slot_h=0.25)
        plan = Plan.idle(problem)
        plan.vehicle_charge[0, 0] = level
        result = simulate(problem, plan)
        assert result.charge_stored_wh[0, 0] == pytest.approx(missing_wh)
        assert result.vehicle_loss_wh[0] == pytest.approx(missing_wh / 0.95 - missing_wh)
        assert result.charge_raw_wh[0, 0] <= level * 11_040.0 * 0.25
        assert result.final_soc_wh[0] == pytest.approx(60_000.0)
        assert plan.vehicle_charge[0].tolist() == [level, 0.0, 0.0, 0.0]
        assert check_plan(problem, plan) == []
        assert repair_plan(problem, plan).vehicle_charge[0].tolist() == [level, 0.0, 0.0, 0.0]

    def test_full_vehicle_has_no_charge_command_or_energy(self) -> None:
        problem = make_problem(self.charger(100.0), [0.0] * 4, slot_h=0.25)
        plan = Plan.idle(problem)
        plan.vehicle_charge[0] = 0.375
        result = simulate(problem, plan)
        assert not result.charge_raw_wh.any()
        assert not result.grid_import_wh.any()
        assert {v.reason for v in check_plan(problem, plan)} == {"charging at full state of charge"}
        assert not repair_plan(problem, plan).vehicle_charge.any()

    def test_complete_slot_at_the_minimum_current(self) -> None:
        stored, losses = Unit(self.charger(80.0), 0.25).charge(level=0.375)
        assert stored + losses == pytest.approx(4_140.0 * 0.25)
        assert stored == pytest.approx(4_140.0 * 0.25 * 0.95)

    def test_vehicle_respects_a_lower_maximum(self) -> None:
        unit = Unit(self.charger(95.9, maximum=96.0), 0.25)
        unit.charge(level=0.375)
        assert unit.soc[0] == pytest.approx(57_600.0)

    def test_stationary_battery_keeps_its_levels(self) -> None:
        """Room for 600 / 0.95 Wh is less than the 1035 Wh of the lowest level: no charge."""
        unit = Unit(self.charger(99.0, vehicle=False), 0.25)
        assert unit.charge(level=0.375) == (0.0, 0.0)
        assert unit.charged_raw[0] == 0.0
        assert unit.soc[0] == 59_400.0

    def test_full_target_charges_to_the_capacity_without_overcharge(self) -> None:
        settings = BatteriesCommonSettings(
            device_id="ev",
            profile_adjustment=BatteryProfileAdjustment(
                nominal_capacity_wh=1_000, max_charge_power_w=1_000
            ),
            min_soc_percentage=100,
            max_soc_percentage=100,
        )
        params = settings.to_storage_params(
            None, True, initial_soc_percentage=70.0, is_vehicle=True
        )
        result = run(make_problem(params, [0.0] * 4, slot_h=0.25), vehicle=[1.0] * 4)
        assert result.vehicle_soc_pct[0, 0] == pytest.approx(70.0)
        assert np.all(result.vehicle_soc_pct <= 100.0)
        assert result.final_soc_wh[0] == pytest.approx(1_000.0)
        assert result.final_soc_wh[0] <= 1_000.0
        # 300 Wh take two slots of at most 250 Wh: nothing is left for the last slot.
        assert result.charge_raw_wh[0, 3] == pytest.approx(0.0, abs=1e-9)

    def test_vehicle_never_discharges(self) -> None:
        params = self.charger(60.0)
        result = run(make_problem(params, [0.0], [5_000.0], direct_marketing=True))
        assert result.final_soc_wh[0] == 36_000.0
        assert result.grid_import_wh[0] == 5_000.0


class TestSlotBudget:
    """Several charges or discharges in one slot share the power of the slot."""

    LIMIT: dict[str, Any] = {"max_charge_power_w": 1_000.0, "max_discharge_power_w": 1_000.0}

    def test_charges_share_one_budget(self) -> None:
        unit = Unit(battery(initial_soc_pct=0.0, **self.LIMIT), 0.25)
        assert unit.charge(200.0)[0] == pytest.approx(200.0)
        assert unit.charge(200.0)[0] == pytest.approx(50.0)
        assert unit.soc[0] == pytest.approx(250.0)

    def test_pv_and_grid_charge_share_the_budget_of_each_slot(self) -> None:
        """200 Wh of PV leave 50 Wh for the grid; the next slot has its 250 Wh again."""
        problem = make_problem(
            battery(initial_soc_pct=0.0, **self.LIMIT), [200.0, 0.0], slot_h=0.25
        )
        result = run(problem, grid=[1.0, 1.0])
        assert result.battery_pv_charge_wh[0] == pytest.approx([200.0, 0.0])
        assert result.battery_grid_charge_ac_wh[0] == pytest.approx([50.0, 250.0])
        assert result.final_soc_wh[0] == pytest.approx(500.0)

    def test_discharges_share_one_budget(self) -> None:
        unit = Unit(battery(initial_soc_pct=100.0, **self.LIMIT), 0.25)
        assert unit.discharge(200.0)[0] == pytest.approx(200.0)
        assert unit.discharge(200.0)[0] == pytest.approx(50.0)
        assert unit.discharged_dc[0] == pytest.approx(250.0)
        assert unit.soc[0] == pytest.approx(9_750.0)

    def test_load_and_export_share_the_budget_of_each_slot(self) -> None:
        """200 Wh of load leave 50 Wh for the export; without load 250 Wh are exported."""
        problem = make_problem(
            battery(initial_soc_pct=100.0, **self.LIMIT),
            [0.0, 0.0],
            [200.0, 0.0],
            slot_h=0.25,
            direct_marketing=True,
        )
        result = run(problem, export=1.0)
        assert result.discharge_dc_wh[0] == pytest.approx([250.0, 250.0])
        assert result.grid_export_wh == pytest.approx([50.0, 250.0])
        assert result.final_soc_wh[0] == pytest.approx(9_500.0)


class TestDischargePower:
    """The discharge power limit is separate from the charge power limit."""

    def test_limits_discharge_not_charge(self) -> None:
        params = battery(
            initial_soc_pct=100.0, max_charge_power_w=8_000.0, max_discharge_power_w=4_000.0
        )
        unit = Unit(params)
        assert unit.discharge(9_000.0)[0] == pytest.approx(4_000.0)
        assert unit.remaining() == pytest.approx(0.0)
        assert unit.rated() == pytest.approx(4_000.0)
        empty = Unit(
            battery(initial_soc_pct=0.0, max_charge_power_w=8_000.0, max_discharge_power_w=4_000.0)
        )
        assert empty.charge(9_000.0)[0] == pytest.approx(8_000.0)

    def test_quarter_hour_budget(self) -> None:
        unit = Unit(battery(initial_soc_pct=100.0, max_discharge_power_w=4_000.0), 0.25)
        assert unit.remaining() == pytest.approx(1_000.0)
        assert unit.discharge(2_000.0)[0] == pytest.approx(1_000.0)

    def test_zero_inhibits_discharge(self) -> None:
        params = battery(initial_soc_pct=100.0, max_discharge_power_w=0.0)
        unit = Unit(params)
        assert unit.discharge(1_000.0) == (0.0, 0.0)
        assert unit.rated() == 0.0
        result = run(make_problem(params, [0.0], [1_000.0], direct_marketing=True), export=1.0)
        assert result.final_soc_wh[0] == 10_000.0
        assert result.grid_import_wh[0] == 1_000.0

    @pytest.mark.parametrize("slot_h", [0.25, 1.0])
    def test_rated_energy_scales_with_the_slot(self, slot_h: float) -> None:
        assert Unit(lossy_battery(), slot_h).rated() == pytest.approx(8_000.0 * slot_h * 0.88)

    def test_hourly_request_defaults_to_the_charge_power(self) -> None:
        """``POST /optimize`` without a discharge power discharges with the charge power."""
        start = to_datetime("2026-09-16T00:00:00+02:00", in_timezone="Europe/Berlin")
        request = HourlyOptimizationRequest.model_validate(
            {
                "ems": {
                    "pv_prognose_wh": [0.0] * 24,
                    "strompreis_euro_pro_wh": [0.0003] * 24,
                    "einspeiseverguetung_euro_pro_wh": 0.00008,
                    "preis_euro_pro_wh_akku": 0.0,
                    "gesamtlast": [9_000.0] * 24,
                },
                "pv_akku": {
                    "device_id": "battery1",
                    "capacity_wh": 10_000,
                    "initial_soc_percentage": 100,
                    "max_charge_power_w": 8_000,
                    "charging_efficiency": 1.0,
                    "discharging_efficiency": 1.0,
                },
                "inverter": {
                    "device_id": "inverter1",
                    "max_power_wh": 20_000,
                    "battery_id": "battery1",
                },
                "eauto": None,
            }
        )
        problem = hourly_task(request, start).problem
        assert problem.batteries[0].max_discharge_power_w == 8_000.0
        result = simulate(problem, Plan.idle(problem))
        assert result.discharge_dc_wh[0, 0] == pytest.approx(8_000.0)

    def test_negative_request_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="max_discharge_power_w"):
            HourlyBattery(device_id="battery1", capacity_wh=10_000, max_discharge_power_w=-1)

    @pytest.mark.parametrize("is_vehicle", [False, True])
    @pytest.mark.parametrize(
        ("limits", "charge_w", "discharge_w"),
        [
            # The generic profile is capped at 5000 W without an installation limit.
            ({}, 5_000.0, 4_000.0),
            # With one, the C-rates of the profile apply: 1 C charging, 0.5 C discharging.
            (
                {"max_charge_power_w": 10_000, "max_discharge_power_w": 10_000},
                8_000.0,
                4_000.0,
            ),
        ],
        ids=["default", "installation-limit"],
    )
    def test_profile_and_installation_limits_reach_the_storage(
        self, limits: dict[str, Any], charge_w: float, discharge_w: float, is_vehicle: bool
    ) -> None:
        """``generic-lfp`` allows 1 C charging but only 0.5 C discharging; here C is 8 kW."""
        settings = BatteriesCommonSettings(
            device_id="battery1",
            profile_adjustment=BatteryProfileAdjustment(nominal_capacity_wh=8_000, **limits),
        )
        params = settings.to_storage_params(
            None, True, initial_soc_percentage=50.0, is_vehicle=is_vehicle
        )
        assert params.max_charge_power_w == pytest.approx(charge_w)
        assert params.max_discharge_power_w == pytest.approx(discharge_w)


class TestPowerCurves:
    """Power limits that depend on the state of charge, efficiencies that depend on the power."""

    # 100 % efficiency at no power, 50 % at the rated power.
    FALLING = ((0.0, 1.0), (1.0, 0.5))

    def test_small_positive_power_has_losses_in_both_directions(self) -> None:
        """25 W is only a quarter of the first power step of a 10 kW battery."""
        params = battery(
            charging_efficiency_curve=self.FALLING,
            discharging_efficiency_curve=self.FALLING,
            interpolate_charge_efficiency=True,
            interpolate_discharge_efficiency=True,
        )
        efficiency = 1.0 - 0.5 * 25.0 / 10_000.0
        assert Unit(params).charge(25.0)[0] == pytest.approx(25.0 * efficiency)
        assert Unit(params).discharge(25.0 * efficiency) == pytest.approx(
            (25.0 * efficiency, 25.0 * (1.0 - efficiency))
        )
        assert Unit(params, slot_h=0.25, scale=0.5).charge(25.0 / 8)[0] == pytest.approx(
            25.0 * efficiency / 8
        )
        legacy = replace(params, interpolate_charge_efficiency=False)
        assert Unit(legacy).charge(25.0)[0] == 25.0
        rising = replace(params, charging_efficiency_curve=((0.0, 0.6), (0.01, 0.9)))
        assert Unit(rising).charge(25.0)[0] == pytest.approx(25.0 * 0.675)
        knee = ((0.0, 0.60), (0.0025, 0.90), (0.01, 0.95))
        sharp = replace(params, charging_efficiency_curve=knee, discharging_efficiency_curve=knee)
        assert Unit(sharp).charge(25.0)[0] == pytest.approx(22.5)
        assert Unit(sharp).discharge(22.5) == pytest.approx((22.5, 2.5))

    def test_map_uses_actual_input_for_discharge_and_capacity_limited_charging(self) -> None:
        """15 Wh output requires x Wh input, where x * (0.6 + 0.012 * x) = 15."""
        knee = ((0.0, 0.60), (0.0025, 0.90), (0.01, 0.95))
        params = battery(
            discharging_efficiency=0.95,
            charging_efficiency_curve=knee,
            discharging_efficiency_curve=knee,
            interpolate_charge_efficiency=True,
            interpolate_discharge_efficiency=True,
        )
        raw = 25.0 * (np.sqrt(3.0) - 1.0)
        assert Unit(params).discharge(15.0) == pytest.approx((15.0, raw - 15.0))
        full = Unit(replace(params, initial_soc_pct=99.85))
        assert full.charge(100.0) == pytest.approx((15.0, raw - 15.0))
        assert full.soc[0] == pytest.approx(10_000.0)
        partial = Unit(params, slot_h=0.25, scale=0.5)
        assert partial.discharge(15.0 / 8) == pytest.approx((15.0 / 8, (raw - 15.0) / 8))
        # A second request in the same slot sees the combined input power.
        assert partial.discharge((25.0 - raw) * 0.9 / 8)[1] == pytest.approx((25.0 - raw) * 0.1 / 8)
        capped = Unit(replace(params, initial_soc_pct=0.1))
        assert capped.discharge(15.0) == pytest.approx((7.2, 2.8))
        assert Unit(params).discharge(950.0) == pytest.approx((950.0, 50.0))

    def test_mapped_efficiency_uses_reduced_charge_level(self) -> None:
        """Only 1 kW fits, so the 10 kW efficiency must not apply."""
        params = battery(
            initial_soc_pct=90.0,
            charge_rates=(0.0, 0.1, 1.0),
            charging_efficiency_curve=self.FALLING,
            interpolate_charge_efficiency=True,
        )
        assert Unit(params).charge(level=1.0) == pytest.approx((950.0, 50.0))
        assert Unit(replace(params, initial_soc_pct=94.0)).charge(level=1.0) == (0.0, 0.0)

    @pytest.mark.parametrize(("soc", "expected_wh"), [(10.0, 3_000.0), (30.0, 1_000.0)])
    def test_charge_limit_at_the_current_soc(self, soc: float, expected_wh: float) -> None:
        """The limit caps the energy, it does not lower the level of the plan."""
        table = (3_000.0,) * 21 + (1_000.0,) * 80
        params = battery(initial_soc_pct=soc, charge_power_limit_w_by_soc=table)
        assert Unit(params).charge(level=0.5)[0] == pytest.approx(expected_wh)
        problem = make_problem(params, [0.0])
        plan = Plan.idle(problem)
        plan.battery_grid_charge[0, 0] = 0.5
        assert simulate(problem, plan).charge_stored_wh[0, 0] == pytest.approx(expected_wh)
        assert plan.battery_grid_charge[0, 0] == 0.5

    def test_charge_limit_is_shared_within_a_slot(self) -> None:
        unit = Unit(battery(charge_power_limit_w_by_soc=(4_000.0,) * 101), 0.25)
        assert unit.charge(600.0)[0] == pytest.approx(600.0)
        assert unit.charge(600.0)[0] == pytest.approx(400.0)

    def test_discharge_limit_at_the_current_soc(self) -> None:
        table = (500.0,) * 51 + (3_000.0,) * 50
        high = Unit(battery(initial_soc_pct=80.0, discharge_power_limit_w_by_soc=table))
        low = Unit(battery(initial_soc_pct=30.0, discharge_power_limit_w_by_soc=table))
        assert high.discharge(9_000.0)[0] == pytest.approx(3_000.0)
        assert high.remaining() == pytest.approx(0.0)
        assert low.remaining() == pytest.approx(500.0)
        assert low.discharge(9_000.0)[0] == pytest.approx(500.0)

    def test_charging_efficiency_at_the_slot_power(self) -> None:
        unit = Unit(battery(initial_soc_pct=0.0, charging_efficiency_curve=self.FALLING))
        # Half the rated power: efficiency 0.75.
        assert unit.charge(5_000.0) == pytest.approx((3_750.0, 1_250.0))
        assert unit.charged_stored[0] == pytest.approx(3_750.0)

    def test_discharging_efficiency_at_the_slot_power(self) -> None:
        unit = Unit(battery(initial_soc_pct=100.0, discharging_efficiency_curve=self.FALLING))
        assert unit.discharge(5_000.0) == pytest.approx((5_000.0, 5_000.0 / 0.75 - 5_000.0))
        assert unit.discharged_dc[0] == pytest.approx(5_000.0)
        assert unit.soc[0] == pytest.approx(10_000.0 - 5_000.0 / 0.75)

    def test_rated_energy_uses_the_efficiency_at_the_rated_power(self) -> None:
        unit = Unit(battery(discharging_efficiency_curve=((0.0, 1.0), (1.0, 0.8))))
        assert unit.rated() == pytest.approx(8_000.0)

    def test_energies_are_kept_per_slot(self) -> None:
        """A slot and a further run start without the energies of the one before."""
        curve = ((0.0, 0.9), (1.0, 0.9))
        problem = make_problem(
            battery(charging_efficiency_curve=curve), [1_000.0, 0.0], [0.0, 1_000.0]
        )
        for _ in range(2):
            result = run(problem)
            assert result.charge_stored_wh[0] == pytest.approx([900.0, 0.0])
            assert result.discharge_dc_wh[0] == pytest.approx([0.0, 1_000.0])

    def test_flat_curves_match_a_plain_battery(self) -> None:
        flat = {
            "charge_power_limit_w_by_soc": (10_000.0,) * 101,
            "discharge_power_limit_w_by_soc": (10_000.0,) * 101,
            "charging_efficiency_curve": ((0.0, 1.0), (1.0, 1.0)),
            "discharging_efficiency_curve": ((0.0, 1.0), (1.0, 1.0)),
        }
        # PV charging, grid charging at 50 % and covering a load, one slot each.
        for update in ({}, flat):
            problem = make_problem(
                battery(initial_soc_pct=30.0, **update), [2_500.0, 0.0, 0.0], [0.0, 0.0, 4_000.0]
            )
            result = run(problem, grid=[0.0, 0.5, 0.0])
            # 5000 Wh (50 %) do not fit into 4500 Wh of room: the next level is 40 %.
            assert result.charge_stored_wh[0] == pytest.approx([2_500.0, 4_000.0, 0.0])
            assert result.discharge_dc_wh[0] == pytest.approx([0.0, 0.0, 4_000.0])
            assert result.final_soc_wh[0] == pytest.approx(5_500.0)


class TestFirstSlotFraction:
    """A run within slot 0 simulates only the remaining part of that slot."""

    @staticmethod
    def unit(**update: Any) -> StorageParams:
        """Return a lossless 40 kWh battery with 8 kW charging and 4 kW discharging."""
        values: dict[str, Any] = {
            "capacity_wh": 40_000.0,
            "max_charge_power_w": 8_000.0,
            "max_discharge_power_w": 4_000.0,
        }
        return battery(**{**values, **update})

    def test_charges_only_the_remaining_part(self) -> None:
        unit = Unit(self.unit(), scale=0.25)
        assert unit.charge(level=1.0)[0] == pytest.approx(2_000.0)
        # A PV surplus is capped the same way.
        assert unit.charge(5_000.0) == pytest.approx((0.0, 0.0))

    @pytest.mark.parametrize(("fraction", "first_wh"), [(0.25, 2_000.0), (1.0, 8_000.0)])
    @pytest.mark.parametrize("pv_wh", [0.0, 9_000.0])
    def test_only_slot_0_is_shortened_for_charging(
        self, fraction: float, first_wh: float, pv_wh: float
    ) -> None:
        problem = make_problem(self.unit(), [pv_wh] * 2, first_slot_fraction=fraction)
        result = run(problem, grid=[0.0 if pv_wh else 1.0] * 2)
        assert result.charge_stored_wh[0] == pytest.approx([first_wh, 8_000.0])

    def test_discharges_only_the_remaining_part(self) -> None:
        unit = Unit(self.unit(), scale=0.25)
        assert unit.remaining() == pytest.approx(1_000.0)
        assert unit.rated() == pytest.approx(1_000.0)
        assert Unit(self.unit()).rated() == pytest.approx(4_000.0)
        assert unit.discharge(9_000.0)[0] == pytest.approx(1_000.0)

    @pytest.mark.parametrize(("fraction", "first_wh"), [(0.25, 1_000.0), (1.0, 4_000.0)])
    @pytest.mark.parametrize("export", [0.0, 1.0])
    def test_only_slot_0_is_shortened_for_discharging(
        self, fraction: float, first_wh: float, export: float
    ) -> None:
        """Covering the load and exporting have the same power limit."""
        load_wh = [0.0 if export else 9_000.0] * 2
        problem = make_problem(
            self.unit(), [0.0] * 2, load_wh, first_slot_fraction=fraction, direct_marketing=True
        )
        result = run(problem, export=export)
        assert result.discharge_dc_wh[0] == pytest.approx([first_wh, 4_000.0])

    def test_soc_power_limit_scales_with_the_remaining_part(self) -> None:
        params = self.unit(
            charge_power_limit_w_by_soc=(6_000.0,) * 101,
            discharge_power_limit_w_by_soc=(2_000.0,) * 101,
        )
        unit = Unit(params, scale=0.5)
        assert unit.charge(level=1.0)[0] == pytest.approx(3_000.0)
        assert unit.discharge(9_000.0)[0] == pytest.approx(1_000.0)

    def test_efficiency_is_read_at_the_power_not_the_energy(self) -> None:
        """Full power for 15 min has the efficiency of full power, not of 25 %."""
        curve = ((0.0, 0.95), (0.25, 0.95), (1.0, 0.80))
        params = self.unit(charging_efficiency_curve=curve, discharging_efficiency_curve=curve)
        unit = Unit(params, scale=0.25)
        stored, losses = unit.charge(level=1.0)
        assert stored + losses == pytest.approx(2_000.0)
        assert stored == pytest.approx(2_000.0 * 0.80)
        delivered, losses = unit.discharge(9_000.0)
        assert delivered + losses == pytest.approx(1_000.0)
        assert delivered == pytest.approx(1_000.0 * 0.80)

    @pytest.mark.parametrize("fraction", [0.0, -0.1, 1.5])
    def test_invalid_fraction_is_rejected(self, fraction: float) -> None:
        with pytest.raises(ValueError, match="first_slot_fraction"):
            make_problem(self.unit(), [0.0], first_slot_fraction=fraction)


class TestVehicleAndCosts:
    """What a vehicle, an export and the storage cost do to the energy and cost of a slot."""

    def test_vehicle_load_is_its_raw_input(self) -> None:
        params = battery(
            capacity_wh=1_000.0,
            initial_soc_pct=0.0,
            charging_efficiency=0.8,
            max_charge_power_w=100.0,
            is_vehicle=True,
        )
        problem = make_problem(params, [0.0], import_price_per_wh=np.array([0.001]))
        result = run(problem, vehicle=[1.0])
        assert result.load_wh[0] == pytest.approx(100.0)
        assert result.grid_import_wh[0] == pytest.approx(100.0)
        assert result.cost_eur[0] == pytest.approx(0.1)
        assert result.losses_wh[0] == pytest.approx(20.0)
        assert result.final_soc_wh[0] == pytest.approx(80.0)

    @staticmethod
    def exporting(
        lcos_per_kwh: float = 0.0,
        dc_to_ac_efficiency: float = 1.0,
        tariff: float = 2e-4,
        discharging_efficiency: float = 1.0,
    ) -> PlanningProblem:
        """Return a full 1 kWh battery with 500 W behind a 500 W inverter, direct marketing."""
        params = battery(
            capacity_wh=1_000.0,
            initial_soc_pct=100.0,
            max_charge_power_w=500.0,
            max_discharge_power_w=500.0,
            lcos_per_kwh=lcos_per_kwh,
            discharging_efficiency=discharging_efficiency,
        )
        return make_problem(
            params,
            [0.0, 0.0],
            import_price_per_wh=np.zeros(2),
            feed_in_tariff_per_wh=np.full(2, tariff),
            inverters=(InverterParams(500.0, 0, dc_to_ac_efficiency=dc_to_ac_efficiency),),
            direct_marketing=True,
        )

    def test_discharge_permission_alone_does_not_export(self) -> None:
        result = run(self.exporting())
        assert not result.grid_export_wh.any()
        assert result.final_soc_wh[0] == 1_000.0

    @pytest.mark.parametrize(("level", "exported_wh"), [(1.0, 500.0), (0.5, 250.0)])
    def test_export_level_is_a_share_of_the_rated_power(
        self, level: float, exported_wh: float
    ) -> None:
        problem = self.exporting()
        plan = Plan.idle(problem)
        plan.battery_export[0, 0] = level
        result = simulate(problem, plan)
        assert result.grid_export_wh == pytest.approx([exported_wh, 0.0])
        assert result.revenue_eur[0] == pytest.approx(exported_wh * 2e-4)
        assert result.final_soc_wh[0] == pytest.approx(1_000.0 - exported_wh)

    @pytest.mark.parametrize("tariff", [0.0, -1e-4])
    def test_battery_is_not_sold_without_a_positive_tariff(self, tariff: float) -> None:
        result = run(self.exporting(tariff=tariff), export=1.0)
        assert not result.grid_export_wh.any()
        assert not result.losses_wh.any()
        assert result.final_soc_wh[0] == 1_000.0

    @pytest.mark.parametrize(
        ("efficiency", "cost_eur", "revenue_eur"),
        [
            # 500 Wh DC cost 0.5 kWh * 0.12 EUR/kWh; 400 Wh AC after the inverter earn 0.08 EUR.
            (1.0, 0.06, 0.08),
            # 500 Wh from the battery are 400 Wh DC (0.4 * 0.12 EUR) and 320 Wh AC. A cost on
            # the 500 Wh taken from the battery would be 0.06 EUR.
            (0.8, 0.048, 0.064),
        ],
    )
    def test_storage_cost_is_charged_once_on_the_delivered_energy(
        self, efficiency: float, cost_eur: float, revenue_eur: float
    ) -> None:
        problem = self.exporting(
            lcos_per_kwh=0.12, dc_to_ac_efficiency=0.8, discharging_efficiency=efficiency
        )
        plan = Plan.idle(problem)
        plan.battery_export[0, 0] = 1.0
        result = simulate(problem, plan)
        assert result.discharge_raw_wh[0, 0] == pytest.approx(500.0)
        assert result.cost_eur == pytest.approx([cost_eur, 0.0])
        assert result.total_cost_eur == pytest.approx(cost_eur)
        assert result.revenue_eur[0] == pytest.approx(revenue_eur)
        assert result.total_balance_eur == pytest.approx(cost_eur - revenue_eur)

    def test_direct_marketing_curtails_pv_at_a_negative_tariff(self) -> None:
        problem = PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.full(2, 500.0),
            load_wh=np.zeros(2),
            import_price_per_wh=np.full(2, -1e-4),
            feed_in_tariff_per_wh=np.full(2, -1e-4),
            inverters=(InverterParams(1_000.0, None),),
            direct_marketing=True,
        )
        result = simulate(problem, Plan.idle(problem))
        assert not result.grid_export_wh.any()
        assert not result.revenue_eur.any()
        assert result.losses_wh == pytest.approx([500.0, 500.0])


class TestSettings:
    """Battery settings and what reaches the planning problem."""

    def test_grid_export_rates_are_sorted_and_deduplicated(self) -> None:
        settings = BatteriesCommonSettings(
            device_id="battery1", grid_export_rates=[1.0, 0.5, 0.5, 0.25]
        )
        assert settings.grid_export_rates == [0.25, 0.5, 1.0]

    def test_grid_export_rates_default_and_override(self) -> None:
        default = [0.25, 0.5, 0.75, 1.0]
        assert BatteriesCommonSettings(device_id="battery1").grid_export_rates == default
        fallback = BatteriesCommonSettings(device_id="battery1", grid_export_rates=None)
        assert fallback.grid_export_rates == default
        full = BatteriesCommonSettings(device_id="battery1", grid_export_rates=[1.0])
        assert full.grid_export_rates == [1.0]

    @pytest.mark.parametrize(
        "rates", [[0.0, 0.5], [1.5], [-0.25], [np.nan], [np.inf], [[0.5]], 0.5]
    )
    def test_grid_export_rates_reject_invalid_values(self, rates: Any) -> None:
        """0.0 is not an export level, and rates above the rated power are rejected."""
        with pytest.raises(ValidationError):
            BatteriesCommonSettings(device_id="battery1", grid_export_rates=rates)

    @pytest.mark.parametrize(("minimum", "maximum"), [(100, 99), (81, 80), (101, 100), (-1, 100)])
    def test_inverted_or_out_of_range_soc_limits_are_rejected(
        self, minimum: int, maximum: int
    ) -> None:
        with pytest.raises(ValidationError):
            BatteriesCommonSettings(
                device_id="ev", min_soc_percentage=minimum, max_soc_percentage=maximum
            )

    @pytest.mark.asyncio
    async def test_id_storage_cost_and_levels_reach_the_problem(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        devices = {
            "batteries": {
                "house": {
                    "profile_adjustment": {"nominal_capacity_wh": 8_000},
                    "charge_rates": [0.0, 0.5, 1.0],
                    "grid_export_rates": [1.0, 0.25],
                    "levelized_cost_of_storage_amt_kwh": 0.123,
                }
            },
            "inverters": {"inv1": {**INVERTER, "battery_id": "house"}},
        }
        task = await resolve_task(config_eos, devices, {"house": 50})
        assert task.battery_ids == ("house",)
        assert task.problem.batteries[0].charge_rates == (0.0, 0.5, 1.0)
        assert task.search.export_levels_of(0) == (0.25, 1.0)
        assert task.problem.batteries[0].lcos_per_kwh == pytest.approx(0.123)
        assert isinstance(BatteriesCommonSettings.validate_and_sort_charge_rates(None), np.ndarray)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("target", [0, 50, 100])
    async def test_equal_soc_limits_are_a_valid_vehicle_target(
        self, config_eos: ConfigEOS, fake_measurement: Any, target: int
    ) -> None:
        devices = {
            "electric_vehicles": {
                "ev": {
                    "min_soc_percentage": target,
                    "max_soc_percentage": target,
                    "profile_adjustment": {"nominal_capacity_wh": 8_000},
                }
            },
            "inverters": {"inv1": {"profile_adjustment": {"nominal_power_w": 8_000}}},
        }
        task = await resolve_task(config_eos, devices, {"ev": 0})
        wanted = task.objective.vehicle_targets[0]
        assert wanted is not None and wanted.target_soc_pct == target
        assert task.problem.vehicles[0].max_soc_pct == target


class TestStartAboveTheCeiling:
    """A battery above ``max_soc_pct``, e.g. after a periodic full charge, keeps its energy."""

    @staticmethod
    def problem(load_wh: list[float], price_eur_per_kwh: list[float]) -> PlanningProblem:
        """Return a full lossless 10 kWh battery with a ceiling of 80 % and no PV."""
        slots = len(load_wh)
        return PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.zeros(slots),
            load_wh=np.array(load_wh),
            import_price_per_wh=np.array(price_eur_per_kwh) / 1000,
            feed_in_tariff_per_wh=np.zeros(slots),
            batteries=(battery(initial_soc_pct=100.0, max_soc_pct=80.0),),
            inverters=(InverterParams(10_000.0, 0, max_ac_charge_power_w=10_000.0),),
        )

    def test_the_energy_above_the_ceiling_covers_the_load(self) -> None:
        problem = self.problem([1_000.0, 1_000.0, 1_000.0], [0.3] * 3)
        plan = Plan.idle(problem)
        plan.battery_grid_charge[0, 1] = 1.0
        plan.battery_discharge_limit[0, 1] = 0.0
        result = simulate(problem, plan)
        # No charging above the ceiling, no loss of energy either.
        assert result.soc_pct[0] == pytest.approx([100.0, 90.0, 90.0])
        assert result.final_soc_wh[0] == pytest.approx(8_000.0)
        assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-9

    def test_the_search_uses_the_energy_above_the_ceiling(self) -> None:
        """10 kWh cover both expensive hours if nothing is spent in the cheap one before."""
        problem = self.problem([1_000.0, 5_000.0, 5_000.0], [0.1, 0.4, 0.4])
        settings = ObjectiveSettings()
        found = DeviceSearch(problem, Objective(problem, settings)).solve()
        assert found.violations == []
        result = simulate(problem, found.plan)
        assert result.grid_import_wh == pytest.approx([1_000.0, 0.0, 0.0], abs=1e-6)
        assert result.final_soc_wh[0] == pytest.approx(0.0, abs=1e-6)

    def test_the_energy_above_the_ceiling_has_a_value_at_the_end(self) -> None:
        problem = self.problem([10_000.0], [0.4])
        settings = ObjectiveSettings(
            terminal_value=TerminalValueSettings(mode="AUTO", window_slots=1)
        )
        assert Objective(problem, settings).terminal_credit(np.array([10_000.0])) == pytest.approx(
            4.0
        )

    @pytest.mark.parametrize("tail_slots", [0, 1])
    def test_each_battery_of_a_pool_keeps_its_own_energy_above_the_ceiling(
        self, tail_slots: int
    ) -> None:
        """10 kWh stay in the first battery, the second can reach its ceiling of 8 kWh."""
        problem = replace(
            self.problem([20_000.0], [0.4]),
            batteries=tuple(
                battery(initial_soc_pct=soc, max_soc_pct=80.0, max_discharge_power_w=20_000.0)
                for soc in (100.0, 50.0)
            ),
            inverters=tuple(InverterParams(20_000.0, index) for index in range(2)),
            tail_pv_wh=np.zeros(tail_slots),
            tail_load_wh=np.full(tail_slots, 20_000.0),
            tail_import_price_per_wh=np.full(tail_slots, 4e-4),
            tail_feed_in_tariff_per_wh=np.zeros(tail_slots),
        )
        terminal = TerminalValueSettings(mode="AUTO", window_slots=1, lookahead=tail_slots > 0)
        objective = Objective(problem, ObjectiveSettings(terminal_value=terminal))
        assert objective.curve.energy_wh[-1] == pytest.approx(18_000.0)
        credit = [
            objective.terminal_credit(np.array([10_000.0, second])) for second in (6_000.0, 8_000.0)
        ]
        assert credit[1] - credit[0] == pytest.approx(0.8)
