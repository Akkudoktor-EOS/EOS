"""Shared base for price-like predictions (electricity price, feed-in tariff)."""

from abc import abstractmethod
from typing import Generic, Optional, cast

import numpy as np
import pandas as pd
import requests
from loguru import logger
from pydantic import PrivateAttr

from akkudoktoreos.core.coreabc import PredictionMixin
from akkudoktoreos.core.dataabc import DataRecordT
from akkudoktoreos.prediction.predictionabc import PredictionProvider
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    compare_datetimes,
    to_datetime,
    to_duration,
)

# Wait before the next request after a source did not answer. One update with all attempts may
# block a run for minutes.
REQUEST_PAUSE = to_duration("15 minutes")

# Grid the fees are applied on when the raw prices are coarser: the shortest fee interval.
FEE_INTERVAL = pd.Timedelta(minutes=15)


class PricePredictionProviderBase(
    PredictionMixin, PredictionProvider[DataRecordT], Generic[DataRecordT]
):
    """Common forecasting + fee-application logic shared by price-like providers.

    Subclasses must supply the raw/gross record keys, the fee keys to pull from
    the prediction store, and the formula that combines raw price + fees.
    """

    # Market (e.g. bidding zone) of the stored prices, and of the last prices requested by the
    # provider itself. Kept in memory only: after a restart a provider with a retained history
    # requests its full history again (``highest_orig_datetime`` is unset) and overwrites it.
    _held_market: Optional[str] = PrivateAttr(default=None)
    _requested_market: Optional[str] = PrivateAttr(default=None)

    _request_paused_until: Optional[DateTime] = PrivateAttr(default=None)

    # --- source outage ----------------------------------------------------

    def _pause_requests(self, exc: Exception) -> None:
        """Pause the requests if the source did not answer. Other errors are cheap to repeat."""
        if isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
            self._request_paused_until = to_datetime() + REQUEST_PAUSE

    def _requests_paused(self) -> bool:
        """Whether the source did not answer a short time ago."""
        return (
            self._request_paused_until is not None
            and compare_datetimes(to_datetime(), self._request_paused_until).lt
        )

    # --- identity hooks -------------------------------------------------

    @property
    def _fills_gaps(self) -> bool:
        """Whether the gross series carries the last raw price across missing raw slots.

        Providers that only serve published prices return False: a missing slot then has
        no gross price either, and the planning sees the gap. Their prices are published in
        `FEE_INTERVAL` slots, a longer spacing is always a gap.
        """
        return True

    @property
    @abstractmethod
    def _raw_key(self) -> str:
        """Record key holding the fee-free raw series."""

    @property
    @abstractmethod
    def _gross_key(self) -> str:
        """Record key to write the fee-inclusive series to."""

    @property
    @abstractmethod
    def _fee_keys(self) -> list[str]:
        """Prediction keys to fetch for fee computation."""

    @abstractmethod
    def _compute_gross(self, raw_amt_wh: pd.Series, df_fee: pd.DataFrame) -> pd.Series:
        """Combine the raw series with the fetched fee dataframe."""

    # --- market identity --------------------------------------------------

    def _holds_other_market(self, market: str) -> bool:
        """Whether the stored prices are known to belong to another market."""
        return self._held_market is not None and self._held_market != market

    async def _drop_other_market(self, market: str) -> bool:
        """Drop the prices of the previous market after a change of the settings.

        The retained history is sufficient by its timestamps only. Without this the prices
        of the previous bidding zone stay active and train the forecast of the new one.

        Args:
            market: Identity of the configured market, e.g. the bidding zone.

        Returns:
            True if prices of another market are or were held, or were the last ones requested.
            They have to be requested again with ``force_update``, as the request cache keeps
            the response for the previous settings for a while. `_market_updated` ends this
            state.
        """
        if not self._holds_other_market(market):
            return self._requested_market not in (None, market)
        logger.info(
            "{}: market changed from {} to {}, dropping the retained prices",
            self.provider_id(),
            self._held_market,
            market,
        )
        for key in (self._raw_key, self._gross_key):
            await self.key_delete_by_datetime(key)
        # Declared as a field by the providers with a retained history only; mirrored prices
        # have none.
        if "highest_orig_datetime" in type(self).model_fields:
            setattr(self, "highest_orig_datetime", None)
        return True

    def _market_updated(self, market: str, requested: bool = True) -> None:
        """Remember the market of the stored prices.

        Args:
            market: Identity of the market.
            requested: Whether the provider requested the prices itself. Otherwise its request
                cache may still hold the prices of another market.
        """
        self._held_market = market
        if requested:
            self._requested_market = market

    # --- forecasting helpers (verbatim, shared) --------------------------

    def _resolution_seconds(self, series: pd.Series) -> int:
        """Infer the native slot size in seconds from the series timestamps.

        Uses the median of the timestamp differences so that a single outlier gap does
        not distort the result. Falls back to hourly (3600 s) when fewer than two
        timestamps are available.
        """
        if len(series) < 2:
            return 3600
        index = pd.DatetimeIndex(series.sort_index().index).drop_duplicates()
        deltas = index.to_series().diff().dropna().dt.total_seconds()
        deltas = deltas[deltas > 0].tail(96)
        if deltas.empty:
            return 3600
        resolution = int(round(float(deltas.median())))
        return resolution if resolution > 0 and 3600 % resolution == 0 else 3600

    def _cap_outliers(self, data: np.ndarray, sigma: int = 2) -> np.ndarray:
        """Clip extreme values in a price history to a range around the mean.

        Values further than ``sigma`` standard deviations from the mean are clipped
        to the corresponding bound. Used to keep single-point spikes (e.g. negative
        price events or data glitches) from dominating seasonal decomposition or a
        median fallback.

        Args:
            data: The raw price history to clip.
            sigma: Number of standard deviations from the mean to allow before
                clipping. Defaults to 2.

        Returns:
            A copy of ``data`` with outliers clipped to ``[mean - sigma * std,
            mean + sigma * std]``.
        """
        mean = data.mean()
        std = data.std()
        lower_bound = mean - sigma * std
        upper_bound = mean + sigma * std
        return data.clip(min=lower_bound, max=upper_bound)

    def _predict_ets(self, history: np.ndarray, seasonal_periods: int, hours: int) -> np.ndarray:
        """Forecast future prices with additive Exponential Smoothing (ETS).

        Fits a Holt-Winters model with an additive seasonal component to the
        outlier-capped history and forecasts the requested number of hours ahead.

        Args:
            history: Historical price values, ordered oldest to newest.
            seasonal_periods: Length of one seasonal cycle in the same unit as
                ``history`` (e.g. 24 for daily seasonality, 168 for weekly
                seasonality on hourly data).
            hours: Number of hours to forecast beyond the end of ``history``.

        Returns:
            An array of ``hours`` forecasted values.

        Raises:
            ValueError: If ``history`` has fewer than ``2 * seasonal_periods``
                observations, which ETS needs to reliably estimate the seasonal
                component.
        """
        required_observations = 2 * seasonal_periods
        if len(history) < required_observations:
            raise ValueError(
                f"Not enough history for ETS with seasonal_periods="
                f"{seasonal_periods}: got {len(history)}, "
                f"need at least {required_observations}"
            )
        # statsmodels is only needed for this fallback forecast; import it on use.
        from statsmodels.tsa.holtwinters import ExponentialSmoothing

        clean_history = self._cap_outliers(history)
        model = ExponentialSmoothing(
            clean_history, seasonal="add", seasonal_periods=seasonal_periods
        ).fit()
        return model.forecast(hours)

    def _predict_median(self, history: np.ndarray, hours: int) -> np.ndarray:
        """Forecast future prices as a constant equal to the historical median.

        Fallback used when there isn't enough history for a seasonal ETS forecast.

        Args:
            history: Historical price values, ordered oldest to newest.
            hours: Number of hours to forecast.

        Returns:
            An array of ``hours`` values, all equal to the median of the
            outlier-capped history.
        """
        clean_history = self._cap_outliers(history)
        return np.full(hours, np.median(clean_history))

    def _predict(self, history: np.ndarray, hours: int, slots_per_hour: int = 1) -> np.ndarray:
        """Forecast future prices, choosing seasonality by available history length.

        Uses weekly-seasonal ETS if there's enough history for it, falls back to
        daily-seasonal ETS with less, and to a constant median with too little
        history for either.

        Args:
            history: Historical price values, ordered oldest to newest.
            hours: Number of forecast steps to produce, at the resolution implied
                by ``slots_per_hour`` (despite the name, not necessarily clock hours).
            slots_per_hour: Number of samples per hour in ``history`` (e.g. 4 for
                15-minute data). Scales the seasonal period so a "week" or "day"
                still spans the right number of samples at sub-hourly resolution.
                Defaults to 1 (hourly data).

        Returns:
            An array of ``hours`` forecasted values.

        Raises:
            ValueError: If ``history`` is empty.
        """
        weekly_periods = 168 * slots_per_hour
        daily_periods = 24 * slots_per_hour
        history_length = len(history)
        if history_length >= 2 * weekly_periods:
            return self._predict_ets(history, seasonal_periods=weekly_periods, hours=hours)
        elif history_length >= 2 * daily_periods:
            return self._predict_ets(history, seasonal_periods=daily_periods, hours=hours)
        elif history_length > 0:
            logger.warning(
                "Using median fallback to predict prices with only {} values.", len(history)
            )
            return self._predict_median(history, hours=hours)
        logger.error("No data available for prediction")
        raise ValueError("No data available")

    # --- fee application (shared plumbing, subclass supplies formula) ----

    async def _apply_fees(self, raw_price_amt_wh: pd.Series) -> pd.Series:
        """Apply fees to a raw price-like time series to produce the gross series.

        The raw series is first normalized to a strictly uniform, sorted,
        duplicate-free DatetimeIndex: a series that is coarser than 15 minutes (e.g.
        hourly prices) or not uniformly spaced is expanded to a fixed 15-minute grid
        with forward-fill, so fees that differ within an hour apply to their own
        quarter-hour. Fees are fetched from the prediction store over the resulting
        `[start, end)` window at that resolution. The fee values are then combined with the raw series
        via `_compute_gross`, which each subclass implements with its own formula
        (e.g. add-then-percent for consumption, percent-then-subtract for feed-in).

        Args:
            raw_price_amt_wh: Raw price-like series (amount/Wh), indexed by a
                timezone-aware DatetimeIndex. Excludes fees.

        Returns:
            pd.Series: Raw series with fees applied (amount/Wh), named the same
            as `raw_price_amt_wh`. If the input index was uniform with at most
            15-minute spacing, the returned index matches it; otherwise the returned
            index is the fixed 15-minute grid that also covers the last input slot.
            Missing raw slots are forward-filled, or NaN unless `_fills_gaps`.

        Raises:
            ValueError: If `raw_price_amt_wh` is empty, or has fewer than two
                entries (so no interval can be derived) and `_fills_gaps`.
            TypeError: If `raw_price_amt_wh` is not indexed by a DatetimeIndex,
                or if the derived interval is not a `pd.Timedelta`.
        """
        if raw_price_amt_wh.empty:
            raise ValueError("raw_price_amt_wh must not be empty.")
        if self._fills_gaps and len(raw_price_amt_wh.index) < 2:
            raise ValueError(
                "raw_price_amt_wh must have at least two entries to derive the interval."
            )

        # Normalize the index: sorted, unique timestamps only. Later duplicate
        # timestamps win, since they're assumed to be the more recently written value.
        index = raw_price_amt_wh.index.sort_values()
        if not isinstance(index, pd.DatetimeIndex):
            raise TypeError("raw_price_amt_wh must have a DatetimeIndex")
        index = cast(pd.DatetimeIndex, index)

        raw_price_amt_wh = raw_price_amt_wh.reindex(index)
        raw_price_amt_wh = raw_price_amt_wh[~raw_price_amt_wh.index.duplicated(keep="last")]
        index = cast(pd.DatetimeIndex, raw_price_amt_wh.index)

        # Determine whether the (deduplicated) index has a single, uniform spacing.
        diffs = index.to_series().diff().dropna().unique()
        longest_seconds = float(index.to_series().diff().dt.total_seconds().max())
        if len(diffs) != 1 or longest_seconds > FEE_INTERVAL.total_seconds():
            # Spacing is irregular (e.g. gaps or mixed resolutions) or coarser than the
            # fees: use a fixed 15-minute grid over the same period, including the whole
            # last slot, so every slot has a value before fees are fetched/applied.
            if len(diffs) != 1:
                logger.warning(
                    f"raw_price_amt_wh has non uniform spacing {diffs}; resampled to fixed "
                    "15-minutes grid "
                    + ("with forward filling gaps" if self._fills_gaps else "keeping gaps")
                )
            diff0 = FEE_INTERVAL
            if self._fills_gaps:
                # One of the last two spacings may span a missing slot.
                last_slot = min(
                    index.to_series().diff().dropna().iloc[-2:].min(), pd.Timedelta(hours=1)
                )
            else:
                # The observed spacings may all span missing slots.
                last_slot = FEE_INTERVAL
            uniform_index = pd.date_range(
                start=index[0],
                end=index[-1] + last_slot,
                freq=diff0,
                inclusive="left",
                tz=index.tz,
            )
            raw_price_amt_wh = raw_price_amt_wh.reindex(
                uniform_index,
                method="ffill",
                tolerance=None if self._fills_gaps else FEE_INTERVAL - pd.Timedelta(seconds=1),
            )
            index = uniform_index
        else:
            # Already uniform: use the single observed spacing as-is.
            diff = diffs[0]
            if not isinstance(diff, pd.Timedelta):
                raise TypeError("Expected a Timedelta")
            diff0 = diff

        # Window and resolution used to fetch fee data matching the raw series exactly.
        # end_datetime is exclusive, so it's one interval past the last raw timestamp.
        start_datetime = to_datetime(index[0].to_pydatetime())
        end_datetime = to_datetime(index[-1].to_pydatetime() + diff0.to_pytimedelta())
        interval = to_duration(f"{diff0.total_seconds()} seconds")

        # Fetch the fee series/percentages this provider needs (subclass-specific keys).
        keys = self._fee_keys
        try:
            df_fee = await self.prediction.keys_to_dataframe(
                keys=keys,
                start_datetime=start_datetime,
                end_datetime=end_datetime,
                interval=interval,
                # A fee is valid until the next one, it does not change gradually.
                fill_method="ffill",
                resample_method="mean",
                dropna=False,
                boundary="context",
                align_to_interval=True,
            )
        except KeyError:
            # No fee provider enabled/configured for these keys: treat as zero
            # fees rather than failing the whole price calculation.
            df_fee = pd.DataFrame(0.0, index=raw_price_amt_wh.index, columns=keys)

        # Guard against any boundary/resample mismatch between the fee dataframe
        # and the raw price index (e.g. missing edge timestamps) by reindexing
        # onto the raw index exactly and treating anything still missing as zero.
        df_fee = df_fee.reindex(raw_price_amt_wh.index).fillna(0.0)

        # Subclass-specific formula combining raw price and fees.
        price_amt_wh = self._compute_gross(raw_price_amt_wh, df_fee)
        price_amt_wh.name = raw_price_amt_wh.name
        return price_amt_wh

    async def _store_gross_series(
        self,
        start_datetime: DateTime | None = None,
        end_datetime: DateTime | None = None,
    ) -> None:
        """Derive the fee-inclusive series from the fee-free (raw) series.

        Recomputes the fee-inclusive series over `[start_datetime, end_datetime)`
        only, so that historic and predicted values within that window get their
        own correct time-window/weekday-specific fee amount. Deliberately bounded
        rather than covering the entire retained history, which can span years -
        callers are responsible for choosing bounds that cover every timestamp
        written or possibly affected during the current update cycle.

        Note: timestamps outside the given bounds keep whatever gross value was
        computed for them in an earlier update cycle. If the fee schedule changes
        in a way that should retroactively affect already-processed history, that
        older range needs to be explicitly recomputed (e.g. via a forced refetch),
        it will not happen automatically here.

        Args:
            start_datetime: Inclusive lower bound of the raw series to recompute.
            end_datetime: Exclusive upper bound of the raw series to recompute.
        """
        # Read back only the fee-free slice that needs recomputing...
        full_raw_series = await self.key_to_raw_series(
            key=self._raw_key, start_datetime=start_datetime, end_datetime=end_datetime
        )
        # ...apply fees to it...
        full_series_with_fees = await self._apply_fees(full_raw_series)
        # ...and persist the result under the gross key.
        await self.key_from_series(self._gross_key, full_series_with_fees)
