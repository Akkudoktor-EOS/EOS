"""Energy flows of the inverter in the kernel: PV, battery, load and grid within one slot.

The expected values are derived by hand. Where PV and load overlap only partly, the direct
consumption comes from ``EOSLoadInterpolator``, the independent evaluation of the load table.
In the "full overlap" cases the PV power lies above every minute load of the table, so the
direct consumption is the whole load; a short slot gives such powers with small energies.
"""

from typing import Any, Optional

import numpy as np
import pytest
from pydantic import ValidationError

from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.settings.invertersettings import InverterCommonSettings
from akkudoktoreos.optimization.kernel import (
    Plan,
    PlanningProblem,
    SimulationResult,
    simulate,
)
from akkudoktoreos.optimization.objective import (
    Objective,
    ObjectiveBreakdown,
    ObjectiveSettings,
    TerminalValueSettings,
)
from akkudoktoreos.prediction.interpolator import get_eos_load_interpolator
from akkudoktoreos.server.rest.optimizecompatmodels import HourlyInverter

# Slot of 3 minutes: 500 Wh are 10 kW, above every minute load for a mean load of 4 kW.
FULL_OVERLAP_SLOT_H = 0.05


def storage(**update: Any) -> StorageParams:
    """Return a lossless, half full 10 kWh battery with 5 kW, changed by ``update``."""
    values: dict[str, Any] = {
        "capacity_wh": 10000.0,
        "initial_soc_pct": 50.0,
        "charging_efficiency": 1.0,
        "discharging_efficiency": 1.0,
        "max_charge_power_w": 5000.0,
        "max_discharge_power_w": 5000.0,
    }
    values.update(update)
    return StorageParams(**values)


def make_problem(
    pv_wh: list[float],
    load_wh: list[float],
    inverter: InverterParams,
    battery: Optional[StorageParams] = None,
    *,
    slot_h: float = 1.0,
    price: float | list[float] = 3e-4,
    tariff: float = 8e-5,
    **update: Any,
) -> PlanningProblem:
    """Return a problem with one inverter and at most one battery."""
    slots = len(pv_wh)
    return PlanningProblem(
        slot_duration_h=slot_h,
        pv_wh=np.array(pv_wh),
        load_wh=np.array(load_wh),
        import_price_per_wh=np.broadcast_to(price, slots),
        feed_in_tariff_per_wh=np.full(slots, tariff),
        batteries=() if battery is None else (battery,),
        inverters=(inverter,),
        **update,
    )


def direct_wh(load_wh: float, pv_wh: float, hours: float = 1.0) -> float:
    """Return the direct consumption of the load table for energies within ``hours``."""
    table = get_eos_load_interpolator()
    return table.calculate_expected_direct_consumption(load_wh / hours, pv_wh / hours) * hours


def assert_balanced(result: SimulationResult) -> None:
    """Check the energy balance of every slot from the published series."""
    stored = result.charge_stored_wh.sum(axis=0) - result.discharge_raw_wh.sum(axis=0)
    assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-9
    assert result.final_soc_wh.sum() - result.soc_wh[:, 0].sum() == pytest.approx(stored.sum())


class TestDirectConsumption:
    """Direct PV consumption follows the load table at the mean power of the slot."""

    @pytest.mark.parametrize(
        ("pv", "load", "slot_h"),
        [
            (600.0, 200.0, 1.0),
            (300.0, 300.0, 1.0),
            (300.0, 200.0, 0.25),  # 1200 W and 800 W
            # Mean loads above the 3450 W of the table.
            (5000.0, 4000.0, 1.0),
            (20000.0, 10000.0, 1.0),
        ],
    )
    def test_gap_and_surplus_occur_in_the_same_slot(
        self, pv: float, load: float, slot_h: float
    ) -> None:
        """What PV does not cover directly is imported, the rest of the PV is fed in."""
        inverter = InverterParams(max_power_w=25000.0, battery_index=None)
        problem = make_problem([pv], [load], inverter, slot_h=slot_h)
        result = simulate(problem, Plan.idle(problem))
        direct = direct_wh(load, pv, slot_h)
        assert 0.0 < direct <= min(load, pv)
        assert result.grid_import_wh[0] == pytest.approx(load - direct, abs=1e-9)
        assert result.grid_export_wh[0] == pytest.approx(pv - direct, abs=1e-9)
        assert result.losses_wh[0] == 0.0
        for flow in (result.grid_import_wh, result.grid_export_wh, result.losses_wh):
            assert np.all(np.isfinite(flow)) and np.all(flow >= 0.0)

    def test_quarter_hour_energy_is_looked_up_as_power(self) -> None:
        """200 Wh load and 300 Wh PV in 15 min are 800 W and 1200 W: 621 W are used directly."""
        inverter = InverterParams(max_power_w=2000.0, battery_index=None)
        problem = make_problem([300.0], [200.0], inverter, slot_h=0.25)
        result = simulate(problem, Plan.idle(problem))
        # 621 W +- 2 W is the reference of the load table (see test_interpolator.py).
        assert 200.0 - result.grid_import_wh[0] == pytest.approx(0.25 * 621.0, abs=0.25 * 2.0)
        assert 300.0 - result.grid_export_wh[0] == pytest.approx(0.25 * 621.0, abs=0.25 * 2.0)


class TestSlotFlows:
    """Flows of one slot behind an inverter that passes 500 Wh."""

    @pytest.mark.parametrize(
        ("load", "pv", "soc_pct", "export", "stored", "charge_loss"),
        [
            # 110 Wh of the surplus fill the battery (100 Wh stored, 10 Wh lost).
            (200.0, 600.0, 90.0, 290.0, 100.0, 10.0),
            (0.0, 500.0, 90.0, 390.0, 100.0, 10.0),
            # A full battery takes nothing.
            (200.0, 500.0, 100.0, 300.0, 0.0, 0.0),
        ],
    )
    def test_surplus_charges_first_and_is_fed_in_after(
        self,
        load: float,
        pv: float,
        soc_pct: float,
        export: float,
        stored: float,
        charge_loss: float,
    ) -> None:
        """Full overlap: the PV covers the whole load, the rest is surplus."""
        battery = storage(
            capacity_wh=1000.0,
            initial_soc_pct=soc_pct,
            charging_efficiency=100.0 / 110.0,
            max_charge_power_w=20000.0,
        )
        inverter = InverterParams(max_power_w=500.0 / FULL_OVERLAP_SLOT_H)
        problem = make_problem([pv], [load], inverter, battery, slot_h=FULL_OVERLAP_SLOT_H)
        result = simulate(problem, Plan.idle(problem))
        assert result.grid_import_wh[0] == pytest.approx(0.0, abs=1e-9)
        assert result.grid_export_wh[0] == pytest.approx(export)
        assert result.charge_stored_wh[0, 0] == pytest.approx(stored)
        assert result.losses_wh[0] == pytest.approx(charge_loss, abs=1e-9)
        assert result.discharge_raw_wh[0, 0] == pytest.approx(0.0, abs=1e-9)
        assert_balanced(result)

    @pytest.mark.parametrize(
        ("load", "pv", "delivered", "battery_loss"),
        [
            (250.0, 100.0, 100.0, 10.0),  # the battery cannot cover the gap
            (400.0, 200.0, 50.0, 5.0),
            (300.0, 0.0, 100.0, 5.0),  # without PV
            (300.0, 100.0, 0.0, 0.0),  # empty battery
            (500.0, 100.0, 0.0, 0.0),
            (1000.0, 100.0, 0.0, 0.0),  # load above the inverter power
            (300.0, 300.0, 0.0, 0.0),  # equal means still leave a gap and a surplus
            (0.0, 0.0, 0.0, 0.0),
        ],
    )
    def test_the_grid_covers_what_pv_and_battery_leave(
        self, load: float, pv: float, delivered: float, battery_loss: float
    ) -> None:
        """The battery holds ``delivered + battery_loss`` above its minimum, as given."""
        raw = delivered + battery_loss
        battery = storage(
            initial_soc_pct=10.0 + raw / 100.0,  # 10 kWh: 100 Wh per percent
            min_soc_pct=10.0,
            discharging_efficiency=delivered / raw if raw else 1.0,
        )
        problem = make_problem([pv], [load], InverterParams(max_power_w=500.0), battery)
        plan = Plan.idle(problem)
        plan.battery_pv_charge[:] = 0.0
        result = simulate(problem, plan)
        direct = direct_wh(load, pv)
        assert result.battery_discharge_ac_wh[0, 0] == pytest.approx(delivered, abs=1e-9)
        assert result.grid_import_wh[0] == pytest.approx(load - direct - delivered, abs=1e-9)
        assert result.grid_export_wh[0] == pytest.approx(pv - direct, abs=1e-9)
        assert result.losses_wh[0] == pytest.approx(battery_loss, abs=1e-9)
        assert result.final_soc_wh[0] == pytest.approx(1000.0)
        assert_balanced(result)

    @pytest.mark.parametrize(
        ("load", "pv", "loss"),
        [
            (600.0, 0.0, 10.0),  # 500 Wh of 600 Wh, 10 Wh lost in the battery
            (1000.0, 100.0, None),  # direct PV and battery share the 500 Wh
        ],
    )
    def test_direct_pv_and_battery_share_the_inverter_limit(
        self, load: float, pv: float, loss: Optional[float]
    ) -> None:
        """Together they deliver 500 Wh, the grid the rest of the load."""
        battery = storage(discharging_efficiency=500.0 / 510.0)
        problem = make_problem([pv], [load], InverterParams(max_power_w=500.0), battery)
        plan = Plan.idle(problem)
        plan.battery_pv_charge[:] = 0.0
        result = simulate(problem, plan)
        delivered = 500.0 - direct_wh(load, pv)
        assert result.battery_discharge_ac_wh[0, 0] == pytest.approx(delivered)
        assert result.grid_import_wh[0] == pytest.approx(load - 500.0)
        # The limit is used up, so the PV surplus of the slot is curtailed.
        assert result.grid_export_wh[0] == pytest.approx(0.0, abs=1e-9)
        curtailed = pv - direct_wh(load, pv)
        expected = delivered * 10.0 / 500.0 + curtailed if loss is None else loss
        assert result.losses_wh[0] == pytest.approx(expected)
        assert_balanced(result)

    @pytest.mark.parametrize(
        ("pv", "dc_to_ac", "discharging"), [(600.0, 1.0, 20.0 / 22.0), (500.0, 0.9, 1.0)]
    )
    def test_a_slot_can_discharge_for_the_gap_and_charge_from_the_surplus(
        self, pv: float, dc_to_ac: float, discharging: float
    ) -> None:
        """The battery closes the gap of the load table and stores its surplus."""
        # The charge power limit takes 110 Wh of the surplus: 100 Wh stored, 10 Wh lost.
        battery = storage(
            discharging_efficiency=discharging,
            charging_efficiency=100.0 / 110.0,
            max_charge_power_w=110.0,
        )
        inverter = InverterParams(max_power_w=500.0, dc_to_ac_efficiency=dc_to_ac)
        problem = make_problem([pv], [200.0], inverter, battery)
        result = simulate(problem, Plan.idle(problem))
        direct = direct_wh(200.0, pv)
        gap = 200.0 - direct
        assert gap > 1.0
        dc_wh = gap / dc_to_ac
        assert result.discharge_dc_wh[0, 0] == pytest.approx(dc_wh)
        assert result.discharge_raw_wh[0, 0] == pytest.approx(dc_wh / discharging)
        assert result.grid_import_wh[0] == pytest.approx(0.0, abs=1e-9)
        assert result.grid_export_wh[0] == pytest.approx(pv - direct - 110.0)
        assert result.losses_wh[0] == pytest.approx(dc_wh / discharging - gap + 10.0)
        assert_balanced(result)


class TestBatteryGridExport:
    """Load and direct marketing export share the battery power of the slot."""

    @pytest.mark.parametrize(
        ("slot_h", "load", "discharge_w", "level", "grid_import", "export"),
        [
            (1.0, 100.0, 300.0, 1.0, 0.0, 200.0),  # 300 Wh rated, 100 Wh used by the load
            (1.0, 100.0, 300.0, 0.5, 0.0, 150.0),  # half of the rated 300 Wh
            (0.25, 1000.0, 7000.0, 1.0, 0.0, 750.0),  # 1750 Wh per quarter hour
            (0.25, 1500.0, 4000.0, 1.0, 500.0, 0.0),  # 1000 Wh, all for the load
        ],
    )
    def test_load_and_export_share_the_discharge_power(
        self,
        slot_h: float,
        load: float,
        discharge_w: float,
        level: float,
        grid_import: float,
        export: float,
    ) -> None:
        """The load comes first; the export level is a share of the rated power."""
        battery = storage(
            initial_soc_pct=100.0, max_charge_power_w=7000.0, max_discharge_power_w=discharge_w
        )
        inverter = InverterParams(max_power_w=10000.0)
        problem = make_problem(
            [0.0], [load], inverter, battery, slot_h=slot_h, direct_marketing=True
        )
        plan = Plan.idle(problem)
        plan.battery_export[:] = level
        result = simulate(problem, plan)
        assert result.grid_import_wh[0] == pytest.approx(grid_import, abs=1e-9)
        assert result.grid_export_wh[0] == pytest.approx(export, abs=1e-9)
        # Lossless: the battery gives exactly what load and export take from it.
        assert 10000.0 - result.final_soc_wh[0] == pytest.approx(load - grid_import + export)
        assert result.losses_wh[0] == pytest.approx(0.0, abs=1e-9)


class TestConstantEfficiency:
    """Conversion losses with constant efficiencies."""

    @pytest.mark.parametrize(
        ("efficiency", "pv", "load"), [(0.95, 0.0, 200.0), (1.0, 100.0, 300.0)]
    )
    def test_limited_discharge_loses_the_conversion(
        self, efficiency: float, pv: float, load: float
    ) -> None:
        """110 Wh in the battery give 100 Wh DC (10 Wh lost) and 100 Wh x efficiency AC."""
        battery = storage(initial_soc_pct=1.1, discharging_efficiency=100.0 / 110.0)
        inverter = InverterParams(max_power_w=10000.0, dc_to_ac_efficiency=efficiency)
        problem = make_problem([pv], [load], inverter, battery)
        plan = Plan.idle(problem)
        plan.battery_pv_charge[:] = 0.0
        result = simulate(problem, plan)
        delivered = 100.0 * efficiency
        direct = direct_wh(load, pv)
        assert result.discharge_dc_wh[0, 0] == pytest.approx(100.0)
        assert result.grid_import_wh[0] == pytest.approx(load - direct - delivered)
        assert result.losses_wh[0] == pytest.approx(10.0 + 100.0 - delivered)

    def test_discharge_draws_the_conversion_loss_from_the_battery(self) -> None:
        """1000 Wh AC need 1000 / 0.9 Wh DC and 1000 / 0.81 Wh from the battery."""
        battery = storage(initial_soc_pct=80.0, discharging_efficiency=0.9)
        inverter = InverterParams(max_power_w=10000.0, dc_to_ac_efficiency=0.9)
        problem = make_problem([0.0], [1000.0], inverter, battery)
        result = simulate(problem, Plan.idle(problem))
        assert result.grid_import_wh[0] == pytest.approx(0.0, abs=1e-9)
        assert result.discharge_dc_wh[0, 0] == pytest.approx(1000.0 / 0.9)
        assert result.losses_wh[0] == pytest.approx(1000.0 / 0.81 - 1000.0)

    @pytest.mark.parametrize(
        ("ac_to_dc", "limit_w", "level", "dc_wh"),
        [
            (1.0, None, 0.5, 2500.0),
            (0.95, None, 0.5, 2500.0),
            (0.95, 2000.0, 1.0, 1900.0),  # 2000 W AC are 1900 W DC
            (0.95, 0.0, 1.0, 0.0),
            (0.0, None, 1.0, 0.0),
        ],
    )
    def test_grid_charging(
        self, ac_to_dc: float, limit_w: Optional[float], level: float, dc_wh: float
    ) -> None:
        """The level applies to the 5 kW of the battery, 10 % are lost while charging."""
        battery = storage(charging_efficiency=0.9, discharging_efficiency=0.9)
        inverter = InverterParams(
            max_power_w=10000.0, ac_to_dc_efficiency=ac_to_dc, max_ac_charge_power_w=limit_w
        )
        problem = make_problem([0.0] * 3, [1000.0] * 3, inverter, battery)
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[:] = 0.0
        plan.battery_pv_charge[:] = 0.0
        plan.battery_grid_charge[0, 1] = level
        result = simulate(problem, plan)
        ac_wh = dc_wh / ac_to_dc if dc_wh else 0.0
        assert result.grid_import_wh == pytest.approx([1000.0, 1000.0 + ac_wh, 1000.0])
        assert result.battery_grid_charge_ac_wh[0] == pytest.approx([0.0, ac_wh, 0.0])
        assert result.losses_wh == pytest.approx([0.0, ac_wh - 0.9 * dc_wh, 0.0])
        assert result.soc_pct[0] == pytest.approx([50.0, 50.0, 50.0 + 0.9 * dc_wh / 100.0])

    def test_round_trip_losses_raise_the_cost(self) -> None:
        """The same plan costs and loses more with a lossy inverter."""
        results = []
        for efficiency in (1.0, 0.93):
            inverter = InverterParams(
                max_power_w=10000.0,
                dc_to_ac_efficiency=efficiency,
                ac_to_dc_efficiency=efficiency,
            )
            battery = storage(charging_efficiency=0.9, discharging_efficiency=0.9)
            problem = make_problem([0.0] * 24, [1000.0] * 24, inverter, battery)
            plan = Plan.idle(problem)
            plan.battery_grid_charge[0, 1] = 0.5
            plan.battery_discharge_limit[0, 1] = 0.0
            results.append(simulate(problem, plan))
        assert results[1].total_cost_eur > results[0].total_cost_eur
        assert results[1].total_losses_wh > results[0].total_losses_wh


class TestFirstSlotFraction:
    """A run within slot 0 simulates only the remaining part of that slot."""

    def test_slot_0_moves_only_the_remaining_part(self) -> None:
        """4 kW pass 1000 Wh in a quarter of the hour and 4000 Wh in a whole one."""
        inverter = InverterParams(max_power_w=4000.0, battery_index=None)
        problem = make_problem([5000.0, 5000.0], [0.0, 0.0], inverter, first_slot_fraction=0.25)
        result = simulate(problem, Plan.idle(problem))
        assert result.grid_export_wh == pytest.approx([1000.0, 4000.0])
        assert result.losses_wh == pytest.approx([4000.0, 1000.0])

    def test_load_table_gets_the_power_of_the_remaining_part(self) -> None:
        """250 Wh load in the remaining 15 min are 1000 W, in the next hour 250 W."""
        inverter = InverterParams(max_power_w=4000.0, battery_index=None)
        problem = make_problem([500.0, 500.0], [250.0, 250.0], inverter, first_slot_fraction=0.25)
        result = simulate(problem, Plan.idle(problem))
        table = get_eos_load_interpolator()
        remaining = 0.25 * table.calculate_expected_direct_consumption(1000.0, 2000.0)
        whole = table.calculate_expected_direct_consumption(250.0, 500.0)
        assert abs(remaining - whole) > 1.0
        assert result.grid_import_wh == pytest.approx([250.0 - remaining, 250.0 - whole])

    @pytest.mark.parametrize("limits_total_charge", [False, True])
    def test_grid_charging_uses_the_remaining_part(self, limits_total_charge: bool) -> None:
        """Half of 8 kW for 15 min are 1000 Wh, for an hour 4000 Wh."""
        battery = storage(capacity_wh=40000.0, initial_soc_pct=0.0, max_charge_power_w=8000.0)
        inverter = InverterParams(
            max_power_w=4000.0, ac_charge_limits_total_charge=limits_total_charge
        )
        problem = make_problem([0.0, 0.0], [0.0, 0.0], inverter, battery, first_slot_fraction=0.25)
        plan = Plan.idle(problem)
        plan.battery_grid_charge[:] = 0.5
        result = simulate(problem, plan)
        assert result.battery_grid_charge_ac_wh[0] == pytest.approx([1000.0, 4000.0])

    @pytest.mark.parametrize("fraction", [0.0, 1.01])
    def test_invalid_fraction_is_rejected(self, fraction: float) -> None:
        """The remaining part of slot 0 is above 0 and at most 1."""
        with pytest.raises(ValueError, match="first_slot_fraction"):
            make_problem(
                [0.0],
                [0.0],
                InverterParams(max_power_w=4000.0, battery_index=None),
                first_slot_fraction=fraction,
            )


class TestInverterParameters:
    """Defaults and limits of the inverter parameters and of their request and settings."""

    def test_defaults_are_lossless_and_without_charge_limit(self) -> None:
        """The request and the model have the same defaults."""
        request = HourlyInverter(device_id="inv1", max_power_wh=5000)
        for parameters in (request, InverterParams(max_power_w=5000.0)):
            assert parameters.dc_to_ac_efficiency == 1.0
            assert parameters.ac_to_dc_efficiency == 1.0
            assert parameters.max_ac_charge_power_w is None

    @pytest.mark.parametrize(
        "values",
        [
            {
                "dc_to_ac_efficiency": 0.95,
                "ac_to_dc_efficiency": 0.93,
                "max_ac_charge_power_w": 3000,
            },
            {"ac_to_dc_efficiency": 0.0},  # disables charging from the grid
            {"max_ac_charge_power_w": 0},  # as well
        ],
    )
    def test_request_keeps_the_given_values(self, values: dict[str, float]) -> None:
        """A request may set efficiencies and switch grid charging off."""
        request = HourlyInverter.model_validate(
            {"device_id": "inv1", "max_power_wh": 5000, **values}
        )
        assert {name: getattr(request, name) for name in values} == values

    def test_request_rejects_a_discharge_without_output(self) -> None:
        """A DC to AC efficiency of 0 is invalid."""
        with pytest.raises(ValidationError, match="dc_to_ac_efficiency"):
            HourlyInverter(device_id="inv1", max_power_wh=5000, dc_to_ac_efficiency=0.0)

    def test_settings_need_a_nominal_power(self, config_eos: Any) -> None:
        """The generic inverter profile provides no nominal power."""
        settings = InverterCommonSettings(device_id="inverter")
        with pytest.raises(ValueError, match="nominal_power_w"):
            settings.to_inverter_params()
        settings.profile_adjustment.nominal_power_w = 4200
        assert settings.to_inverter_params().max_power_w == 4200


@pytest.mark.parametrize(("dc_to_ac", "usable_wh"), [(1.0, 4500.0), (0.95, 4275.0)])
def test_the_inverter_applies_once_to_the_usable_battery_energy(
    dc_to_ac: float, usable_wh: float
) -> None:
    """5000 Wh stored deliver 4500 Wh DC (90 %) and that times the inverter efficiency AC."""
    battery = storage(discharging_efficiency=0.9)
    inverter = InverterParams(max_power_w=5000.0, dc_to_ac_efficiency=dc_to_ac)
    objective = Objective(make_problem([0.0], [0.0], inverter, battery))
    assert objective.terminal_energy_wh(np.array([5000.0])) == pytest.approx(usable_wh)


class TestAcChargeBreakEven:
    """Grid charging that cannot earn back its round trip is penalised."""

    # Grid to battery 0.93, charge, discharge and battery to house 0.95 each.
    ROUND_TRIP = 0.93 * 0.95 * 0.95 * 0.95
    # 5 kWh into the battery in one hour at level 1.0.
    AC_WH = 5000.0 / 0.93

    @staticmethod
    def evaluate(
        prices: list[float],
        *,
        level: float = 1.0,
        loads: Optional[list[float]] = None,
        with_battery: bool = True,
        soc_pct: float = 0.0,
        min_soc_pct: float = 0.0,
        factor: float = 1.0,
    ) -> ObjectiveBreakdown:
        """Return the objective of a plan that charges at ``level`` in slot 0 only."""
        battery = storage(
            initial_soc_pct=soc_pct,
            min_soc_pct=min_soc_pct,
            charging_efficiency=0.95,
            discharging_efficiency=0.95,
        )
        inverter = InverterParams(
            max_power_w=10000.0,
            battery_index=0 if with_battery else None,
            dc_to_ac_efficiency=0.95,
            ac_to_dc_efficiency=0.93,
        )
        problem = make_problem(
            [0.0] * len(prices),
            loads or [1000.0] * len(prices),
            inverter,
            battery if with_battery else None,
            price=prices,
        )
        plan = Plan.idle(problem)
        plan.battery_grid_charge[:, 0] = level
        settings = ObjectiveSettings(
            terminal_value=TerminalValueSettings(fixed_price_per_wh=0.0),
            ac_break_even_factor=factor,
        )
        parts = Objective(problem, settings).evaluate(plan, simulate(problem, plan))
        assert parts.total_eur == pytest.approx(parts.balance_eur + parts.ac_break_even_penalty_eur)
        return parts

    @pytest.mark.parametrize(
        ("prices", "options"),
        [
            ([3e-4] * 24, {"level": 0.0}),
            ([1e-3] * 24, {"level": 0.0}),
            # Break-even at 0.0001 / 0.797 = 0.000125, below the later 0.0003.
            ([1e-4] + [3e-4] * 23, {}),
            ([1e-3] * 24, {"with_battery": False}),
        ],
    )
    def test_no_penalty(self, prices: list[float], options: dict[str, Any]) -> None:
        """No grid charging, a profitable one, or no battery cost nothing extra."""
        assert self.evaluate(prices, **options).ac_break_even_penalty_eur == 0.0

    @pytest.mark.parametrize(
        ("prices", "soc_pct", "best_uncovered"),
        [
            # Empty battery: the best later price counts.
            ([4e-4] + [3e-4] * 23, 0.0, 3e-4),
            ([5e-4] + [3e-4] * 22 + [6e-4], 0.0, 6e-4),
            # 5000 Wh stored deliver 4512 Wh: they cover the hour at 0.0006 and three more.
            ([5e-4] + [3e-4] * 22 + [6e-4], 50.0, 3e-4),
            # 8000 Wh stored deliver 7220 Wh: more than all later hours need.
            ([1e-3, 8e-4, 8e-4, 2e-4, 2e-4], 80.0, 0.0),
        ],
    )
    def test_penalty_is_the_gap_to_the_best_uncovered_price(
        self, prices: list[float], soc_pct: float, best_uncovered: float
    ) -> None:
        """The penalty is AC energy times price gap times factor."""
        gap = prices[0] / self.ROUND_TRIP - best_uncovered
        assert gap > 0.0
        single = self.evaluate(prices, soc_pct=soc_pct).ac_break_even_penalty_eur
        assert single == pytest.approx(self.AC_WH * gap)
        double = self.evaluate(prices, soc_pct=soc_pct, factor=2.0).ac_break_even_penalty_eur
        assert double == pytest.approx(2.0 * single, rel=1e-6)

    def test_break_even_price_is_the_charge_price_over_the_round_trip(self) -> None:
        """Just above that price there is no penalty, just below there is one."""
        price = 4e-4 / self.ROUND_TRIP
        above = self.evaluate([4e-4, price * (1.0 + 1e-6)]).ac_break_even_penalty_eur
        below = self.evaluate([4e-4, price * (1.0 - 1e-6)]).ac_break_even_penalty_eur
        assert above == 0.0
        assert below == pytest.approx(self.AC_WH * price * 1e-6)

    @pytest.mark.parametrize(("load_offset_wh", "best_uncovered"), [(-0.01, 2e-4), (0.01, 8e-4)])
    def test_stored_energy_above_the_minimum_covers_the_best_hour(
        self, load_offset_wh: float, best_uncovered: float
    ) -> None:
        """(6000 - 500) Wh x 0.95 x 0.95 = 4963.75 Wh are free for the hour at 0.0008."""
        parts = self.evaluate(
            [1e-3, 8e-4, 2e-4],
            loads=[1000.0, 4963.75 + load_offset_wh, 1000.0],
            soc_pct=60.0,
            min_soc_pct=5.0,
        )
        gap = 1e-3 / self.ROUND_TRIP - best_uncovered
        assert parts.ac_break_even_penalty_eur == pytest.approx(self.AC_WH * gap)
