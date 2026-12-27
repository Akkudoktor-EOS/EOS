import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
import pytest
import requests

from akkudoktoreos.core.cache import CacheFileStore
from akkudoktoreos.core.coreabc import get_ems
from akkudoktoreos.core.dataabc import DataContainer
from akkudoktoreos.prediction.elecfeefixed import ElecFeeFixed
from akkudoktoreos.prediction.elecpriceenergycharts import (
    ElecPriceEnergyCharts,
    EnergyChartsElecPrice,
)
from akkudoktoreos.prediction.feedintariffenergycharts import FeedInTariffEnergyCharts
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration

DIR_TESTDATA = Path(__file__).absolute().parent.joinpath("testdata")

FILE_TESTDATA_ELECPRICE_ENERGYCHARTS_JSON = DIR_TESTDATA.joinpath(
    "elecpriceforecast_energycharts.json"
)


@pytest.fixture
def provider(config_eos):
    """Fixture to create a ElecPriceProvider instance."""
    config_eos.merge_settings_from_dict(
        {
            "elecprice": {
                "provider": "ElecPriceEnergyCharts",
                "energycharts": {"bidding_zone": "DE-LU"},
            },
        }
    )
    provider = ElecPriceEnergyCharts()
    provider.highest_orig_datetime = None
    # Left by another test: the pause after a failed request and the market of the stored prices.
    provider._request_paused_until = None
    provider._held_market = provider._requested_market = None
    assert provider.enabled()
    provider._db_reset_state()
    return provider


@pytest.fixture
def elecfee_provider(config_eos):
    """Fixture to create a ElecFeeFixed instance."""
    config_eos.merge_settings_from_dict(
        {
            "elecfee": {
                "provider": "ElecFeeFixed",
            },
        }
    )
    provider = ElecFeeFixed()
    assert provider.enabled()
    provider._db_reset_state()
    return provider


@pytest.fixture
def sample_energycharts_json():
    with FILE_TESTDATA_ELECPRICE_ENERGYCHARTS_JSON.open(
        "r", encoding="utf-8", newline=None
    ) as f_res:
        input_data = json.load(f_res)
    """Fixture that returns sample forecast data report."""
    return input_data


@pytest.fixture
def cache_store():
    """A pytest fixture that creates a new CacheFileStore instance for testing."""
    return CacheFileStore()


class TestElecPriceEnergyCharts:
    # ------------------------------------------------
    # General forecast
    # ------------------------------------------------

    def test_singleton_instance(self, provider):
        """Test that ElecPriceForecast behaves as a singleton."""
        another_instance = ElecPriceEnergyCharts()
        assert provider is another_instance

    def test_invalid_provider(self, provider, monkeypatch):
        """Test requesting an unsupported provider."""
        monkeypatch.setenv("EOS_ELECPRICE__ELECPRICE_PROVIDER", "<invalid>")
        provider.config.reset_settings()
        assert not provider.enabled()

    # ------------------------------------------------
    # EnergyCharts
    # ------------------------------------------------

    @patch("akkudoktoreos.prediction.elecpriceenergycharts.logger.error")
    def test_validate_data_invalid_format(self, mock_logger, provider):
        """Test validation for invalid Energy-Charts data."""
        invalid_data = '{"invalid": "data"}'
        with pytest.raises(ValueError):
            provider._validate_data(invalid_data)
        mock_logger.assert_called_once_with(mock_logger.call_args[0][0])

    @patch("requests.get")
    def test_request_forecast(self, mock_get, provider, sample_energycharts_json):
        """Test requesting forecast from Energy-Charts."""
        # Mock response object
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.content = json.dumps(sample_energycharts_json)
        mock_get.return_value = mock_response

        # Test function
        energy_charts_data = provider._request_forecast()

        assert isinstance(energy_charts_data, EnergyChartsElecPrice)
        assert energy_charts_data.unix_seconds[0] == 1733785200
        assert energy_charts_data.price[0] == 92.85

    @pytest.mark.asyncio
    @patch("requests.get")
    async def test_update_data(self, mock_get, provider, sample_energycharts_json, cache_store):
        """Fetch the forecast without running the blocking HTTP request on the event loop."""
        event_loop_thread = get_ident()
        # Mock response object
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.content = json.dumps(sample_energycharts_json)

        def request(*_args: object, **_kwargs: object) -> Mock:
            assert get_ident() != event_loop_thread
            return mock_response

        mock_get.side_effect = request

        cache_store.clear(clear_all=True)

        # Call the method
        ems_eos = get_ems()
        ems_eos.set_start_datetime(to_datetime("2024-12-11 00:00:00", in_timezone="Europe/Berlin"))
        await provider.update_data(force_enable=True, force_update=True)

        # Assert: Verify the result is as expected
        mock_get.assert_called_once()
        raw = await provider.key_to_raw_series("elecprice_marketprice_raw_wh", dropna=True)
        assert len(raw) == 73
        # The hourly prices get the fees of every quarter-hour.
        gross = await provider.key_to_raw_series("elecprice_marketprice_wh", dropna=True)
        assert len(gross) == 73 * 4
        # we have 48 datasets in the api response, we want to know 48h into the future. The data we get has already 23h into the future so we need only 25h more. 48+25=73

        # Assert we get hours prioce values by resampling
        np_price_array = await provider.key_to_array(
            key="elecprice_marketprice_wh",
            start_datetime=provider.ems_start_datetime,
            end_datetime=provider.end_datetime,
            fill_method="ffill",
        )
        assert len(np_price_array) == provider.total_hours

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fetch_fails", [False, True])
    @patch("requests.get")
    async def test_cancelled_fetch_finishes_before_the_next_refresh(
        self, mock_get, provider, sample_energycharts_json, fetch_fails: bool
    ) -> None:
        """Keep the container locked until the cached fetch has stopped touching shared state."""
        class PriceContainer(DataContainer[ElecPriceEnergyCharts]):
            """Isolate the container lock to the current test's event loop."""

        get_ems().set_start_datetime(to_datetime("2024-12-11 00:00:00", in_timezone="Europe/Berlin"))
        container = PriceContainer(providers=[provider])
        loop = asyncio.get_running_loop()
        fetch_started = asyncio.Event()
        finish_fetch = Event()
        response = Mock(content=json.dumps(sample_energycharts_json))

        def request(*_args: object, **_kwargs: object) -> Mock:
            if not finish_fetch.is_set():
                loop.call_soon_threadsafe(fetch_started.set)
                assert finish_fetch.wait(timeout=5)
                if fetch_fails:
                    raise ValueError("first fetch failed")
            return response

        mock_get.side_effect = request

        async def refresh() -> None:
            await container.update_data(force_update=True)

        first = asyncio.create_task(refresh())
        second = None
        try:
            await asyncio.wait_for(fetch_started.wait(), timeout=5)
            first.cancel()
            second = asyncio.create_task(refresh())
            turn = asyncio.Event()
            loop.call_soon(turn.set)
            await turn.wait()
            assert not first.done()
            assert mock_get.call_count == 1

            first.cancel()
            turn.clear()
            loop.call_soon(turn.set)
            await turn.wait()
            assert not first.done()
            assert mock_get.call_count == 1
        finally:
            finish_fetch.set()
            pending = [first] if second is None else [first, second]
            first_result, *following_results = await asyncio.gather(
                *pending, return_exceptions=True
            )

        assert isinstance(first_result, asyncio.CancelledError)
        assert following_results == [None]
        assert mock_get.call_count == 2
        assert provider.highest_orig_datetime is not None

    @pytest.mark.parametrize(
        ("old_interval_minutes", "recent_intervals_minutes", "expected_seconds"),
        [
            pytest.param(60, [15, 15, 15, 15], 900, id="hourly-to-quarter-hourly"),
            pytest.param(15, [60, 60, 60, 60], 3600, id="quarter-hourly-to-hourly"),
            pytest.param(60, [15, 15, 60, 15, 15], 900, id="quarter-hourly-with-gap"),
            pytest.param(15, [60, 60, 120, 60, 60], 3600, id="hourly-with-gap"),
            pytest.param(60, [15, 15, 15, 15, 60], 900, id="quarter-hourly-with-last-gap"),
            pytest.param(15, [60, 60, 60, 60, 15], 3600, id="hourly-with-last-outlier"),
            pytest.param(60, [15, 15, 15], 3600, id="insufficient-quarter-hourly-run"),
            pytest.param(15, [60, 60, 60], 900, id="insufficient-hourly-run"),
            pytest.param(60, [15, 60, 15, 60, 15], 3600, id="ambiguous-latest-intervals"),
        ],
    )
    def test_coverage_resolution_recognizes_recent_cadence(
        self,
        provider: ElecPriceEnergyCharts,
        old_interval_minutes: int,
        recent_intervals_minutes: list[int],
        expected_seconds: int,
    ) -> None:
        """A supported recent cadence survives one outlier; ambiguous samples use the median."""
        transition = pd.Timestamp("2026-01-15 18:00:00", tz="Europe/Berlin")
        older_index = pd.date_range(
            start=transition - pd.Timedelta(days=1),
            end=transition,
            freq=f"{old_interval_minutes}min",
        )
        recent_index = transition + pd.to_timedelta(np.cumsum(recent_intervals_minutes), unit="min")
        source = pd.Series(0.0001, index=older_index.append(recent_index))

        assert provider._coverage_resolution_seconds(source) == expected_seconds

    @pytest.mark.parametrize(
        ("offsets_minutes", "expected_seconds"),
        [
            pytest.param([], 3600, id="empty"),
            pytest.param([0], 3600, id="one-timestamp"),
            pytest.param([0, 0], 3600, id="duplicate-only"),
            pytest.param([0, 15], 900, id="two-timestamps"),
            pytest.param([60, 15, 0, 45, 30, 30], 900, id="unordered-and-duplicated"),
            pytest.param([0, 45, 90, 135, 180], 3600, id="unsupported-interval"),
        ],
    )
    def test_coverage_resolution_handles_sparse_or_irregular_source(
        self,
        provider: ElecPriceEnergyCharts,
        offsets_minutes: list[int],
        expected_seconds: int,
    ) -> None:
        """Normalize source ordering and retain the shared helper's sparse-data fallback."""
        start = pd.Timestamp("2026-01-15 00:00:00", tz="Europe/Berlin")
        source = pd.Series(0.0001, index=start + pd.to_timedelta(offsets_minutes, unit="min"))

        assert provider._coverage_resolution_seconds(source) == expected_seconds

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        (
            "now",
            "last_price",
            "interval_minutes",
            "needs_update",
            "host_timezone",
            "history_interval_minutes",
            "recent_source_points",
        ),
        [
            ("2026-01-15 13:59:59", "2026-01-15 23:00", 15, True, "UTC", 60, 5),
            ("2026-01-15 13:59:59", "2026-01-15 23:45", 15, False, "Europe/Berlin", 60, 5),
            ("2026-01-15 13:59:59", "2026-01-15 23:00", 60, False, "UTC", 15, 5),
            ("2026-01-15 14:00:00", "2026-01-16 23:00", 15, True, "Europe/Berlin", 15, 5),
            ("2026-01-15 14:00:00", "2026-01-16 23:45", 15, False, "UTC", 60, None),
            ("2026-01-15 14:00:00", "2026-01-16 23:00", 60, False, "Europe/Berlin", 15, None),
            ("2026-01-15 14:00:00", "2026-01-15 23:45", 15, True, "UTC", 15, None),
            ("2026-03-28 14:00:00", "2026-03-29 23:45", 15, False, "Europe/Berlin", 60, None),
            ("2026-03-28 14:00:00", "2026-03-29 23:30", 15, True, "UTC", 60, 5),
            ("2026-10-24 14:00:00", "2026-10-25 23:45", 15, False, "Europe/Berlin", 60, 5),
            ("2026-10-24 14:00:00", "2026-10-25 23:30", 15, True, "UTC", 15, 5),
        ],
    )
    async def test_update_data_refreshes_incomplete_published_intervals(
        self,
        provider: ElecPriceEnergyCharts,
        set_other_timezone: Callable[[str], str],
        host_timezone: str,
        history_interval_minutes: int,
        recent_source_points: int | None,
        now: str,
        last_price: str,
        interval_minutes: int,
        needs_update: bool,
    ) -> None:
        """Fetch missing source intervals without refreshing an already complete day.

        The host zone, the older cadence and the number of recent points are spread over the
        cases: each of their values occurs with both outcomes.

        Variants: one per publication time, resolution and clock change, the expectation differs.
        """
        set_other_timezone(host_timezone)
        provider.config.merge_settings_from_dict(
            {"general": {"latitude": 52.52, "longitude": 13.405}}
        )
        fixed_now = pd.Timestamp(now, tz="Europe/Berlin")
        start = to_datetime(fixed_now, in_timezone="Europe/Berlin").start_of("day")
        last_original = to_datetime(
            pd.Timestamp(last_price, tz="Europe/Berlin"), in_timezone="Europe/Berlin"
        )
        get_ems().set_start_datetime(start)
        source_start = (
            start
            if recent_source_points is None
            else last_original.subtract(minutes=(recent_source_points - 1) * interval_minutes)
        )
        source_index = pd.date_range(
            start=source_start, end=last_original, freq=f"{interval_minutes}min"
        )
        history_index = pd.date_range(
            start=start.subtract(days=35),
            end=source_index[0],
            freq=f"{history_interval_minutes}min",
            inclusive="left",
        )
        await provider.key_from_series(
            "elecprice_marketprice_raw_wh",
            pd.Series(0.0001, index=history_index.append(source_index)),
        )
        provider.highest_orig_datetime = last_original

        # Predicted values share the raw key but must not determine source coverage.
        # Use enough slots at a different resolution to dominate an unbounded estimate.
        predicted_interval_minutes = 60 if interval_minutes == 15 else 15
        predicted_index = pd.date_range(
            start=last_original.add(minutes=predicted_interval_minutes),
            periods=120,
            freq=f"{predicted_interval_minutes}min",
        )
        await provider.key_from_series(
            "elecprice_marketprice_raw_wh", pd.Series(0.00005, index=predicted_index)
        )

        published_end = start.add(days=1 if fixed_now.hour < 14 else 2)
        response_index = pd.date_range(
            start=start, end=published_end, freq=f"{interval_minutes}min", inclusive="left"
        )
        response = EnergyChartsElecPrice(
            license_info="",
            unix_seconds=[int(timestamp.timestamp()) for timestamp in response_index],
            price=[200.0] * len(response_index),
            unit="EUR/MWh",
            deprecated=False,
        )

        def predict(history: np.ndarray, hours: int, slots_per_hour: int = 1) -> np.ndarray:
            return np.full(hours, 0.00005)

        with (
            patch("akkudoktoreos.prediction.elecpriceenergycharts.pd", wraps=pd) as pandas,
            patch.object(provider, "_request_forecast", return_value=response) as request,
            patch.object(provider, "_predict", side_effect=predict),
        ):
            pandas.Timestamp.now.return_value = fixed_now
            await provider._update_data(force_update=False)

        if needs_update:
            # Request dates use the host timezone; the publication boundary uses Berlin.
            request.assert_called_once_with(
                start_date=start.in_timezone(host_timezone).format("YYYY-MM-DD"),
                force_update=False,
            )
            assert pd.Timestamp(provider.highest_orig_datetime) == response_index[-1]
            fetched = await provider.key_to_raw_series(
                key="elecprice_marketprice_raw_wh",
                start_datetime=last_original,
                end_datetime=published_end,
            )
            expected_index = response_index[response_index >= pd.Timestamp(last_original)].tz_convert(
                "UTC"
            )
            assert fetched.index.equals(expected_index)
            np.testing.assert_allclose(fetched.to_numpy(), 0.0002)
        else:
            request.assert_not_called()
            assert provider.highest_orig_datetime == last_original

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        (
            "history_days",
            "history_end_days_ago",
            "force_update",
            "complete_horizon",
            "fetch_fails",
            "needs_update",
        ),
        [
            pytest.param(35, 0, False, True, False, False, id="unchanged"),
            pytest.param(35, 0, False, False, False, True, id="successful-refresh"),
            pytest.param(35, 0, False, False, True, True, id="failed-refresh"),
            pytest.param(35, 0, True, True, False, True, id="forced-refresh"),
            pytest.param(0, 0, False, True, False, True, id="missing-history"),
            pytest.param(2, 0, False, True, False, True, id="insufficient-history"),
            pytest.param(14, 0, False, True, False, True, id="history-threshold"),
            pytest.param(15, 0, False, True, False, False, id="sufficient-history"),
            pytest.param(35, 35, False, True, False, True, id="history-outside-window"),
        ],
    )
    async def test_update_data_reuses_source_snapshot_until_successful_fetch(
        self,
        provider: ElecPriceEnergyCharts,
        set_other_timezone: Callable[[str], str],
        history_days: int,
        history_end_days_ago: int,
        force_update: bool,
        complete_horizon: bool,
        fetch_fails: bool,
        needs_update: bool,
    ) -> None:
        """Retain history repair and fallback while rereading source data only after a fetch."""
        set_other_timezone("Europe/Berlin")
        provider.config.merge_settings_from_dict(
            {"general": {"latitude": 52.52, "longitude": 13.405}}
        )
        start = to_datetime("2026-01-15 00:00:00", in_timezone="Europe/Berlin")
        fixed_now = pd.Timestamp("2026-01-15 13:59:59", tz="Europe/Berlin")
        get_ems().set_start_datetime(start)
        last_original = start.add(hours=23 if complete_horizon else 22)
        history_end = start.subtract(days=history_end_days_ago)
        history_index = pd.date_range(
            start=history_end.subtract(days=history_days), periods=history_days * 24, freq="1h"
        )
        source_index = pd.date_range(start=start, end=last_original, freq="1h")
        await provider.key_from_series(
            "elecprice_marketprice_raw_wh",
            pd.Series(0.0001, index=history_index.append(source_index)),
        )
        provider.highest_orig_datetime = last_original
        predicted_index = pd.date_range(
            start=last_original.add(minutes=15), periods=120, freq="15min"
        )
        await provider.key_from_series(
            "elecprice_marketprice_raw_wh", pd.Series(0.00005, index=predicted_index)
        )

        repair_history = history_days <= 14 or history_end_days_ago > 0 or force_update
        fetch_start = start.subtract(days=35) if repair_history else start
        response_index = pd.date_range(
            start=fetch_start, end=start.add(days=1), freq="1h", inclusive="left"
        )
        response = EnergyChartsElecPrice(
            license_info="",
            unix_seconds=[int(timestamp.timestamp()) for timestamp in response_index],
            price=[200.0] * len(response_index),
            unit="EUR/MWh",
            deprecated=False,
        )

        def predict(history: np.ndarray, hours: int, slots_per_hour: int = 1) -> np.ndarray:
            return np.full(hours, 0.00005)

        # Isolate source lookups from resampling and gross-price derivation, which
        # perform their own raw-series reads for different purposes.
        with (
            patch("akkudoktoreos.prediction.elecpriceenergycharts.pd", wraps=pd) as pandas,
            patch.object(
                provider,
                "_request_forecast",
                return_value=response,
                side_effect=requests.exceptions.ReadTimeout("unavailable") if fetch_fails else None,
            ) as request,
            patch.object(
                ElecPriceEnergyCharts, "key_to_raw_series", wraps=provider.key_to_raw_series
            ) as raw_reads,
            patch.object(ElecPriceEnergyCharts, "key_to_array", return_value=np.full(48, 0.0001)),
            patch.object(provider, "_store_gross_series"),
            patch.object(provider, "_resolution_seconds", wraps=provider._resolution_seconds)
            as resolution,
            patch.object(provider, "_predict", side_effect=predict) as prediction,
        ):
            pandas.Timestamp.now.return_value = fixed_now
            await provider._update_data(force_update=force_update)

        if needs_update:
            request.assert_called_once_with(
                start_date=fetch_start.format("YYYY-MM-DD"), force_update=force_update
            )
        else:
            request.assert_not_called()

        fetched = needs_update and not fetch_fails
        assert raw_reads.await_count == (2 if fetched else 1)
        assert raw_reads.await_args_list[0].kwargs["end_datetime"] == last_original.add(seconds=1)
        last_source = to_datetime(response_index[-1]) if fetched else last_original
        assert provider.highest_orig_datetime == last_source
        if fetched:
            assert raw_reads.await_args_list[1].kwargs["end_datetime"] == last_source.add(seconds=1)

        # Forecast resolution must use the refreshed snapshot after success and
        # retain the original one when a request fails, without predicted points.
        forecast_source = resolution.call_args.args[0]
        assert forecast_source.index.max() == pd.Timestamp(last_source)
        assert forecast_source.iloc[-1] == pytest.approx(0.0002 if fetched else 0.0001)
        prediction.assert_called_once()

    @pytest.mark.asyncio
    @patch("requests.get")
    async def test_update_data_with_incomplete_forecast(self, mock_get, caplog, provider):
        """Test `_update_data` with incomplete or missing forecast data (cold start, fatal)."""
        incomplete_data: dict = {
            "license_info": "",
            "unix_seconds": [],
            "price": [],
            "unit": "",
            "deprecated": False
        }
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.content = json.dumps(incomplete_data)
        mock_get.return_value = mock_response
        with caplog.at_level("WARNING"):
            with pytest.raises(ValueError, match="No Energy-Charts electricity price data available"):
                await provider._update_data(force_update=True)

    @pytest.mark.asyncio
    async def test_update_data_keeps_quarter_hour_resolution(self, provider):
        # Use a range that does not overlap the hourly fixture data used by the
        # neighbouring tests; the provider is a singleton by design.
        start = to_datetime("2025-01-15 00:00:00", in_timezone="Europe/Berlin")
        get_ems().set_start_datetime(start)
        provider.highest_orig_datetime = None
        raw_slots = provider.config.prediction.hours * 2
        energy_charts_data = EnergyChartsElecPrice(
            license_info="",
            unix_seconds=[int(start.add(minutes=15 * i).timestamp()) for i in range(raw_slots)],
            price=[100.0] * raw_slots,
            unit="EUR/MWh",
            deprecated=False,
        )
        with patch.object(provider, "_request_forecast", return_value=energy_charts_data):
            await provider._update_data(force_update=True)
        result = await provider.key_to_series(
            key="elecprice_marketprice_wh",
            start_datetime=start,
            end_datetime=start.add(hours=provider.config.prediction.hours),
            interval=to_duration("15 minutes"),
        )
        assert len(result) == provider.config.prediction.hours * 4
        assert result.index.to_series().diff().dropna().dt.total_seconds().unique().tolist() == [900.0]

    @pytest.mark.asyncio
    async def test_update_data_adds_fees(self, provider, elecfee_provider, config_eos):
        """Build the gross retail price from market price and the matching Module 3 fee.

        Also verifies the raw market price series stays fee-free, since it's what
        ETS/median training relies on.
        """
        fixed_fees_amt_kwh: float = (
            0.0205  # electricity_tax
            + 0.0132  # concession_fee
            + 0.00446  # kwkg_levy
            + 0.01559  # section_19_levy
            + 0.00941  # offshore_grid_levy
        )
        amt_kwh: list[float] = [  # includes dynamic network fees
            0.0095 + fixed_fees_amt_kwh,
            0.0953 + fixed_fees_amt_kwh,
            0.1565 + fixed_fees_amt_kwh,
            0.0953 + fixed_fees_amt_kwh,
        ]
        percent_amt: float = 19.0  # VAT %

        config_eos.merge_settings_from_dict(
            {
                "prediction": {
                    "hours": 48,
                },
                "elecfee": {
                    "provider": "ElecFeeFixed",
                    "elecfeefixed": {
                        "consumption_amt_kwh": {
                            "windows": [
                                {"start_time": "00:00", "duration": "7 hours", "value": amt_kwh[0]},
                                {"start_time": "07:00", "duration": "8 hours", "value": amt_kwh[1]},
                                {"start_time": "15:00", "duration": "5 hours", "value": amt_kwh[2]},
                                {"start_time": "20:00", "duration": "4 hours", "value": amt_kwh[3]},
                            ],
                        },
                        "consumption_percent_amt": {
                            "windows": [
                                {"start_time": "00:00", "duration": "24 hours", "value": percent_amt},
                            ],
                        },
                    },
                },
            },
        )
        ems_eos = get_ems()
        start = to_datetime("2026-01-15 00:00:00", in_timezone="Europe/Berlin")
        ems_eos.set_start_datetime(start)

        # Create fees prediction
        await elecfee_provider._update_data(force_update=True)
        timestamps = [start, start.add(hours=7), start.add(hours=15), start.add(hours=20)]
        energy_charts_data = EnergyChartsElecPrice(
            license_info="",
            unix_seconds=[int(timestamp.timestamp()) for timestamp in timestamps],
            price=[100.0] * len(timestamps),
            unit="EUR/MWh",
            deprecated=False,
        )
        with patch.object(provider, "_request_forecast", return_value=energy_charts_data):
            await provider._update_data(force_update=True)

        # Raw series must stay pure market price, unaffected by fees, at every
        # timestamp - including the ones covered by the ETS/median-predicted tail.
        raw_result = await provider.key_to_series(
            key="elecprice_marketprice_raw_wh",
            start_datetime=start,
            end_datetime=start.add(hours=provider.config.prediction.hours),
            interval=to_duration("15 minutes"),
        )
        raw_result_kwh = raw_result * 1000

        slots_for_test = (0*4, 7*4, 15*4, 20*4)
        for slot in slots_for_test:
            assert raw_result_kwh.iloc[slot] == pytest.approx(0.1)

        result = await provider.key_to_series(
            key="elecprice_marketprice_wh",
            start_datetime=start,
            end_datetime=start.add(hours=provider.config.prediction.hours),
            interval=to_duration("15 minutes"),
        )
        result_kwh = result * 1000

        rate_amt = 1.0 + percent_amt / 100.0
        for idx, slot in enumerate(slots_for_test):
            assert result_kwh.iloc[slot] == pytest.approx((raw_result_kwh.iloc[slot] + amt_kwh[idx]) * rate_amt)

    @pytest.mark.asyncio
    async def test_update_data_applies_fees_to_predicted_tail(self, provider, elecfee_provider, config_eos):
        """Predicted timestamps beyond the fetched data must still get fees applied.

        Regression test for a bug where the ETS/median-extrapolated tail of the
        series was written to elecprice_marketprice_wh without ever going through
        apply_fees(), silently dropping VAT and all fee components for any
        timestamp past what Energy-Charts had actually published.
        """
        fixed_fees_amt_kwh: float = (
            0.0205  # electricity_tax
            + 0.0132  # concession_fee
            + 0.00446  # kwkg_levy
            + 0.01559  # section_19_levy
            + 0.00941  # offshore_grid_levy
        )
        amt_kwh: list[float] = [  # includes dynamic network fees
            0.0095 + fixed_fees_amt_kwh,
            0.0953 + fixed_fees_amt_kwh,
            0.1565 + fixed_fees_amt_kwh,
            0.0953 + fixed_fees_amt_kwh,
        ]
        percent_amt: float = 19.0  # VAT %
        config_eos.merge_settings_from_dict(
            {
                "prediction": {
                    "hours": 48,
                },
                "elecfee": {
                    "provider": "ElecFeeFixed",
                    "elecfeefixed": {
                        "consumption_amt_kwh": {
                            "windows": [
                                {"start_time": "00:00", "duration": "7 hours", "value": amt_kwh[0]},
                                {"start_time": "07:00", "duration": "8 hours", "value": amt_kwh[1]},
                                {"start_time": "15:00", "duration": "5 hours", "value": amt_kwh[2]},
                                {"start_time": "20:00", "duration": "4 hours", "value": amt_kwh[3]},
                            ],
                        },
                        "consumption_percent_amt": {
                            "windows": [
                                {"start_time": "00:00", "duration": "24 hours", "value": percent_amt},
                            ],
                        },
                    },
                },
                "elecprice": {
                    "provider": "ElecPriceEnergyCharts",
                },
            },
        )
        ems_eos = get_ems()
        start = to_datetime("2026-01-15 00:00:00", in_timezone="Europe/Berlin")
        ems_eos.set_start_datetime(start)
        await elecfee_provider._update_data(force_update=True)

        # Only 4 known market-price points, spanning just 20 hours of day 1.
        # With a 48h prediction horizon, everything from hour 21 onward has to
        # come from the median/ETS fallback rather than from the mocked API data.
        timestamps = [start, start.add(hours=7), start.add(hours=15), start.add(hours=20)]
        energy_charts_data = EnergyChartsElecPrice(
            license_info="",
            unix_seconds=[int(timestamp.timestamp()) for timestamp in timestamps],
            price=[100.0] * len(timestamps),  # 100 EUR/MWh = 0.1 EUR/kWh
            unit="EUR/MWh",
            deprecated=False,
        )
        with patch.object(provider, "_request_forecast", return_value=energy_charts_data):
            await provider._update_data(force_update=True)

        # Day 2, 06:00 - inside the predicted (non-fetched) range, and inside the
        # same 00:00-07:00 fee window as amt_kwh[0] on day 1.
        predicted_timestamp = start.add(hours=30)
        assert predicted_timestamp <= start.add(hours=provider.config.prediction.hours)

        raw_result = await provider.key_to_series(
            key="elecprice_marketprice_raw_wh",
            start_datetime=predicted_timestamp,
            end_datetime=predicted_timestamp.add(minutes=15),
            interval=to_duration("15 minutes"),
        )
        raw_result_kwh = raw_result * 1000
        # All four known market prices were equal (0.1 EUR/kWh); ETS on a flat
        # series should stay close to that, allowing for optimizer noise.
        assert raw_result_kwh.iloc[0] == pytest.approx(0.1, abs=0.01)

        result = await provider.key_to_series(
            key="elecprice_marketprice_wh",
            start_datetime=predicted_timestamp,
            end_datetime=predicted_timestamp.add(minutes=15),
            interval=to_duration("15 minutes"),
        )
        result_kwh = result * 1000
        rate_amt = 1.0 + percent_amt / 100.0
        # Derived from the actually-measured raw value above, not a hardcoded
        # 0.1, so this checks fee application on the real predicted price
        # rather than re-asserting what the ETS prediction should be.
        assert result_kwh.iloc[0] == pytest.approx((raw_result_kwh.iloc[0] + amt_kwh[0]) * rate_amt)

    @pytest.mark.asyncio
    async def test_update_data_covers_full_horizon_after_stale_fetch_outage(self, provider):
        """Regression test: needed_slots must include the gap when a fetch outage
        leaves highest_orig_datetime behind the current ems_start_datetime.

        Before the fix, `covered_slots` was clamped to 0 whenever
        highest_orig_datetime was older than ems_start_datetime, instead of
        being allowed to go negative. That left `needed_slots` at only
        `prediction.hours * slots_per_hour`, so the predicted tail only
        reached `highest_orig_datetime + prediction.hours` - ending before
        the actually-requested `ems_start_datetime + prediction.hours`
        whenever an outage persisted long enough for the two to diverge.
        """
        provider.config.prediction.hours = 48

        start = to_datetime("2026-01-15 00:00:00", in_timezone="Europe/Berlin")
        get_ems().set_start_datetime(start)

        # Seed enough 15-minute history for the weekly-ETS branch of _predict.
        raw_start = start.subtract(days=35)
        raw_slots = int((start - raw_start).total_seconds() // 900) + 1
        energy_charts_data = EnergyChartsElecPrice(
            license_info="",
            unix_seconds=[int(raw_start.add(minutes=15 * i).timestamp()) for i in range(raw_slots)],
            price=[50.0 + float(i % 96) for i in range(raw_slots)],
            unit="EUR/MWh",
            deprecated=False,
        )

        event_loop_thread = get_ident()

        def fake_ets(history: np.ndarray, seasonal_periods: int, hours: int) -> np.ndarray:
            assert get_ident() != event_loop_thread
            return np.full(hours, 0.00005)

        with (
            patch.object(provider, "_request_forecast", return_value=energy_charts_data),
            patch.object(ElecPriceEnergyCharts, "_predict_ets", side_effect=fake_ets),
        ):
            await provider.update_data(force_enable=True, force_update=True)

        last_good = provider.highest_orig_datetime
        assert last_good is not None

        # Advance ems_start_datetime well past the last known data point, as
        # if a fetch outage has persisted for a while - highest_orig_datetime
        # is now *before* ems_start_datetime, not just close behind it.
        outage_gap_hours = 20
        new_start = to_datetime(last_good).add(hours=outage_gap_hours)
        get_ems().set_start_datetime(new_start)

        with (
            patch.object(
                provider, "_request_forecast", side_effect=requests.exceptions.ReadTimeout("boom")
            ),
            patch.object(ElecPriceEnergyCharts, "_predict_ets", side_effect=fake_ets),
        ):
            await provider.update_data(force_enable=True, force_update=True)

        # Fallback kept the stale history rather than raising (cold-start
        # fatality only applies when there's no history at all).
        assert provider.highest_orig_datetime == last_good

        # The predicted series must reach the end of the horizon measured
        # from the *current* ems_start_datetime - i.e. it must also backfill
        # the outage_gap_hours gap, not just prediction.hours beyond the
        # stale highest_orig_datetime.
        horizon_end = new_start.add(hours=provider.config.prediction.hours)
        raw_result = await provider.key_to_series(
            key="elecprice_marketprice_raw_wh",
            start_datetime=horizon_end.subtract(minutes=15),
            end_datetime=horizon_end,
            interval=to_duration("15 minutes"),
        )
        assert len(raw_result) == 1
        assert not raw_result.isna().any()

    @pytest.mark.parametrize(
        "status_code, exception",
        [(400, requests.exceptions.HTTPError), (500, requests.exceptions.HTTPError), (200, None)],
    )
    @patch("requests.get")
    def test_request_forecast_status_codes(
        self, mock_get, provider, sample_energycharts_json, status_code, exception
    ):
        """Test handling of various API status codes."""
        mock_response = Mock()
        mock_response.status_code = status_code
        mock_response.content = json.dumps(sample_energycharts_json)
        mock_response.raise_for_status.side_effect = (
            requests.exceptions.HTTPError if exception else None
        )
        mock_get.return_value = mock_response
        # force_update: bypass the file cache, the request must be made in every case.
        if exception:
            with pytest.raises(exception):
                provider._request_forecast(force_update=True)
        else:
            provider._request_forecast(force_update=True)
        mock_get.assert_called_once()

    @pytest.mark.asyncio
    @patch("requests.get")
    @patch("akkudoktoreos.core.cache.CacheFileStore")
    async def test_cache_integration(self, mock_cache, mock_get, provider, sample_energycharts_json):
        """Test caching of 8-day electricity price data."""
        # Mock response object
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.content = json.dumps(sample_energycharts_json)
        mock_get.return_value = mock_response

        # Mock cache object
        mock_cache_instance = mock_cache.return_value
        mock_cache_instance.get.return_value = None  # Simulate no cache

        await provider._update_data(force_update=True)
        mock_cache_instance.create.assert_called_once()
        mock_cache_instance.get.assert_called_once()

    @pytest.mark.asyncio
    @patch("requests.get")
    async def test_key_to_array_resampling(self, mock_get, provider, sample_energycharts_json):
        """Test resampling of forecast data to NumPy array."""
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.content = json.dumps(sample_energycharts_json)
        mock_get.return_value = mock_response

        get_ems().set_start_datetime(
            to_datetime("2024-12-11 00:00:00", in_timezone="Europe/Berlin")
        )
        await provider.update_data(force_update=True)
        mock_get.assert_called_once()
        array = await provider.key_to_array(
            key="elecprice_marketprice_wh",
            start_datetime=provider.ems_start_datetime,
            end_datetime=provider.end_datetime,
            fill_method="ffill",
        )
        assert isinstance(array, np.ndarray)
        assert len(array) == provider.total_hours

    @pytest.mark.parametrize("bidding_zone", ["DE-LU", "HR"])
    @patch("requests.get")
    def test_request_forecast_url_bidding_zone_is_value(
        self, mock_get, provider, sample_energycharts_json, bidding_zone
    ):
        """Test that the bidding zone in the API URL uses the enum *value* (e.g. 'DE-LU'),
        not the enum repr (e.g. 'EnergyChartsBiddingZones.DE_LU').

        Regression test for: bzn=EnergyChartsBiddingZones.DE_LU appearing in the URL
        instead of bzn=DE-LU, which caused a 400 Bad Request from the Energy-Charts API.
        """
        provider.config.merge_settings_from_dict(
            {"elecprice": {"energycharts": {"bidding_zone": bidding_zone}}}
        )
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.content = json.dumps(sample_energycharts_json)
        mock_get.return_value = mock_response

        provider._request_forecast(force_update=True)

        assert mock_get.called, "requests.get was never called"
        actual_url: str = mock_get.call_args[0][0]
        assert parse_qs(urlparse(actual_url).query)["bzn"] == [bidding_zone]

    # ------------------------------------------------
    # Development Energy Charts
    # ------------------------------------------------

    @pytest.mark.skip(reason="For development only")
    def test_energycharts_development_forecast_data(self, provider):
        """Fetch data from real Energy-Charts server."""
        # Preset, as this is usually done by update_data()
        provider.ems_start_datetime = to_datetime("2024-10-26 00:00:00")

        energy_charts_data = provider._request_forecast()

        with FILE_TESTDATA_ELECPRICE_ENERGYCHARTS_JSON.open(
            "w", encoding="utf-8", newline="\n"
        ) as f_out:
            json.dump(energy_charts_data, f_out, indent=4)


def _hourly_prices(start: str, price: float, count: int) -> EnergyChartsElecPrice:
    """Energy-Charts response with one constant hourly price."""
    first = int(to_datetime(start, in_timezone="Europe/Berlin").timestamp())
    return EnergyChartsElecPrice(
        license_info="",
        unix_seconds=[first + 3600 * hour for hour in range(count)],
        price=[price] * count,
        unit="EUR/MWh",
        deprecated=False,
    )


class TestMarketChange:
    """Prices of the previous bidding zone must not survive a change of the zone."""

    @pytest.mark.asyncio
    async def test_bidding_zone_change_replaces_the_history(self, provider, config_eos):
        today = to_datetime(in_timezone="Europe/Berlin").start_of("day")
        get_ems().set_start_datetime(today)
        first = to_datetime(today.subtract(days=35), as_string=True)
        german = _hourly_prices(first, 100.0, 37 * 24)
        with patch.object(ElecPriceEnergyCharts, "_request_forecast", return_value=german):
            await provider._update_data()
        config_eos.elecprice.energycharts.bidding_zone = "FR"

        # A failed request leaves no prices, and the next update tries again.
        with patch.object(
            ElecPriceEnergyCharts, "_request_forecast", side_effect=requests.Timeout("timed out")
        ):
            with pytest.raises(requests.Timeout):
                await provider._update_data()
        assert (await provider.key_to_raw_series("elecprice_marketprice_wh", dropna=True)).empty

        french = _hourly_prices(first, 40.0, 37 * 24)
        with patch.object(
            ElecPriceEnergyCharts, "_request_forecast", return_value=french
        ) as request:
            await provider._update_data()

        # Forced, as the request cache still serves the previous settings for a while.
        assert request.call_args.kwargs["force_update"] is True
        raw = await provider.key_to_raw_series("elecprice_marketprice_raw_wh", dropna=True)
        assert raw.to_numpy() == pytest.approx(40.0 / 1_000_000)


class TestExtrapolationHistory:
    """The forecast starts one slot after the last published price."""

    @pytest.mark.asyncio
    async def test_training_history_ends_with_the_last_published_price(self, provider):
        start = to_datetime("2024-12-11 00:00:00", in_timezone="Europe/Berlin")
        get_ems().set_start_datetime(start)
        prices = _hourly_prices("2024-12-10 00:00:00", 10.0, 48)
        prices.price[-1] = 77.0
        with (
            patch.object(ElecPriceEnergyCharts, "_request_forecast", return_value=prices),
            patch.object(
                ElecPriceEnergyCharts, "_predict", side_effect=lambda history, slots, **_: np.zeros(slots)
            ) as predict,
        ):
            await provider._update_data(force_update=True)

        history = predict.call_args.args[0]
        assert len(history) == 48
        assert history[-1] == pytest.approx(77.0 / 1_000_000)


class TestMissingPrices:
    """Energy-Charts returns ``null`` for slots without a published price."""

    def test_slots_without_a_price_are_dropped(self, provider, sample_energycharts_json):
        seconds = sample_energycharts_json["unix_seconds"]
        prices = sample_energycharts_json["price"]
        response = {**sample_energycharts_json, "price": [None, *prices[1:-1], None]}

        data = provider._validate_data(json.dumps(response))

        assert data.unix_seconds == seconds[1:-1]
        assert data.price == prices[1:-1]

    def test_invalid_prices_are_still_rejected(self, provider, sample_energycharts_json):
        prices = sample_energycharts_json["price"]
        response = {**sample_energycharts_json, "price": [None, "n/a", *prices[2:]]}

        with pytest.raises(ValueError, match="Input should be a valid number"):
            provider._validate_data(json.dumps(response))

    @pytest.mark.asyncio
    async def test_update_data_bridges_a_day_without_prices(self, provider):
        """The bidding zone HR had no prices for a whole day (issue #1829)."""
        start = to_datetime("2024-12-11 00:00:00", in_timezone="Europe/Berlin")
        get_ems().set_start_datetime(start)
        response = _hourly_prices("2024-12-08 00:00:00", 10.0, 96).model_dump()
        response["price"][24:48] = [None] * 24
        prices = provider._validate_data(json.dumps(response))
        with (
            patch.object(ElecPriceEnergyCharts, "_request_forecast", return_value=prices),
            patch.object(
                ElecPriceEnergyCharts, "_predict", side_effect=lambda history, slots, **_: np.zeros(slots)
            ) as predict,
        ):
            await provider._update_data(force_update=True)

        history = predict.call_args.args[0]
        assert len(history) == 96
        assert history == pytest.approx(10.0 / 1_000_000)


class TestSourceDoesNotAnswer:
    """Every attempt may block a run for minutes."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "provider_class, key",
        [
            (ElecPriceEnergyCharts, "elecprice_marketprice_raw_wh"),
            (FeedInTariffEnergyCharts, "feed_in_tariff_raw_wh"),
        ],
    )
    async def test_requests_pause_after_a_timeout(self, config_eos, provider_class, key):
        start = to_datetime(in_timezone="Europe/Berlin").start_of("hour")
        get_ems().set_start_datetime(start)
        provider = provider_class()
        provider._db_reset_state()
        provider._held_market = provider._requested_market = None
        provider._request_paused_until = None
        await provider.key_from_series(
            key, pd.Series(0.0001, index=[start.subtract(hours=hour) for hour in range(400, 0, -1)])
        )
        provider.highest_orig_datetime = start.subtract(hours=1)

        async def requested(error, **kwargs):
            with (
                patch.object(provider, "_request_forecast", side_effect=error) as request,
                patch.object(
                    provider_class, "_predict_ets", side_effect=lambda h, **kw: np.zeros(kw["hours"])
                ),
            ):
                await provider.update_data(force_enable=True, **kwargs)
            return request.call_count == 1

        timeout = requests.exceptions.ReadTimeout("boom")
        # An error that comes at once does not pause the requests.
        assert await requested(ValueError("schema"))
        assert await requested(timeout)
        assert not await requested(timeout)
        assert await requested(timeout, force_update=True)
        assert not await requested(timeout)
        provider._request_paused_until = to_datetime().subtract(seconds=1)
        assert await requested(timeout)
        # Without prices there is nothing to plan with.
        provider.highest_orig_datetime = None
        with pytest.raises(requests.exceptions.ReadTimeout):
            await requested(timeout)
        provider._request_paused_until = None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "provider_class, key",
        [
            (ElecPriceEnergyCharts, "elecprice_marketprice_raw_wh"),
            (FeedInTariffEnergyCharts, "feed_in_tariff_raw_wh"),
        ],
    )
    async def test_update_after_an_outage_replaces_the_missed_days(
        self, config_eos, provider_class, key
    ):
        start = to_datetime("2024-12-10 00:00:00")
        get_ems().set_start_datetime(start)
        provider = provider_class()
        provider._db_reset_state()
        provider._held_market = provider._requested_market = None
        provider._request_paused_until = None
        last_original = start.subtract(days=3)
        # The missed days hold extrapolated values.
        history = pd.date_range(start=start.subtract(days=35), end=start, freq="1h")
        await provider.key_from_series(key, pd.Series(0.0001, index=history))
        provider.highest_orig_datetime = last_original

        def published(start_date, **kwargs):
            first = int(to_datetime(start_date).timestamp())
            unix_seconds = list(range(first, int(start.add(days=1).timestamp()), 3600))
            return EnergyChartsElecPrice(
                license_info="",
                unix_seconds=unix_seconds,
                price=[200.0] * len(unix_seconds),
                unit="EUR/MWh",
                deprecated=False,
            )

        with (
            patch.object(provider, "_request_forecast", side_effect=published) as request,
            patch.object(
                provider_class, "_predict_ets", side_effect=lambda h, **kw: np.zeros(kw["hours"])
            ),
        ):
            await provider._update_data(force_update=False)

        assert request.call_args.kwargs["start_date"] == last_original.format("YYYY-MM-DD")
        missed = await provider.key_to_raw_series(
            key=key, start_datetime=last_original.add(hours=1), end_datetime=start
        )
        assert missed.to_numpy() == pytest.approx(200.0 / 1_000_000)
