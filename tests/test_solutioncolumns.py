"""The unqualified columns of the general solution carry the planned levels of the battery.

They exist for a single battery only. Home Assistant can publish each column as an entity.
"""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_ohmrakel42ems import START, configure
from test_requestfixtures import fake_measurement_fixture  # noqa: F401  (registers the fixture)
from test_requestfixtures import (
    BATTERY,
    forecast_series,
    resolve_task,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core import ems as ems_module
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.optimization.kernel import Plan, simulate
from akkudoktoreos.optimization.request.task import PlanningTask
from akkudoktoreos.optimization.solution import solution_frames

EXPORT = "genetic_battery_grid_export_allowed_factor"
LEVELS = (0.0, 0.25, 0.5, 0.75, 1.0)


def devices(batteries: int = 1, **battery: Any) -> dict[str, Any]:
    """Batteries with an inverter each."""
    numbers = range(1, batteries + 1)
    return {
        "batteries": {f"bat{n}": {**BATTERY, **battery} for n in numbers},
        "inverters": {
            f"inv{n}": {"battery_id": f"bat{n}", "profile_adjustment": {"nominal_power_w": 8000}}
            for n in numbers
        },
    }


def direct_marketing(enabled: bool) -> dict[str, Any]:
    return {"feedintariff": {"direct_marketing_enabled": enabled}}


async def task_of(
    config: ConfigEOS, interval: int, batteries: int = 1, direct: bool = True, **battery: Any
) -> PlanningTask:
    return await resolve_task(
        config,
        devices(batteries, **battery),
        {f"bat{n}": 80 for n in range(1, batteries + 1)},
        interval=interval,
        extra=direct_marketing(direct),
    )


def export_plan(task: PlanningTask) -> Plan:
    """A plan that repeats the export levels, each battery starting one level later."""
    plan = Plan.idle(task.problem)
    plan.battery_discharge_limit[:] = 1.0
    for number in range(len(task.battery_ids)):
        plan.battery_export[number] = [
            LEVELS[(slot + number) % len(LEVELS)] for slot in range(task.problem.slots)
        ]
    plan.battery_pv_charge[:] = plan.battery_export == 0.0
    return plan


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [900, 3600])
async def test_the_export_column_has_the_planned_level(
    interval: int, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task = await task_of(config_eos, interval)
    assert task.problem.direct_marketing
    plan = export_plan(task)
    frame, _ = solution_frames(task, plan, simulate(task.problem, plan))
    assert len(frame) == 24 * 3600 // interval
    assert frame[EXPORT].tolist() == [LEVELS[slot % 5] for slot in range(len(frame))]
    # It is the factor of the operation mode, which is 0 in the other modes.
    assert frame[EXPORT].tolist() == frame["bat1_grid_support_export_op_factor"].tolist()


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [900, 3600])
@pytest.mark.parametrize("batteries", [0, 1])
async def test_without_export_the_column_is_zero(
    batteries: int, interval: int, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    if batteries:
        task = await task_of(config_eos, interval, direct=False)
    else:
        pv_only = {"inverters": {"inv1": {"profile_adjustment": {"nominal_power_w": 8000}}}}
        task = await resolve_task(
            config_eos, pv_only, {}, interval=interval, extra=direct_marketing(False)
        )
    plan = Plan.idle(task.problem)
    frame, _ = solution_frames(task, plan, simulate(task.problem, plan))
    assert len(task.battery_ids) == batteries
    assert frame[EXPORT].tolist() == [0.0] * len(frame)


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [900, 3600])
async def test_several_batteries_have_only_their_own_columns(
    interval: int, config_eos: ConfigEOS, fake_measurement: Any
) -> None:
    task = await task_of(config_eos, interval, batteries=2)
    plan = export_plan(task)
    frame, _ = solution_frames(task, plan, simulate(task.problem, plan))
    assert not [column for column in frame.columns if column.startswith("genetic_battery")]
    for number, device in enumerate(task.battery_ids):
        levels = [LEVELS[(slot + number) % 5] for slot in range(len(frame))]
        assert frame[f"{device}_grid_support_export_op_factor"].tolist() == levels


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [900, 3600])
@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("path", ["/v1/energy-management/run", "/v1/optimize"])
async def test_a_planned_export_reaches_every_reader(
    path: str,
    direct: bool,
    interval: int,
    ems_world: Any,  # noqa: F811
    config_eos: ConfigEOS,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The only export level is 0.5, and a high tariff in the evening makes it pay."""
    from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
    from akkudoktoreos.adapter.nodered import NodeREDAdapter
    from akkudoktoreos.server import eos

    clock = ems_module.to_datetime
    monkeypatch.setattr(
        ems_module,
        "to_datetime",
        lambda value=None, **kwargs: START if value is None else clock(value, **kwargs),
    )
    configure(
        config_eos,
        devices(grid_export_rates=[0.5]),
        interval=interval,
        extra=direct_marketing(direct),
    )
    series = forecast_series("optimize_input_1.json", interval)
    per_hour = 3600 // interval
    evening = range(18 * per_hour, 20 * per_hour)
    series["feed_in_tariff_per_wh"] = [
        2e-3 if slot in evening else 1e-5 for slot in range(len(series["total_load"]))
    ]
    body = {"soc": {"bat1": 80}, "forecasts": series}
    client = TestClient(eos.app)
    answer = client.post(path, json=body)
    assert answer.status_code == 200, answer.text

    planned = ems_world.planning_outcome().plan.battery_export[0].tolist()
    assert set(planned) == ({0.0, 0.5} if direct else {0.0})
    stored = client.get("/v1/energy-management/optimization/solution").json()
    assert _column(stored["solution"], EXPORT) == planned
    if path == "/v1/optimize":  # its own field still only says whether export is allowed
        allowed = [int(level > 0.0) for level in planned] if direct else []
        assert answer.json()["battery_grid_export_allowed"] == allowed

    # Home Assistant publishes the value of the column, Node-RED does not read it.
    solution = ems_world.optimization_solution()
    slot = planned.index(max(planned))
    ems = MagicMock()
    ems.stage.return_value = EnergyManagementStage.CONTROL_DISPATCH
    ems.optimization_solution.return_value = solution
    ems.plan.return_value.get_active_instructions.return_value = []
    entity = f"sensor.eos_{EXPORT}"
    config_eos.merge_settings_from_dict(
        {
            "adapter": {
                "provider": ["HomeAssistant"],
                "homeassistant": {"solution_entity_ids": [entity]},
            }
        }
    )
    assistant = HomeAssistantAdapter()
    monkeypatch.setitem(assistant.__dict__, "ems", ems)
    states: dict[str, Any] = {}
    with (
        patch.object(
            HomeAssistantAdapter,
            "set_entity_state",
            lambda self, name, state, attributes=None: states.update({name: state}),
        ),
        patch("pandas.Timestamp.now", return_value=solution.solution.to_dataframe().index[slot]),
    ):
        await assistant.update_data(force_enable=True)
    assert float(states[entity]) == max(planned)

    config_eos.set_nested_value("adapter/provider", ["NodeRED"])
    node = NodeREDAdapter()
    monkeypatch.setitem(node.__dict__, "ems", ems)
    with patch("requests.post") as post:
        post.return_value.status_code = 200
        await node.update_data(force_enable=True)
    for call in post.call_args_list:
        assert not [key for key in call.kwargs["json"] if key.startswith("genetic_")]


def _column(frame: dict[str, Any], name: str) -> list[float]:
    """Return a column of a serialized solution frame in the order of its rows."""
    rows = frame["data"]
    return [float(rows[key][name]) for key in sorted(rows)]
