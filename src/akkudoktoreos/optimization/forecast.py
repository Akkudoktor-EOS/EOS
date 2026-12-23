"""Forecast coverage and reading interval averages without filling gaps."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Any

import numpy as np
import pandas as pd

from akkudoktoreos.utils.datetimeutil import DateTime, Duration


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

    Source timestamps are interval starts. Infer their smallest positive cadence,
    capped at one hour. A missing source interval, explicit NaN or the end of the
    available forecast remains missing. UTC elapsed time handles DST transitions.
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
    if series.empty:
        return result
    series = pd.to_numeric(series, errors="coerce").sort_index()
    series = series[~series.index.duplicated(keep="last")]
    stamps = pd.to_datetime(series.index, utc=True).as_unit("ns").asi8 / 1e9
    values = series.to_numpy(dtype=float)
    differences = np.diff(stamps)
    cadence = min(3600.0, float(np.min(differences))) if len(differences) else 3600.0
    for slot in range(len(result)):
        left = start + slot * seconds
        right = left + seconds
        position = max(0, int(np.searchsorted(stamps, left, side="right")) - 1)
        covered = 0.0
        weighted = 0.0
        while position < len(stamps) and stamps[position] < right:
            source_end = stamps[position] + cadence
            if position + 1 < len(stamps):
                source_end = min(source_end, stamps[position + 1])
            overlap = max(0.0, min(right, source_end) - max(left, stamps[position]))
            if overlap and np.isfinite(values[position]):
                covered += overlap
                weighted += (overlap / seconds) * values[position]
            position += 1
        if abs(covered - seconds) < 1e-6:
            result[slot] = weighted
    return result
