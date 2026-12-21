"""Provide native quarter-hour feed-in prices from the Tibber API."""

from asyncio import to_thread
from datetime import datetime
from typing import Optional

import numpy as np
import pandas as pd
import requests
from loguru import logger

from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.prediction.elecpricetibber import (
    TIBBER_GRAPHQL_URL,
    TIBBER_PRICE_QUERY_QUARTER_HOURLY,
    ElecPriceTibber,
    TibberGraphQLResponse,
    TibberPricePoint,
)
from akkudoktoreos.prediction.feedintariffabc import FeedInTariffProvider
from akkudoktoreos.prediction.predictionabc import cache_request
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration


class FeedInTariffTibberCommonSettings(SettingsBaseModel):
    """Settings for the Tibber feed-in tariff provider.

    Authentication is shared with ``elecprice.tibber`` so the access token and
    home id do not have to be configured twice.
    """


class FeedInTariffTibber(FeedInTariffProvider):
    """Use Tibber's native quarter-hour energy component as feed-in price.

    Tibber documents ``energy`` as the spot-price component. Unlike the
    end-customer ``total`` component it excludes taxes. It is stored as
    ``feed_in_tariff_raw_wh``; ElecFee feed-in fees then give ``feed_in_tariff_wh``.
    """

    highest_orig_datetime: Optional[datetime] = None

    @classmethod
    def provider_id(cls) -> str:
        """Return the unique provider identifier."""
        return "FeedInTariffTibber"

    def historic_hours_min(self) -> int:
        """Keep enough history for seasonal price extrapolation."""
        return 24 * 35

    @cache_request("elecprice/tibber/access_token")
    def _request_forecast(self) -> TibberGraphQLResponse:
        """Request strictly quarter-hourly Tibber prices.

        Unlike the electricity-price provider, this provider deliberately has
        no hourly fallback because it promises a native 15-minute signal.
        """
        access_token = self.config.elecprice.tibber.access_token
        if not access_token:
            raise ValueError("Tibber access_token is required")

        response = requests.post(
            TIBBER_GRAPHQL_URL,
            json={"query": TIBBER_PRICE_QUERY_QUARTER_HOURLY},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        logger.debug("Response from Tibber GraphQL API for feed-in tariff: {}", response)
        response.raise_for_status()
        tibber_data = ElecPriceTibber._validate_data(response.content)
        self.update_datetime = to_datetime(in_timezone=self.config.general.timezone)
        return tibber_data

    def _check_resolution(self, response: TibberGraphQLResponse) -> None:
        """Reject a response whose current prices are not native quarter-hour prices.

        Each published day is checked on its own: the history has many more points and may
        have another resolution.

        Args:
            response: Validated Tibber response.

        Raises:
            ValueError: If a published day has another spacing than 15 minutes.
        """
        tibber = ElecPriceTibber()
        subscription = tibber._select_home(response).currentSubscription
        if subscription is None or subscription.priceInfo is None:
            return
        for points in (subscription.priceInfo.today, subscription.priceInfo.tomorrow):
            if len(points) < 2:
                continue
            index = [to_datetime(point.startsAt, in_timezone="UTC") for point in points]
            resolution_seconds = self._resolution_seconds(pd.Series(0.0, index=index))
            if resolution_seconds != 900:
                raise ValueError(
                    "FeedInTariffTibber requires native 15-minute prices; "
                    f"received {resolution_seconds}-second intervals"
                )

    def _price_points(self, response: TibberGraphQLResponse) -> list[TibberPricePoint]:
        """Collect historical, today, and tomorrow price points."""
        tibber = ElecPriceTibber()
        home = tibber._select_home(response)
        subscription = home.currentSubscription
        if subscription is None:
            raise ValueError("Tibber home has no current subscription")

        points: list[TibberPricePoint] = []
        if subscription.priceInfoRange is not None:
            points.extend(subscription.priceInfoRange.nodes)
        if subscription.priceInfo is not None:
            points.extend(subscription.priceInfo.today)
            points.extend(subscription.priceInfo.tomorrow)
            if not subscription.priceInfo.tomorrow:
                logger.warning("Tibber tomorrow prices not available yet")
        return points

    def _parse_data(self, response: TibberGraphQLResponse) -> pd.Series:
        """Convert Tibber's EUR/kWh spot-price component to EUR/Wh."""
        series = pd.Series(dtype=float)
        for point in self._price_points(response):
            if point.energy is None:
                raise ValueError("Tibber response does not contain the energy price component")
            timestamp = to_datetime(point.startsAt, in_timezone=self.config.general.timezone)
            series.loc[(timestamp,)] = point.energy / 1000.0

        if series.empty:
            raise ValueError("Tibber response contains no feed-in price points")
        return ElecPriceTibber()._normalize_series(series)

    async def _update_data(self, force_update: Optional[bool] = False) -> None:
        """Store native 15-minute values and forecast missing horizon slots."""
        if not self.ems_start_datetime:
            raise ValueError(f"Start DateTime not set: {self.ems_start_datetime}")

        gross_start_datetime = self.ems_start_datetime
        try:
            data = await self._run_request(self._request_forecast, force_update=force_update)
            self._check_resolution(data)
            series = self._parse_data(data)
            resolution_seconds = ElecPriceTibber()._resolution_seconds(series)
            if resolution_seconds != 900:
                raise ValueError(
                    "FeedInTariffTibber requires native 15-minute prices; "
                    f"received {resolution_seconds}-second intervals"
                )
            self.highest_orig_datetime = to_datetime(
                series.index.max(), in_timezone=self.config.general.timezone
            )
            await self.key_from_series("feed_in_tariff_raw_wh", series)
            gross_start_datetime = min(gross_start_datetime, series.index.min())
        except Exception as exc:
            if self.highest_orig_datetime is None:
                raise
            logger.warning(
                "Tibber feed-in tariff update failed ({}); retaining existing 15-minute data.",
                exc,
            )

        if self.highest_orig_datetime is None:
            raise ValueError("Highest original datetime not available")

        interval_seconds = 900
        history = np.asarray(
            await self.key_to_array(
                key="feed_in_tariff_raw_wh",
                # The end is exclusive: include the last published slot.
                end_datetime=to_datetime(self.highest_orig_datetime).add(seconds=interval_seconds),
                interval=to_duration(f"{interval_seconds} seconds"),
                fill_method="linear",
            ),
            dtype=np.float64,
        )
        # Negative after an outage: the forecast also has to bridge the slots between the last
        # known price and the start.
        covered_slots = (
            int(
                (self.highest_orig_datetime - self.ems_start_datetime).total_seconds()
                // interval_seconds
            )
            + 1
        )
        needed_slots = self.config.prediction.hours * 4 - covered_slots
        if needed_slots <= 0:
            await self._store_gross_series(
                start_datetime=gross_start_datetime,
                end_datetime=to_datetime(self.highest_orig_datetime) + to_duration("1 second"),
            )
            return

        prediction = await to_thread(
            ElecPriceTibber()._predict_missing_prices, history, slots=needed_slots, slots_per_hour=4
        )
        prediction_series = pd.Series(
            data=prediction,
            index=[
                self.highest_orig_datetime + to_duration(f"{(i + 1) * interval_seconds} seconds")
                for i in range(len(prediction))
            ],
        )
        await self.key_from_series("feed_in_tariff_raw_wh", prediction_series)
        await self._store_gross_series(
            start_datetime=gross_start_datetime,
            end_datetime=prediction_series.index.max() + to_duration("1 second"),
        )
