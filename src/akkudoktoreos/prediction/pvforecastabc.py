"""Abstract and base classes for pvforecast predictions.

Notes:
    - Ensure appropriate API keys or configurations are set up if required by external data sources.
"""

from abc import abstractmethod
from itertools import pairwise
from typing import Generic, List, Optional, TypeVar

import pandas as pd
from loguru import logger
from pydantic import Field

from akkudoktoreos.prediction.predictionabc import PredictionProvider, PredictionRecord
from akkudoktoreos.utils.datetimeutil import DateTime, to_datetime, to_duration


class PVForecastDataRecord(PredictionRecord):
    """Represents a pvforecast data record containing various pvforecast attributes at a specific datetime."""

    pvforecast_dc_power: Optional[float] = Field(
        default=None, json_schema_extra={"description": "Total DC power (W)."}
    )
    pvforecast_ac_power: Optional[float] = Field(
        default=None, json_schema_extra={"description": "Total AC power (W)."}
    )


PVForecastDataRecordT = TypeVar("PVForecastDataRecordT", bound=PVForecastDataRecord)


class PVForecastProvider(PredictionProvider[PVForecastDataRecordT], Generic[PVForecastDataRecordT]):
    """Abstract base class for pvforecast providers.

    PVForecastProvider is a thread-safe singleton, ensuring only one instance of this class is created.

    Configuration variables:
        provider (str): Prediction provider for pvforecast.

    Attributes:
        hours (int, optional): The number of hours into the future for which predictions are generated.
        historic_hours (int, optional): The number of past hours for which historical data is retained.
        latitude (float, optional): The latitude in degrees, must be within -90 to 90.
        longitude (float, optional): The longitude in degrees, must be within -180 to 180.
        start_datetime (datetime, optional): The starting datetime for predictions (inlcusive), defaults to the current datetime if unspecified.
        end_datetime (datetime, computed): The datetime representing the end of the prediction range (exclusive),
            calculated based on `start_datetime` and `hours`.
        keep_datetime (datetime, computed): The earliest datetime for retaining historical data (inclusive), calculated
            based on `start_datetime` and `historic_hours`.
    """

    # overload
    records: List[PVForecastDataRecordT] = Field(
        default_factory=list,
        json_schema_extra={"description": "List of PVForecastDataRecord records"},
    )

    @classmethod
    @abstractmethod
    def provider_id(cls) -> str:
        return "PVForecastProvider"

    def enabled(self) -> bool:
        logger.debug(
            f"PVForecastProvider ID {self.provider_id()} vs. config {self.config.pvforecast.provider}"
        )
        return self.provider_id() == self.config.pvforecast.provider

    @property
    def _measured_key(self) -> Optional[str]:
        """Record key of measured values that are stored along with the forecast, if any."""
        return None

    async def key_to_raw_series(
        self,
        key: str,
        start_datetime: Optional[DateTime] = None,
        end_datetime: Optional[DateTime] = None,
        dropna: bool = True,
    ) -> pd.Series:
        """Return the raw time series stored for a key.

        Records that hold a measured value but no forecast are no forecast slots. They are
        left out of the forecast series, as the planning infers the slot length from it.

        Args:
            key: Field name to extract from the stored records.
            start_datetime: Inclusive lower bound for timestamps.
            end_datetime: Exclusive upper bound for timestamps.
            dropna: Whether to discard records whose value is None or NaN.

        Returns:
            A pandas Series indexed by the original timestamps.

        Raises:
            KeyError: If the key does not exist.
        """
        series = await super().key_to_raw_series(key, start_datetime, end_datetime, dropna)
        if (
            dropna
            or self._measured_key is None
            or key not in ("pvforecast_ac_power", "pvforecast_dc_power")
        ):
            return series
        measured = await super().key_to_raw_series(self._measured_key, start_datetime, end_datetime)
        return series[series.notna() | ~series.index.isin(measured.index)]

    async def _drop_off_grid_records(self, date_times: list[DateTime]) -> None:
        """Remove the stored records that a new forecast with another time grid makes obsolete.

        The planning infers the slot length from all stored timestamps, also from those
        without a value. Records of an earlier forecast between the slots of the new one
        would make it look incomplete. Measured values stay, only the forecast values of
        their records are removed.

        Args:
            date_times: Date-times of the new forecast.
        """
        new = sorted({int(date_time.timestamp()) for date_time in date_times})
        if len(new) < 2:
            return
        stored = await self.key_to_raw_series("pvforecast_ac_power", dropna=False)
        old = {int(stamp.timestamp()) for stamp in stored.index}
        slot = min([3600, *(right - left for left, right in pairwise(new))])
        stamps = sorted(old.union(new))
        if all(right - left >= slot for left, right in pairwise(stamps)):
            return
        measured: set[int] = set()
        if self._measured_key is not None:
            measured_series = await self.key_to_raw_series(self._measured_key)
            measured = {int(stamp.timestamp()) for stamp in measured_series.index}
        forecast_keys = set(self.record_keys_writable) - {"date_time", self._measured_key}
        for stamp in sorted(old.difference(new)):
            if not (stamp - new[0]) % slot:
                continue
            start = to_datetime(stamp, in_timezone="UTC")
            end = start + to_duration("1 second")
            if stamp in measured:
                for key in forecast_keys:
                    await self.key_delete_by_datetime(key, start, end)
            else:
                await self.delete_by_datetime(start, end)
