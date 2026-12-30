"""Provide feed-in tariff data from Akkudoktor market prices."""

import time
from asyncio import to_thread
from datetime import datetime
from typing import Optional

import numpy as np
import pandas as pd
import requests
from loguru import logger

from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.prediction.elecpriceakkudoktor import (
    AkkudoktorElecPrice,
    ElecPriceAkkudoktor,
)
from akkudoktoreos.prediction.feedintariffabc import FeedInTariffProvider
from akkudoktoreos.prediction.predictionabc import cache_request
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration


class FeedInTariffAkkudoktorCommonSettings(SettingsBaseModel):
    """Settings for the Akkudoktor feed-in tariff provider.

    The public Akkudoktor price endpoint only needs the timezone already
    configured in ``general.timezone``, so no provider-specific values are
    currently required.
    """


class FeedInTariffAkkudoktor(FeedInTariffProvider):
    """Use raw Akkudoktor day-ahead market prices as feed-in tariff data.

    The upstream aWATTar endpoint currently supplies hourly values. EOS stores
    those source values unchanged; consumers requesting a shorter interval can
    forward-fill them onto the optimization grid.

    Prices returned in EUR/MWh are converted to EUR/Wh and stored as
    ``feed_in_tariff_raw_wh``; ElecFee feed-in fees then give ``feed_in_tariff_wh``.
    """

    highest_orig_datetime: Optional[datetime] = None

    def historic_hours_min(self) -> int:
        """Keep enough history for weekly seasonal price extrapolation."""
        return 24 * 35

    @classmethod
    def provider_id(cls) -> str:
        """Return the unique provider identifier."""
        return "FeedInTariffAkkudoktor"

    @cache_request("general/timezone", "prediction/hours")
    def _request_forecast(self) -> AkkudoktorElecPrice:
        """Fetch market prices from the public Akkudoktor API."""
        if not self.ems_start_datetime:
            raise ValueError(f"Start DateTime not set: {self.ems_start_datetime}")

        start_date = to_datetime(
            self.ems_start_datetime - to_duration("35 days"), as_string="YYYY-MM-DD"
        )
        end_date = to_datetime(self.end_datetime, as_string="YYYY-MM-DD")
        timezone = self.config.general.timezone
        url = f"https://api.akkudoktor.net/prices?start={start_date}&end={end_date}&tz={timezone}"

        max_attempts = 3
        last_exc: Optional[Exception] = None
        for attempt in range(1, max_attempts + 1):
            try:
                response = requests.get(url, timeout=(5, 20))
                logger.debug("Response from {}: {}", url, response)
                response.raise_for_status()
                data = ElecPriceAkkudoktor._validate_data(response.content)
                self.update_datetime = to_datetime(in_timezone=timezone)
                return data
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
                last_exc = exc
                logger.warning(
                    "Akkudoktor feed-in tariff request attempt {}/{} failed: {}",
                    attempt,
                    max_attempts,
                    exc,
                )
                if attempt < max_attempts:
                    time.sleep(2 * attempt)

        raise last_exc  # type: ignore[misc]

    def _parse_data(self, data: AkkudoktorElecPrice) -> pd.Series:
        """Convert raw EUR/MWh values to a timezone-aware EUR/Wh series."""
        series = pd.Series(dtype=float)
        for value in data.values:
            timestamp = to_datetime(value.start, in_timezone=self.config.general.timezone)
            series.loc[(timestamp,)] = value.marketprice / 1_000_000
        return series

    async def _update_data(self, force_update: Optional[bool] = False) -> None:
        """Update raw prices and extrapolate any missing horizon values."""
        if not self.ems_start_datetime:
            raise ValueError(f"Start DateTime not set: {self.ems_start_datetime}")

        gross_start_datetime = self.ems_start_datetime
        try:
            data = await self._run_request(self._request_forecast, force_update=force_update)
            series = self._parse_data(data)
            if series.empty:
                raise ValueError("No Akkudoktor feed-in tariff data available")
            self.highest_orig_datetime = to_datetime(
                series.index.max(), in_timezone=self.config.general.timezone
            )
            await self.key_from_series("feed_in_tariff_raw_wh", series)
            gross_start_datetime = min(gross_start_datetime, series.index.min())
        except Exception as exc:
            if self.highest_orig_datetime is None:
                raise
            logger.warning(
                "Akkudoktor feed-in tariff update failed ({}); retaining existing data.",
                exc,
            )

        if self.highest_orig_datetime is None:
            raise ValueError("Highest original datetime not available")

        history = np.asarray(
            await self.key_to_array(
                key="feed_in_tariff_raw_wh",
                # The end is exclusive: include the last published slot.
                end_datetime=to_datetime(self.highest_orig_datetime).add(hours=1),
                fill_method="linear",
            ),
            dtype=np.float64,
        )
        # Negative after an outage: the forecast also has to bridge the hours between the last
        # known price and the start.
        covered_hours = (
            int((self.highest_orig_datetime - self.ems_start_datetime).total_seconds() // 3600) + 1
        )
        needed_hours = self.config.prediction.hours - covered_hours
        if needed_hours <= 0:
            await self._store_gross_series(
                start_datetime=gross_start_datetime,
                end_datetime=to_datetime(self.highest_orig_datetime) + to_duration("1 second"),
            )
            return

        prediction = await to_thread(self._predict, history, needed_hours)

        prediction_series = pd.Series(
            data=prediction,
            index=[
                self.highest_orig_datetime + to_duration(f"{i + 1} hours")
                for i in range(len(prediction))
            ],
        )
        await self.key_from_series("feed_in_tariff_raw_wh", prediction_series)
        await self._store_gross_series(
            start_datetime=gross_start_datetime,
            end_datetime=prediction_series.index.max() + to_duration("1 second"),
        )
