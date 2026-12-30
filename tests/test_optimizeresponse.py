"""POST /v1/optimize builds its response before the plan is published.

If the response cannot be built, nothing is published or dispatched, and the next run works.
"""

import asyncio
import json
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from loguru import logger
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_ohmrakel42ems import (
    SIMPLE_DEVICES,
    SIMPLE_SOC,
    START,
    configure,
)
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core import ems as ems_module
from akkudoktoreos.core.ems import EnergyManagement, EnergyManagementStage
from akkudoktoreos.server.rest import optimizecompat
from akkudoktoreos.server.rest.error import EOSProblem
from akkudoktoreos.server.rest.optimizecompatmodels import (
    ConfigInverterParameters,
    ConfigOptimizationRequest,
)

MADE_UP = "made-up-value-4711"


@pytest.fixture
def client(
    ems_world: Any,  # noqa: F811
    config_eos: ConfigEOS,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    from akkudoktoreos.server import eos

    clock = ems_module.to_datetime
    monkeypatch.setattr(
        ems_module,
        "to_datetime",
        lambda value=None, **kwargs: START if value is None else clock(value, **kwargs),
    )
    monkeypatch.setattr(ems_module, "notify_optimization_completed", Mock())
    configure(config_eos, SIMPLE_DEVICES)
    return TestClient(eos.app, raise_server_exceptions=False)


def body() -> dict[str, Any]:
    return {
        "soc": SIMPLE_SOC,
        "forecasts": {
            "total_load": [900.0] * 48,
            "pv_forecast_wh": [250.0] * 48,
            "electricity_price_per_wh": [0.0003] * 48,
            "feed_in_tariff_per_wh": [0.00008] * 48,
        },
    }


def published(ems: Any) -> tuple[Any, ...]:
    return (
        ems.plan(),
        ems.optimization_solution(),
        ems.ohmrakel42_solution(),
        ems.planning_outcome(),
        EnergyManagement._ohmrakel42_warm_start,
        EnergyManagement._last_run_datetime,
    )


def invalid_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A value the model rejects. The message of Pydantic would contain it."""
    build = optimizecompat._configured_parameters

    def broken(*args: Any) -> Any:
        build(*args)
        return ConfigInverterParameters.model_validate({"max_power_wh": MADE_UP})

    monkeypatch.setattr(optimizecompat, "_configured_parameters", broken)


def invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """A value that was set later and that FastAPI cannot send."""
    build = optimizecompat.configured_response

    class NoNumber:
        def __repr__(self) -> str:
            return MADE_UP

    def broken(*args: Any) -> Any:
        response = build(*args)
        series: list[Any] = response.result.grid_consumption_wh_per_hour
        series[0] = NoNumber()
        return response

    monkeypatch.setattr(optimizecompat, "configured_response", broken)


def unexpected_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """An internal error unrelated to response validation or serialization."""

    def broken(*args: Any) -> Any:
        raise RuntimeError(MADE_UP)

    monkeypatch.setattr(optimizecompat, "configured_response", broken)


@pytest.mark.parametrize(
    ("fault", "status", "title"),
    [
        (invalid_model, 503, "Optimization failed"),
        (invalid_json, 503, "Optimization failed"),
        (unexpected_failure, 500, "Internal Server Error"),
    ],
)
def test_a_response_that_fails_publishes_nothing(
    fault: Callable[[pytest.MonkeyPatch], None],
    status: int,
    title: str,
    config_eos: ConfigEOS,
    client: TestClient,
    ems_world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert client.post("/v1/optimize", json=body()).status_code == 200
    before = published(ems_world)
    stored = client.get("/v1/energy-management/optimization/solution").json()
    calls = ems_world.adapter.update_data.await_count
    messages: list[str] = []
    sink = logger.add(messages.append, level="DEBUG", backtrace=True, diagnose=False)
    with monkeypatch.context() as patched:
        fault(patched)
        answer = client.post("/v1/optimize", json=body())
    logger.remove(sink)
    assert answer.status_code == status and answer.json()["title"] == title
    assert answer.headers["content-type"] == "application/problem+json"
    assert MADE_UP not in answer.text
    output = config_eos.general.data_output_path
    assert output is not None
    identifier = answer.json()["report_id"]
    content = (output / "ems-reports" / f"{identifier}.json").read_text()
    assert json.loads(content)["report_id"] == identifier
    assert MADE_UP not in content
    if status == 503:
        assert MADE_UP not in "".join(messages)
    assert all(now is then for now, then in zip(published(ems_world), before))
    assert client.get("/v1/energy-management/optimization/solution").json() == stored
    assert ems_world.adapter.update_data.await_count == calls + 1  # only the acquisition
    assert EnergyManagement._stage == EnergyManagementStage.IDLE
    assert not EnergyManagement._run_lock.locked()
    # The next runs work, on both ways.
    for path in ("/v1/energy-management/run", "/v1/optimize"):
        last = ems_world.plan()
        assert client.post(path, json=body()).status_code == 200
        assert ems_world.plan() is not last


def test_a_gap_before_the_planning_start_still_gives_a_plan(
    client: TestClient,
    ems_world: Any,  # noqa: F811
) -> None:
    """Unused gaps keep their midnight index and are identified separately for old clients."""
    assert START.hour > 3
    request = body()
    for values in request["forecasts"].values():
        values[:3] = [float("nan")] * 3
    answer = client.post(
        "/v1/optimize",
        content=json.dumps(request),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 200, answer.text
    result = answer.json()
    forecasts = result["parameters"]["ems"]
    assert result["missing_forecast_slots"] == {key: [0, 1, 2] for key in request["forecasts"]}
    for key, values in request["forecasts"].items():
        assert forecasts[key] == [0.0] * 3 + values[3:]
    assert client.get("/v1/energy-management/optimization/solution/GENETIC").json() == result
    assert ems_world.planning_outcome() is not None


@pytest.mark.asyncio
async def test_the_response_belongs_to_the_plan_of_its_own_run(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runs at the same time wait for each other. One of them fails and disturbs none.

    It calls the endpoint itself: the lifespan of the app would start EOSdash and other jobs.
    """
    from akkudoktoreos.server import eos

    build = optimizecompat.configured_response

    def checked(outcome: Any) -> Any:
        assert outcome is not EnergyManagement._planning_outcome  # not published yet
        if outcome.task.problem.batteries[0].initial_soc_pct == 30.0:
            raise ValueError(MADE_UP)
        return build(outcome)

    monkeypatch.setattr(optimizecompat, "configured_response", checked)
    # A lock that was waited for belongs to the event loop of this test.
    monkeypatch.setattr(EnergyManagement, "_run_lock", asyncio.Lock())
    scope = {"type": "http", "query_string": b"", "headers": []}
    socs = [20.0, 30.0, 70.0]
    answers = await asyncio.gather(
        *(
            eos.fastapi_optimize_config(
                Request(scope),
                ConfigOptimizationRequest.model_validate(
                    {**body(), "soc": {**SIMPLE_SOC, "bat1": soc}}
                ),
            )
            for soc in socs
        ),
        return_exceptions=True,
    )
    assert isinstance(answers[1], EOSProblem) and answers[1].status == 503
    assert MADE_UP not in str(answers[1].detail)
    for index in (0, 2):
        answer = answers[index]
        assert not isinstance(answer, BaseException), answer
        battery = answer.parameters.pv_battery
        assert battery is not None and battery.initial_soc_percentage == socs[index]
    outcome = EnergyManagement._planning_outcome
    assert outcome is not None
    assert outcome.task.problem.batteries[0].initial_soc_pct in (20.0, 70.0)
    assert not EnergyManagement._run_lock.locked()
