import asyncio
import json
from unittest.mock import Mock, patch

import pytest
import pytest_asyncio

from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.prediction.elecpriceakkudoktor import AkkudoktorElecPrice
from akkudoktoreos.prediction.feedintariffakkudoktor import FeedInTariffAkkudoktor
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration


@pytest.fixture
def provider(config_eos):
    config_eos.merge_settings_from_dict(
        {
            "feedintariff": {"provider": "FeedInTariffAkkudoktor"},
        }
    )
    provider = FeedInTariffAkkudoktor()
    provider.highest_orig_datetime = None
    assert provider.enabled()
    provider._db_reset_state()
    return provider


@pytest.fixture
def response_data():
    return {
        "meta": {
            "start_timestamp": "1733871600",
            "end_timestamp": "1733958000",
            "start": "2024-12-11T00:00:00+01:00",
            "end": "2024-12-12T00:00:00+01:00",
        },
        "values": [
            {
                "start_timestamp": 1733871600,
                "end_timestamp": 1733875200,
                "start": "2024-12-11T00:00:00+01:00",
                "end": "2024-12-11T01:00:00+01:00",
                "marketprice": 100.0,
                "unit": "Eur/MWh",
                "marketpriceEurocentPerKWh": 10.0,
            },
            {
                "start_timestamp": 1733875200,
                "end_timestamp": 1733878800,
                "start": "2024-12-11T01:00:00+01:00",
                "end": "2024-12-11T02:00:00+01:00",
                "marketprice": 200.0,
                "unit": "Eur/MWh",
                "marketpriceEurocentPerKWh": 20.0,
            },
        ],
    }


class TestFeedInTariffAkkudokor:

    def test_provider_is_available(self, config_eos):
        assert "FeedInTariffAkkudoktor" in config_eos.feedintariff.providers

    def test_parse_data_uses_raw_market_price_without_import_charges(self, provider, response_data):
        data = AkkudoktorElecPrice.model_validate(response_data)
        series = provider._parse_data(data)
        assert series.iloc[0] == pytest.approx(0.0001)

    @pytest.mark.asyncio
    async def test_hourly_prices_are_held_constant_on_quarter_hour_grid(self, provider, response_data):
        data = AkkudoktorElecPrice.model_validate(response_data)
        await provider.key_from_series("feed_in_tariff_wh", provider._parse_data(data))
        start = to_datetime("2024-12-11 00:00:00", in_timezone="Europe/Berlin")

        values = await provider.key_to_array(
            key="feed_in_tariff_wh",
            start_datetime=start,
            end_datetime=start + to_duration("2 hours"),
            interval=to_duration("15 minutes"),
            fill_method="ffill",
        )

        assert values.tolist() == pytest.approx([0.0001] * 4 + [0.0002] * 4)

    @patch("requests.get")
    def test_request_uses_akkudoktor_prices_endpoint(self, mock_get, provider, response_data):
        response = Mock()
        response.content = json.dumps(response_data)
        response.raise_for_status = Mock()
        mock_get.return_value = response
        get_ems().set_start_datetime(to_datetime("2024-12-11 00:00:00", in_timezone="Europe/Berlin"))

        provider._request_forecast(force_update=True)

        url = mock_get.call_args[0][0]
        assert url.startswith("https://api.akkudoktor.net/prices?")
        assert "tz=Europe/Berlin" in url
        assert mock_get.call_args.kwargs["timeout"] == (5, 20)

    @pytest.mark.asyncio
    async def test_update_deducts_feedin_fees_from_raw_prices(
        self, provider, response_data, config_eos, fixed_elecfee, monkeypatch
    ):
        """Raw market prices stay fee-free; feed-in fees give ``feed_in_tariff_wh`` (#1254)."""
        config_eos.merge_settings_from_dict({"prediction": {"hours": 2}})
        start = to_datetime("2024-12-11 00:00:00", in_timezone="Europe/Berlin")
        get_ems().set_start_datetime(start)
        await fixed_elecfee(feedin_amt_kwh=0.01, feedin_percent_amt=10.0)
        data = AkkudoktorElecPrice.model_validate(response_data)
        monkeypatch.setattr(provider, "_request_forecast", lambda **_: data)

        await provider._update_data(force_update=True)

        window = {"start_datetime": start, "end_datetime": start + to_duration("2 hours")}
        raw = await provider.key_to_raw_series("feed_in_tariff_raw_wh", **window)
        gross = await provider.key_to_raw_series("feed_in_tariff_wh", **window)
        assert raw.tolist() == pytest.approx([0.0001, 0.0002])
        # Hourly prices get the fees of every quarter-hour.
        assert gross.to_numpy() == pytest.approx(raw.to_numpy().repeat(4) * 0.9 - 0.01 / 1000)
