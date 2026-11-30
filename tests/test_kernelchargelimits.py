"""Grid charging next to PV: what the grid charge level and the limits of the inverter allow.

By default PV charges the battery first, up to its rated power, and the grid adds the level
times the charge power that is left. With ``ac_charge_limits_total_charge`` (some hybrid
inverters in time-of-use grid charging, e.g. Deye) the level caps the total charge power: PV
above the cap is exported, and the grid only fills what PV leaves of the cap. Without grid
charging the flag changes nothing.

The house has no load, the battery 20 kWh at 20 %, 90 % charging efficiency and 5 kW. Unless a
test says otherwise a slot lasts one hour and the inverter converts without loss. All expected
values are derived by hand, not taken from a simulation.
"""

import dataclasses
from typing import Any, Optional

import numpy as np
import pytest
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
)
from test_requestfixtures import (
    BATTERY,
    INVERTER,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.profile.inverterprofile import InverterProfileSettings
from akkudoktoreos.devices.profile.profilestore import get_profile_store
from akkudoktoreos.devices.settings.invertersettings import InverterCommonSettings
from akkudoktoreos.optimization.kernel import (
    Plan,
    PlanningProblem,
    SimulationResult,
    simulate,
    simulate_batch,
)
from akkudoktoreos.optimization.objective import (
    Objective,
    ObjectiveSettings,
    TerminalValueSettings,
)
from akkudoktoreos.optimization.search import DeviceSearch, check_plan, repair_plan

MAX_CHARGE_W = 5_000.0

UNIT = StorageParams(
    capacity_wh=20_000.0,
    initial_soc_pct=20.0,
    charging_efficiency=0.9,
    discharging_efficiency=0.9,
    max_charge_power_w=MAX_CHARGE_W,
)


def make_problem(
    limits_total: bool,
    pv_wh: list[float],
    *,
    unit: StorageParams = UNIT,
    inverter: Optional[dict[str, Any]] = None,
    **update: Any,
) -> PlanningProblem:
    """Return a problem with the battery behind one inverter and no load."""
    slots = len(pv_wh)
    values: dict[str, Any] = {
        "slot_duration_h": 1.0,
        "pv_wh": np.array(pv_wh),
        "load_wh": np.zeros(slots),
        "import_price_per_wh": np.full(slots, 3e-4),
        "feed_in_tariff_per_wh": np.full(slots, 8e-5),
        "batteries": (unit,),
        "inverters": (
            InverterParams(
                10_000.0, 0, ac_charge_limits_total_charge=limits_total, **(inverter or {})
            ),
        ),
    }
    return PlanningProblem(**{**values, **update})


def plan_of(problem: PlanningProblem, levels: list[float]) -> Plan:
    """Return a plan with the grid charge levels of the first battery."""
    plan = Plan.idle(problem)
    plan.battery_grid_charge[0] = levels
    # As the operation modes carry it: no discharging while charging from the grid.
    plan.battery_discharge_limit[0] = np.where(np.array(levels) > 0.0, 0.0, 1.0)
    return plan


def run(problem: PlanningProblem, levels: list[float]) -> SimulationResult:
    """Simulate grid charge levels; the energy balance of every slot is closed."""
    plan = plan_of(problem, levels)
    result = simulate(problem, plan)
    assert np.max(np.abs(result.energy_balance_residual_wh)) <= 1e-9
    batch = simulate_batch(problem, [plan])
    assert batch.total_balance_eur[0] == pytest.approx(result.total_balance_eur, abs=1e-12)
    return result


@pytest.mark.parametrize(
    ("limits_total", "pv_wh", "raw_wh", "export_wh", "grid_wh"),
    [
        # The cap is 50 % of 5000 W. PV alone exceeds it: the surplus is exported.
        (True, 6_000.0, 2_500.0, 3_500.0, 0.0),
        (True, 1_000.0, 2_500.0, 0.0, 1_500.0),
        (True, 2_500.0, 2_500.0, 0.0, 0.0),
        (True, 0.0, 2_500.0, 0.0, 2_500.0),
        # Default: PV up to 5000 W, then the grid adds 50 % of what is left.
        (False, 6_000.0, 5_000.0, 1_000.0, 0.0),
        (False, 1_000.0, 3_000.0, 0.0, 2_000.0),
        (False, 2_500.0, 3_750.0, 0.0, 1_250.0),
        (False, 0.0, 2_500.0, 0.0, 2_500.0),
    ],
)
def test_half_grid_charge_level_with_pv(
    limits_total: bool, pv_wh: float, raw_wh: float, export_wh: float, grid_wh: float
) -> None:
    result = run(make_problem(limits_total, [pv_wh]), [0.5])
    assert result.charge_raw_wh[0, 0] == pytest.approx(raw_wh)
    assert result.charge_stored_wh[0, 0] == pytest.approx(0.9 * raw_wh)
    assert result.battery_pv_charge_wh[0, 0] == pytest.approx(raw_wh - grid_wh)
    assert result.grid_export_wh[0] == pytest.approx(export_wh)
    assert result.grid_import_wh[0] == pytest.approx(grid_wh)
    assert result.battery_grid_charge_ac_wh[0, 0] == pytest.approx(grid_wh)
    assert result.cost_eur[0] == pytest.approx(grid_wh * 3e-4)
    assert result.revenue_eur[0] == pytest.approx(export_wh * 8e-5)


@pytest.mark.parametrize(
    ("pv_wh", "efficiency", "raw_wh", "export_wh", "grid_wh"),
    [
        (6_000.0, 1.0, 2_000.0, 4_000.0, 0.0),
        # The limit holds at the AC side: 2000 W AC are 1800 W DC, of which PV leaves 800 W.
        (6_000.0, 0.9, 1_800.0, 4_200.0, 0.0),
        (1_000.0, 0.9, 1_800.0, 0.0, 800.0 / 0.9),
    ],
)
def test_the_ac_charge_power_lowers_the_total_cap(
    pv_wh: float, efficiency: float, raw_wh: float, export_wh: float, grid_wh: float
) -> None:
    """``max_ac_charge_power_w`` of 2000 W lowers the level and with it the total cap."""
    problem = make_problem(
        True,
        [pv_wh],
        inverter={"ac_to_dc_efficiency": efficiency, "max_ac_charge_power_w": 2_000.0},
    )
    result = run(problem, [1.0])
    assert result.charge_raw_wh[0, 0] == pytest.approx(raw_wh)
    assert result.grid_export_wh[0] == pytest.approx(export_wh)
    assert result.grid_import_wh[0] == pytest.approx(grid_wh)


@pytest.mark.parametrize("limits_total", [False, True])
def test_only_slots_with_grid_charging_are_capped(limits_total: bool) -> None:
    """The cap of a slot does not outlast it, neither in the run nor in the next one."""
    problem = make_problem(limits_total, [6_000.0, 6_000.0])
    for _ in range(2):
        result = run(problem, [0.5, 0.0])
        first_wh = 2_500.0 if limits_total else MAX_CHARGE_W
        assert result.charge_raw_wh[0] == pytest.approx([first_wh, MAX_CHARGE_W])
        assert result.grid_export_wh == pytest.approx([6_000.0 - first_wh, 1_000.0])
    uncapped = run(problem, [0.0, 0.0])
    assert uncapped.charge_raw_wh[0] == pytest.approx([MAX_CHARGE_W] * 2)


def test_the_cap_scales_with_the_slot_and_its_remaining_part() -> None:
    """2500 W are 625 Wh in 15 min and 250 Wh in the 6 min left of slot 0."""
    problem = make_problem(
        True, [600.0, 1_500.0, 500.0], slot_duration_h=0.25, first_slot_fraction=0.4
    )
    result = run(problem, [0.5] * 3)
    assert result.charge_raw_wh[0] == pytest.approx([250.0, 625.0, 625.0])
    assert result.grid_export_wh == pytest.approx([350.0, 875.0, 0.0])
    assert result.grid_import_wh == pytest.approx([0.0, 0.0, 125.0])


@pytest.mark.parametrize(
    ("update", "raw_wh"),
    [
        # 900 Wh of room are 1000 Wh of input.
        ({"max_soc_pct": 24.5}, 1_000.0),
        # The battery takes less at its state of charge than the cap allows.
        ({"charge_power_limit_w_by_soc": (1_500.0,) * 101}, 1_500.0),
    ],
    ids=["room", "soc-power-limit"],
)
def test_the_battery_may_take_less_than_the_cap(update: dict[str, Any], raw_wh: float) -> None:
    """The grid fills what PV (600 Wh) leaves of the room or of the power limit."""
    problem = make_problem(True, [600.0], unit=dataclasses.replace(UNIT, **update))
    result = run(problem, [0.5])
    assert result.charge_raw_wh[0, 0] == pytest.approx(raw_wh)
    assert result.grid_import_wh[0] == pytest.approx(raw_wh - 600.0)
    assert result.grid_export_wh[0] == pytest.approx(0.0, abs=1e-9)


def test_the_cap_applies_only_to_the_battery_of_its_inverter() -> None:
    """Of 6000 Wh PV the capped battery takes 2500 Wh, the next one all of the rest."""
    problem = make_problem(
        True,
        [6_000.0],
        batteries=(UNIT, UNIT),
        inverters=(
            InverterParams(5_000.0, 0, ac_charge_limits_total_charge=True),
            InverterParams(5_000.0, 1),
        ),
    )
    plan = plan_of(problem, [0.5])
    plan.battery_grid_charge[1] = 0.5
    result = simulate(problem, plan)
    # The second one gets 3500 Wh PV and 50 % of the 1500 W left from the grid.
    assert result.battery_pv_charge_wh[:, 0] == pytest.approx([2_500.0, 3_500.0])
    assert result.battery_grid_charge_ac_wh[:, 0] == pytest.approx([0.0, 750.0])
    assert result.grid_export_wh[0] == pytest.approx(0.0, abs=1e-9)
    assert result.grid_import_wh[0] == pytest.approx(750.0)


class TestPlanUnderSurplus:
    """Under a PV surplus a grid charge level costs stored energy only with the flag."""

    PV_WH = [0.0, 8_000.0, 0.0]

    def problem(self, limits_total: bool) -> PlanningProblem:
        """Return a 30 kWh battery and 8 kWh of PV in slot 1."""
        unit = dataclasses.replace(UNIT, capacity_wh=30_000.0, charge_rates=(0.0, 0.5, 1.0))
        return make_problem(limits_total, self.PV_WH, unit=unit)

    def test_a_grid_charge_slot_exports_more_with_the_flag(self) -> None:
        problem = self.problem(True)
        grid = run(problem, [0.0, 0.5, 0.0])
        pv_only = run(problem, [0.0, 0.0, 0.0])
        assert pv_only.grid_export_wh[1] == pytest.approx(3_000.0)
        assert grid.grid_export_wh[1] == pytest.approx(3_000.0 + 0.5 * MAX_CHARGE_W)
        assert grid.soc_pct[0, 2] < pv_only.soc_pct[0, 2]

    def test_a_grid_charge_slot_is_like_pv_charging_without_the_flag(self) -> None:
        problem = self.problem(False)
        grid = run(problem, [0.0, 0.5, 0.0])
        pv_only = run(problem, [0.0, 0.0, 0.0])
        assert grid.grid_export_wh[1] == pytest.approx(pv_only.grid_export_wh[1])
        assert grid.soc_pct[0, 2] == pytest.approx(pv_only.soc_pct[0, 2])

    def test_the_search_stores_the_surplus_instead_of_capping_it(self) -> None:
        """1 kWh of PV is worth 0.9 * 0.9 * 0.2 = 0.162 EUR stored, 0.08 EUR exported."""
        problem = self.problem(True)
        settings = ObjectiveSettings(
            terminal_value=TerminalValueSettings(mode="FIXED", fixed_price_per_wh=2e-4)
        )
        objective = Objective(problem, settings)
        # The start plan caps the surplus.
        result = DeviceSearch(problem, objective).solve(plan_of(problem, [0.0, 0.5, 0.0]))
        assert result.violations == []
        best = simulate(problem, result.plan)
        assert best.charge_raw_wh[0] == pytest.approx([0.0, MAX_CHARGE_W, 0.0])
        assert not best.grid_import_wh.any()


class TestDisabledGridCharging:
    """An inverter that cannot charge from the grid: no charge and no command for one."""

    @pytest.mark.parametrize(
        "inverter",
        [{"max_ac_charge_power_w": 0.0}, {"ac_to_dc_efficiency": 0.0}],
        ids=["no-power", "no-efficiency"],
    )
    def test_a_plan_does_not_keep_the_command(self, inverter: dict[str, Any]) -> None:
        """A controller would execute a command that was neither simulated nor paid for."""
        unit = dataclasses.replace(UNIT, charge_rates=(0.0, 0.8))
        # The import is paid for, so any possible grid charge would be planned.
        problem = make_problem(
            False,
            [0.0, 0.0],
            unit=unit,
            inverter=inverter,
            import_price_per_wh=np.full(2, -3e-4),
        )
        result = run(problem, [0.8, 0.0])
        assert result.final_soc_wh[0] == pytest.approx(4_000.0)
        assert not result.grid_import_wh.any()
        plan = plan_of(problem, [0.8, 0.0])
        assert [(v.slot, v.reason) for v in check_plan(problem, plan)] == [
            (0, "grid charge level not allowed")
        ]
        assert repair_plan(problem, plan).battery_grid_charge[0].tolist() == [0.0, 0.0]
        objective = Objective(problem, ObjectiveSettings())
        solved = DeviceSearch(problem, objective).solve(plan)
        assert solved.plan.battery_grid_charge[0].tolist() == [0.0, 0.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_the_profile_passes_the_flag_to_the_problem(
    config_eos: ConfigEOS,
    fake_measurement: Any,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    generic = get_profile_store().get(InverterProfileSettings, "generic-hybrid")
    profile = dataclasses.replace(generic, ac_charge_limits_total_charge=enabled)
    monkeypatch.setattr(InverterCommonSettings, "get_inverter_profile", lambda self: profile)
    devices = {"batteries": {"bat1": BATTERY}, "inverters": {"inv1": INVERTER}}
    task = await resolve_task(config_eos, devices, {"bat1": 50})
    assert task.problem.inverters[0].ac_charge_limits_total_charge is enabled
