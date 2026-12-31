"""Operation modes a battery supports (``supported_operation_modes``, issue 1740).

The plan of a battery uses only these modes: in the search, in the start plans, in what is
changed after the search and in the instructions.
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional
from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_ohmrakel42ems import SIMPLE_DEVICES, SIMPLE_SOC, configure, request_for
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    BATTERY,
    INVERTER,
    fake_measurement_fixture,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.coreabc import get_config
from akkudoktoreos.core.emplan import (
    EnergyManagementPlan,
    FRBCInstruction,
    PlanningRejection,
)
from akkudoktoreos.core.ems import EnergyManagement
from akkudoktoreos.core.emsettings import EnergyManagementMode
from akkudoktoreos.core.version import __version__
from akkudoktoreos.devices.models.inverter import InverterParams
from akkudoktoreos.devices.models.storage import StorageParams
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.optimization import planner
from akkudoktoreos.optimization.kernel import (
    GridConnection,
    Plan,
    PlanningProblem,
    simulate,
)
from akkudoktoreos.optimization.objective import (
    FullChargeTarget,
    Objective,
    ObjectiveSettings,
)
from akkudoktoreos.optimization.planner import run_planning
from akkudoktoreos.optimization.search import DeviceSearch, SearchSettings, check_plan
from akkudoktoreos.optimization.search.actions import (
    battery_actions,
    drop_cut_charge,
    release_pv_limit,
)
from akkudoktoreos.optimization.search.warmstart import secure_full_charge
from akkudoktoreos.optimization.solution import (
    battery_instruction_modes,
    battery_operation,
)
from akkudoktoreos.server.eos import app
from akkudoktoreos.utils.datetimeutil import to_datetime

ALL_MODES = ["IDLE", "SELF_CONSUMPTION", "NON_EXPORT", "FORCED_CHARGE", "GRID_SUPPORT_EXPORT"]
RESERVE = {"adapter_supports_peak_shaving": True, "reserve_soc_percentage": 40}
FULL_CHARGE = {
    "full_charge_allow_grid": True,
    "full_charge_completion": "measurement",
    "profile_adjustment": {"nominal_capacity_wh": 8000, "full_charge_interval_days": 14},
}


def home(
    load_wh: list[float],
    price: list[float],
    pv_wh: Optional[list[float]] = None,
    export_limit_w: Optional[float] = None,
    **battery: Any,
) -> PlanningProblem:
    """A house with one battery without losses."""
    unit: dict[str, Any] = {
        "capacity_wh": 1000.0,
        "initial_soc_pct": 50.0,
        "min_soc_pct": 0.0,
        "max_charge_power_w": 1000.0,
        "max_discharge_power_w": 1000.0,
        "charging_efficiency": 1.0,
        "discharging_efficiency": 1.0,
        "charge_rates": (0.0,),
        **battery,
    }
    slots = len(load_wh)
    return PlanningProblem(
        slot_duration_h=1.0,
        pv_wh=np.array([0.0] * slots if pv_wh is None else pv_wh),
        load_wh=np.array(load_wh),
        import_price_per_wh=np.array(price),
        feed_in_tariff_per_wh=np.full(slots, 1e-5),
        batteries=(StorageParams(**unit),),
        inverters=(InverterParams(max_power_w=5000.0, battery_index=0),),
        grid=GridConnection(export_limit_w=export_limit_w),
    )


def search_settings(modes: Optional[list[str]], **settings: Any) -> SearchSettings:
    return SearchSettings(
        battery_modes=(None if modes is None else frozenset(modes),), random_starts=0, **settings
    )


def battery_settings(modes: list[str], **others: Any) -> BatteriesCommonSettings:
    return BatteriesCommonSettings.model_validate(
        {"device_id": "b", "supported_operation_modes": modes, **others}
    )


def modes_of(plan: Plan) -> list[str]:
    return [
        battery_operation(
            plan.battery_grid_charge[0, slot],
            plan.battery_discharge_limit[0, slot],
            plan.battery_pv_charge[0, slot],
            plan.battery_export[0, slot],
            carries_pv_limit=True,
        )[0].value
        for slot in range(plan.battery_grid_charge.shape[1])
    ]


class TestSetting:
    @pytest.mark.parametrize(
        ("modes", "others", "match"),
        [
            ([], {}, "at least one of IDLE"),
            (["FORCED_CHARGE", "GRID_SUPPORT_EXPORT"], {}, "at least one of IDLE"),
            (["NON_EXPORT", "NON_EXPORT"], {}, "twice"),
            (["PEAK_SHAVING"], {}, "supported_operation_modes"),
            (["IDLE", "SELF_CONSUMPTION"], {}, "pv_charge_switchable"),
            (["SELF_CONSUMPTION"], RESERVE, "needs NON_EXPORT in"),
            (
                ["SELF_CONSUMPTION", "NON_EXPORT"],
                {**RESERVE, "adapter_supports_pv_charge_limit": True},
                "needs IDLE in",
            ),
            (["SELF_CONSUMPTION"], FULL_CHARGE, "needs FORCED_CHARGE or NON_EXPORT"),
        ],
    )
    def test_lists_that_cannot_be_planned_are_rejected(
        self, modes: list[str], others: dict[str, Any], match: str
    ) -> None:
        with pytest.raises(ValidationError, match=match):
            battery_settings(modes, **others)

    def test_the_default_and_all_modes_need_no_other_setting(self) -> None:
        assert BatteriesCommonSettings(device_id="b").supported_operation_modes is None
        assert battery_settings(ALL_MODES, **RESERVE).supported_operation_modes == ALL_MODES
        # A battery that never discharges for the house is never held at its reserve.
        assert battery_settings(["NON_EXPORT"], **RESERVE).reserve_soc_percentage == 40
        # A full charge is held by charging or without discharging; without an interval there is none.
        for modes, change in (
            (["SELF_CONSUMPTION", "FORCED_CHARGE"], {}),
            (["SELF_CONSUMPTION", "NON_EXPORT"], {}),
            (["SELF_CONSUMPTION"], {"profile_adjustment": {"nominal_capacity_wh": 8000}}),
            (["SELF_CONSUMPTION"], {"full_charge_completion": "soc"}),
            (["SELF_CONSUMPTION"], {"full_charge_allow_grid": False}),
        ):
            assert battery_settings(modes, **{**FULL_CHARGE, **change}).full_charge_soc_percentage
        # A reserve at the minimum state of charge never holds the battery.
        at_minimum = {**RESERVE, "min_soc_percentage": 40}
        assert battery_settings(["SELF_CONSUMPTION"], **at_minimum).reserve_soc_percentage == 40
        # The windows have their own value: the reserve of 40 % applies nowhere.
        windows = {"windows": [{"start_time": "06:00", "duration": "2 hours", "value": 0}]}
        unused = {**RESERVE, "reserve_soc_time_windows": windows}
        assert battery_settings(["SELF_CONSUMPTION"], **unused).reserve_soc_percentage == 40

    def test_a_partial_update_is_checked_with_the_stored_settings(
        self, config_eos: ConfigEOS
    ) -> None:
        client = TestClient(app)
        path = "/v1/config/devices/batteries"
        update = {"supported_operation_modes": ["IDLE", "SELF_CONSUMPTION"]}
        body: dict[str, Any] = {"devices": {"batteries": {"b": update}}}
        assert client.put(path, json={"b": {}}).status_code == 200
        refused = client.put("/v1/config", json=body)
        assert refused.status_code == 400
        assert "pv_charge_switchable" in refused.text
        assert client.put(path, json={"b": {"pv_charge_switchable": True}}).status_code == 200
        assert client.put("/v1/config", json=body).status_code == 200
        assert client.put(f"{path}/b/pv_charge_switchable", json=False).status_code >= 400
        # A value below another setting of the battery is checked with the list, too.
        windows = {"windows": [{"start_time": "06:00", "duration": "2 hours", "value": 0}]}
        others = {"adapter_supports_peak_shaving": True, "reserve_soc_time_windows": windows}
        body = {"devices": {"batteries": {"b": others}}}
        assert client.put("/v1/config", json=body).status_code == 200
        value = f"{path}/b/reserve_soc_time_windows/windows/0/value"
        assert client.put(value, json=50).status_code == 400
        assert config_eos.devices.batteries is not None
        reserve = config_eos.devices.batteries["b"].reserve_soc_time_windows
        assert reserve is not None and reserve.windows[0].value == 0

    def test_a_file_or_backup_is_checked_with_the_environment(
        self, config_eos: ConfigEOS, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        variable = "EOS_DEVICES__BATTERIES__b__PV_CHARGE_SWITCHABLE"
        monkeypatch.setenv(variable, "true")
        config = get_config(init=True)
        client = TestClient(app)
        modes = ["IDLE", "SELF_CONSUMPTION"]
        body = {"devices": {"batteries": {"b": {"supported_operation_modes": modes}}}}
        assert client.put("/v1/config", json=body).status_code == 200
        exported = client.get("/v1/config/export").json()
        restored = client.put("/v1/config/restore", json=exported)
        assert restored.status_code == 200, restored.text
        # The file is migrated after an update of EOS.
        config.to_config_file()
        saved = json.loads(uncreated_config.read_text())
        saved["general"]["version"] = "0.3.0"
        uncreated_config.write_text(json.dumps(saved))
        monkeypatch.setattr(ConfigEOS, "_runtime_settings", {})
        config.reset_settings()
        assert config.devices.batteries is not None
        assert config.devices.batteries["b"].supported_operation_modes == modes
        assert ConfigEOS.planning_block() is None
        # Without the environment, the same data is not valid.
        monkeypatch.delenv(variable)
        refused = client.put("/v1/config/restore", json=body)
        assert refused.status_code == 400
        assert "pv_charge_switchable" in refused.text

    @pytest.mark.parametrize(
        ("others", "version", "environment", "planned"),
        [
            # Checked while the settings are loaded: no profile can be read yet.
            ({**FULL_CHARGE, "profile_adjustment": {}}, __version__, {}, True),
            (FULL_CHARGE, __version__, {}, False),
            (FULL_CHARGE, "0.3.0", {}, False),
            # The environment holds a setting of the devices, but not the one that is missing.
            (FULL_CHARGE, "0.3.0", {"MIN_SOC_PERCENTAGE": "5"}, False),
            (FULL_CHARGE, "0.3.0", {"FULL_CHARGE_ALLOW_GRID": "false"}, True),
        ],
    )
    def test_eos_starts_with_every_list_and_keeps_an_invalid_file(
        self,
        uncreated_config: Path,
        monkeypatch: pytest.MonkeyPatch,
        others: dict[str, Any],
        version: str,
        environment: dict[str, str],
        planned: bool,
    ) -> None:
        for name, value in environment.items():
            monkeypatch.setenv(f"EOS_DEVICES__BATTERIES__b__{name}", value)
        battery = {"device_id": "b", "supported_operation_modes": ["SELF_CONSUMPTION"], **others}
        text = json.dumps(
            {"general": {"version": version}, "devices": {"batteries": {"b": battery}}}
        )
        uncreated_config.parent.mkdir(parents=True, exist_ok=True)
        uncreated_config.write_text(text)
        assert (get_config(init=True).planning_block() is None) is planned
        assert planned or uncreated_config.read_text() == text


class TestSearch:
    @pytest.mark.parametrize(
        ("modes", "expected"),
        [
            (None, ["NON_EXPORT"] * 2 + ["SELF_CONSUMPTION"] * 2),
            (["IDLE", "SELF_CONSUMPTION"], ["IDLE"] * 2 + ["SELF_CONSUMPTION"] * 2),
            (["SELF_CONSUMPTION"], ["SELF_CONSUMPTION"] * 4),
            (["NON_EXPORT"], ["NON_EXPORT"] * 4),
        ],
    )
    def test_energy_is_kept_for_the_high_price_only_with_a_supported_mode(
        self, modes: Optional[list[str]], expected: list[str]
    ) -> None:
        """The example of the issue: 500 Wh, four loads of 250 Wh, the last two are expensive."""
        problem = home([250.0] * 4, [2e-4, 2e-4, 4e-4, 4e-4])
        settings = search_settings(modes, pv_charge_switchable=modes is not None)
        previous = Plan.idle(problem)
        previous.battery_discharge_limit[0] = 0.0
        previous.battery_pv_charge[0] = 1.0
        assert modes_of(previous) == ["NON_EXPORT"] * 4
        for start in (None, previous):
            found = DeviceSearch(problem, Objective(problem), None, settings).solve(start)
            assert not found.violations
            assert modes_of(found.plan) == expected

    @pytest.mark.parametrize("batteries", [1, 2])
    def test_pv_is_stored_and_kept_for_the_high_price_without_non_export(
        self, batteries: int
    ) -> None:
        """Self-consumption stores the PV surplus, also with an empty battery and no load."""
        problem = home(
            [0.0, 250.0, 500.0], [2e-4, 2e-4, 6e-4], pv_wh=[500.0, 0.0, 0.0], initial_soc_pct=0.0
        )
        if batteries == 2:
            problem = replace(
                problem,
                batteries=(*problem.batteries, replace(problem.batteries[0], capacity_wh=1.0)),
                inverters=(
                    *problem.inverters,
                    InverterParams(max_power_w=5000.0, battery_index=1),
                ),
            )
        settings = search_settings(["IDLE", "SELF_CONSUMPTION"])
        found = DeviceSearch(problem, Objective(problem), None, settings).solve()
        assert modes_of(found.plan) == ["SELF_CONSUMPTION", "IDLE", "SELF_CONSUMPTION"]

    def test_all_modes_give_the_same_actions_as_no_list(self) -> None:
        problem = home([250.0, 0.0], [2e-4, 4e-4], charge_rates=(0.0, 1.0))
        plan = Plan.idle(problem)
        tables = [
            battery_actions(problem, Objective(problem), search_settings(modes), plan, 0)
            for modes in (None, ALL_MODES)
        ]
        for name in ("values", "valid", "extra"):
            np.testing.assert_array_equal(getattr(tables[0], name), getattr(tables[1], name))

    def test_an_expired_time_budget_still_gives_a_supported_plan(self) -> None:
        problem = home([250.0] * 4, [2e-4, 2e-4, 4e-4, 4e-4])
        settings = search_settings(["IDLE"], time_budget_s=1e-9)
        found = DeviceSearch(problem, Objective(problem), None, settings).solve()
        assert not found.violations
        assert modes_of(found.plan) == ["IDLE"] * 4

    def test_the_start_plan_of_a_full_charge_keeps_the_energy_with_idle(self) -> None:
        problem = home(
            [250.0] * 4, [1e-4, 4e-4, 4e-4, 4e-4], charge_rates=(0.0, 0.5), initial_soc_pct=50.0
        )
        objective = Objective(
            problem, ObjectiveSettings(full_charge_targets=(FullChargeTarget(100.0, 3, 0),))
        )
        settings = search_settings(["IDLE", "SELF_CONSUMPTION", "FORCED_CHARGE"])
        plan = secure_full_charge(problem, objective, Plan.idle(problem), None, settings)
        assert modes_of(plan)[:3] == ["FORCED_CHARGE", "IDLE", "IDLE"]
        assert not check_plan(problem, plan, None, settings)

    def test_an_idle_battery_stays_idle_when_pv_limits_are_released(self) -> None:
        problem = home(
            [0.0, 0.0], [3e-4] * 2, pv_wh=[3000.0, 0.0], export_limit_w=2500.0, charge_rates=(0.0,)
        )
        settings = search_settings(["IDLE", "SELF_CONSUMPTION"], battery_pv_limitable=(True,))
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0] = 0.0
        plan.battery_pv_charge[0] = 0.0
        released = release_pv_limit(problem, Objective(problem), plan, settings)
        assert modes_of(released) == ["IDLE", "IDLE"]

    def test_the_start_plan_does_not_count_on_pv_an_idle_battery_leaves_out(self) -> None:
        problem = home(
            [0.0] * 4,
            [1e-4, 2e-4, 3e-4, 4e-4],
            pv_wh=[0.0, 0.0, 500.0, 0.0],
            charge_rates=(0.0, 0.5),
            initial_soc_pct=0.0,
        )
        objective = Objective(
            problem, ObjectiveSettings(full_charge_targets=(FullChargeTarget(100.0, 3, 0),))
        )
        settings = search_settings(["IDLE", "SELF_CONSUMPTION", "FORCED_CHARGE"])
        plan = secure_full_charge(problem, objective, Plan.idle(problem), None, settings)
        assert simulate(problem, plan).soc_wh[0].max() == pytest.approx(1000.0)

    def test_a_hold_with_pv_charging_needs_non_export(self) -> None:
        problem = home(
            [0.0, 0.0], [3e-4] * 2, pv_wh=[3000.0, 0.0], export_limit_w=2500.0, charge_rates=(0.0,)
        )
        hold = Plan.idle(problem)
        hold.battery_discharge_limit[0] = 0.0
        for modes, supported in ((None, True), (["IDLE", "SELF_CONSUMPTION"], False)):
            settings = search_settings(modes, battery_pv_limitable=(True,))
            assert (not check_plan(problem, hold, None, settings)) is supported
            # The search offers it only to a battery that supports it, also with a PV limit.
            values = battery_actions(problem, Objective(problem), settings, hold, 0).values[0]
            offered = (values[:, 0] <= 0) & (values[:, 1] <= 0) & (values[:, 2] > 0)
            assert (offered & (values[:, 3] <= 0)).any() == supported

    def test_a_charge_the_import_limit_cuts_stays_without_non_export(self) -> None:
        """The other batteries get a hold instead, which is NON_EXPORT."""
        problem = home([500.0, 500.0], [3e-4] * 2, charge_rates=(0.0, 1.0), peak_shaving=True)
        problem = replace(problem, grid=GridConnection(import_limit_w=500.0))
        plan = Plan.idle(problem)
        plan.battery_discharge_limit[0] = 0.0
        plan.battery_grid_charge[0] = 1.0
        assert modes_of(drop_cut_charge(problem, plan)) == ["NON_EXPORT"] * 2
        settings = search_settings(["SELF_CONSUMPTION", "FORCED_CHARGE"])
        assert modes_of(drop_cut_charge(problem, plan, settings)) == ["FORCED_CHARGE"] * 2


@pytest.mark.asyncio
class TestPlanning:
    async def _task(self, config_eos: ConfigEOS, **battery: Any) -> Any:
        devices = {"batteries": {"bat1": {**BATTERY, **battery}}, "inverters": {"inv1": INVERTER}}
        return await resolve_task(config_eos, devices, {"bat1": 10})

    async def test_the_instructions_contain_only_supported_modes(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        modes = ["IDLE", "SELF_CONSUMPTION"]
        task = await self._task(
            config_eos, supported_operation_modes=modes, pv_charge_switchable=True
        )
        assert task.problem.batteries[0].charge_rates == (0.0,)  # no FORCED_CHARGE
        plan = run_planning(task).energy_management_plan
        assert {getattr(i, "operation_mode_id") for i in plan.instructions} <= set(modes)

    async def test_energy_that_saves_no_import_is_worth_nothing_at_the_end(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        # The battery can sell its energy or cap import peaks, but not supply the house.
        sells = ["NON_EXPORT", "FORCED_CHARGE", "GRID_SUPPORT_EXPORT"]
        for lists, mode, worthless in (
            ([sells], "AUTO", True),
            ([sells], "FIXED", False),  # the value is the user's own
            ([sells, ["SELF_CONSUMPTION", "FORCED_CHARGE"]], "AUTO", False),
            ([None], "AUTO", False),
        ):
            batteries = {
                f"bat{number}": {
                    **BATTERY,
                    "supported_operation_modes": modes,
                    "adapter_supports_peak_shaving": True,
                }
                for number, modes in enumerate(lists, start=1)
            }
            task = await resolve_task(
                config_eos,
                {
                    "batteries": batteries,
                    "inverters": {
                        f"inv_{name}": {**INVERTER, "battery_id": name} for name in batteries
                    },
                    "grid_connection": {"import_limit_w": 6000},
                },
                dict.fromkeys(batteries, 10),
                extra={
                    "feedintariff": {"direct_marketing_enabled": True},
                    "optimization": {
                        "terminal_value_mode": mode,
                        "terminal_value_euro_per_kwh": 0.2,
                    }
                },
            )
            full = np.array([unit.capacity_wh for unit in task.problem.batteries])
            credit = Objective(task.problem, task.objective).terminal_credit(full)
            assert (credit == 0.0) is worthless
            # The configured price stays the one that AUTO falls back to.
            assert task.objective.terminal_value.fixed_price_per_wh == (0.0 if worthless else 0.0002)

    async def test_a_battery_that_only_sells_is_charged_if_the_sale_pays_off(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        modes = ["NON_EXPORT", "FORCED_CHARGE", "GRID_SUPPORT_EXPORT"]
        battery = {**BATTERY, "supported_operation_modes": modes}
        for sale, charged in ((3e-4, True), (1.5e-4, False)):
            task = await resolve_task(
                config_eos,
                {"batteries": {"bat1": battery}, "inverters": {"inv1": INVERTER}},
                {"bat1": 10},
                start="2026-09-16T00:00:00+02:00",
                forecasts={
                    "pv_forecast_wh": [0.0] * 48,
                    "total_load": [200.0] * 48,
                    "electricity_price_per_wh": [2e-4] * 48,
                    "feed_in_tariff_per_wh": [
                        sale if hour % 24 in (20, 21) else 5e-5 for hour in range(48)
                    ],
                },
                extra={
                    "feedintariff": {"direct_marketing_enabled": True},
                    "optimization": {"horizon_hours": 24, "tail_horizon_hours": 24},
                },
            )
            plan = run_planning(task).energy_management_plan
            used = {getattr(i, "operation_mode_id") for i in plan.instructions}
            assert ("FORCED_CHARGE" in used) is charged

    async def test_an_action_the_battery_has_to_take_but_does_not_support_is_an_error(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        task = await self._task(config_eos, supported_operation_modes=["SELF_CONSUMPTION"])
        for change, cause in (
            ({"full_charge_hold_slots": 2}, "holding its full charge"),
            ({"max_discharge_power_w": 0.0}, "neither discharge nor idle"),
        ):
            unit = replace(task.problem.batteries[0], **change)
            stuck = replace(task, problem=replace(task.problem, batteries=(unit,)))
            with pytest.raises(PlanningRejection, match=f"bat1, slot 0 .*{cause}.*NON_EXPORT"):
                run_planning(stuck)

    async def test_a_hold_at_the_reserve_is_checked_after_the_plan(
        self, config_eos: ConfigEOS, fake_measurement: Any
    ) -> None:
        """The instructions hold where the plan discharges: the plan itself is supported."""
        task = await self._task(config_eos, supported_operation_modes=["SELF_CONSUMPTION"])
        limited = np.zeros((1, task.problem.slots), dtype=bool)
        plan = Plan.idle(task.problem)
        assert battery_instruction_modes(task, plan, 0, limited)
        limited[0, 3] = True
        with pytest.raises(PlanningRejection, match="slot 3 .*at its reserve.*NON_EXPORT"):
            battery_instruction_modes(task, plan, 0, limited)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("modes", "devices", "active"),
    [
        (None, {"bat1", "ev1"}, {"bat1", "ev1"}),
        (["SELF_CONSUMPTION", "NON_EXPORT"], {"bat1", "ev1"}, {"bat1", "ev1"}),
        # Only a later instruction needs NON_EXPORT.
        (["SELF_CONSUMPTION"], {"bat1", "ev1"}, {"ev1"}),
        (["SELF_CONSUMPTION"], {"bat1"}, set()),
        # Only the running instruction needs SELF_CONSUMPTION.
        (["NON_EXPORT"], {"bat1", "ev1"}, {"ev1"}),
    ],
)
async def test_a_failed_run_drops_the_instructions_a_battery_no_longer_supports(
    ems_world: EnergyManagement,
    config_eos: ConfigEOS,
    monkeypatch: pytest.MonkeyPatch,
    modes: Optional[list[str]],
    devices: set[str],
    active: set[str],
) -> None:
    battery = {**BATTERY, "supported_operation_modes": modes}
    configure(config_eos, {**SIMPLE_DEVICES, "batteries": {"bat1": battery}})
    now = to_datetime()
    # An instruction of the past that the battery does not support does not matter.
    plan = EnergyManagementPlan(
        id="plan",
        generated_at=now,
        valid_from=now.subtract(hours=2),
        valid_until=now.add(hours=2),
        instructions=[
            FRBCInstruction(
                resource_id=device,
                actuator_id=device,
                execution_time=now.add(hours=hours),
                operation_mode_id=mode,
                operation_mode_factor=1.0,
            )
            for device, hours, mode in (
                ("bat1", -2, "IDLE"),
                ("bat1", -1, "SELF_CONSUMPTION"),
                ("ev1", -1, "GRID_SUPPORT_IMPORT"),
                ("bat1", 1, "NON_EXPORT"),
                ("ev1", 1, "IDLE"),
            )
            if device in devices
        ],
    )
    monkeypatch.setattr(EnergyManagement, "_plan", plan)
    monkeypatch.setattr(planner, "run_planning", Mock(side_effect=ValueError("no plan")))
    plans: list[EnergyManagementPlan] = []
    for _ in range(2):  # the second run changes nothing more
        with pytest.raises(ValueError, match="no plan"):
            await ems_world.run(
                start_datetime=now,
                mode=EnergyManagementMode.OPTIMIZATION,
                ohmrakel42_request=request_for(3600, SIMPLE_SOC),
            )
        last = ems_world.plan()
        assert last is not None
        plans.append(last)
    after = plans[-1]
    assert after.valid_until is not None and after.valid_until == plans[0].valid_until
    if not active:  # nothing else to control: the plan stays readable, but ends
        assert after.instructions == plan.instructions and not after.get_active_instructions()
        assert after.valid_until.timezone_name == config_eos.general.timezone
        return
    assert after.valid_until == plan.valid_until
    assert after.instructions == [i for i in plan.instructions if i.resource_id in active]
    assert {instruction.resource_id for instruction in after.get_active_instructions()} == active
