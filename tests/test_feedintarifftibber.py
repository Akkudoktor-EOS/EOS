"""Tests for the native quarter-hour Tibber feed-in tariff provider."""

import json
import threading
from typing import Any
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
import pytest
import pytest_asyncio
import requests

from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.prediction.elecpricetibber import (
    ElecPriceTibber,
    TibberGraphQLResponse,
)
from akkudoktoreos.prediction.feedintarifftibber import FeedInTariffTibber
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration


def _point(starts_at: str, energy: float, total: float = 0.40) -> dict[str, object]:
    return {"startsAt": starts_at, "energy": energy, "total": total}


def _payload(points: list[dict[str, object]]) -> dict[str, object]:
    return {
        "data": {
            "viewer": {
                "homes": [
                    {
                        "id": "home-1",
                        "currentSubscription": {
                            "priceInfo": {"today": points[:4], "tomorrow": points[4:]},
                            "priceInfoRange": {"nodes": points},
                        },
                    }
                ]
            }
        }
    }


@pytest.fixture
def quarter_hour_points() -> list[dict]:
    return [
        _point(f"2026-07-15T0{index // 4}:{(index % 4) * 15:02d}:00+02:00", 0.10 + index / 100)
        for index in range(8)
    ]


@pytest.fixture
def provider(config_eos):
    """Create a fresh Tibber feed-in tariff provider."""
    config_eos.merge_settings_from_dict(
        {
            "elecprice": {"tibber": {"access_token": "token-123", "home_id": "home-1"}},
            "feedintariff": {
                "provider": "FeedInTariffTibber",
            },
            "prediction": {"hours": 2},
        }
    )
    get_ems().set_start_datetime(
        to_datetime("2026-07-15T00:00:00+02:00", in_timezone="Europe/Berlin")
    )
    provider = FeedInTariffTibber()
    provider.highest_orig_datetime = None
    assert provider.enabled()
    provider._db_reset_state()
    return provider


class TestFeedInTariffTibber:

    def test_provider_is_registered_and_used_for_direct_marketing(self, provider, config_eos):
        assert provider.enabled()
        assert "FeedInTariffTibber" in config_eos.feedintariff.provider

    def test_parse_uses_energy_component_at_native_quarter_hour_resolution(
        self, provider, quarter_hour_points
    ):
        response = TibberGraphQLResponse.model_validate(_payload(quarter_hour_points))

        series = provider._parse_data(response)

        assert series.tolist() == pytest.approx([(0.10 + index / 100) / 1000 for index in range(8)])
        assert series.index.to_series().diff().dropna().dt.total_seconds().unique().tolist() == [900.0]

    @patch("requests.post")
    def test_request_is_strictly_quarter_hourly_and_requests_energy(
        self, mock_post, provider, quarter_hour_points
    ):
        response = Mock()
        response.content = json.dumps(_payload(quarter_hour_points)).encode()
        response.raise_for_status = Mock()
        mock_post.return_value = response

        provider._request_forecast(force_update=True)

        query = mock_post.call_args.kwargs["json"]["query"]
        assert "priceInfo(resolution: QUARTER_HOURLY)" in " ".join(query.split())
        assert "priceInfoRange(resolution: QUARTER_HOURLY" in " ".join(query.split())
        assert "energy" in query
        assert mock_post.call_args.kwargs["headers"]["Authorization"] == "Bearer token-123"

    @pytest.mark.asyncio
    async def test_update_keeps_four_distinct_prices_per_hour(self, provider, quarter_hour_points, monkeypatch):
        response = TibberGraphQLResponse.model_validate(_payload(quarter_hour_points))
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: response)

        await provider._update_data(force_update=True)

        start = to_datetime("2026-07-15T00:00:00+02:00", in_timezone="Europe/Berlin")
        prices = await provider.key_to_array(
            key="feed_in_tariff_wh",
            start_datetime=start,
            end_datetime=start + to_duration("2 hours"),
            interval=to_duration("15 minutes"),
            fill_method="ffill",
        )
        assert prices.tolist() == pytest.approx([(0.10 + index / 100) / 1000 for index in range(8)])

    @pytest.mark.asyncio
    async def test_update_rejects_hourly_tibber_data(self, provider, monkeypatch):
        hourly = [
            _point("2026-07-15T00:00:00+02:00", 0.10),
            _point("2026-07-15T01:00:00+02:00", 0.11),
        ]
        response = TibberGraphQLResponse.model_validate(_payload(hourly))
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: response)

        with pytest.raises(ValueError, match="requires native 15-minute prices"):
            await provider._update_data(force_update=True)

    @pytest.mark.asyncio
    async def test_quarter_hour_history_does_not_hide_hourly_prices(
        self, provider, quarter_hour_points, monkeypatch
    ):
        payload: dict[str, Any] = _payload(quarter_hour_points)
        subscription = payload["data"]["viewer"]["homes"][0]["currentSubscription"]
        subscription["priceInfo"]["tomorrow"] = [
            _point(f"2026-07-16T{hour:02d}:00:00+02:00", 0.10) for hour in range(3)
        ]
        response = TibberGraphQLResponse.model_validate(payload)
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: response)

        with pytest.raises(ValueError, match="requires native 15-minute prices"):
            await provider._update_data(force_update=True)

    @pytest.mark.asyncio
    async def test_update_deducts_feedin_fees_once_from_energy_price(
        self, provider, quarter_hour_points, monkeypatch, config_eos, fixed_elecfee
    ):
        """Feed-in fees act on ``energy`` once; consumption fees do not touch it (#1254)."""
        config_eos.merge_settings_from_dict({"prediction": {"hours": 3}})
        await fixed_elecfee(
            consumption_amt_kwh=0.2,
            consumption_percent_amt=19.0,
            feedin_amt_kwh=0.01,
            feedin_percent_amt=10.0,
        )
        response = TibberGraphQLResponse.model_validate(_payload(quarter_hour_points))
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: response)

        for _ in range(2):
            await provider._update_data(force_update=True)

        start = to_datetime("2026-07-15T00:00:00+02:00", in_timezone="Europe/Berlin")
        window = {"start_datetime": start, "end_datetime": start + to_duration("3 hours")}
        raw = await provider.key_to_raw_series("feed_in_tariff_raw_wh", **window)
        gross = await provider.key_to_raw_series("feed_in_tariff_wh", **window)
        assert len(raw) == 12  # 8 published and 4 forecast slots
        assert raw.iloc[:8].tolist() == pytest.approx([(0.10 + i / 100) / 1000 for i in range(8)])
        assert gross.index.equals(raw.index)
        assert gross.to_numpy() == pytest.approx(raw.to_numpy() * 0.9 - 0.01 / 1000)


class TestOutage:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("outage_hours", [0, 5, 30])
    async def test_forecast_reaches_the_end_of_the_horizon(self, provider, outage_hours):
        """The forecast starts at the last known price, also if that is before the start."""
        provider.config.prediction.hours = 48
        start = to_datetime("2026-01-15T00:00:00", in_timezone="Europe/Berlin")
        await provider.key_from_series(
            "feed_in_tariff_raw_wh",
            pd.Series(0.0001, index=[start.subtract(minutes=15 * i) for i in range(288, -1, -1)]),
        )
        provider.highest_orig_datetime = start
        start = get_ems().set_start_datetime(start.add(hours=outage_hours))
        threads = []

        def predict(history, slots, slots_per_hour):
            threads.append(threading.get_ident())
            return np.full(slots, 0.0002)

        with (
            patch.object(
                provider, "_request_forecast", side_effect=requests.exceptions.ReadTimeout("boom")
            ),
            patch.object(ElecPriceTibber, "_predict_missing_prices", side_effect=predict),
        ):
            await provider.update_data()

        series = await provider.key_to_raw_series("feed_in_tariff_raw_wh")
        assert to_datetime(series.index.max()) == start.add(hours=48).subtract(minutes=15)
        assert threads and threading.get_ident() not in threads
