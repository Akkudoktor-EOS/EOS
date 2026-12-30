"""Wire compatibility of the former solution GETs using synthetic devices and forecasts."""

import json
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_ohmrakel42ems import (  # noqa: F401
    START,
    configure,
    ems_world,
    fake_measurement_fixture,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core import ems as ems_module
from akkudoktoreos.core.ems import EnergyManagement
from akkudoktoreos.optimization.request.grid import build_time_grid
from akkudoktoreos.server import eos
from akkudoktoreos.server.rest.legacysolution import (
    _aggregate_forecasts,
    _hourly_appliance_start,
)
from akkudoktoreos.utils.datetimeutil import to_datetime

BASE = "/v1/energy-management/optimization/solution"
INVERTER = {"device_id": "inverter", "profile_adjustment": {"nominal_power_w": 5000}}


def forecasts(interval: int, count: int = 120) -> dict[str, list[float]]:
    """Provide complete synthetic forecasts at the requested planning interval."""
    return {
        "total_load": [interval / 3] * count,
        "pv_forecast_wh": [0.0] * count,
        "electricity_price_per_wh": [0.0001 + (i % 4) * 0.00001 for i in range(count)],
        "feed_in_tariff_per_wh": [0.00005] * count,
    }


@pytest.fixture
def client(ems_world: EnergyManagement, monkeypatch: pytest.MonkeyPatch) -> TestClient:  # noqa: F811
    """Use a fixed planning instant and a fresh snapshot for each endpoint test."""
    monkeypatch.setattr(ems_module, "to_datetime", Mock(return_value=START))
    monkeypatch.setattr(eos, "to_datetime", Mock(return_value=START))
    monkeypatch.setattr(eos.app.state, "hourly_optimization_outcome", None, raising=False)
    return TestClient(eos.app)


class TestHistoricalSolutionGet:
    """Check compatibility with historical plan consumers."""

    def test_single_result_has_both_old_shapes_and_openapi_routes(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """Expose both legacy response shapes for a single successful run."""
        device = {"device_id": "ev", "profile_adjustment": {"nominal_capacity_wh": 20000}}
        storage = {"device_id": "storage", "profile_adjustment": {"nominal_capacity_wh": 9000}}
        configure(
            config_eos,
            {
                "inverters": {"inverter": {**INVERTER, "battery_id": "storage"}},
                "electric_vehicles": {"ev": device},
                "batteries": {"storage": storage},
                "home_appliances": {"washer": {"consumption_wh": 400, "duration_h": 1}},
            },
            horizon=4,
        )
        series = forecasts(3600)
        temperatures = [12.5] * len(series["total_load"])
        run = client.post(
            "/v1/optimize",
            json={
                "soc": {"ev": 50, "storage": 50},
                "forecasts": {**series, "temperature_forecast": temperatures},
            },
        )
        assert run.status_code == 200, run.text
        native = client.get(f"{BASE}/OHMRAKEL42").json()
        for name in ("GENETIC", "GENETIC0"):
            answer = client.get(f"{BASE}/{name}")
            assert answer.status_code == 200, answer.text
            old = answer.json()
            padding = [] if name == "GENETIC" else [0.0] * START.hour
            assert old["ac_charge"] == padding + native["controls"]["storage_grid_charge"]
            assert old["parameters"]["pv_battery"] == old["parameters"]["pv_akku"]
            assert "charge_power_limit_w_by_soc" not in old["parameters"]["pv_battery"]
            if name == "GENETIC0":
                assert old["parameters"]["dishwasher"]["device_id"] == "washer"
            else:
                assert old["parameters"]["home_appliances"][0]["device_id"] == "washer"
                assert old == run.json()
            assert old["parameters"]["temperature_forecast"] == temperatures
            assert "missing_forecast_slots" not in old
            assert old["start_hour"] == START.hour
            assert old["ev_obj"] == old["eauto_obj"]
            assert "max_discharge_power_w" not in old["ev_obj"]
            assert old["parameters"]["ev"] == old["parameters"]["eauto"]
            assert "soc_value_steps" not in old["parameters"]["ev"]
            assert "max_discharge_power_w" not in old["parameters"]["ev"]
            assert old["result"]["Gesamtbilanz_Euro"] == old["result"]["total_balance"]
            assert old["ev_charge_hours_float"][-4:] == native["controls"]["ev_charge"]
            assert old["parameters"]["ems"]["total_load"] == series["total_load"]
            assert old["start_solution"] is None and old["fitness_history"] is None
        assert client.get(f"{BASE}/GENETIC0").json()["ev_obj"]["hours"] == START.hour + 4
        paths = client.get("/openapi.json").json()["paths"]
        assert all(f"{BASE}/{name}" in paths for name in ("GENETIC", "GENETIC0", "OHMRAKEL42"))

    def test_quarter_hours_keep_the_hourly_bill_and_total_energy(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """Preserve the energy and price paid when aggregating quarters."""
        configure(config_eos, {"inverters": {"inverter": INVERTER}}, interval=900, horizon=4)
        run = client.post("/v1/energy-management/run", json={"forecasts": forecasts(900)})
        assert run.status_code == 200, run.text
        quarters = client.get(f"{BASE}/GENETIC").json()
        response = client.get(f"{BASE}/GENETIC0")
        assert response.status_code == 200, response.text
        hourly = response.json()
        # The input forecast excludes the idle generic hybrid inverter (13 W).
        assert quarters["parameters"]["ems"]["total_load"][:16] == [300] * 16
        assert quarters["result"]["load_wh_per_hour"] == [300 + 13 / 4] * 16
        assert hourly["result"]["load_wh_per_hour"] == [1200 + 13] * 4
        assert hourly["result"]["grid_consumption_wh_per_hour"] == [1200 + 13] * 4
        assert hourly["result"]["total_costs"] == pytest.approx(quarters["result"]["total_costs"])
        assert hourly["result"]["costs_per_hour"] == pytest.approx(
            [
                price * energy
                for price, energy in zip(
                    hourly["result"]["electricity_price"],
                    hourly["result"]["grid_consumption_wh_per_hour"],
                )
            ]
        )

    def test_hourly_post_keeps_its_parameters_and_later_configured_run_wins(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """Keep the submitted parameters with their run until a newer run succeeds."""
        assert client.get(f"{BASE}/GENETIC0").status_code == 404
        body: dict[str, Any] = {
            "ems": {**forecasts(3600, count=24), "price_per_wh_battery": 0},
            "pv_battery": None,
            "ev": None,
            "inverter": None,
        }
        first = client.post("/optimize?start_hour=3", json=body)
        assert first.status_code == 200, first.text
        old = client.get(f"{BASE}/GENETIC0").json()
        assert old["parameters"]["ems"]["pv_forecast_wh"] == body["ems"]["pv_forecast_wh"]
        assert old["parameters"]["inverter"] is None
        assert old["start_hour"] == 3
        assert old["result"] == first.json()["result"]
        assert client.get(f"{BASE}/GENETIC").status_code == 404
        assert client.post("/optimize?start_hour=33", json=body).status_code == 422
        assert client.get(f"{BASE}/GENETIC0").json() == old
        configure(config_eos, {"inverters": {"inverter": INVERTER}}, horizon=4)
        assert (
            client.post(
                "/v1/energy-management/run", json={"forecasts": forecasts(3600)}
            ).status_code
            == 200
        )
        current = client.get(f"{BASE}/GENETIC0").json()
        assert current["parameters"]["inverter"]["device_id"] == "inverter"
        assert current["start_hour"] == START.hour

    @pytest.mark.parametrize(
        ("date", "expected_load", "expected_price"),
        [
            ("2026-03-29T04:00:00+02:00", [1, 2, 0, 3, 4], [1, 2, 0, 3, 4]),
            ("2026-10-25T04:00:00+01:00", [1, 2, 7, 5, 6], [1, 2, 3.5, 5, 6]),
        ],
    )
    def test_hourly_forecast_indices_follow_the_civil_clock_before_start(
        self, date: str, expected_load: list[int], expected_price: list[float]
    ) -> None:
        """Use civil hours for the forecast prefix around both DST transitions."""
        start = to_datetime(date, in_timezone="Europe/Berlin")
        grid = build_time_grid(
            interval_seconds=3600,
            horizon_hours=1,
            tail_horizon_hours=0,
            prediction_hours=24,
            start=start,
            observation=start,
        )
        values = list(range(1, grid.first + 2))
        parameters: dict[str, Any] = {
            "ems": {name: values.copy() for name in forecasts(3600)},
            "temperature_forecast": None,
        }
        _aggregate_forecasts(parameters, grid, {})
        assert parameters["ems"]["total_load"] == expected_load
        assert parameters["ems"]["electricity_price_per_wh"] == expected_price

    @pytest.mark.parametrize(
        ("planning_start", "appliance_start", "expected"),
        [
            ("2026-10-25T02:00:00+02:00", "2026-10-25T02:00:00+02:00", 2),
            ("2026-10-25T02:15:00+02:00", "2026-10-25T02:00:00+01:00", 3),
            ("2026-10-25T02:00:00+01:00", "2026-10-25T02:00:00+01:00", 2),
            ("2026-10-25T02:00:00+01:00", "2026-10-25T02:00:00+02:00", None),
        ],
    )
    def test_hourly_appliance_start_uses_elapsed_order_in_repeated_hour(
        self, planning_start: str, appliance_start: str, expected: int | None
    ) -> None:
        """Distinguish repeated local time when accepting and indexing appliance starts."""
        timezone = "Europe/Berlin"
        start = to_datetime(planning_start, in_timezone=timezone)
        appliance = to_datetime(appliance_start, in_timezone=timezone)
        grid = build_time_grid(
            interval_seconds=900,
            horizon_hours=1,
            tail_horizon_hours=0,
            prediction_hours=24,
            start=start,
            observation=start,
        )
        if expected is None:
            with pytest.raises(ValueError, match="requires an appliance start"):
                _hourly_appliance_start(appliance, grid)
        else:
            assert _hourly_appliance_start(appliance, grid) == expected

    def test_hourly_get_documents_past_forecast_gaps(self, client: TestClient) -> None:
        """Report missing values in the unused prefix without changing the result."""
        series = forecasts(3600, count=24)
        series["total_load"][1] = float("nan")
        body = {
            "ems": {**series, "price_per_wh_battery": 0},
            "pv_battery": None,
            "ev": None,
            "inverter": None,
        }
        answer = client.post(
            "/optimize?start_hour=3",
            content=json.dumps(body),
            headers={"Content-Type": "application/json"},
        )
        assert answer.status_code == 200, answer.text
        old = client.get(f"{BASE}/GENETIC0").json()
        assert old["missing_forecast_slots"] == {"total_load": [1]}
        assert old["parameters"]["ems"]["total_load"] == [1200, 0, *series["total_load"][2:]]
        assert old["result"] == answer.json()["result"]

    def test_multi_device_plan_remains_available_at_native_route(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """Keep native access when a plan exceeds the historical device limit."""
        second = {**INVERTER, "device_id": "second"}
        configure(config_eos, {"inverters": {"inverter": INVERTER, "second": second}}, horizon=4)
        assert (
            client.post(
                "/v1/energy-management/run", json={"forecasts": forecasts(3600)}
            ).status_code
            == 200
        )
        for name in ("GENETIC", "GENETIC0"):
            response = client.get(f"{BASE}/{name}")
            assert response.status_code == 409
            assert f"{BASE}/OHMRAKEL42" in response.json()["detail"]
        assert client.get(f"{BASE}/OHMRAKEL42").status_code == 200

    def test_quarter_hour_control_change_cannot_be_issued_as_a_single_hour(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """Reject an hourly conversion that would alter quarter-hour controls."""
        ev = {
            "profile_adjustment": {"nominal_capacity_wh": 10000, "max_charge_power_w": 5000},
            "min_soc_percentage": 35,
            "min_soc_deadline_datetime": START.add(hours=1).isoformat(),
            "charge_start_datetime": START.add(minutes=15).isoformat(),
            "charge_rates": [0, 1],
        }
        configure(
            config_eos,
            {"inverters": {"inverter": INVERTER}, "electric_vehicles": {"ev": ev}},
            interval=900,
            horizon=4,
        )
        answer = client.post(
            "/v1/energy-management/run", json={"soc": {"ev": 20}, "forecasts": forecasts(900)}
        )
        assert answer.status_code == 200, answer.text
        quarters = client.get(f"{BASE}/GENETIC").json()["ev_charge_hours_float"]
        assert quarters[0] == 0 and any(quarters[1:4])
        historic = client.get(f"{BASE}/GENETIC0")
        assert historic.status_code == 409
        assert "control change within an hour" in historic.json()["detail"]
