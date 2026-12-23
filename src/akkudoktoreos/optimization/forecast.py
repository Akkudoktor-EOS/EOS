"""Forecast coverage and reading interval averages without filling gaps."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Any

import numpy as np
import pandas as pd

from akkudoktoreos.utils.datetimeutil import DateTime, Duration

# A stored value is valid for one hour at most.
MAX_VALIDITY_SECONDS = 3600.0

# Number of following distances that must be at least as long before a longer distance counts
# as a new time grid instead of a gap.
GRID_CHANGE_DISTANCES = 4


def _validity_seconds(stamps: np.ndarray, record_stamps: np.ndarray) -> np.ndarray:
    """Return how long each stored value is valid, at most until the next one.

    A series can change its time grid, for example when an import switches from 15 minutes to
    one hour, so the validity is determined locally: the distance to the next value counts if
    it is not longer than the validity before, or if the following distances confirm it as the
    new time grid. Any other longer distance is a gap, and the value keeps the validity before.

    A record without a value either belongs to another key or marks a missing value. Until the
    distances between the values confirm a time grid, it is taken as the latter.

    Args:
        stamps: Ascending unique timestamps [s] of the stored values.
        record_stamps: The same for all records, also those without a value.

    Returns:
        Validity [s] of each value.
    """
    validity = np.empty(len(stamps))
    distances = np.diff(stamps)
    following_records = record_stamps[record_stamps > stamps[0]]
    current = min([MAX_VALIDITY_SECONDS, *distances[:GRID_CHANGE_DISTANCES]])
    if len(following_records):
        current = min(current, float(following_records[0] - stamps[0]))
    for position, distance in enumerate(distances):
        following = distances[position : position + GRID_CHANGE_DISTANCES]
        shortest = float(np.min(following)) if len(following) == GRID_CHANGE_DISTANCES else 0.0
        # The tolerance covers the float rounding of timestamps with a fraction of a second.
        if distance <= max(current, shortest) + 1e-3:
            current = float(distance)
        validity[position] = current
    validity[-1] = current
    return np.minimum(validity, MAX_VALIDITY_SECONDS)


@dataclass(frozen=True)
class ForecastCoverageWindow:
    """Requested slots and valid counts per series in one forecast window."""

    requested_slots: int
    pv: int
    load: int
    import_price: int
    feed_in_tariff: int


@dataclass(frozen=True)
class ForecastCoverage:
    """Coverage of the control horizon and the requested forecast tail."""

    control: ForecastCoverageWindow
    tail: ForecastCoverageWindow


class ForecastCoverageError(ValueError):
    """Unusable forecasts within the control horizon."""

    def __init__(self, message: str, count_coverage: Callable[[], ForecastCoverage]) -> None:
        super().__init__(message)
        self._count_coverage = count_coverage

    @cached_property
    def coverage(self) -> ForecastCoverage:
        """Count coverage when requested by diagnostics."""
        return self._count_coverage()


async def bounded_forecast_array(
    prediction: Any,
    *,
    key: str,
    start_datetime: DateTime,
    end_datetime: DateTime,
    interval: Duration,
) -> np.ndarray:
    """Integrate stored interval averages only across completely covered target slots.

    Source timestamps are interval starts. Infer the validity of each value from the
    distances around it, capped at one hour. A missing source interval, explicit NaN or the
    end of the available forecast remains missing. UTC elapsed time handles DST transitions.
    The returned values retain the input units; callers convert W to slot Wh once.
    """
    seconds = int(interval.total_seconds())
    start = start_datetime.timestamp()
    end = end_datetime.timestamp()
    if seconds <= 0 or end <= start or (end - start) % seconds:
        raise ValueError("Forecast bounds must contain a positive whole number of slots.")
    result = np.full(int((end - start) / seconds), np.nan)
    try:
        series = await prediction.key_to_raw_series(key=key, dropna=False)
    except KeyError:
        return result
    series = pd.to_numeric(series, errors="coerce").sort_index()
    series = series[~series.index.duplicated(keep="last")]
    values = series.to_numpy(dtype=float)
    finite = np.isfinite(values)
    if not finite.any():
        return result
    record_stamps = pd.to_datetime(series.index, utc=True).as_unit("ns").asi8 / 1e9
    stamps, values = record_stamps[finite], values[finite]
    validity = _validity_seconds(stamps, record_stamps)
    for slot in range(len(result)):
        left = start + slot * seconds
        right = left + seconds
        position = max(0, int(np.searchsorted(stamps, left, side="right")) - 1)
        covered = 0.0
        weighted = 0.0
        while position < len(stamps) and stamps[position] < right:
            source_end = stamps[position] + validity[position]
            if position + 1 < len(stamps):
                source_end = min(source_end, stamps[position + 1])
            overlap = max(0.0, min(right, source_end) - max(left, stamps[position]))
            if overlap:
                covered += overlap
                weighted += (overlap / seconds) * values[position]
            position += 1
        if abs(covered - seconds) < 1e-6:
            result[slot] = weighted
    return result
