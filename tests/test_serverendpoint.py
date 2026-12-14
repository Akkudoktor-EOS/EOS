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
