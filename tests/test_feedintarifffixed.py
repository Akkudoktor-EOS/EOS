import json
from pathlib import Path

import pytest

from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.prediction.feedintarifffixed import FeedInTariffFixed
from akkudoktoreos.utils.datetimeutil import compare_datetimes, to_datetime

DIR_TESTDATA = Path(__file__).absolute().parent.joinpath("testdata")


@pytest.fixture
def provider(config_eos):
    """Fixture to create a FeedInTariffProvider instance."""
    settings = {
        "feedintariff": {
            "provider": "FeedInTariffFixed",
            "feedintarifffixed": {
                "feed_in_tariff_amt_kwh": {
                    "windows": [
                        {"start_time": "00:00", "duration": "24 hours", "value": 0.078},
                    ],
                },
            },
        }
    }
    config_eos.merge_settings_from_dict(settings)
    provider = FeedInTariffFixed()
    assert provider.enabled()
    provider._db_reset_state()
    return provider


# ------------------------------------------------
# General forecast
# ------------------------------------------------


def test_singleton_instance(provider):
    """Test that ElecPriceForecast behaves as a singleton."""
    another_instance = FeedInTariffFixed()
    assert provider is another_instance


def test_invalid_provider(provider, config_eos):
    """Test requesting an unsupported provider."""
    settings = {
        "feedintariff": {
            "provider": "<invalid>",
            "feedintarifffixed": {
                "feed_in_tariff_kwh": 0.078,
            },
        }
    }
    with pytest.raises(ValueError, match="not a valid feed in tariff provider"):
        config_eos.merge_settings_from_dict(settings)


# ------------------------------------------------
# Fixed feed in tariv values
# ------------------------------------------------


class TestFeedInTariffFixedCleared:
    """Removing the tariff windows has to end the earlier tariff."""

    @pytest.mark.asyncio
    async def test_cleared_schedule_replaces_earlier_tariff(self, provider, config_eos):
        config_eos.merge_settings_from_dict({"prediction": {"hours": 48}})
        start = to_datetime("2024-01-01 00:00:00", in_timezone="Europe/Berlin")
        get_ems().set_start_datetime(start)
        await provider._update_data(force_update=True)
        config_eos.feedintariff.feedintarifffixed.feed_in_tariff_amt_kwh.windows = []

        await provider._update_data(force_update=True)

        tariff = await provider.key_to_raw_series("feed_in_tariff_wh")
        assert len(tariff) == 48 * 4
        assert tariff.abs().max() == 0.0
