"""Test server endpoints directly calling the endpoint function (unit tests)."""

import numpy as np
import pytest

from akkudoktoreos.server.eos import (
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


class _FakeDataframePrediction:
    record_keys = ["pvforecast_ac_power", "load_mean"]
    ems_start_datetime = None
    end_datetime = None

    async def keys_to_dataframe(self, **kwargs):
        raise ValueError("resampling failed")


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

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("query", "detail"),
        [
            ({"start_datetime": "not-a-date"}, "Invalid start datetime 'not-a-date'"),
            ({"end_datetime": "not-a-date"}, "Invalid end datetime 'not-a-date'"),
        ],
    )
    async def test_fastapi_prediction_dataframe_get_invalid_datetime(
        self, monkeypatch, query, detail
    ):
        monkeypatch.setattr(
            "akkudoktoreos.server.eos.get_prediction",
            lambda: _FakeDataframePrediction(),
        )

        with pytest.raises(EOSProblem) as exc_info:
            await fastapi_prediction_dataframe_get(keys=["pvforecast_ac_power"], **query)

        assert exc_info.value.status == 400
        assert exc_info.value.detail == detail

    @pytest.mark.asyncio
    async def test_fastapi_prediction_dataframe_get_unknown_key(self, monkeypatch):
        monkeypatch.setattr(
            "akkudoktoreos.server.eos.get_prediction",
            lambda: _FakeDataframePrediction(),
        )

        with pytest.raises(EOSProblem) as exc_info:
            await fastapi_prediction_dataframe_get(keys=["unknown_key"])

        assert exc_info.value.status == 404
        assert exc_info.value.detail == "Key 'unknown_key' is not available."

    @pytest.mark.asyncio
    async def test_fastapi_prediction_dataframe_get_error_does_not_name_key(self, monkeypatch):
        monkeypatch.setattr(
            "akkudoktoreos.server.eos.get_prediction",
            lambda: _FakeDataframePrediction(),
        )

        with pytest.raises(EOSProblem) as exc_info:
            await fastapi_prediction_dataframe_get(keys=["pvforecast_ac_power", "load_mean"])

        assert exc_info.value.status == 400
        assert "load_mean" not in exc_info.value.detail
        assert "resampling failed" in exc_info.value.detail
