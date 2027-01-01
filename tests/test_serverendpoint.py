"""Test server endpoints in this process, without a running server."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, NoReturn, Optional
from unittest.mock import Mock

import pytest
import requests
from fastapi.testclient import TestClient
from loguru import logger

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core import ems
from akkudoktoreos.core.cache import CacheFileStore
from akkudoktoreos.core.coreabc import get_ems, get_measurement, get_prediction
from akkudoktoreos.core.ems import EnergyManagement, EnergyManagementStage
from akkudoktoreos.core.pydantic import (
    PydanticDateTimeDataFrame,
    PydanticDateTimeSeries,
)
from akkudoktoreos.measurement.measurement import Measurement
from akkudoktoreos.prediction.elecfeefixed import ElecFeeFixed
from akkudoktoreos.prediction.elecpriceakkudoktor import (
    AkkudoktorElecPrice,
    AkkudoktorElecPriceMeta,
    AkkudoktorElecPriceValue,
    ElecPriceAkkudoktor,
)
from akkudoktoreos.prediction.predictionabc import PredictionProvider
from akkudoktoreos.prediction.pvforecastakkudoktor import PVForecastAkkudoktor
from akkudoktoreos.server import eos
from akkudoktoreos.server.eos import app, fastapi_prediction_dataframe_get
from akkudoktoreos.server.rest.error import EOSProblem
from akkudoktoreos.server.server import ServerCommonSettings
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime, to_duration

BERLIN = "Europe/Berlin"
KEY = "gesamtlast_emr"


@pytest.fixture
def client(config_eos: ConfigEOS) -> TestClient:
    """Client of an EOS in Berlin with a meter."""
    config_eos.merge_settings_from_dict(
        {
            "general": {"latitude": 52.52, "longitude": 13.405},
            "measurement": {"load_emr_keys": [KEY]},
        }
    )
    assert config_eos.general.timezone == BERLIN
    http = TestClient(app)
    assert http.delete("/v1/measurement/range", params={"key": KEY}).status_code == 200
    return http


@pytest.fixture
def updates(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Names of the updated providers and adapters, which do not access the network."""
    called: list[str] = []

    async def update_provider(
        self: PredictionProvider,
        force_enable: Optional[bool] = False,
        force_update: Optional[bool] = False,
    ) -> None:
        if force_enable or self.enabled():
            called.append(self.provider_id())
            if self.provider_id() == "WeatherImport":
                raise RuntimeError("https://example.org/?token=secret")

    async def update_adapters(self: Any, force_enable: Optional[bool] = False) -> None:
        called.append("adapters")

    for provider in get_prediction().providers:
        monkeypatch.setattr(type(provider), "update_data", update_provider)
    monkeypatch.setattr(type(get_ems().adapter), "update_data", update_adapters)
    return called


class TestHomeAssistantForecastPreview:
    def test_preview_uses_configured_keys_and_units(
        self, client: TestClient, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_eos.merge_settings_from_dict(
            {
                "adapter": {
                    "homeassistant": {"base_url": "https://shared.example", "token": "token"}
                },
                "pvforecast": {
                    "homeassistant": {
                        "entity_id": "sensor.forecast",
                        "attribute": "periods",
                        "datetime_key": "when",
                        "value_key": "power",
                        "value_unit": "kW",
                    }
                },
            }
        )
        result = Mock(status_code=200)
        result.json.return_value = {
            "attributes": {
                "periods": [
                    {"when": "2026-01-01T10:00:00+01:00", "power": 1.25},
                    {"when": "2026-01-01T10:15:00+01:00", "power": 0},
                    {"when": "invalid", "power": 10},
                    {"when": "2026-01-01T10:30:00+01:00", "power": "NaN"},
                    {"when": None, "power": 20},
                ]
            }
        }
        get = Mock(return_value=result)
        monkeypatch.setattr(requests, "get", get)
        response = client.get("/v1/homeassistant/forecast")
        assert response.status_code == 200
        preview = response.json()
        assert preview["usable_count"] == 2
        assert preview["skipped_count"] == 3
        assert [row["watts"] for row in preview["entries"]] == [1250, 0]
        assert get.call_args.args == ("https://shared.example/api/states/sensor.forecast",)
        assert get.call_args.kwargs["allow_redirects"] is False
        assert response.headers["cache-control"] == "no-store"

    def test_invalid_forecast_is_reported_without_raw_data(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "private-token")
        result = Mock(status_code=200)
        result.json.return_value = {"attributes": {"forecast": [{"private": "private-token"}]}}
        monkeypatch.setattr(requests, "get", Mock(return_value=result))
        response = client.get("/v1/homeassistant/forecast")
        assert response.status_code == 502
        assert "private-token" not in response.text


class TestHomeAssistantEntities:
    def test_soc_suggestions_include_unitless_factor_sensors(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
        result = Mock(status_code=200)
        result.json.return_value = [
            {"entity_id": "sensor.battery_soc_factor", "state": "0.7", "attributes": {}},
            {
                "entity_id": "sensor.battery_voltage",
                "state": "48",
                "attributes": {"unit_of_measurement": "V"},
            },
        ]
        monkeypatch.setattr(requests, "get", Mock(return_value=result))
        response = client.get("/v1/homeassistant/entities", params={"role": "soc"})
        assert response.status_code == 200
        assert [entity["entity_id"] for entity in response.json()["entities"]] == [
            "sensor.battery_soc_factor"
        ]

    def test_forecast_suggestions_do_not_expose_unrelated_sensor_states(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
        result = Mock(status_code=200)
        result.json.return_value = [
            {"entity_id": "sensor.other", "state": "private message", "attributes": {}}
        ]
        monkeypatch.setattr(requests, "get", Mock(return_value=result))
        response = client.get("/v1/homeassistant/entities", params={"role": "forecast"})
        assert response.status_code == 200
        assert response.json()["entities"][0]["state"] == ""
        assert "private message" not in response.text

    def test_forecast_selection_uses_the_forecast_connection(
        self, client: TestClient, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_eos.merge_settings_from_dict(
            {
                "adapter": {
                    "homeassistant": {"base_url": "https://shared.example", "token": "shared"}
                },
                "pvforecast": {
                    "homeassistant": {"base_url": "https://forecast.example", "token": "forecast"}
                },
            }
        )
        result = Mock(status_code=200)
        result.json.return_value = []
        get = Mock(return_value=result)
        monkeypatch.setattr(requests, "get", get)
        response = client.get("/v1/homeassistant/entities", params={"role": "forecast"})
        assert response.status_code == 200
        assert get.call_args.args == ("https://forecast.example/api/states",)
        assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer forecast"

    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            ("energy", ["sensor.energy"]),
            ("power", ["sensor.power"]),
            ("soc", ["sensor.battery"]),
            ("temperature", ["sensor.temperature"]),
            (
                "forecast",
                [
                    "sensor.energy",
                    "sensor.battery",
                    "sensor.battery_voltage",
                    "sensor.power",
                    "sensor.temperature",
                ],
            ),
        ],
    )
    def test_selects_sensors_with_compatible_metadata(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch, role: str, expected: list[str]
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "private-token")
        result = Mock(status_code=200)
        result.json.return_value = [
            {
                "entity_id": "sensor.energy",
                "state": "0",
                "last_updated": "2026-01-01T00:00:00Z",
                "attributes": {
                    "friendly_name": "Energy",
                    "unit_of_measurement": "kWh",
                    "state_class": "total_increasing",
                },
            },
            {
                "entity_id": "sensor.power",
                "state": "unavailable",
                "attributes": {"unit_of_measurement": "W"},
            },
            {
                "entity_id": "sensor.battery",
                "state": "50",
                "attributes": {"device_class": "battery", "unit_of_measurement": "%"},
            },
            {
                "entity_id": "sensor.battery_voltage",
                "state": "48",
                "attributes": {"device_class": "battery", "unit_of_measurement": "V"},
            },
            {
                "entity_id": "sensor.temperature",
                "state": "20",
                "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
            },
            {
                "entity_id": "sensor.eos_plan",
                "state": "1",
                "attributes": {"unit_of_measurement": "W"},
            },
            {
                "entity_id": "sensor.akkudoktor_eos_plan_status",
                "state": "active",
                "attributes": {},
            },
            {"entity_id": "switch.test", "state": "on", "attributes": {}},
        ]
        get = Mock(return_value=result)
        monkeypatch.setattr(requests, "get", get)
        response = client.get("/v1/homeassistant/entities", params={"role": role})
        assert response.status_code == 200
        assert [entity["entity_id"] for entity in response.json()["entities"]] == expected
        assert response.headers["cache-control"] == "no-store"
        assert "private-token" not in response.text
        assert get.call_args.kwargs["allow_redirects"] is False
        if role == "energy":
            assert response.json()["entities"][0]["state"] == "0"
        if role == "power":
            assert response.json()["entities"][0]["state"] == "unavailable"

    def test_search_is_case_insensitive_and_bounded(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "private-token")
        result = Mock(status_code=200)
        result.json.return_value = [
            {"entity_id": f"sensor.pv_{index}", "state": "0", "attributes": {}}
            for index in range(101)
        ]
        monkeypatch.setattr(requests, "get", Mock(return_value=result))
        response = client.get(
            "/v1/homeassistant/entities", params={"role": "forecast", "search": "PV"}
        )
        assert response.status_code == 200
        assert len(response.json()["entities"]) == 100
        assert response.json()["truncated"] is True

    def test_failure_is_not_an_empty_sensor_list(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "private-token")
        monkeypatch.setattr(requests, "get", Mock(side_effect=requests.Timeout("private-token")))
        response = client.get("/v1/homeassistant/entities", params={"role": "energy"})
        assert response.status_code == 502
        assert "private-token" not in response.text


class TestHomeAssistantConnection:
    """The connection check uses the saved access without changing the configuration."""

    @pytest.mark.parametrize("direct", [False, True], ids=["supervisor", "direct"])
    def test_connection(
        self,
        client: TestClient,
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
        direct: bool,
    ) -> None:
        if direct:
            config_eos.merge_settings_from_dict(
                {
                    "adapter": {
                        "homeassistant": {"base_url": "https://ha.example", "token": "direct"}
                    }
                }
            )
        monkeypatch.setenv("SUPERVISOR_TOKEN", "supervisor")
        before = config_eos.model_dump(exclude_computed_fields=True)
        result = Mock(status_code=200)
        result.json.return_value = {"message": "API running."}
        get = Mock(return_value=result)
        monkeypatch.setattr(requests, "get", get)

        response = client.get("/v1/homeassistant/connection")

        assert response.status_code == 200
        assert response.json() == {"connected": True}
        assert response.headers["cache-control"] == "no-store"
        assert config_eos.model_dump(exclude_computed_fields=True) == before
        base = "https://ha.example" if direct else "http://supervisor/core"
        assert get.call_args.args == (f"{base}/api/",)
        assert get.call_args.kwargs["allow_redirects"] is False

    @pytest.mark.parametrize(
        "failure", ["missing", "unauthorized", "redirect", "invalid", "timeout"]
    )
    def test_failure_does_not_expose_secrets(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch, failure: str
    ) -> None:
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        if failure != "missing":
            monkeypatch.setenv("SUPERVISOR_TOKEN", "private-token")
        result = Mock(status_code={"unauthorized": 401, "redirect": 302}.get(failure, 200))
        result.json.return_value = {"message": "private-token"}
        get = Mock(return_value=result)
        if failure == "timeout":
            get.side_effect = requests.Timeout("private-token")
        monkeypatch.setattr(requests, "get", get)

        response = client.get("/v1/homeassistant/connection")

        assert response.status_code == (503 if failure == "missing" else 502)
        assert "private-token" not in response.text
        if failure == "unauthorized":
            assert response.json()["title"] == "Home Assistant authentication failed"
        if failure == "missing":
            get.assert_not_called()


class TestHomeAssistantLocation:
    """A location lookup reads only the home coordinates and leaves both systems unchanged."""

    @pytest.mark.parametrize("direct", [False, True], ids=["supervisor", "direct"])
    def test_preview(
        self,
        client: TestClient,
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
        direct: bool,
    ) -> None:
        """Use the configured access even when the adapter is inactive."""
        if direct:
            access = {"base_url": "https://ha.example/", "token": "direct-token"}
            config_eos.merge_settings_from_dict({"adapter": {"homeassistant": access}})
        monkeypatch.setenv("SUPERVISOR_TOKEN", "supervisor-token")
        before = config_eos.model_dump(exclude_computed_fields=True)
        get = Mock()
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "latitude": 0,
            "longitude": -8.123456,
            "location_name": "Private home",
            "time_zone": "UTC",
            "components": ["private"],
        }
        monkeypatch.setattr(requests, "get", get)

        response = client.get("/v1/homeassistant/location")

        assert response.status_code == 200
        assert response.json() == {"latitude": 0, "longitude": -8.123456}
        assert response.headers["cache-control"] == "no-store"
        assert config_eos.model_dump(exclude_computed_fields=True) == before
        get.assert_called_once()
        base = "https://ha.example" if direct else "http://supervisor/core"
        assert get.call_args.args == (f"{base}/api/config",)
        token = "direct-token" if direct else "supervisor-token"
        assert get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {token}"
        assert get.call_args.kwargs["timeout"] > 0
        assert get.call_args.kwargs["allow_redirects"] is False

    def test_missing_access(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Do not contact Home Assistant without credentials."""
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        get = Mock()
        monkeypatch.setattr(requests, "get", get)
        response = client.get("/v1/homeassistant/location")
        get.assert_not_called()
        assert response.status_code == 503
        assert response.headers["content-type"] == "application/problem+json"

    @pytest.mark.parametrize(
        "payload",
        [
            [],
            {"longitude": 11},
            {"latitude": 48},
            {"latitude": "NaN", "longitude": 11},
            {"latitude": 91, "longitude": 11},
            {"latitude": 48, "longitude": -181},
            {"latitude": 48, "longitude": False},
            {"latitude": "private", "longitude": 11},
        ],
    )
    def test_invalid_pair(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch, payload: object
    ) -> None:
        """Discard the entire pair if either coordinate is unusable."""
        monkeypatch.setenv("SUPERVISOR_TOKEN", "private")
        result = Mock(status_code=200)
        result.json.return_value = payload
        monkeypatch.setattr(requests, "get", Mock(return_value=result))
        response = client.get("/v1/homeassistant/location")
        assert response.status_code == 502
        assert response.headers["content-type"] == "application/problem+json"
        assert "private" not in response.text
        assert "latitude" not in response.text
        assert "longitude" not in response.text

    @pytest.mark.parametrize("failure", [requests.Timeout("private"), 401, 302])
    def test_lookup_failure(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch, failure: Exception | int
    ) -> None:
        """A timeout, authentication failure or redirect cannot return a suggestion."""
        monkeypatch.setenv("SUPERVISOR_TOKEN", "private")
        get = Mock()
        if isinstance(failure, Exception):
            get.side_effect = failure
        else:
            get.return_value.status_code = failure
            get.return_value.json.return_value = {"latitude": 10, "longitude": 20}
        monkeypatch.setattr(requests, "get", get)
        response = client.get("/v1/homeassistant/location")
        assert response.status_code == 502
        assert "private" not in response.text


class TestNaiveTimes:
    """Times without an offset are local times of the location, whatever the host's zone is."""

    @pytest.fixture(autouse=True, params=["UTC", "Asia/Singapore"])
    def host(self, request: pytest.FixtureRequest, set_other_timezone: Callable) -> None:
        set_other_timezone(request.param)

    @staticmethod
    def instants(response: Any) -> dict[str, float]:
        """The instants, in UTC, and values of a series response."""
        assert response.status_code == 200, response.text
        return {
            to_datetime(time, in_timezone="UTC").format("DD HH:mm"): value
            for time, value in response.json()["data"].items()
        }

    def put(self, client: TestClient, time: str, value: float) -> dict[str, float]:
        params: dict[str, Any] = {"datetime": time, "key": KEY, "value": value}
        return self.instants(client.put("/v1/measurement/value", params=params))

    def test_measurement_value_and_range(self, client: TestClient) -> None:
        self.put(client, "2026-07-01T08:00:00", 1)
        self.put(client, "2026-07-01 09:00", 2)
        stored = self.put(client, "2026-07-01T12:00:00+02:00", 3)
        assert stored == {"01 06:00": 1, "01 07:00": 2, "01 10:00": 3}

        period = {"key": KEY, "start_datetime": "2026-07-01T09:00", "end_datetime": "2026-07-01T12:00"}
        read = client.get("/v1/measurement/series", params=period)
        assert self.instants(read) == {"01 07:00": 2}

        left = client.delete("/v1/measurement/range", params=period)
        assert self.instants(left) == {"01 06:00": 1, "01 10:00": 3}

    @pytest.mark.parametrize(
        "path, params, body",
        [
            ("series", {"key": KEY}, {"data": {"2026-07-01T08:00:00": 1.0}}),
            ("dataframe", {}, {"data": {"2026-07-01T08:00:00": {KEY: 1.0}}}),
            ("data", {}, {"start_datetime": "2026-07-01 08:00:00", KEY: [1.0]}),
        ],
    )
    def test_measurement_bodies(
        self, client: TestClient, path: str, params: dict, body: dict
    ) -> None:
        response = client.put(f"/v1/measurement/{path}", params=params, json=body)
        assert response.status_code == 200, response.text

        read = client.get("/v1/measurement/series", params={"key": KEY})
        assert self.instants(read) == {"01 06:00": 1}

    @pytest.mark.parametrize("path", ["series", "dataframe", "data"])
    def test_measurement_text_does_not_lose_other_values(
        self, client: TestClient, path: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Numbers as text are converted, other text is skipped and keeps the stored value."""

        def put_values(values: list[Any]) -> int:
            times = [f"2026-07-01T{hour:02}:00:00" for hour in range(8, 8 + len(values))]
            bodies: dict[str, dict[str, Any]] = {
                "series": {"data": dict(zip(times, values)), "dtype": "bool"},
                "dataframe": {
                    "data": {time: {KEY: v} for time, v in zip(times, values)},
                    "dtypes": {KEY: "bool"},
                },
                "data": {"start_datetime": times[0], KEY: values},
            }
            params = {"key": KEY} if path == "series" else {}
            response = client.put(f"/v1/measurement/{path}", params=params, json=bodies[path])
            return response.status_code

        self.put(client, "2026-07-01T09:00:00", 5)
        expected = {"01 06:00": 10, "01 07:00": 5, "01 08:00": 12}

        assert put_values(["10", "unavailable", 12.0]) == 200
        assert f"Measurement '{KEY}': ignored text 'unavailable'" in caplog.text
        read = client.get("/v1/measurement/series", params={"key": KEY})
        assert self.instants(read) == expected

        # Nothing usable: an error, the stored values stay
        assert put_values(["unavailable", "nan"]) == 400
        read = client.get("/v1/measurement/series", params={"key": KEY})
        assert self.instants(read) == expected

        # Only /series removes a stored value with null
        if path == "series":
            del expected["01 06:00"]
        assert put_values([None, "unavailable", 12.0]) == 200
        read = client.get("/v1/measurement/series", params={"key": KEY})
        assert self.instants(read) == expected
        samples = client.get(
            "/v1/measurement/samples",
            params={"key": KEY, "start": "2026-07-01T06:00:00Z", "end": "2026-07-01T09:00:00Z"},
        )
        assert samples.status_code == 200, samples.text
        assert [sample["value"] for sample in samples.json()] == list(expected.values())

        # The dtype "bool" of the requests does not change numbers
        assert put_values([10.5]) == 200
        read = client.get("/v1/measurement/series", params={"key": KEY})
        assert self.instants(read) == expected | {"01 06:00": 10.5}

    def test_the_answer_with_a_long_history_does_not_block_the_server(
        self, client: TestClient, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The answer holds all values of the keys: it is created beside the event loop."""
        in_event_loop: list[bool] = []

        def record(model: type, name: str) -> None:
            create = getattr(model, name)

            def recorded(*args: Any, **kwargs: Any) -> Any:
                try:
                    asyncio.get_running_loop()
                    in_event_loop.append(True)
                except RuntimeError:
                    in_event_loop.append(False)
                return create(*args, **kwargs)

            monkeypatch.setattr(model, name, recorded)

        record(PydanticDateTimeSeries, "from_series")
        record(PydanticDateTimeDataFrame, "from_dataframe")
        params: dict[str, Any] = {"datetime": "2026-07-01T08:00", "key": KEY, "value": 5}
        config_eos.merge_settings_from_dict({"load": {"provider": "LoadImport"}})
        forecast = {"data": {"2026-07-01T08:00:00": {"loadforecast_power_w": 1.0}}}
        assert client.put("/v1/prediction/import/LoadImport", json=forecast).status_code == 200

        assert client.put("/v1/measurement/value", params=params).status_code == 200
        assert client.get("/v1/measurement/series", params={"key": KEY}).status_code == 200
        params = {
            "keys": "loadforecast_power_w",
            "start_datetime": "2026-07-01T08:00",
            "end_datetime": "2026-07-01T09:00",
        }
        assert client.get("/v1/prediction/dataframe", params=params).status_code == 200
        assert in_event_loop == [False, False, False]

    @pytest.mark.parametrize(
        "body",
        [
            {"data": {"2026-07-01T08:00:00": {"loadforecast_power_w": 1.0}}},
            {"start_datetime": "2026-07-01 08:00:00", "loadforecast_power_w": [1.0]},
        ],
    )
    def test_prediction_import_and_range(
        self, client: TestClient, config_eos: ConfigEOS, body: dict
    ) -> None:
        config_eos.merge_settings_from_dict({"load": {"provider": "LoadImport"}})
        assert client.put("/v1/prediction/import/LoadImport", json=body).status_code == 200
        period = {
            "key": "loadforecast_power_w",
            "start_datetime": "2026-07-01T08:00",
            "end_datetime": "2026-07-01T09:00",
        }
        read = client.get("/v1/prediction/series", params=period)
        assert self.instants(read) == {"01 06:00": 1}
        assert self.instants(client.delete("/v1/prediction/range", params=period)) == {}


    def test_a_location_without_time_zone_means_utc(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        config_eos.merge_settings_from_dict({"general": {"latitude": None, "longitude": None}})
        assert config_eos.general.timezone is None
        assert self.put(client, "2026-07-01T08:00:00", 1) == {"01 08:00": 1}
        body = {"data": {"2026-07-01T09:00:00": 2.0}}
        response = client.put("/v1/measurement/series", params={"key": KEY}, json=body)
        assert response.status_code == 200, response.text
        read = client.get("/v1/measurement/series", params={"key": KEY})
        assert self.instants(read) == {"01 08:00": 1, "01 09:00": 2}


class TestPredictionUpdate:
    """Only the requested providers are updated, and a failure is reported."""

    @pytest.fixture(autouse=True)
    def providers(self, client: TestClient, config_eos: ConfigEOS) -> None:
        config_eos.merge_settings_from_dict(
            {"load": {"provider": "LoadImport"}, "elecprice": {"provider": "ElecPriceFixed"}}
        )

    def test_single_provider(self, client: TestClient, updates: list[str]) -> None:
        assert client.post("/v1/prediction/update/LoadImport").status_code == 200
        assert updates == ["LoadImport"]

    def test_force_enable_concerns_only_the_provider(
        self, client: TestClient, updates: list[str]
    ) -> None:
        url = "/v1/prediction/update/LoadAkkudoktor"
        assert client.post(url).status_code == 200
        assert updates == []
        assert client.post(url, params={"force_enable": True}).status_code == 200
        assert updates == ["LoadAkkudoktor"]

    def test_all_providers(self, client: TestClient, updates: list[str]) -> None:
        assert client.post("/v1/prediction/update").status_code == 200
        assert updates == ["adapters", "ElecPriceFixed", "LoadImport"]

    @pytest.mark.parametrize("provider", ["", "/WeatherImport"])
    def test_failure(
        self, client: TestClient, config_eos: ConfigEOS, updates: list[str], provider: str
    ) -> None:
        """The other providers are updated, the cause is not shown."""
        config_eos.merge_settings_from_dict({"weather": {"provider": "WeatherImport"}})

        response = client.post(f"/v1/prediction/update{provider}")

        assert response.status_code == 503
        assert response.json()["title"] == "Prediction update failed"
        assert "secret" not in response.text
        assert "WeatherImport" in updates
        assert ("LoadImport" in updates) == (provider == "")
        assert EnergyManagement.stage() == EnergyManagementStage.IDLE

    def test_unknown_provider(self, client: TestClient) -> None:
        assert client.post("/v1/prediction/update/Unknown").status_code == 404


class TestDeprecatedForecasts:
    """The deprecated endpoints answer without changing what EOS plans with."""

    @pytest.fixture(autouse=True)
    def unchanged(self, client: TestClient, config_eos: ConfigEOS) -> Iterator[None]:
        config_eos.merge_settings_from_dict(
            {"load": {"provider": "LoadImport"}, "elecprice": {"provider": "ElecPriceFixed"}}
        )
        before = config_eos.to_config_json()
        yield
        assert config_eos.to_config_json() == before
        assert config_eos.elecprice.provider == "ElecPriceFixed"
        assert config_eos.load.provider == "LoadImport"

    @staticmethod
    async def store(provider_id: str, values: dict[str, float]) -> None:
        """Let a provider have a value for every hour of today and tomorrow."""
        provider = get_prediction().provider_by_id(provider_id)
        start = to_datetime(in_timezone=BERLIN).start_of("day")
        await provider.delete_by_datetime()
        for hour in range(48):
            await provider.update_value(start.add(hours=hour), values)

    @pytest.mark.asyncio
    async def test_strompreis(self, client: TestClient, updates: list[str]) -> None:
        await self.store("ElecPriceAkkudoktor", {"elecprice_marketprice_wh": 0.0003})

        response = client.get("/strompreis")

        assert response.status_code == 200
        assert response.json() == pytest.approx([0.0003] * 48)
        assert updates == ["ElecPriceAkkudoktor"]

    @pytest.mark.asyncio
    async def test_pvforecast(self, client: TestClient, updates: list[str]) -> None:
        values = {"pvforecast_ac_power": 500.0, "pvforecastakkudoktor_temp_air": 12.0}
        await self.store("PVForecastAkkudoktor", values)

        response = client.get("/pvforecast")

        assert response.status_code == 200
        assert response.json() == {"temperature": [12.0] * 48, "pvpower": [500.0] * 48}
        assert updates == ["PVForecastAkkudoktor"]

    @pytest.fixture
    def log_records(self) -> Iterator[list[str]]:
        """The records of the log from WARNING on. A record holds its traceback."""
        records: list[str] = []
        sink = logger.add(records.append, format="{message}", level="WARNING")
        yield records
        logger.remove(sink)

    @pytest.mark.asyncio
    async def test_pvforecast_without_a_forecast_names_the_problem(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        log_records: list[str],
    ) -> None:
        """Without PV planes the provider refuses the update, and the answer names the forecast."""
        provider = get_prediction().provider_by_id("PVForecastAkkudoktor")
        await provider.delete_by_datetime()
        caplog.clear()

        response = TestClient(app, raise_server_exceptions=False).get("/pvforecast")

        assert response.status_code == 503
        assert response.json()["title"] == "PV forecast prediction failed"
        assert response.json()["detail"] == (
            "EOS has no PV forecast for today and tomorrow. "
            "Check the PV forecast configuration and the EOS log."
        )
        assert "no planes configured" not in response.text
        assert "no planes configured" in caplog.text
        with_traceback = [record for record in log_records if "Traceback" in record]
        assert len(with_traceback) == 1

    @pytest.mark.asyncio
    async def test_pvforecast_answers_former_data_when_the_update_fails(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed update does not stop the answer while the provider has the forecast."""

        async def fail(self: object, force_update: Optional[bool] = False) -> NoReturn:
            raise RuntimeError("failed")

        monkeypatch.setattr(PVForecastAkkudoktor, "_update_data", fail)
        values = {"pvforecast_ac_power": 500.0, "pvforecastakkudoktor_temp_air": 12.0}
        await self.store("PVForecastAkkudoktor", values)

        response = client.get("/pvforecast")

        assert response.status_code == 200
        assert response.json() == {"temperature": [12.0] * 48, "pvpower": [500.0] * 48}

    def test_missing_pvforecast_is_an_error_of_eos(
        self,
        client: TestClient,
        updates: list[str],
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The route takes no input, so a missing forecast is never an error of the client."""

        async def missing(self: object, **kwargs: object) -> NoReturn:
            raise KeyError("No valid data found for the requested keys.")

        provider = get_prediction().provider_by_id("PVForecastAkkudoktor")
        monkeypatch.setattr(type(provider), "key_to_array", missing)
        caplog.clear()

        response = TestClient(app, raise_server_exceptions=False).get("/pvforecast")

        assert response.status_code == 500
        assert "Traceback" in caplog.text

    @pytest.mark.asyncio
    async def test_strompreis_without_prices_names_the_problem(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        log_records: list[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The update of the price provider fails.

        The answer names the problem, and the log names the cause.
        """

        async def fail(self: object, force_update: Optional[bool] = False) -> NoReturn:
            raise RuntimeError("price source unreachable")

        monkeypatch.setattr(ElecPriceAkkudoktor, "_update_data", fail)
        await get_prediction().provider_by_id("ElecPriceAkkudoktor").delete_by_datetime()
        caplog.clear()

        response = TestClient(app, raise_server_exceptions=False).get("/strompreis")

        assert response.status_code == 503
        assert response.json()["title"] == "Electricity price prediction failed"
        assert response.json()["detail"] == (
            "EOS has no electricity price for today and tomorrow. "
            "Check the electricity price configuration and the EOS log."
        )
        assert "price source unreachable" not in response.text
        assert "price source unreachable" in caplog.text
        with_traceback = [record for record in log_records if "Traceback" in record]
        assert len(with_traceback) == 1

    @pytest.mark.asyncio
    async def test_strompreis_answers_former_data_when_the_update_fails(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed update does not stop the answer while the provider has the prices."""

        async def fail(self: object, force_update: Optional[bool] = False) -> NoReturn:
            raise RuntimeError("failed")

        monkeypatch.setattr(ElecPriceAkkudoktor, "_update_data", fail)
        await self.store("ElecPriceAkkudoktor", {"elecprice_marketprice_wh": 0.0003})

        response = client.get("/strompreis")

        assert response.status_code == 200
        assert response.json() == pytest.approx([0.0003] * 48)

    def test_a_key_error_of_the_price_read_is_an_error_of_eos(
        self,
        client: TestClient,
        updates: list[str],
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The route takes no input, so a `KeyError` of the price read is no error of the client."""

        async def missing(self: object, **kwargs: object) -> NoReturn:
            raise KeyError("No valid data found for the requested keys.")

        provider = get_prediction().provider_by_id("ElecPriceAkkudoktor")
        monkeypatch.setattr(type(provider), "key_to_array", missing)
        caplog.clear()

        response = TestClient(app, raise_server_exceptions=False).get("/strompreis")

        assert response.status_code == 500
        assert "Traceback" in caplog.text

    def test_gesamtlast_simple(self, client: TestClient) -> None:
        """The energy of two days of a household with 3650 kWh per year, scaled by the energy."""
        one, two = (
            client.get("/gesamtlast_simple", params={"year_energy": energy}).json()
            for energy in (3_650_000, 7_300_000)
        )
        assert len(one) == 48
        assert 10_000 < sum(one) < 40_000
        assert two == pytest.approx([2 * value for value in one])

    @pytest.mark.parametrize("day", ["2026-03-28", "2026-03-29", "2026-10-24", "2026-10-25"])
    @pytest.mark.asyncio
    async def test_48_hours_over_a_change_of_the_clock(
        self, client: TestClient, updates: list[str], monkeypatch: pytest.MonkeyPatch, day: str
    ) -> None:
        """Every endpoint answers with the 48 hours from midnight, not with two days."""
        now = to_datetime(f"{day}T12:00:00", in_timezone=BERLIN)
        midnight = now.start_of("day")
        monkeypatch.setattr(
            eos, "to_datetime", lambda *args, **kwargs: to_datetime(*(args or (now,)), **kwargs)
        )
        hours = [float(hour) for hour in range(48)]
        for provider_id, keys in (
            ("ElecPriceAkkudoktor", ["elecprice_marketprice_wh"]),
            ("PVForecastAkkudoktor", ["pvforecast_ac_power", "pvforecastakkudoktor_temp_air"]),
        ):
            provider = get_prediction().provider_by_id(provider_id)
            await provider.delete_by_datetime()
            for hour in range(60):
                values = dict.fromkeys(keys, float(hour))
                await provider.update_value(midnight.add(hours=hour), values)

        assert client.get("/strompreis").json() == hours
        assert client.get("/pvforecast").json() == {"temperature": hours, "pvpower": hours}
        simple = client.get("/gesamtlast_simple", params={"year_energy": 3_650_000}).json()
        body = {"year_energy": 3650.0, "measured_data": [], "hours": 48}
        assert client.post("/gesamtlast", json=body).json() == simple
        assert len(simple) == 48

    def test_gesamtlast_is_adjusted_by_the_measurements(self, client: TestClient) -> None:
        now = to_datetime(in_timezone=BERLIN).start_of("hour")
        measured = [
            {"time": now.subtract(hours=hour).to_iso8601_string(), "Last": 1.5}
            for hour in range(24 * 7, 0, -1)
        ]
        body = {"year_energy": 0.0, "measured_data": measured, "hours": 48}

        response = client.post("/gesamtlast", json=body)

        assert response.status_code == 200, response.text
        assert response.json() == pytest.approx([1500.0] * 48)
        stored = client.get("/v1/measurement/series", params={"key": KEY}).json()["data"]
        assert len(stored) == 24 * 7 + 1

    @pytest.mark.asyncio
    async def test_gesamtlast_equals_the_adjusted_load_provider(self, client: TestClient) -> None:
        now = to_datetime(in_timezone=BERLIN).start_of("hour")
        measured = [
            {"time": now.subtract(hours=hour).to_iso8601_string(), "Last": 0.2 + hour % 7 / 10}
            for hour in range(24 * 9, 0, -1)
        ]
        body = {"year_energy": 4000.0, "measured_data": measured, "hours": 48}
        response = client.post("/gesamtlast", json=body)
        provider = get_prediction().provider_by_id("LoadAkkudoktorAdjusted")
        settings = provider.config.load.loadakkudoktor
        former = settings.loadakkudoktor_year_energy_kwh
        settings.loadakkudoktor_year_energy_kwh = 4000.0
        try:
            get_ems().set_start_datetime(now)
            await provider.update_data(force_enable=True, force_update=True)
        finally:
            settings.loadakkudoktor_year_energy_kwh = former
        start = now.start_of("day")

        expected = await provider.key_to_array(
            key="loadforecast_power_w",
            start_datetime=start,
            end_datetime=start.add(days=1),
            interval=to_duration("1 hour"),
        )

        assert response.json()[: len(expected)] == pytest.approx(expected.tolist())

    @pytest.mark.parametrize("entry", [{"Last": 1.0}, {"time": "2026-07-01T08:00"}, {"time": "x", "Last": 1}])
    def test_invalid_gesamtlast_keeps_the_measurements(
        self, client: TestClient, entry: dict
    ) -> None:
        params: dict[str, Any] = {"datetime": "2026-07-01T08:00", "key": KEY, "value": 5}
        before = client.put("/v1/measurement/value", params=params).json()

        valid = {"time": "2026-07-01T07:00", "Last": 1.0}
        body = {"year_energy": 1000.0, "measured_data": [valid, entry], "hours": 48}
        response = client.post("/gesamtlast", json=body)
        assert response.status_code == 400
        assert response.json()["title"] == "Total load prediction failed"

        assert client.get("/v1/measurement/series", params={"key": KEY}).json() == before


class TestStrompreisFees:
    """The prices without fees are 0.1 per kWh in the whole response."""

    @pytest.fixture(autouse=True)
    def now(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[DateTime]:
        """10:30 of a day in summer, with prices of the API up to the end of this day."""
        time = to_datetime("2026-06-10T10:30:00", in_timezone=BERLIN)
        self.set_time(monkeypatch, time)
        for provider_id in ("ElecPriceAkkudoktor", "ElecFeeFixed", "ElecFeeImport"):
            asyncio.run(get_prediction().provider_by_id(provider_id).delete_by_datetime())
        yield time

    @staticmethod
    def set_time(monkeypatch: pytest.MonkeyPatch, now: DateTime) -> None:
        """Let the server answer at a time."""
        start = now.start_of("day").subtract(days=7)
        prices = AkkudoktorElecPrice(
            meta=AkkudoktorElecPriceMeta(start_timestamp="", end_timestamp="", start="", end=""),
            values=[
                AkkudoktorElecPriceValue(
                    start_timestamp=0,
                    end_timestamp=0,
                    start=start.add(hours=hour).to_iso8601_string(),
                    end="",
                    marketprice=100.0,
                    unit="Eur/MWh",
                    marketpriceEurocentPerKWh=10.0,
                )
                for hour in range(24 * 8)
            ],
        )
        monkeypatch.setattr(ElecPriceAkkudoktor, "_request_forecast", lambda self, **kwargs: prices)
        for module in (eos, ems):
            monkeypatch.setattr(
                module,
                "to_datetime",
                lambda *args, **kwargs: to_datetime(*(args or (now,)), **kwargs),
            )

    @staticmethod
    def configure(config: ConfigEOS, before_10: float, from_10: float, percent: float = 0) -> None:
        """Set fees per kWh before and from 10:00, and a percentage."""
        fees = {
            "consumption_amt_kwh": {
                "windows": [
                    {"start_time": "00:00", "duration": "10 hours", "value": before_10},
                    {"start_time": "10:00", "duration": "14 hours", "value": from_10},
                ]
            },
            "consumption_percent_amt": {
                "windows": [{"start_time": "00:00", "duration": "24 hours", "value": percent}]
            },
        }
        config.merge_settings_from_dict(
            {
                "prediction": {"hours": 24},
                "elecfee": {"provider": "ElecFeeFixed", "elecfeefixed": fees},
                "elecprice": {"provider": "ElecPriceFixed"},
            }
        )

    def test_configured_fees_are_included(self, client: TestClient, config_eos: ConfigEOS) -> None:
        """In all 48 hours, without a former prediction run and right after a change of the fees."""
        for before_10, from_10 in ((0.1, 0.2), (0.3, 0.4)):
            self.configure(config_eos, before_10, from_10, percent=20)
            before = config_eos.to_config_json()

            response = client.get("/strompreis")

            assert response.status_code == 200
            morning, later = (0.1 + before_10) * 1.2 / 1000, (0.1 + from_10) * 1.2 / 1000
            assert response.json() == pytest.approx(([morning] * 10 + [later] * 14) * 2)
            assert config_eos.to_config_json() == before

    @pytest.mark.parametrize(("day", "hours"), [("2026-03-29", 9), ("2026-10-25", 11)])
    def test_fees_follow_the_clock(
        self,
        client: TestClient,
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
        day: str,
        hours: int,
    ) -> None:
        """A fee starts at 10:00 of the clock, also if the clock was changed in the night."""
        self.set_time(monkeypatch, to_datetime(f"{day}T10:30:00", in_timezone=BERLIN))
        windows = [{"start_time": "10:00", "duration": "5 hours", "value": 0.2}]
        fees = {"consumption_amt_kwh": {"windows": windows}}
        config_eos.merge_settings_from_dict(
            {"elecfee": {"provider": "ElecFeeFixed", "elecfeefixed": fees}}
        )

        prices = client.get("/strompreis").json()

        assert len(prices) == 48
        assert prices[: hours + 1] == pytest.approx([0.0001] * hours + [0.0003])

    def test_fees_that_change_within_an_hour(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        windows = [{"start_time": "00:15", "duration": "15 minutes", "value": 0.4}]
        fees = {"consumption_amt_kwh": {"windows": windows}}
        config_eos.merge_settings_from_dict(
            {"elecfee": {"provider": "ElecFeeFixed", "elecfeefixed": fees}}
        )

        prices = client.get("/strompreis").json()

        assert prices == pytest.approx(([0.0002] + [0.0001] * 23) * 2)

    def test_a_window_without_a_value_keeps_the_former_fee(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        windows = [
            {"start_time": "00:00", "duration": "1 hour", "value": None},
            {"start_time": "01:00", "duration": "23 hours", "value": 0.2},
        ]
        fees = {"consumption_amt_kwh": {"windows": windows}}
        config_eos.merge_settings_from_dict(
            {"elecfee": {"provider": "ElecFeeFixed", "elecfeefixed": fees}}
        )

        response = client.get("/strompreis")

        assert response.status_code == 200
        assert response.json() == pytest.approx([0.0001] + [0.0003] * 47)

    def test_fixed_fees_do_not_need_the_update(
        self, client: TestClient, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The configured fees apply, also if the update of their provider fails."""

        async def fail(self: Any, force_update: Optional[bool] = False) -> None:
            raise RuntimeError("failed")

        monkeypatch.setattr(ElecFeeFixed, "_update_data", fail)
        self.configure(config_eos, 0.1, 0.2)

        response = client.get("/strompreis")

        assert response.status_code == 200
        assert response.json() == pytest.approx(([0.0002] * 10 + [0.0003] * 14) * 2)

    def test_without_prices_the_route_names_the_problem(
        self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without prices the route names the problem, also with the configured fees."""

        async def fail(self: object, force_update: Optional[bool] = False) -> NoReturn:
            raise RuntimeError("failed")

        monkeypatch.setattr(ElecPriceAkkudoktor, "_update_data", fail)
        self.configure(config_eos, 0.1, 0.2)

        response = TestClient(app, raise_server_exceptions=False).get("/strompreis")

        assert response.status_code == 503
        assert response.json()["title"] == "Electricity price prediction failed"
        assert response.json()["detail"] == (
            "EOS has no electricity price for today and tomorrow. "
            "Check the electricity price configuration and the EOS log."
        )

    def test_imported_fees(self, client: TestClient, config_eos: ConfigEOS) -> None:
        """The imported fees are added, and if the import fails the last ones stay."""
        start = to_datetime("2026-06-10T00:00:00", in_timezone=BERLIN).to_iso8601_string()
        data = {
            "start_datetime": start,
            "interval": "1 hour",
            "elecfee_consumption_amt_wh": ([0.0001] * 10 + [0.0002] * 14) * 2,
        }
        expected = pytest.approx(([0.0002] * 10 + [0.0003] * 14) + ([0.0002] * 10))
        for import_json in (json.dumps(data), '{"start_datetime": "x"}'):
            config_eos.merge_settings_from_dict(
                {
                    "elecfee": {
                        "provider": "ElecFeeImport",
                        "elecfeeimport": {"import_json": import_json},
                    }
                }
            )

            response = client.get("/strompreis")

            assert response.status_code == 200
            assert response.json()[:34] == expected


class TestAdmin:
    def test_loading_the_cache_does_not_save_it(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []

        def record(name: str) -> dict:
            calls.append(name)
            return {}

        monkeypatch.setattr(CacheFileStore, "load_store", lambda self: record("load"))
        monkeypatch.setattr(CacheFileStore, "save_store", lambda self: record("save"))

        assert client.post("/v1/admin/cache/load").status_code == 200

        assert calls == ["load"]

    @staticmethod
    def fail(*args: object, **kwargs: object) -> NoReturn:
        """Fail as a function of EOS fails when the disk is full."""
        raise OSError("No space left on device")

    @staticmethod
    async def fail_async(*args: object, **kwargs: object) -> NoReturn:
        """Fail as an asynchronous function of EOS fails when the disk is full."""
        raise OSError("No space left on device")

    @pytest.mark.parametrize(
        "method, path, callee, asynchronous",
        [
            ("post", "/v1/admin/cache/clear", "akkudoktoreos.server.eos.cache_clear", False),
            (
                "post",
                "/v1/admin/cache/clear-expired",
                "akkudoktoreos.server.eos.cache_clear",
                False,
            ),
            ("post", "/v1/admin/cache/save", "akkudoktoreos.server.eos.cache_save", False),
            ("post", "/v1/admin/cache/load", "akkudoktoreos.server.eos.cache_load", False),
            (
                "get",
                "/v1/admin/cache",
                "akkudoktoreos.core.cache.CacheFileStore.current_store",
                False,
            ),
            (
                "get",
                "/v1/admin/database/stats",
                "akkudoktoreos.measurement.measurement.Measurement.db_get_stats",
                True,
            ),
            (
                "post",
                "/v1/admin/database/vacuum",
                "akkudoktoreos.measurement.measurement.Measurement.db_vacuum",
                True,
            ),
        ],
    )
    def test_a_failure_of_eos_is_a_server_error_with_a_traceback(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        method: str,
        path: str,
        callee: str,
        asynchronous: bool,
    ) -> None:
        """The routes take no input from the client, so only EOS can fail."""
        monkeypatch.setattr(callee, self.fail_async if asynchronous else self.fail)
        caplog.clear()

        response = getattr(client, method)(path)

        assert response.status_code == 500
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["status"] == 500
        assert response.json()["detail"] == "No space left on device"
        assert "Traceback" in caplog.text

    def test_measurements_that_are_not_saved_are_reported(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def save(self: Measurement) -> bool:
            return False

        monkeypatch.setattr(Measurement, "save", save)
        caplog.clear()

        response = client.post("/v1/admin/database/save")

        assert response.status_code == 500
        assert "could not be saved" in response.json()["detail"]
        assert "Traceback" in caplog.text


class TestLoggingGetLog:
    """Tests for GET /v1/logging/log."""

    def test_missing_log_file_returns_404_problem(self, monkeypatch, tmp_path: Path):
        missing_path = tmp_path / "eos.log"
        fake_config = SimpleNamespace(
            general=SimpleNamespace(timezone="UTC"),
            server=ServerCommonSettings(),
            logging=SimpleNamespace(file_path=missing_path),
        )
        monkeypatch.setattr("akkudoktoreos.server.eos.get_config", lambda: fake_config)

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/v1/logging/log?limit=5")

        assert response.status_code == 404
        assert response.headers["content-type"] == "application/problem+json"
        body = response.json()
        assert body["status"] == 404
        assert body["title"] == "Log file not found"
        assert body["detail"] == "Log file not found"
        assert body["instance"] == "/v1/logging/log"

    def test_unconfigured_log_path_returns_400_problem(self, monkeypatch):
        fake_config = SimpleNamespace(
            logging=SimpleNamespace(file_path=None), server=ServerCommonSettings()
        )
        monkeypatch.setattr("akkudoktoreos.server.eos.get_config", lambda: fake_config)

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/v1/logging/log?limit=5")

        assert response.status_code == 400
        assert response.headers["content-type"] == "application/problem+json"
        body = response.json()
        assert body["status"] == 400
        assert body["title"] == "Error on log retrieval"
        assert "not configured" in body["detail"]

    def test_existing_log_file_returns_filtered_entries(self, monkeypatch, tmp_path: Path):
        log_path = tmp_path / "eos.log"
        entries = [
            {"level": {"name": "INFO"}, "message": "first info", "time": "2026-12-14T10:00:00Z"},
            {"level": {"name": "ERROR"}, "message": "boom error", "time": "2026-12-14T10:01:00Z"},
            {"level": {"name": "INFO"}, "message": "second info", "time": "2026-12-14T10:02:00Z"},
        ]
        log_path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
        fake_config = SimpleNamespace(
            general=SimpleNamespace(timezone="UTC"),
            server=ServerCommonSettings(),
            logging=SimpleNamespace(file_path=log_path),
        )
        monkeypatch.setattr("akkudoktoreos.server.eos.get_config", lambda: fake_config)

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/v1/logging/log?level=INFO&limit=1")

        assert response.status_code == 200
        body = response.json()
        assert len(body) == 1
        assert body[0]["message"] == "first info"


class _FakeDataframePrediction:
    """Prediction singleton stub for the dataframe endpoint error paths."""

    def __init__(self, record_keys=("pvforecast_ac_power",)):
        self.record_keys = set(record_keys)
        self.ems_start_datetime = None
        self.end_datetime = None
        self.dataframe_kwargs = None

    async def keys_to_dataframe(self, **kwargs):
        self.dataframe_kwargs = kwargs
        raise AssertionError("keys_to_dataframe must not be called on a rejected request")


class TestPredictionDataframeEndpoint:
    def _monkeypatch_prediction(self, monkeypatch, prediction):
        monkeypatch.setattr(
            "akkudoktoreos.server.eos.get_prediction",
            lambda: prediction,
        )
        return prediction

    @pytest.mark.asyncio
    async def test_invalid_start_datetime_is_a_client_error(self, monkeypatch):
        prediction = self._monkeypatch_prediction(monkeypatch, _FakeDataframePrediction())

        with pytest.raises(EOSProblem) as exc_info:
            await fastapi_prediction_dataframe_get(
                keys=["pvforecast_ac_power"], start_datetime="not-a-date"
            )

        assert exc_info.value.status == 400
        assert exc_info.value.detail == "Invalid start datetime 'not-a-date'"
        assert prediction.dataframe_kwargs is None

    @pytest.mark.asyncio
    async def test_invalid_end_datetime_is_a_client_error(self, monkeypatch):
        prediction = self._monkeypatch_prediction(monkeypatch, _FakeDataframePrediction())

        with pytest.raises(EOSProblem) as exc_info:
            await fastapi_prediction_dataframe_get(
                keys=["pvforecast_ac_power"], end_datetime="not-a-date"
            )

        assert exc_info.value.status == 400
        assert exc_info.value.detail == "Invalid end datetime 'not-a-date'"
        assert prediction.dataframe_kwargs is None

    @pytest.mark.asyncio
    async def test_invalid_interval_names_the_interval_not_a_key(self, monkeypatch):
        prediction = self._monkeypatch_prediction(
            monkeypatch,
            _FakeDataframePrediction(("pvforecast_ac_power", "pvforecast_ac_power2")),
        )

        with pytest.raises(EOSProblem) as exc_info:
            await fastapi_prediction_dataframe_get(
                keys=["pvforecast_ac_power", "pvforecast_ac_power2"], interval="whenever"
            )

        assert exc_info.value.status == 400
        assert exc_info.value.detail == "Invalid interval 'whenever'"
        assert prediction.dataframe_kwargs is None

    @pytest.mark.asyncio
    async def test_unavailable_key_is_a_problem_detail_404(self, monkeypatch):
        self._monkeypatch_prediction(monkeypatch, _FakeDataframePrediction())

        with pytest.raises(EOSProblem) as exc_info:
            await fastapi_prediction_dataframe_get(keys=["no_such_key"])

        assert exc_info.value.status == 404
        assert exc_info.value.detail == "Key 'no_such_key' is not available."

    @pytest.mark.parametrize("value", ["rain", "10"])
    def test_text_can_be_imported_again(
        self, client: TestClient, config_eos: ConfigEOS, value: str
    ) -> None:
        config_eos.merge_settings_from_dict({"weather": {"provider": "WeatherImport"}})
        url = "/v1/prediction/import/WeatherImport"
        body = {"data": {"2026-07-01T08:00:00Z": {"weather_precip_type": value}}}
        assert client.put(url, json=body).status_code == 200

        params = {
            "keys": "weather_precip_type",
            "start_datetime": "2026-07-01T08:00:00Z",
            "end_datetime": "2026-07-01T09:00:00Z",
        }
        response = client.get("/v1/prediction/dataframe", params=params)

        assert response.status_code == 200, response.text
        assert list(response.json()["data"].values()) == [{"weather_precip_type": value}]
        assert client.put(url, json=response.json()).status_code == 200


class TestConfigGetKey:
    """GET /v1/config/{path} answers 404 or 400 for a wrong path, and 200 for a value.

    The detail of an error names the path first. An empty path gives the message alone.
    """

    @pytest.mark.parametrize(
        "path, status, detail",
        [
            pytest.param(
                "no_such_key",
                404,
                "no_such_key: \"Key 'no_such_key' not found in model.\"",
                id="unknown-key",
            ),
            pytest.param(
                "general/no_such_key",
                404,
                "general/no_such_key: \"Key 'no_such_key' not found in model.\"",
                id="unknown-key-of-a-group",
            ),
            pytest.param(
                "pvforecast/no_such_provider/token",
                404,
                "pvforecast/no_such_provider/token: \"Key 'no_such_provider' not found in model.\"",
                id="unknown-provider-of-a-secret",
            ),
            pytest.param("", 404, "\"Key '' not found in model.\"", id="empty-path"),
            pytest.param(
                "measurement/load_emr_keys/abc",
                400,
                "measurement/load_emr_keys/abc: Invalid list index at "
                "'measurement/load_emr_keys/abc': abc; "
                "invalid literal for int() with base 10: 'abc'",
                id="list-index-that-is-no-number",
            ),
            pytest.param(
                "measurement/load_emr_keys/99",
                400,
                "measurement/load_emr_keys/99: Invalid list index at "
                "'measurement/load_emr_keys/99': 99; list index out of range",
                id="list-index-out-of-range",
            ),
        ],
    )
    def test_wrong_path_is_a_problem_detail(
        self, client: TestClient, path: str, status: int, detail: str
    ) -> None:
        response = client.get(f"/v1/config/{path}")

        assert response.status_code == status
        problem = response.json()
        assert problem["title"] == "Error on config value retrieval"
        assert problem["status"] == status
        assert problem["detail"] == detail
        assert problem["instance"] == f"/v1/config/{path}"

    def test_key_answers_its_value(self, client: TestClient) -> None:
        response = client.get("/v1/config/general/latitude")

        assert response.status_code == 200
        assert response.json() == 52.52


class TestRemovedReading:
    """A reading removed with null is no sample, see docs/akkudoktoreos/measurement.md."""

    @pytest.mark.asyncio
    async def test_energy_uses_the_remaining_readings(self, client: TestClient) -> None:
        def put(data: dict[str, Any]) -> None:
            body = {"data": data, "dtype": "float64", "tz": "UTC"}
            response = client.put("/v1/measurement/series", params={"key": KEY}, json=body)
            assert response.status_code == 200, response.text

        start, end = "2026-07-01T06:00:00Z", "2026-07-01T07:00:00Z"
        put({start: 1.0, "2026-07-01T06:30:00Z": 99.0, end: 3.0})
        put({"2026-07-01T06:30:00Z": None})

        params: dict[str, str | int] = {
            "key": KEY,
            "start": start,
            "end": end,
            "interval_seconds": 3600,
        }
        response = client.get("/v1/measurement/energy", params=params)
        assert [(i["energy_wh"], i["flags"]) for i in response.json()] == [(2000.0, [])]

        window = (to_datetime(start), to_datetime(end), 3600)
        [meters] = await get_measurement().cumulative_meter_intervals([KEY], [window])
        assert not isinstance(meters, ValueError)
        assert [interval.energy_wh for interval in meters[KEY]] == [2000.0]


class TestInfiniteMeasurement:
    @pytest.mark.parametrize("path", ["value", "series", "dataframe", "data"])
    def test_is_not_stored(self, client: TestClient, path: str) -> None:
        """JSON knows no infinity, but 1e999 is read as one. Other values are stored."""
        first, second = "2026-07-01T06:00:00Z", "2026-07-01T07:00:00Z"
        bodies = {
            "value": "",
            "series": f'{{"data": {{"{first}": 1e999, "{second}": 2.0}}}}',
            "dataframe": f'{{"data": {{"{first}": {{"{KEY}": 1e999}}, "{second}": {{"{KEY}": 2.0}}}}}}',
            "data": f'{{"start_datetime": "{first}", "{KEY}": [1e999, 2.0]}}',
        }
        params = {"key": KEY, "datetime": first, "value": "inf"}
        headers = {"Content-Type": "application/json"}
        used = {"value": params, "series": {"key": KEY}}.get(path, {})
        response = client.put(f"/v1/measurement/{path}", params=used, content=bodies[path], headers=headers)
        assert response.status_code == (400 if path == "value" else 200), response.text

        span = {"key": KEY, "start": first, "end": "2026-07-01T08:00:00Z"}
        samples = client.get("/v1/measurement/samples", params=span)
        assert samples.status_code == 200, samples.text
        expected = [] if path == "value" else [2.0]
        assert [sample["value"] for sample in samples.json()] == expected


class TestClientErrorsWithoutTraceback:
    """A client error leaves no traceback in the log. A failure of EOS keeps its traceback."""

    CLIENT_ERRORS = [
        ("put", "/v1/measurement/value?datetime=2026-07-01T08:00:00&key=date_time&value=1.5", 400),
        ("put", f"/v1/measurement/value?datetime=2026-07-01T08:00:00&key={KEY}&value=abc", 400),
        ("get", f"/v1/measurement/series?key={KEY}&start_datetime=not-a-date", 400),
        ("get", "/v1/config/no_such_key", 404),
        ("get", "/v1/config/measurement/load_emr_keys/abc", 400),
        ("get", "/v1/config/general/latitude/extra", 404),
        ("put", "/v1/prediction/import/NoProvider", 404),
        ("post", "/v1/prediction/update/NoProvider", 404),
        ("put", "/v1/measurement/value?datetime=2026-07-01T08:00:00&key=date_time", 422),
        ("get", "/v1/resource/status?resource_id=no_meter", 404),
    ]
    STATUS = {
        "type": "OMBCStatus",
        "active_operation_mode_id": "mode1",
        "operation_mode_factor": 1.0,
    }

    @pytest.mark.parametrize("method, path, status", CLIENT_ERRORS)
    def test_client_error_logs_no_traceback(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        method: str,
        path: str,
        status: int,
    ) -> None:
        caplog.clear()

        response = getattr(client, method)(path)

        assert response.status_code == status
        assert "Traceback" not in caplog.text

    def test_measurement_of_the_index_key_keeps_its_problem_detail(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        params: dict[str, str | float] = {
            "datetime": "2026-07-01T08:00:00Z",
            "key": "date_time",
            "value": 1.5,
        }
        caplog.clear()

        response = client.put("/v1/measurement/value", params=params)

        assert response.status_code == 400
        assert response.json() == {
            "type": "about:blank",
            "title": "Measurement value merge failed",
            "status": 400,
            "detail": "\"Key 'date_time' is the index of the records, not a writable value\"",
            "instance": "/v1/measurement/value",
        }
        assert "Traceback" not in caplog.text

    def test_unavailable_resource_status_names_its_problem(self, client: TestClient) -> None:
        response = client.get("/v1/resource/status", params={"resource_id": "no_meter"})

        assert response.status_code == 404
        assert response.json() == {
            "type": "about:blank",
            "title": "Resource status not found",
            "status": 404,
            "detail": "Key 'resource_id='no_meter' actuator_id=None' is not available.",
            "instance": "/v1/resource/status",
        }

    def test_unexpected_error_of_a_resource_status_update_logs_a_traceback(
        self, client: TestClient, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The registry raises nothing for a request, so every exception means that EOS failed."""

        def broken(*args: object, **kwargs: object) -> NoReturn:
            raise RuntimeError("The update is broken.")

        monkeypatch.setattr("akkudoktoreos.devices.devices.ResourceRegistry.update_status", broken)
        caplog.clear()

        response = TestClient(app, raise_server_exceptions=False).put(
            "/v1/resource/status", params={"resource_id": "meter"}, json=self.STATUS
        )

        assert response.status_code == 500
        assert "Traceback" in caplog.text

    @pytest.mark.parametrize(
        "target, path, body",
        [
            (
                "akkudoktoreos.config.config.ConfigEOS.set_nested_value",
                "/v1/config/general/latitude",
                52.0,
            ),
            (
                "akkudoktoreos.config.config.ConfigEOS.merge_settings_from_dict",
                "/v1/config",
                {"general": {"latitude": 52.0}},
            ),
        ],
    )
    def test_unexpected_error_of_a_config_update_logs_a_traceback(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        target: str,
        path: str,
        body: object,
    ) -> None:
        """A rejected setting is a client error. Any other exception means that EOS failed."""

        def broken(*args: object, **kwargs: object) -> NoReturn:
            raise RuntimeError("The update is broken.")

        monkeypatch.setattr(target, broken)
        caplog.clear()

        response = TestClient(app, raise_server_exceptions=False).put(path, json=body)

        assert response.status_code == 500
        assert "Traceback" in caplog.text

    @pytest.mark.parametrize(
        "path, value, detail",
        [
            pytest.param(
                "no_such_key",
                1,
                "no_such_key: Field 'no_such_key' does not exist in model 'ConfigEOS'.",
                id="TypeError",
            ),
            pytest.param(
                "general/latitude/extra",
                1,
                "general/latitude/extra: \"Key 'extra' not found in model.\"",
                id="KeyError",
            ),
            pytest.param(
                "measurement/load_emr_keys/abc",
                1,
                "measurement/load_emr_keys/abc: Invalid list index 'abc' at "
                "'measurement/load_emr_keys/abc': invalid literal for int() with base 10: 'abc'",
                id="IndexError",
            ),
            pytest.param(
                "general/latitude",
                "abc",
                "general/latitude: latitude: Input should be a valid number, "
                "unable to parse string as a number",
                id="ValueError",
            ),
            pytest.param(
                "pvforecast/no_such_provider/token",
                "***",
                "pvforecast/no_such_provider/token: \"Key 'no_such_provider' not found in model.\"",
                id="KeyError of a masked secret",
            ),
            pytest.param("", 1, "Field '' does not exist in model 'ConfigEOS'.", id="empty-path"),
        ],
    )
    def test_rejected_setting_is_a_client_error(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        path: str,
        value: object,
        detail: str,
    ) -> None:
        caplog.clear()

        response = client.put(f"/v1/config/{path}", json=value)

        assert response.status_code == 400
        problem = response.json()
        assert problem["title"] == "Error on update of configuration"
        assert problem["detail"] == detail
        assert "Traceback" not in caplog.text

    @pytest.mark.parametrize(
        "method, path",
        [("put", "/v1/prediction/import/NoProvider"), ("post", "/v1/prediction/update/NoProvider")],
    )
    def test_unexpected_error_of_the_provider_lookup_logs_a_traceback(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        method: str,
        path: str,
    ) -> None:
        """An unknown provider raises ValueError. Any other exception means that EOS failed."""

        def broken_lookup(self: object, provider_id: str) -> NoReturn:
            raise RuntimeError("The lookup is broken.")

        monkeypatch.setattr(type(get_prediction()), "provider_by_id", broken_lookup)
        caplog.clear()

        response = getattr(TestClient(app, raise_server_exceptions=False), method)(path)

        assert response.status_code == 500
        assert "Traceback" in caplog.text

    @pytest.mark.parametrize(
        "failure, status",
        [
            (ValueError("Time index mismatch for key 'pvforecast_ac_power'."), 400),
            (KeyError("No valid data found for the requested keys."), 400),
            (TypeError("Expected DatetimeIndex for key 'pvforecast_ac_power'"), 500),
            (RuntimeError("The query is broken."), 500),
        ],
    )
    def test_unexpected_error_of_the_dataframe_query_logs_a_traceback(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        failure: Exception,
        status: int,
    ) -> None:
        """The query answers a bad request with KeyError or ValueError, for example a zero interval.

        Any other exception means that EOS failed. A time index mismatch is a ValueError too. The
        route answers it with 400, like its sibling routes.
        """
        prediction = _FakeDataframePrediction()

        async def failing_query(**kwargs: object) -> NoReturn:
            raise failure

        monkeypatch.setattr(prediction, "keys_to_dataframe", failing_query)
        monkeypatch.setattr("akkudoktoreos.server.eos.get_prediction", lambda: prediction)
        caplog.clear()

        response = TestClient(app, raise_server_exceptions=False).get(
            "/v1/prediction/dataframe", params={"keys": "pvforecast_ac_power"}
        )

        assert response.status_code == status
        if status == 500:
            assert "Traceback" in caplog.text
        else:
            assert "Traceback" not in caplog.text

    def test_unexpected_error_of_the_body_serialization_logs_a_traceback(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """FastAPI validated the body, so a client cannot cause this failure."""

        def broken(self: PydanticDateTimeDataFrame, *args: object, **kwargs: object) -> NoReturn:
            raise RuntimeError("The serialization is broken.")

        monkeypatch.setattr(PydanticDateTimeDataFrame, "model_dump_json", broken)
        caplog.clear()
        body = {"data": {"2026-07-01T08:00:00": {"pvforecast_ac_power": 1.0}}}

        response = TestClient(app, raise_server_exceptions=False).put(
            "/v1/prediction/import/WeatherImport", params={"force_enable": True}, json=body
        )

        assert response.status_code == 500
        assert "Traceback" in caplog.text

    @pytest.mark.parametrize(
        "target",
        [
            "akkudoktoreos.config.config.ConfigEOS.get_nested_value",
            "akkudoktoreos.server.eos._config_value_response",
        ],
    )
    def test_unexpected_error_of_a_config_value_read_logs_a_traceback(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        target: str,
    ) -> None:
        """A wrong path is a client error. Any other exception means that EOS failed.

        A wrong path raises KeyError or IndexError. A key whose value EOS cannot read raises
        AttributeError, and the route answers 400 for it too.
        """

        def broken(*args: object, **kwargs: object) -> NoReturn:
            raise RuntimeError("The read is broken.")

        monkeypatch.setattr(target, broken)
        caplog.clear()

        response = TestClient(app, raise_server_exceptions=False).get("/v1/config/general/latitude")

        assert response.status_code == 500
        assert "Traceback" in caplog.text


class TestMeasurementKeysOfThermalPlanning:
    """The sensors of heat sources and thermal zones are measurement keys of the server."""

    HEAT_SOURCE_KEYS = [
        "hp_electric_power_w",
        "hp_thermal_power_w",
        "hp_outlet_temp_c",
        "hp_source_temp_c",
    ]
    ZONE_KEYS = [
        "living_room_temp_c",
        "living_presence",
        "living_outdoor_temp_c",
        "living_target_temp_c",
        "living_air_temp_c",
    ]

    @pytest.fixture
    def thermal_client(self, config_eos: ConfigEOS) -> TestClient:
        """Client of an EOS with a heat pump and a zone, whose sensors have their own keys."""
        config_eos.merge_settings_from_dict(
            {
                "devices": {
                    "heat_sources": {
                        "hp": {
                            "kind": "heat_pump",
                            "enabled": True,
                            "max_electric_power_w": 3000,
                            "zone_ids": ["living"],
                            "electric_power_measurement_key": "hp_electric_power_w",
                            "thermal_power_measurement_key": "hp_thermal_power_w",
                            "heat_pump": {
                                "preset": "wolf_cha07",
                                "delivery_temperature_measurement_key": "hp_outlet_temp_c",
                                "source_temperature_measurement_key": "hp_source_temp_c",
                            },
                        }
                    }
                },
                "thermal": {
                    "zones": {
                        "living": {
                            "enabled": True,
                            "room_temperature_measurement_key": "living_room_temp_c",
                            "presence_measurement_key": "living_presence",
                            "outdoor_temperature_measurement_key": "living_outdoor_temp_c",
                            "target_measurement_key": "living_target_temp_c",
                            "distribution": {
                                "kind": "air",
                                "air_capacity_j_per_k": 100000.0,
                                "air_temperature_bounds": {
                                    "min_temperature_c": 5.0,
                                    "max_temperature_c": 60.0,
                                },
                                "fan_levels": [{"level_id": "low", "conductance_w_per_k": 100.0}],
                                "default_fan_level_id": "low",
                            },
                            "distribution_measurements": {
                                "air_temperature_measurement_key": "living_air_temp_c"
                            },
                            "model_reference": "model-v1",
                            "comfort": {
                                "min_temperature_c": 19.0,
                                "target_temperature_c": 20.5,
                                "max_temperature_c": 22.0,
                            },
                        }
                    }
                },
            }
        )
        return TestClient(app)

    def test_keys_are_listed(self, thermal_client: TestClient) -> None:
        response = thermal_client.get("/v1/measurement/keys")
        assert response.status_code == 200, response.text
        keys = response.json()
        for key in self.HEAT_SOURCE_KEYS + self.ZONE_KEYS:
            assert key in keys

    @pytest.mark.parametrize("key", HEAT_SOURCE_KEYS + ZONE_KEYS)
    def test_value_of_a_sensor_is_accepted(self, thermal_client: TestClient, key: str) -> None:
        params: dict[str, Any] = {"datetime": "2026-12-13T22:20:56Z", "key": key, "value": 34.6}
        response = thermal_client.put("/v1/measurement/value", params=params)
        assert response.status_code == 200, response.text
        assert 34.6 in response.json()["data"].values()

    def test_unknown_key_is_still_refused(self, thermal_client: TestClient) -> None:
        params: dict[str, Any] = {"datetime": "2026-12-13T22:20:56Z", "key": "other", "value": 1}
        assert thermal_client.put("/v1/measurement/value", params=params).status_code == 404

    def test_zones_sharing_a_sensor_list_its_key_once(self, config_eos: ConfigEOS) -> None:
        zone = {
            "room_temperature_measurement_key": "room",
            "outdoor_temperature_measurement_key": "outdoor",
        }
        other = {**zone, "room_temperature_measurement_key": "b"}
        config_eos.merge_settings_from_dict({"thermal": {"zones": {"a": zone, "b": other}}})
        assert config_eos.thermal.measurement_keys == ["room", "outdoor", "b"]

    def test_key_with_own_channel_is_listed_once(
        self, config_eos: ConfigEOS, thermal_client: TestClient
    ) -> None:
        """A zone sensor that also has a `measurement.channels` entry is one key (#1745)."""
        config_eos.merge_settings_from_dict(
            {
                "measurement": {
                    "channels": {
                        "living_room_temp_c": {"quantity": "temperature", "unit": "degC"}
                    }
                }
            }
        )

        keys = thermal_client.get("/v1/measurement/keys").json()

        assert keys.count("living_room_temp_c") == 1


@pytest.mark.parametrize(
    "url", ["/v1/prediction/import/LoadImport?force_enable=true", "/v1/measurement/data"]
)
def test_an_import_without_a_known_key_answers_400(client: TestClient, url: str) -> None:
    body = {"start_datetime": "2026-07-01 00:00:00", "loadforecast_power": [1.0, 2.0]}
    response = client.put(url, json=body)
    assert response.status_code == 400
    assert "loadforecast_power" in response.json()["detail"]
    assert "Allowed keys" in response.json()["detail"]


@pytest.mark.parametrize(
    "url, key, interval",
    [
        ("/v1/prediction/import/LoadImport?force_enable=true", "loadforecast_power_w", "0 minutes"),
        ("/v1/measurement/data", KEY, "50 minutes"),
        ("/v1/measurement/data", KEY, "-900"),
        ("/v1/measurement/data", KEY, "22.5 seconds"),
    ],
)
def test_an_import_with_an_unsuitable_interval_answers_400(
    client: TestClient, url: str, key: str, interval: str
) -> None:
    response = client.put(url, json={"interval": interval, key: [1.0]})
    assert response.status_code == 400
    assert "does not fit into hour" in response.json()["detail"]


@pytest.mark.parametrize(
    "body, detail",
    [
        ({"data": {"2026-07-01T08:00:00": {"unknown_key": 1.0}}}, "unknown_key"),
        ({"interval": "7 minutes", "loadforecast_power_w": [1.0]}, "does not fit into hour"),
        ({"interval": "often", "loadforecast_power_w": [1.0]}, "often"),
        ({"loadforecast_power_w": ["much"]}, "loadforecast_power_w"),
    ],
)
def test_invalid_prediction_import_answers_400(
    client: TestClient, body: dict[str, Any], detail: str
) -> None:
    response = client.put("/v1/prediction/import/LoadImport?force_enable=true", json=body)
    assert (response.status_code, response.json()["title"]) == (400, "Prediction import failed")
    assert detail in response.json()["detail"]
