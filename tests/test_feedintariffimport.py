"""Tests for the feed-in tariff import provider."""

import json

import pytest

from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.prediction.feedintariffimport import FeedInTariffImport
from akkudoktoreos.utils.datetimeutil import to_datetime


class TestFeedInTariffImport:
    """The provider reads the tariff from a file or a JSON string."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source", ["import_file_path", "import_json"])
    async def test_update_imports_the_tariff(self, config_eos, tmp_path, source):
        data = json.dumps({"feed_in_tariff_wh": [0.0001, 0.0002, 0.0003]})
        import_file = tmp_path / "tariff.json"
        import_file.write_text(data, encoding="utf-8")
        value = str(import_file) if source == "import_file_path" else data
        config_eos.merge_settings_from_dict(
            {
                "feedintariff": {
                    "provider": "FeedInTariffImport",
                    "feedintariffimport": {source: value},
                }
            }
        )
        get_ems().set_start_datetime(
            to_datetime("2024-01-01 00:00:00", in_timezone="Europe/Berlin")
        )
        provider = FeedInTariffImport()
        provider._db_reset_state()

        await provider._update_data(force_update=True)

        tariff = await provider.key_to_raw_series("feed_in_tariff_wh")
        assert tariff.tolist() == pytest.approx([0.0001, 0.0002, 0.0003])
