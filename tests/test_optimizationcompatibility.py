"""Compatibility contracts of existing optimization clients, using the real ASGI routes."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_ohmrakel42ems import ems_world  # noqa: F401 (fixture)
from test_ohmrakel42ems import fake_measurement_fixture  # noqa: F401 (fixture)
from test_ohmrakel42ems import (
    SIMPLE_DEVICES,
    SIMPLE_SOC,
    START,
    configure,
    forecast_series,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.ems import EnergyManagement
from akkudoktoreos.server import eos
from akkudoktoreos.utils.datetimeutil import to_datetime

PDF = "/v1/energy-management/optimization/solution/GENETIC/pdf"
LEGACY_PDF = "/visualization_results.pdf"
NATIVE = "/v1/energy-management/optimization/solution/OHMRAKEL42"
FIXTURES = Path(__file__).parent / "testdata" / "genetic0"


@pytest.mark.parametrize("filename", ["optimize_input_1.json", "optimize_input_2.json"])
def test_hourly_legacy_request_only_uses_body(ems_world, config_eos, monkeypatch, filename):
    configure(config_eos, SIMPLE_DEVICES, interval=900)
    original = config_eos.model_dump_json(exclude_computed_fields=True)
    monkeypatch.setattr(eos, "to_datetime", Mock(return_value=START))
    monkeypatch.setattr(eos.app.state, "hourly_optimization_outcome", None, raising=False)
    client = TestClient(eos.app)
    assert client.get(LEGACY_PDF).status_code == 404
    raw = json.loads((FIXTURES / filename).read_text(encoding="utf8"))

    response = client.post("/optimize?start_hour=10&ngen=10", json=raw)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["start_solution"] is None
    assert set(result["discharge_allowed"]) <= {0, 1}
    for key in ("ac_charge", "dc_charge", "discharge_allowed", "ev_charge_hours_float"):
        assert len(result[key]) == 48 and result[key][:10] == [0] * 10
    assert result["eautocharge_hours_float"] == result["ev_charge_hours_float"]
    assert result["eauto_obj"] == result["ev_obj"]
    assert "max_discharge_power_w" not in result["ev_obj"]
    # The state of charge at the end, not the one at the start of the simulation
    last_slot_wh = result["result"]["ev_soc_per_hour"][-1] / 100 * result["ev_obj"]["capacity_wh"]
    assert result["ev_obj"]["soc_wh"] >= last_slot_wh - 1.0
    expected_soc = raw.get("pv_akku", raw.get("pv_battery"))["initial_soc_percentage"]
    assert result["result"]["battery_soc_per_hour"][0] == expected_soc
    assert result["result"]["Electricity_price"] == raw["ems"]["strompreis_euro_pro_wh"][10:]
    assert result["result"]["Gesamtbilanz_Euro"] == pytest.approx(
        result["result"]["total_costs"] - result["result"]["total_revenue"]
    )
    if raw.get("dishwasher"):
        assert 10 <= result["washingstart"] < 24
    assert config_eos.model_dump_json(exclude_computed_fields=True) == original
    assert ems_world.plan() is None
    ems_world.adapter.update_data.assert_not_awaited()
    ems_world.prediction.update_data.assert_not_awaited()
    assert client.get(NATIVE).status_code == 404

    report = client.get(LEGACY_PDF)
    assert report.status_code == 200 and report.headers["content-type"] == "application/pdf"
    assert report.content.startswith(b"%PDF-1.4") and b"OHMRAKEL42" in report.content
    assert client.get(PDF).status_code == 404


def test_hourly_unsupported_device_request_returns_problem(ems_world, config_eos, monkeypatch):
    monkeypatch.setattr(eos, "to_datetime", Mock(return_value=START))
    body = json.loads((FIXTURES / "optimize_input_1.json").read_text(encoding="utf8"))
    client = TestClient(eos.app)
    inverter = {**body["inverter"], "battery_id": "other"}
    response = client.post("/optimize", json={**body, "inverter": inverter})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert "must match the request battery" in response.json()["detail"]
    response = client.post("/optimize?start_hour=24", json=body)
    assert response.status_code == 422


def test_configured_legacy_contract_uses_ohmrakel42(ems_world, config_eos):
    configure(config_eos, SIMPLE_DEVICES, interval=900, horizon=24)
    client = TestClient(eos.app)
    before = config_eos.model_dump_json(exclude_computed_fields=True)
    start = ems_world.config.general.timezone
    # Supply forecasts long enough for an arbitrary local start on a 15-minute grid.
    series = forecast_series("optimize_input_1.json", 900)
    body = {
        "soc": {**SIMPLE_SOC, "ev1": 10.125},
        "forecasts": {
            "pv_prognose_wh": series["pv_forecast_wh"],
            "gesamtlast": series["total_load"],
            "strompreis_euro_pro_wh": series["electricity_price_per_wh"],
            "einspeiseverguetung_euro_pro_wh": series["feed_in_tariff_per_wh"],
            "temperature_forecast": [15.0],
        },
        "start_solution": [1, 0, 1],
        "start_solution_datetime": "2026-09-16T10:15:00+02:00",
    }
    response = client.post("/v1/optimize", json=body)
    assert response.status_code == 200, (start, response.text)
    old = response.json()
    native = client.get(NATIVE).json()
    expected_fields = {
        "parameters",
        "ac_charge",
        "dc_charge",
        "discharge_allowed",
        "ev_charge_hours_float",
        "eautocharge_hours_float",
        "ev_obj",
        "eauto_obj",
        "start_hour",
        "start_solution",
        "start_solution_datetime",
        "washingstart",
        "extra_data",
        "fitness_history",
        "fixed_seed",
        "controls_start_at_now",
        "battery_grid_export_allowed",
        "battery_grid_export_factor",
        "terminal_value",
        "appliance_starts",
        "appliance_deadline_missed",
        "interval_seconds",
        "first_slot_fraction",
        "result",
    }
    assert expected_fields <= old.keys()
    assert old["controls_start_at_now"] is True
    assert "max_discharge_power_w" not in old["ev_obj"]
    assert old["ev_obj"] == old["eauto_obj"]
    assert old["terminal_value"]["tail_operating_euro"] == 0.0
    assert old["interval_seconds"] == native["interval_seconds"] == 900
    assert native["storage_limits"]["ev1"]["initial_soc_percentage"] == 10.125
    assert old["result"]["ev_soc_per_hour"][0] == 10.125
    assert old["ac_charge"] == native["controls"]["bat1_grid_charge"]
    assert old["discharge_allowed"] == native["controls"]["bat1_discharge_limit"]
    assert len(old["ac_charge"]) == 96
    assert old["terminal_value"]["credited_euro"] == pytest.approx(
        native["objective"]["terminal_value_eur"]
    )
    assert old["ev_charge_hours_float"] == native["controls"]["ev1_charge"]
    assert old["parameters"]["ems"]["pv_prognose_wh"] == series["pv_forecast_wh"]
    assert "dishwasher" in old["appliance_starts"]
    assert old["result"]["home_appliance_energy_wh"]["dishwasher"]
    assert old["start_solution"] is None
    assert client.get("/v1/energy-management/plan").status_code == 200
    assert client.get("/v1/energy-management/optimization/solution").status_code == 200
    assert config_eos.model_dump_json(exclude_computed_fields=True) == before
    assert ems_world.adapter.update_data.await_count == 2

    report = client.get(PDF)
    assert report.status_code == 200 and report.headers["content-type"] == "application/pdf"
    assert b"%PDF-1.4" in report.content
    assert client.post("/v1/optimize?ngen=10", json=body).status_code == 422
    paths = client.get("/openapi.json").json()["paths"]
    assert paths["/optimize"]["post"]["deprecated"] is True
    assert paths[PDF]["get"]["deprecated"] is True
    assert paths[LEGACY_PDF]["get"]["deprecated"] is True


def test_genetic_solution_names_the_start_of_the_plan_with_its_offset(ems_world, config_eos):
    """``start_hour`` is a local hour: the time stamp gives it with the offset of the location."""
    configure(config_eos, SIMPLE_DEVICES, interval=900, horizon=24)
    client = TestClient(eos.app)
    series = forecast_series("optimize_input_1.json", 900)
    body = {
        "soc": SIMPLE_SOC,
        "forecasts": {
            "pv_prognose_wh": series["pv_forecast_wh"],
            "gesamtlast": series["total_load"],
            "strompreis_euro_pro_wh": series["electricity_price_per_wh"],
            "einspeiseverguetung_euro_pro_wh": series["feed_in_tariff_per_wh"],
            "temperature_forecast": [15.0],
        },
    }
    posted = client.post("/v1/optimize", json=body)
    assert posted.status_code == 200, posted.text
    read = client.get("/v1/energy-management/optimization/solution/GENETIC")
    assert read.status_code == 200, read.text

    for solution in (posted.json(), read.json()):
        value = solution["start_solution_datetime"]
        assert value is not None
        start = to_datetime(value, in_timezone=config_eos.general.timezone)
        assert value == start.isoformat()  # local time with its offset, not UTC
        assert start.hour == solution["start_hour"]
    assert read.json()["start_solution_datetime"] == posted.json()["start_solution_datetime"]


def test_configured_contract_carries_the_vehicle_value_steps(ems_world, config_eos):
    """The steps are shown also where unset, checked, read back and planned with."""
    configure(config_eos, SIMPLE_DEVICES, interval=3600, horizon=24)
    client = TestClient(eos.app)
    devices = client.get("/v1/config").json()["devices"]
    for group in ("batteries", "electric_vehicles"):
        for device in devices[group].values():
            assert device["soc_value_steps"] is None
    path = "/v1/config/devices/electric_vehicles/ev1/soc_value_steps"

    def stored() -> Any:
        ev1 = client.get("/v1/config").json()["devices"]["electric_vehicles"]["ev1"]
        return ev1["soc_value_steps"]

    steps = [[85, 0.3], [95.5, 0.2]]
    assert client.put(path, json=steps).status_code == 200
    assert stored() == steps
    rejected = {
        "outside of ]0, 100]": ([[0, 0.2]], [[101, 0.2]]),
        "negative or not finite": ([[80, -0.1]],),
        "strictly increasing": ([[90, 0.2], [80, 0.1]], [[80, 0.2], [80, 0.1]]),
        "must not rise": ([[80, 0.1], [90, 0.2]],),
    }
    for cause, values in rejected.items():
        for value in values:
            answer = client.put(path, json=value)
            assert answer.status_code == 400
            assert "soc_value_steps" in answer.text and cause in answer.text
            assert stored() == steps  # the stored steps stay as they were
    for text in ("[[90, Infinity]]", "[[90, NaN]]", "[[90, 1e999]]"):
        headers = {"Content-Type": "application/json"}
        assert client.put(path, content=text, headers=headers).status_code in (400, 422)
        assert stored() == steps
    assert client.put(path, json=[[80, 1e5], [90, 0.1]]).status_code == 200  # no largest amount
    assert client.put(path, json=steps).status_code == 200
    series = forecast_series("optimize_input_1.json", 3600)
    body = {
        "soc": SIMPLE_SOC,
        "forecasts": {
            "pv_prognose_wh": series["pv_forecast_wh"],
            "gesamtlast": series["total_load"],
            "strompreis_euro_pro_wh": series["electricity_price_per_wh"],
            "einspeiseverguetung_euro_pro_wh": series["feed_in_tariff_per_wh"],
        },
    }
    response = client.post("/v1/optimize", json=body)
    assert response.status_code == 200, response.text
    assert "soc_value_steps" not in response.json()["parameters"]["ev"]
    assert stored() == steps
    assert client.put(path, json=[]).status_code == 200
    assert stored() is None
    assert client.put(path, json=steps).status_code == 200
    null = client.put(path, content="null", headers={"Content-Type": "application/json"})
    assert null.status_code == 200, null.text
    assert stored() is None


def test_an_infinite_vehicle_value_is_an_error_without_infinite_numbers(ems_world, config_eos):
    """Each value is finite, their sum is not. Nothing is planned or published."""
    vehicle = {**SIMPLE_DEVICES["electric_vehicles"]["ev1"], "soc_value_steps": [[100, 2e306]]}
    vehicles = {"ev1": vehicle, "ev2": dict(vehicle)}
    devices = {**SIMPLE_DEVICES, "electric_vehicles": vehicles}
    configure(config_eos, devices, interval=3600, horizon=24)
    body = {
        "soc": {**SIMPLE_SOC, "ev2": 10},
        "forecasts": forecast_series("optimize_input_1.json", 3600),
    }
    answer = TestClient(eos.app).post("/v1/energy-management/run", json=body)
    assert answer.status_code >= 400
    assert "soc_value_steps: the amounts are too large" in answer.json()["detail"]
    assert "infinity" not in answer.text.lower() and "-inf" not in answer.text
    assert ems_world.planning_outcome() is None


def test_configured_contract_observes_the_vehicle_charge_start(
    ems_world: EnergyManagement, config_eos: ConfigEOS
) -> None:
    """GET /v1/config shows the field of every storage, POST /v1/optimize plans with it."""
    configure(config_eos, SIMPLE_DEVICES, interval=900, horizon=24)
    client = TestClient(eos.app)
    devices = client.get("/v1/config").json()["devices"]
    for group in ("batteries", "electric_vehicles"):
        for device in devices[group].values():
            assert device["charge_start_datetime"] is None
    series = forecast_series("optimize_input_1.json", 900)
    body = {
        "soc": SIMPLE_SOC,
        "forecasts": {
            "pv_prognose_wh": series["pv_forecast_wh"],
            "gesamtlast": series["total_load"],
            "strompreis_euro_pro_wh": series["electricity_price_per_wh"],
            "einspeiseverguetung_euro_pro_wh": series["feed_in_tariff_per_wh"],
        },
    }
    free = client.post("/v1/optimize", json=body)
    assert free.status_code == 200, free.text
    assert "charge_start_datetime" not in free.json()["parameters"]["ev"]
    for hours in (6, 100):  # within and after the horizon
        start = to_datetime().add(hours=hours).start_of("hour")
        path = "/v1/config/devices/electric_vehicles/ev1/charge_start_datetime"
        answer = client.put(path, json=start.isoformat())
        assert answer.status_code == 200, answer.text
        stored = client.get("/v1/config").json()["devices"]["electric_vehicles"]["ev1"]
        assert to_datetime(stored["charge_start_datetime"]) == start
        response = client.post("/v1/optimize", json=body)
        assert response.status_code == 200, response.text
        planned = response.json()
        grid_start = to_datetime(client.get(NATIVE).json()["start_datetime"])
        until = min(start, grid_start.add(hours=24))
        slots = int((until - grid_start).total_seconds() // 900)
        assert slots > 0
        assert not any(planned["ev_charge_hours_float"][:slots])


def test_integer_fields_of_the_legacy_response_are_rounded_not_truncated(ems_world, config_eos):
    configure(config_eos, SIMPLE_DEVICES, interval=900, horizon=24)
    series = forecast_series("optimize_input_1.json", 900)
    body = {
        "soc": {"bat1": 54.6, "ev1": 99.9},
        "forecasts": {
            "pv_prognose_wh": series["pv_forecast_wh"],
            "gesamtlast": series["total_load"],
            "strompreis_euro_pro_wh": series["electricity_price_per_wh"],
            "einspeiseverguetung_euro_pro_wh": series["feed_in_tariff_per_wh"],
            "temperature_forecast": [15.0],
        },
    }
    response = TestClient(eos.app).post("/v1/optimize", json=body)
    assert response.status_code == 200, response.text
    old = response.json()
    assert old["ev_obj"]["initial_soc_percentage"] == 100  # 99.9 was cut to 99
    parameters = old["parameters"]
    assert parameters["ev"]["initial_soc_percentage"] == 100
    assert parameters["pv_battery"]["initial_soc_percentage"] == 55  # 54.6 was cut to 54


def test_storage_parameters_round_half_up() -> None:
    from dataclasses import replace

    import test_searchscenarios as sc

    from akkudoktoreos.server.rest.optimizecompat import _storage_parameters

    problem, _ = sc.build(sc.make_series("winter_clear"), "A", slots=8)
    storage = replace(
        problem.batteries[0],
        capacity_wh=7999.6,
        initial_soc_pct=99.9,
        min_soc_pct=9.5,
        max_soc_pct=89.4,
    )
    values = _storage_parameters("bat1", storage)
    assert values["capacity_wh"] == 8000 and isinstance(values["capacity_wh"], int)
    assert values["initial_soc_percentage"] == 100
    assert values["min_soc_percentage"] == 10  # half up, not to even
    assert values["max_soc_percentage"] == 89


def test_multibattery_v1_rejection_prevents_incompatible_dispatch(ems_world, config_eos):
    batteries = SIMPLE_DEVICES["batteries"]
    configure(
        config_eos,
        {**SIMPLE_DEVICES, "batteries": {**batteries, "battery2": batteries["bat1"]}},
    )
    response = TestClient(eos.app).post("/v1/optimize")
    assert response.status_code == 503 and "at most one device" in response.json()["detail"]
    assert ems_world.plan() is None
    # Acquisition still happens. There has been no control dispatch.
    assert ems_world.adapter.update_data.await_count == 1


@pytest.mark.asyncio
async def test_scheduled_run_and_empty_v1_request_use_configured_forecasts(
    ems_world, config_eos, monkeypatch
):
    from unittest.mock import AsyncMock

    import numpy as np

    from akkudoktoreos.core import ems
    from akkudoktoreos.optimization.request import PlanningRequest
    from akkudoktoreos.optimization.request import grid as grid_module

    configure(config_eos, SIMPLE_DEVICES)
    config_eos.set_nested_value("ems/mode", "OPTIMIZATION")
    clock = ems.to_datetime

    def now(value=None, **kwargs):
        return START if value is None else clock(value, **kwargs)

    monkeypatch.setattr(ems, "to_datetime", now)
    series = forecast_series("optimize_input_1.json", 3600)
    by_key = {
        "pvforecast_ac_power": series["pv_forecast_wh"],
        "loadforecast_power_w": series["total_load"],
        "elecprice_marketprice_wh": series["electricity_price_per_wh"],
        "feed_in_tariff_wh": series["feed_in_tariff_per_wh"],
    }

    async def read(_prediction, *, key, **kwargs):
        return np.asarray(by_key[key])

    monkeypatch.setattr(PlanningRequest, "prediction", Mock(update_data=AsyncMock()))
    monkeypatch.setattr(grid_module, "bounded_forecast_array", read)
    await ems.ems_manage_energy()
    assert ems_world.ohmrakel42_solution() is not None
    assert ems_world.plan() is not None

    result = TestClient(eos.app).post("/v1/optimize")
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["parameters"]["ems"]["pv_forecast_wh"] == series["pv_forecast_wh"]
    assert data["result"]["electricity_price"] == series["electricity_price_per_wh"][10:34]
    assert data["parameters"]["home_appliances"][0]["device_id"] == "dishwasher"
