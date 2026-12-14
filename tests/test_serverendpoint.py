"""Test server endpoints directly calling the endpoint function (unit tests)."""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from akkudoktoreos.server.eos import (
    app,
    fastapi_prediction_dataframe_get,
    fastapi_strompreis,
)
from akkudoktoreos.server.rest.error import EOSProblem
from akkudoktoreos.utils.datetimeutil import to_duration


class _FakeConfig:
    def __init__(self):
        self.settings = None

    def merge_settings(self, settings):
        self.settings = settings


class _FakeEms:
    def __init__(self):
        self.run_kwargs = None

    async def run(self, **kwargs):
        self.run_kwargs = kwargs


class TestServerEndpointDirect:
    @pytest.mark.asyncio
    async def test_fastapi_strompreis(self, monkeypatch):
        class _FakePrediction:
            def __init__(self):
                self.key_to_array_kwargs = None

            async def key_to_array(self, **kwargs):
                self.key_to_array_kwargs = kwargs

                # two hours of hourly values
                return np.array([4.0, 16.0])

        config = _FakeConfig()
        ems = _FakeEms()
        prediction = _FakePrediction()

        monkeypatch.setattr(
            "akkudoktoreos.server.eos.get_config",
            lambda: config,
        )
        monkeypatch.setattr(
            "akkudoktoreos.server.eos.get_ems",
            lambda: ems,
        )
        monkeypatch.setattr(
            "akkudoktoreos.server.eos.get_prediction",
            lambda: prediction,
        )

        result = await fastapi_strompreis()

        assert ems.run_kwargs is not None
        assert prediction.key_to_array_kwargs is not None
        assert result == [4.0, 16.0]

        assert ems.run_kwargs == {
            "mode": ems.run_kwargs["mode"],  # see below
            "force_update": True,
        }

        kwargs = prediction.key_to_array_kwargs

        assert kwargs["key"] == "elecprice_marketprice_wh"
        assert kwargs["interval"] == to_duration("1 hour")
        assert kwargs["fill_method"] == "ffill"
        assert kwargs["resample_method"] == "interval_mean"


class TestLoggingGetLog:
    """Tests for GET /v1/logging/log."""

    def test_missing_log_file_returns_404_problem(self, monkeypatch, tmp_path: Path):
        missing_path = tmp_path / "eos.log"
        fake_config = SimpleNamespace(
            general=SimpleNamespace(timezone="UTC"),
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
        fake_config = SimpleNamespace(logging=SimpleNamespace(file_path=None))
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
