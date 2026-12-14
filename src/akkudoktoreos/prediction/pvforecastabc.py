"""Abstract and base classes for pvforecast predictions.

Notes:
    - Ensure appropriate API keys or configurations are set up if required by external data sources.
"""

from abc import abstractmethod
from itertools import pairwise
from typing import Generic, List, Optional, TypeVar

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

    async def _drop_off_grid_records(self, date_times: list[DateTime]) -> None:
        """Remove the stored records that a new forecast with another time grid makes obsolete.

        The planning infers the slot length from all stored timestamps, also from those
        without a value. Records of an earlier forecast between the slots of the new one
        would make it look incomplete.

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
        for stamp in sorted(old.difference(new)):
            if (stamp - new[0]) % slot:
                start = to_datetime(stamp, in_timezone="UTC")
                await self.delete_by_datetime(start, start + to_duration("1 second"))
