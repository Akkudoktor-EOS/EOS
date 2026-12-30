"""Load dependent efficiency curves of the inverter in the kernel.

A curve replaces the constant efficiency of a conversion by one over the load fraction (AC
power / rated power). Real inverters are much less efficient at low load, which matters for a
small base load at night. A discharge the battery limits is converted with the efficiency at the
AC energy delivered, not at the request; the same holds for the AC energy a grid charge draws.
"""

import dataclasses
from typing import Any, Optional

import numpy as np
import pytest
from pydantic import ValidationError
from test_devicesprofileinverter import make_document
from test_kernelinverter import assert_balanced, make_problem, storage

from akkudoktoreos.devices.models.inverter import (
    AC_TO_DC,
    DC_TO_AC,
    InverterParams,
    dc_to_ac_efficiency_at,
    interpolate_curve_points,
    pack_inverters,
    reference_dc_to_ac_efficiency,
    solve_ac_for_charge_dc_energy,
    solve_ac_for_dc_energy,
)
from akkudoktoreos.devices.profile.inverterprofile import InverterProfileSettings
from akkudoktoreos.devices.settings.invertersettings import (
    InverterCommonSettings,
    InverterProfileAdjustment,
)
from akkudoktoreos.optimization.kernel import (
    Plan,
    PlanningProblem,
    SimulationResult,
    simulate,
)
from akkudoktoreos.optimization.tailvalue import build_tail_value_curve
from akkudoktoreos.optimization.terminalvalue import ValueCurve

Curve = tuple[tuple[float, float], ...]

CURVE: Curve = ((0.05, 0.80), (0.20, 0.90), (0.50, 0.95), (1.0, 0.93))
# Rising up to half load, flat above: efficiency(x) = 0.8 + 0.3 * x for x <= 0.5.
RISING_CURVE: Curve = ((0.0, 0.80), (0.5, 0.95), (1.0, 0.95))
CHARGE_CURVE: Curve = ((0.05, 0.86), (0.3, 0.96), (1.0, 0.95))


def reference_efficiency(curve: Curve, load_fraction: float) -> float:
    """Return the efficiency at a load fraction from ``numpy.interp``, clamped at both ends."""
    fractions, efficiencies = zip(*curve)
    return float(np.interp(load_fraction, fractions, efficiencies))


def efficiency_at(
    inverter: InverterParams, ac_wh: float, slot_h: float = 1.0, scale: float = 1.0
) -> float:
    """Return the DC to AC efficiency the kernel uses for ``ac_wh`` in a slot."""
    return dc_to_ac_efficiency_at(*pack_inverters((inverter,)), 0, ac_wh, slot_h, scale)


def ac_from_dc(curve: Curve, dc_wh: float, upper_ac_wh: float) -> float:
    """Return the AC energy ``dc_wh`` yield on an inverter rated for 1000 Wh per slot."""
    _, curve_x, curve_y = pack_inverters((InverterParams(1000.0, dc_to_ac_efficiency_curve=curve),))
    return solve_ac_for_dc_energy(curve_x, curve_y, 0, len(curve), dc_wh, 1000.0, upper_ac_wh)


def ac_for_charge(curve: Curve, dc_wh: float) -> float:
    """Return the AC energy that charges ``dc_wh`` on an inverter rated for 1000 Wh per slot."""
    _, curve_x, curve_y = pack_inverters((InverterParams(1000.0, ac_to_dc_efficiency_curve=curve),))
    return solve_ac_for_charge_dc_energy(curve_x, curve_y, 0, len(curve), dc_wh, 1000.0)


class TestCurveInput:
    """Curves come from the inverter profile, which validates them."""

    def test_parameters_have_no_curve_by_default(self) -> None:
        """Without curve the constants apply; the reference load is 6 %."""
        parameters = InverterParams(max_power_w=1000.0)
        assert parameters.dc_to_ac_efficiency_curve is None
        assert parameters.ac_to_dc_efficiency_curve is None
        assert parameters.dc_to_ac_efficiency_reference_load_fraction == pytest.approx(0.06)

    def test_document_curve_is_read_unchanged(self) -> None:
        """The points of the document are the points of the compiled curve."""
        document = make_document(
            dc_to_ac_efficiency={
                "load_fraction": [x for x, _ in CURVE],
                "efficiency": [y for _, y in CURVE],
            }
        )
        curve = InverterProfileSettings.model_validate(document).compile_profile()
        points = curve.dc_to_ac_efficiency
        assert tuple(zip(points.x, points.y)) == CURVE

    @pytest.mark.parametrize("field", ["dc_to_ac_efficiency", "ac_to_dc_efficiency"])
    @pytest.mark.parametrize(
        "points",
        [
            [],
            [(0.5, 0.9)],  # fewer than two points
            [(0.2, 0.9), (0.2, 0.8)],  # duplicate load fraction
            [(0.0, float("nan")), (1.0, 0.9)],  # not finite
        ],
    )
    def test_document_with_an_invalid_curve_is_rejected(
        self, field: str, points: list[tuple[float, float]]
    ) -> None:
        """The other rules of a curve are in test_devicesprofileinverter.py."""
        curve = {"load_fraction": [x for x, _ in points], "efficiency": [y for _, y in points]}
        with pytest.raises(ValidationError, match=field):
            InverterProfileSettings.model_validate(make_document(**{field: curve}))

    @pytest.mark.parametrize("fraction", [-0.1, 1.1])
    def test_reference_load_fraction_is_a_fraction(self, fraction: float) -> None:
        """The reference load lies between 0 and the rated power."""
        with pytest.raises(ValidationError, match="dc_to_ac_efficiency_reference_load_fraction"):
            InverterCommonSettings(
                device_id="inverter1", dc_to_ac_efficiency_reference_load_fraction=fraction
            )

    def test_settings_pass_the_profile_curves(self, config_eos: Any) -> None:
        """Not derated at 45 degC, so the curves are the ones of the profile."""
        settings = InverterCommonSettings(
            device_id="inverter1",
            profile_adjustment=InverterProfileAdjustment(nominal_power_w=5000),
            dc_to_ac_efficiency_reference_load_fraction=0.1,
        )
        profile = settings.get_inverter_profile()
        parameters = settings.to_inverter_params()
        for curve, expected in (
            (parameters.dc_to_ac_efficiency_curve, profile.dc_to_ac_efficiency),
            (parameters.ac_to_dc_efficiency_curve, profile.ac_to_dc_efficiency),
        ):
            assert curve is not None
            assert [x for x, _ in curve] == pytest.approx(list(expected.x))
            assert [y for _, y in curve] == pytest.approx(list(expected.y))
        assert parameters.dc_to_ac_efficiency_reference_load_fraction == 0.1
        # The constants: DC to AC at the reference load, AC to DC at the nominal power.
        assert parameters.dc_to_ac_efficiency == pytest.approx(profile.dc_to_ac_efficiency_at(0.1))
        assert parameters.ac_to_dc_efficiency == pytest.approx(profile.ac_to_dc_efficiency_at(1.0))


class TestInterpolation:
    """The efficiency is linear between the points and clamped at both ends."""

    @pytest.mark.parametrize("kind", [DC_TO_AC, AC_TO_DC])
    @pytest.mark.parametrize(
        ("load_fraction", "efficiency"),
        [
            (0.05, 0.80),
            (0.20, 0.90),
            (1.0, 0.93),
            (0.125, 0.85),
            (0.75, 0.94),
            (0.0, 0.80),
            (5.0, 0.93),
        ],
    )
    def test_points_midpoints_and_clamping(
        self, load_fraction: float, efficiency: float, kind: int
    ) -> None:
        """Both curves of an inverter are read on their own."""
        _, curve_x, curve_y = pack_inverters(
            (
                InverterParams(
                    max_power_w=1000.0,
                    dc_to_ac_efficiency_curve=CURVE if kind == DC_TO_AC else RISING_CURVE,
                    ac_to_dc_efficiency_curve=CURVE if kind == AC_TO_DC else RISING_CURVE,
                ),
            )
        )
        value = interpolate_curve_points(curve_x, curve_y, 0, kind, len(CURVE), load_fraction)
        assert value == pytest.approx(efficiency)

    @pytest.mark.parametrize(
        ("max_power_w", "ac_wh", "slot_h", "scale", "efficiency"),
        [
            (1000.0, 50.0, 1.0, 1.0, 0.80),
            (1000.0, 125.0, 1.0, 1.0, 0.85),
            (1000.0, 10.0, 1.0, 1.0, 0.80),
            (1000.0, 5000.0, 1.0, 1.0, 0.93),
            # The same relative load on any device size.
            (5000.0, 1000.0, 1.0, 1.0, 0.90),
            (10000.0, 2000.0, 1.0, 1.0, 0.90),
            # 250 Wh in 15 min are 1 kW of 5 kW, as a slot or as the rest of an hour.
            (5000.0, 250.0, 0.25, 1.0, 0.90),
            (5000.0, 250.0, 1.0, 0.25, 0.90),
        ],
    )
    def test_the_load_fraction_is_the_power_over_the_rated_power(
        self, max_power_w: float, ac_wh: float, slot_h: float, scale: float, efficiency: float
    ) -> None:
        """The energy counts over the simulated part of the slot."""
        inverter = InverterParams(max_power_w=max_power_w, dc_to_ac_efficiency_curve=CURVE)
        assert efficiency_at(inverter, ac_wh, slot_h, scale) == pytest.approx(efficiency)

    @pytest.mark.parametrize("efficiency", [1.0, 0.95, 0.8])
    def test_without_curve_the_constant_applies_at_every_load(self, efficiency: float) -> None:
        """The reference load has no effect either."""
        inverter = InverterParams(
            max_power_w=1000.0,
            dc_to_ac_efficiency=efficiency,
            dc_to_ac_efficiency_reference_load_fraction=0.5,
        )
        for ac_wh in (0.0, 10.0, 500.0, 1000.0, 5000.0):
            assert efficiency_at(inverter, ac_wh) == efficiency
        assert reference_dc_to_ac_efficiency(inverter, 1.0) == efficiency


class TestReferenceEfficiency:
    """Stored energy without a known conversion is valued at the reference load."""

    @pytest.mark.parametrize(
        ("options", "expected"),
        [
            # 6 % lie between 0.05:0.80 and 0.20:0.90.
            ({}, 0.80 + (0.06 - 0.05) / (0.20 - 0.05) * (0.90 - 0.80)),
            ({"dc_to_ac_efficiency_reference_load_fraction": 0.5}, 0.95),
        ],
    )
    @pytest.mark.parametrize("slot_h", [1.0, 0.25])
    def test_reference_load(self, options: dict[str, Any], expected: float, slot_h: float) -> None:
        """The reference load is a power, so it does not depend on the slot length."""
        inverter = InverterParams(max_power_w=1000.0, dc_to_ac_efficiency_curve=CURVE, **options)
        assert reference_dc_to_ac_efficiency(inverter, slot_h) == pytest.approx(expected)

    def test_tail_value_uses_the_reference_efficiency(self) -> None:
        """The same AC energy needs more stored DC energy with a lossy conversion."""

        def tail_curve(efficiency: float) -> ValueCurve:
            """Return the tail value curve for a flat conversion efficiency."""
            return build_tail_value_curve(
                battery=storage(
                    capacity_wh=1000.0, max_charge_power_w=1000.0, max_discharge_power_w=1000.0
                ),
                inverter=InverterParams(
                    max_power_w=5000.0,
                    dc_to_ac_efficiency_curve=((0.0, efficiency), (1.0, efficiency)),
                ),
                slot_duration_h=1.0,
                # Grid charging is never worth it at this price.
                prices_per_wh=np.ones(1),
                feed_in_per_wh=np.zeros(1),
                load_wh=np.zeros(1),
                pv_wh=np.zeros(1),
                continuation=ValueCurve(
                    energy_wh=np.array([0.0, 2000.0]), value_eur=np.array([0.0, 2.0])
                ),
                charge_rates=[0.5, 1.0],
                export_rates=[1.0],
                direct_marketing=False,
            )

        flat = tail_curve(1.0)
        lossy = tail_curve(0.8)
        # 1 EUR per 1000 Wh AC: 400 Wh are worth 0.40 EUR, whatever the conversion.
        assert flat.value(400.0) == pytest.approx(0.4)
        assert lossy.value(400.0) == pytest.approx(0.4)
        assert flat.energy_wh[-1] == pytest.approx(1000.0)
        assert lossy.energy_wh[-1] == pytest.approx(800.0)


class TestSolveAcForDcEnergy:
    """The delivered AC energy and its efficiency belong together."""

    @pytest.mark.parametrize(
        ("curve", "dc_wh", "upper_ac_wh", "expected"),
        [
            # a = 100 * (0.8 + 0.3 * a / 1000)  =>  a = 80 / 0.97
            (RISING_CURVE, 100.0, 500.0, 80.0 / 0.97),
            # Below the first and above the last point the efficiency is constant.
            (((0.2, 0.90), (0.6, 0.96)), 100.0, 1000.0, 90.0),
            (((0.2, 0.90), (0.6, 0.96)), 800.0, 1000.0, 768.0),
            # Falling: a = 900 * (1.02 - 0.12 * a / 1000)  =>  a = 918 / 1.108
            (((0.0, 0.90), (0.5, 0.96), (1.0, 0.90)), 900.0, 1000.0, 918.0 / 1.108),
        ],
    )
    def test_solution_by_hand(
        self, curve: Curve, dc_wh: float, upper_ac_wh: float, expected: float
    ) -> None:
        """Rising, falling and clamped pieces give the value derived by hand."""
        assert ac_from_dc(curve, dc_wh, upper_ac_wh) == pytest.approx(expected)

    def test_never_exceeds_the_bound(self) -> None:
        """The result stays within the requested AC energy."""
        assert ac_from_dc(RISING_CURVE, 900.0, 300.0) <= 300.0 + 1e-6

    @pytest.mark.parametrize("dc_wh", [0.0, -5.0])
    def test_nothing_from_nothing(self, dc_wh: float) -> None:
        """Without DC energy there is no AC energy."""
        assert ac_from_dc(RISING_CURVE, dc_wh, 500.0) == 0.0

    @pytest.mark.parametrize("curve", [CURVE, RISING_CURVE, ((0.1, 0.7), (0.3, 0.97), (1.0, 0.9))])
    @pytest.mark.parametrize("dc_wh", [1.0, 37.0, 180.0, 420.0, 760.0, 1050.0])
    def test_result_is_consistent_with_the_curve(self, curve: Curve, dc_wh: float) -> None:
        """The result solves ``ac = dc * efficiency(ac)``."""
        ac_wh = ac_from_dc(curve, dc_wh, 1000.0)
        if ac_wh < 1000.0 - 1e-6:
            assert ac_wh == pytest.approx(dc_wh * reference_efficiency(curve, ac_wh / 1000.0))


class TestSolveAcForChargeDcEnergy:
    """The drawn AC energy and its efficiency belong together."""

    @pytest.mark.parametrize("dc_wh", [1.0, 30.0, 100.0, 250.0, 500.0, 900.0, 2000.0])
    def test_solution_is_consistent_with_the_curve(self, dc_wh: float) -> None:
        """The result solves ``ac * efficiency(ac) = dc``."""
        ac_wh = ac_for_charge(CHARGE_CURVE, dc_wh)
        efficiency = reference_efficiency(CHARGE_CURVE, ac_wh / 1000.0)
        assert ac_wh * efficiency == pytest.approx(dc_wh, rel=1e-9)

    @pytest.mark.parametrize(
        ("curve", "dc_wh", "expected"),
        [
            # Clamped ends: the first efficiency is 0.86, the last one 0.95.
            (CHARGE_CURVE, 8.6, 10.0),
            (CHARGE_CURVE, 1900.0, 2000.0),
            # A flat curve is a constant efficiency.
            (((0.0, 0.9), (1.0, 0.9)), 450.0, 500.0),
        ],
    )
    def test_solution_by_hand(self, curve: Curve, dc_wh: float, expected: float) -> None:
        """Clamped ends and a flat curve give the value derived by hand."""
        assert ac_for_charge(curve, dc_wh) == pytest.approx(expected)

    def test_no_energy(self) -> None:
        """Without charge energy nothing is drawn."""
        assert ac_for_charge(CHARGE_CURVE, 0.0) == 0.0


def discharge(
    battery: Any,
    load_wh: float,
    *,
    curve: Optional[Curve] = None,
    efficiency: float = 1.0,
    slot_h: float = 1.0,
) -> SimulationResult:
    """Simulate one slot in which a battery covers a load through a 1 kW inverter."""
    inverter = InverterParams(
        max_power_w=1000.0, dc_to_ac_efficiency=efficiency, dc_to_ac_efficiency_curve=curve
    )
    problem = make_problem([0.0], [load_wh], inverter, battery, slot_h=slot_h)
    result = simulate(problem, Plan.idle(problem))
    assert_balanced(result)
    return result


class TestDischarge:
    """A battery discharge through the inverter."""

    def test_partial_load_draws_more_dc(self) -> None:
        """100 Wh are 10 % load: an efficiency of 0.8333 needs 120 Wh DC."""
        result = discharge(storage(), 100.0, curve=CURVE)
        assert result.discharge_dc_wh[0, 0] == pytest.approx(120.0)
        assert result.grid_import_wh[0] == pytest.approx(0.0, abs=1e-9)
        assert result.battery_discharge_ac_wh[0, 0] == pytest.approx(100.0)
        assert result.losses_wh[0] == pytest.approx(20.0)

    def test_without_curve_the_constant_converts(self) -> None:
        """Without curve the result is the product with the constant, to the last bit."""
        result = discharge(storage(), 100.0, efficiency=0.93)
        assert result.discharge_dc_wh[0, 0] == 100.0 / 0.93
        assert result.battery_discharge_ac_wh[0, 0] == 100.0 / 0.93 * 0.93
        assert result.losses_wh[0] == 100.0 / 0.93 - 100.0 / 0.93 * 0.93
        assert result.grid_import_wh[0] == pytest.approx(0.0, abs=1e-9)

    @pytest.mark.parametrize(
        ("battery", "load", "slot_h", "raw", "delivered"),
        [
            # 100 Wh left. a = 100 * (0.8 + 0.3 * a / 1000)  =>  a = 80 / 0.97
            ({"initial_soc_pct": 1.0}, 500.0, 1.0, 100.0, 80.0 / 0.97),
            # In 15 min the rated energy is 250 Wh: the same energy is four times the load.
            # a = 100 * (0.8 + 0.3 * a / 250)  =>  a = 80 / 0.88
            ({"initial_soc_pct": 1.0}, 125.0, 0.25, 100.0, 80.0 / 0.88),
            # 200 W. a = 200 * (0.8 + 0.3 * a / 1000)  =>  a = 160 / 0.94
            ({"max_discharge_power_w": 200.0}, 500.0, 1.0, 200.0, 160.0 / 0.94),
            # a = 50 * (0.8 + 0.3 * a / 250)  =>  a = 40 / 0.94
            ({"max_discharge_power_w": 200.0}, 125.0, 0.25, 50.0, 40.0 / 0.94),
            # The battery loses 10 of its 100 Wh; the curve applies to the 90 Wh it delivers.
            # a = 90 * (0.8 + 0.3 * a / 1000)  =>  a = 72 / 0.973
            (
                {"initial_soc_pct": 1.0, "discharging_efficiency": 0.9},
                500.0,
                1.0,
                100.0,
                72.0 / 0.973,
            ),
            # Not limited: half load, the efficiency is 0.95.
            ({}, 500.0, 1.0, 500.0 / 0.95, 500.0),
        ],
    )
    def test_a_limited_discharge_uses_the_efficiency_at_the_delivered_energy(
        self, battery: dict[str, float], load: float, slot_h: float, raw: float, delivered: float
    ) -> None:
        """The delivered energy solves ``ac = dc * efficiency(ac)``."""
        unit = storage(**battery)
        result = discharge(unit, load, curve=RISING_CURVE, slot_h=slot_h)
        assert result.battery_discharge_ac_wh[0, 0] == pytest.approx(delivered)
        assert result.grid_import_wh[0] == pytest.approx(load - delivered, abs=1e-9)
        assert result.grid_export_wh[0] == 0.0
        assert result.losses_wh[0] == pytest.approx(raw - delivered)
        initial_wh = unit.initial_soc_pct * 100.0
        assert initial_wh - result.final_soc_wh[0] == pytest.approx(raw)
        efficiency = reference_efficiency(RISING_CURVE, delivered / (1000.0 * slot_h))
        assert delivered / result.discharge_dc_wh[0, 0] == pytest.approx(efficiency)

    @pytest.mark.parametrize(
        ("slot_h", "efficiency"),
        [(1.0, 1.0), (1.0, 0.95), (1.0, 0.8), (0.25, 1.0), (0.25, 0.95), (0.25, 0.8)],
    )
    def test_without_curve_a_limited_discharge_uses_the_constant(
        self, slot_h: float, efficiency: float
    ) -> None:
        """A limit of the battery does not change the constant efficiency."""
        # 100 Wh left, or 200 W for the slot.
        for battery, dc_wh in (
            (storage(initial_soc_pct=1.0), 100.0),
            (storage(max_discharge_power_w=200.0), 200.0 * slot_h),
        ):
            result = discharge(battery, 500.0 * slot_h, efficiency=efficiency, slot_h=slot_h)
            assert result.battery_discharge_ac_wh[0, 0] == pytest.approx(dc_wh * efficiency)
            assert result.losses_wh[0] == pytest.approx(dc_wh * (1.0 - efficiency), abs=1e-9)

    def test_export_runs_at_the_efficiency_of_the_exported_energy(self) -> None:
        """The bound of the export is 1000 Wh DC x 0.93 (full load) = 930 Wh.

        The conversion of 930 Wh runs at 0.95 - 0.43 / 0.5 * 0.02 = 0.9328 and draws less
        than the rated 1000 Wh DC.
        """
        battery = storage(initial_soc_pct=100.0, max_discharge_power_w=1000.0)
        inverter = InverterParams(max_power_w=1000.0, dc_to_ac_efficiency_curve=CURVE)
        problem = make_problem([0.0], [0.0], inverter, battery, direct_marketing=True)
        plan = Plan.idle(problem)
        plan.battery_export[:] = 1.0
        result = simulate(problem, plan)
        assert result.grid_export_wh[0] == pytest.approx(930.0)
        assert result.losses_wh[0] == pytest.approx(930.0 / 0.9328 - 930.0)
        assert result.discharge_dc_wh[0, 0] <= 1000.0 + 1e-9

    def test_the_rest_of_slot_0_is_converted_at_its_power(self) -> None:
        """1000 Wh are the full 4 kW in the remaining 15 min and 1 kW in the next hour."""
        inverter = InverterParams(
            max_power_w=4000.0, dc_to_ac_efficiency_curve=((0.0, 0.97), (0.25, 0.97), (1.0, 0.90))
        )
        assert efficiency_at(inverter, 1000.0, scale=0.25) == pytest.approx(0.90)
        assert efficiency_at(inverter, 1000.0) == pytest.approx(0.97)
        problem = make_problem(
            [0.0, 0.0], [1000.0, 1000.0], inverter, storage(), first_slot_fraction=0.25
        )
        result = simulate(problem, Plan.idle(problem))
        assert result.grid_import_wh == pytest.approx([0.0, 0.0], abs=1e-9)
        assert result.discharge_dc_wh[0] == pytest.approx([1000.0 / 0.90, 1000.0 / 0.97])


class TestChargeFromGrid:
    """Grid charging through the AC to DC curve."""

    @pytest.mark.parametrize(
        ("slot_h", "fraction"),
        [(1.0, 1.0), (0.25, 1.0), (1.0, 0.25)],  # an hour, a quarter, the last quarter of an hour
    )
    def test_low_load_draws_more_ac(self, slot_h: float, fraction: float) -> None:
        """50 W are below 30 % load, where the efficiency is 0.84 + 0.4 * x.

        a * (0.84 + 0.0004 * a) = 50  =>  a = (sqrt(0.84**2 + 0.08) - 0.84) / 0.0008 = 57.93 W
        instead of 52.08 W at the constant 0.96.
        """
        hours = slot_h * fraction
        drawn = {}
        for curve in (None, CHARGE_CURVE):
            inverter = InverterParams(
                max_power_w=1000.0, ac_to_dc_efficiency=0.96, ac_to_dc_efficiency_curve=curve
            )
            battery = storage(capacity_wh=1000.0, initial_soc_pct=0.0, max_charge_power_w=1000.0)
            problem = make_problem(
                [0.0], [0.0], inverter, battery, slot_h=slot_h, first_slot_fraction=fraction
            )
            plan = Plan.idle(problem)
            plan.battery_grid_charge[:] = 0.05
            result = simulate(problem, plan)
            drawn[curve] = result.battery_grid_charge_ac_wh[0, 0]
            assert result.final_soc_wh[0] == pytest.approx(50.0 * hours)
            assert result.grid_import_wh[0] == drawn[curve]
            assert result.losses_wh[0] == pytest.approx(drawn[curve] - 50.0 * hours)
            assert_balanced(result)
        assert drawn[None] == pytest.approx(50.0 / 0.96 * hours)
        expected_w = (np.sqrt(0.84**2 + 0.08) - 0.84) / 0.0008
        assert drawn[CHARGE_CURVE] == pytest.approx(expected_w * hours)
        assert drawn[CHARGE_CURVE] > drawn[None]


class TestWholeDay:
    """A day with PV, load, grid charging and battery export."""

    @staticmethod
    def simulate_day(curve: Optional[Curve]) -> SimulationResult:
        """Simulate the day with a constant efficiency of 0.95 or a curve instead."""
        hours = 24
        rng = np.random.default_rng(42)
        problem = PlanningProblem(
            slot_duration_h=1.0,
            pv_wh=np.maximum(rng.normal(1500.0, 1500.0, hours), 0.0),
            import_price_per_wh=rng.uniform(0.0001, 0.0004, hours),
            feed_in_tariff_per_wh=rng.uniform(0.00005, 0.0002, hours),
            load_wh=rng.uniform(100.0, 3000.0, hours),
            batteries=(
                storage(
                    initial_soc_pct=60.0,
                    min_soc_pct=5.0,
                    charging_efficiency=0.95,
                    discharging_efficiency=0.95,
                    max_charge_power_w=4000.0,
                    max_discharge_power_w=4000.0,
                ),
            ),
            inverters=(
                InverterParams(
                    max_power_w=5000.0,
                    dc_to_ac_efficiency=0.95,
                    ac_to_dc_efficiency=0.95,
                    dc_to_ac_efficiency_curve=curve,
                ),
            ),
            direct_marketing=True,
        )
        plan = Plan.idle(problem)
        plan.battery_export[0, 18:22] = [1.0, 0.5, 0.25, 1.0]
        plan.battery_grid_charge[0, 2:4] = 0.5
        result = simulate(problem, plan)
        # The day uses every path: discharge, grid charging and battery export.
        assert result.discharge_raw_wh.sum() > 0.0
        assert result.battery_grid_charge_ac_wh[0, 2:4].min() > 0.0
        assert result.grid_export_wh[18] > 0.0
        assert_balanced(result)
        return result

    def test_flat_curve_equals_the_constant_exactly(self) -> None:
        """A flat curve at the constant efficiency gives identical results."""
        constant = self.simulate_day(None)
        flat = self.simulate_day(((0.0, 0.95), (1.0, 0.95)))
        for entry in dataclasses.fields(constant):
            np.testing.assert_array_equal(
                getattr(constant, entry.name), getattr(flat, entry.name), err_msg=entry.name
            )

    def test_low_efficiency_at_low_load_increases_the_losses(self) -> None:
        """A realistic curve loses more over the day than the constant."""
        curve = ((0.02, 0.80), (0.07, 0.93), (0.3, 0.96), (1.0, 0.95))
        assert self.simulate_day(curve).total_losses_wh > self.simulate_day(None).total_losses_wh
