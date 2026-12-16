"""Tests for the dvhub.online feed-in tariff provider."""

import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests

from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.optimization.forecast import bounded_forecast_array
from akkudoktoreos.prediction.feedintariffdvhubonline import (
    FeedInTariffDvhubOnline,
    FeedInTariffDvhubOnlineCommonSettings,
)
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration

SAMPLE: dict[str, list[dict[str, Any]]] = {
    "data": [
        {"ts": "2026-07-19T12:00:00.000Z", "price": 42.5},   # EUR/MWh
        {"ts": "2026-07-19T12:15:00.000Z", "price": -5.69},  # negative slot
        {"ts": "bogus", "price": 10.0},                      # malformed -> skipped
        {"ts": "2026-07-19T12:30:00.000Z", "price": "x"},    # malformed -> skipped
    ]
}


@pytest.fixture
def provider(config_eos):
    config_eos.merge_settings_from_dict(
        {"feedintariff": {"provider": "FeedInTariffDvhubOnline"}, "prediction": {"hours": 2}}
    )
    get_ems().set_start_datetime(to_datetime("2026-07-19T12:00:00+00:00"))
    provider = FeedInTariffDvhubOnline()
    provider.highest_orig_datetime = None
    object.__setattr__(provider, "_held_market", None)
    object.__setattr__(provider, "_requested_market", None)
    assert provider.enabled()
    provider._db_reset_state()
    return provider


class TestFeedInTariffDvhubOnline:
    def test_provider_id_registered(self, provider, config_eos):
        assert provider.provider_id() == "FeedInTariffDvhubOnline"
        assert provider.enabled()
        assert "FeedInTariffDvhubOnline" in config_eos.feedintariff.providers

    def test_parse_data_eur_mwh_to_eur_wh(self, provider):
        series = provider._parse_data(SAMPLE)
        assert len(series) == 2  # malformed entries skipped
        assert series.iloc[0] == pytest.approx(42.5 / 1_000_000)
        assert series.iloc[1] == pytest.approx(-5.69 / 1_000_000)  # negatives kept

    def test_default_settings(self, provider):
        settings = provider._provider_settings()
        assert settings.base_url == "https://dvhub.online"
        assert settings.zone == "DE-LU"

    def test_request_shape_guard(self, provider):
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"unexpected": True}
        with patch(
            "akkudoktoreos.prediction.feedintariffdvhubonline.requests.get",
            return_value=response,
        ):
            with pytest.raises(ValueError, match="response shape"):
                provider._request_forecast(
                    start_date="2026-07-19", end_date="2026-07-21", force_update=True
                )

    @pytest.mark.asyncio
    async def test_update_stores_only_published_slots(self, provider, monkeypatch):
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: SAMPLE)

        await provider._update_data(force_update=True)

        stored = await provider.key_to_raw_series(key="feed_in_tariff_wh")
        assert len(stored) == 2
        assert stored.tolist() == pytest.approx([42.5 / 1_000_000, -5.69 / 1_000_000])
        assert provider.highest_orig_datetime == to_datetime(SAMPLE["data"][1]["ts"])

    @pytest.mark.asyncio
    async def test_update_invents_no_price_for_a_missing_interval(self, provider, monkeypatch):
        """A slot dvhub does not publish has no price, also if it had one before."""
        start = to_datetime("2026-07-19T12:00:00+00:00")
        slots = [
            {"ts": start.add(minutes=15 * i).isoformat(), "price": 10.0 + i} for i in range(5)
        ]
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: {"data": slots})
        await provider.update_value(start.add(minutes=30), "feed_in_tariff_wh", 1.0)
        del slots[2]

        await provider._update_data(force_update=True)

        stored = await provider.key_to_raw_series(key="feed_in_tariff_wh", dropna=True)
        assert (stored.dropna().to_numpy() * 1_000_000).tolist() == pytest.approx([10, 11, 13, 14])

    @pytest.mark.asyncio
    async def test_update_drops_withdrawn_prices(self, provider, monkeypatch):
        """Slots a later response omits lose the raw and the gross price."""
        start = to_datetime("2026-07-19T12:00:00+00:00")
        slots = [
            {"ts": start.add(minutes=15 * i).isoformat(), "price": 10.0 + i} for i in range(6)
        ]
        # Withdrawn within and at the end of the period.
        for response in (slots, [slots[0], slots[1], slots[3], slots[4]]):
            monkeypatch.setattr(
                provider, "_request_forecast", lambda response=response, **_: {"data": response}
            )
            await provider._update_data(force_update=True)

        for key in ("feed_in_tariff_raw_wh", "feed_in_tariff_wh"):
            stored = (await provider.key_to_raw_series(key=key)).dropna()
            assert (stored.to_numpy() * 1_000_000).tolist() == pytest.approx([10, 11, 13, 14])

    @pytest.mark.asyncio
    async def test_update_accepts_a_single_published_price(self, provider, monkeypatch):
        """The slot length of dvhub is known without a second price."""
        monkeypatch.setattr(
            provider, "_request_forecast", lambda **_: {"data": SAMPLE["data"][:1]}
        )

        await provider._update_data(force_update=True)

        stored = await provider.key_to_raw_series(key="feed_in_tariff_wh")
        assert stored.tolist() == pytest.approx([42.5 / 1_000_000])
        # It is no hourly price: the planning misses the other slots.
        start = to_datetime("2026-07-19T12:00:00+00:00")
        planned = await bounded_forecast_array(
            provider,
            key="feed_in_tariff_wh",
            start_datetime=start,
            end_datetime=start.add(hours=1),
            interval=to_duration("15 minutes"),
        )
        assert planned.tolist() == pytest.approx([42.5 / 1_000_000] + 3 * [float("nan")], nan_ok=True)

    @pytest.mark.asyncio
    async def test_zone_change_bypasses_the_request_cache(self, provider, config_eos, monkeypatch):
        """The request cache still serves the former zone for a while."""
        forced = []

        def request(force_update=None, **_):
            forced.append(bool(force_update))
            return SAMPLE

        monkeypatch.setattr(provider, "_request_forecast", request)
        for zone in ("DE-LU", "AT", "AT"):
            config_eos.merge_settings_from_dict({"feedintariff": {"dvhubonline": {"zone": zone}}})
            await provider._update_data()

        assert forced == [False, True, False]

    @pytest.mark.asyncio
    async def test_update_deducts_feedin_fees_only_on_published_slots(
        self, provider, monkeypatch, fixed_elecfee
    ):
        """Feed-in fees act on the raw price and add no slots (#1254)."""
        await fixed_elecfee(feedin_amt_kwh=0.01, feedin_percent_amt=10.0)
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: SAMPLE)

        await provider._update_data(force_update=True)

        raw = await provider.key_to_raw_series(key="feed_in_tariff_raw_wh")
        gross = await provider.key_to_raw_series(key="feed_in_tariff_wh")
        assert raw.tolist() == pytest.approx([42.5 / 1_000_000, -5.69 / 1_000_000])
        assert gross.index.equals(raw.index)
        assert gross.to_numpy() == pytest.approx(raw.to_numpy() * 0.9 - 0.01 / 1000)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [requests.HTTPError("400 Bad Request"), ValueError("invalid JSON"), RuntimeError("bug")],
    )
    async def test_update_propagates_failure_despite_existing_history(
        self, provider, monkeypatch, error
    ):
        previous = to_datetime(SAMPLE["data"][0]["ts"])
        provider.highest_orig_datetime = previous

        def fail(**kwargs):
            raise error

        monkeypatch.setattr(provider, "_request_forecast", fail)
        with pytest.raises(type(error), match=str(error)):
            await provider._update_data(force_update=True)
        assert provider.highest_orig_datetime == previous

    @pytest.mark.asyncio
    async def test_update_rejects_empty_response_with_existing_history(self, provider, monkeypatch):
        provider.highest_orig_datetime = to_datetime(SAMPLE["data"][0]["ts"])
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: {"data": []})

        with pytest.raises(ValueError, match="No dvhub.online feed-in tariff data"):
            await provider._update_data(force_update=True)

    @pytest.mark.asyncio
    async def test_update_does_not_mark_failed_storage_as_fresh(self, provider, monkeypatch):
        previous = to_datetime(SAMPLE["data"][0]["ts"])
        provider.highest_orig_datetime = previous
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: SAMPLE)
        with patch.object(
            FeedInTariffDvhubOnline,
            "key_from_series",
            new=AsyncMock(side_effect=RuntimeError("storage failed")),
        ):
            with pytest.raises(RuntimeError, match="storage failed"):
                await provider._update_data(force_update=True)
        assert provider.highest_orig_datetime == previous


@pytest.mark.skipif(
    os.environ.get("EOS_DVHUB_ONLINE_LIVE") != "1",
    reason="live API smoke — set EOS_DVHUB_ONLINE_LIVE=1 to run",
)
def test_live_api_smoke(provider):
    data = provider._request_forecast(
        start_date="2026-07-19", end_date="2026-07-20", force_update=True
    )
    series = provider._parse_data(data)
    assert not series.empty
