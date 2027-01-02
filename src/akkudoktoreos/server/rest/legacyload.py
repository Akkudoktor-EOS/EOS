"""Load forecast of the deprecated `/gesamtlast` and `/gesamtlast_simple` endpoints.

The requests carry their own yearly consumption and measurements. The forecast is calculated from
them alone, so a request changes neither the configuration nor the forecast EOS plans with.
"""

from typing import Iterable

import numpy as np

from akkudoktoreos.core.coreabc import get_config
from akkudoktoreos.prediction.loadakkudoktor import (
    LOAD_ADJUSTMENT_DEFAULT_DAYS,
    LOAD_ADJUSTMENT_STALE_DAYS,
    robust_mean_difference,
)
from akkudoktoreos.utils.datetimeutil import DateTime, compare_datetimes


def _adjustment(
    mean_power_w: np.ndarray, hourly_energy_kwh: Iterable[tuple[DateTime, float]], now: DateTime
) -> np.ndarray:
    """Return by how much the measured load differs from the profile [W].

    It is calculated like the one of the prediction provider `LoadAkkudoktorAdjusted` with its
    default period: from the last 28 days, recent days with a higher weight, without the lowest
    and the highest difference of an hour that has at least five.

    Args:
        mean_power_w (np.ndarray): The load profile by day of the year and hour [W].
        hourly_energy_kwh (Iterable[tuple[DateTime, float]]): Start and energy [kWh] of the hours.
        now (DateTime): The time of the request.

    Returns:
        np.ndarray: The difference by kind of day (0: working day, 1: weekend) and hour.
    """
    # Key by the instant: an hour that is given twice keeps its last value.
    hours = {start.timestamp(): (start, energy) for start, energy in hourly_energy_kwh}
    difference = np.zeros((2, 24))
    if not hours:
        return difference
    end = hours[max(hours)][0].start_of("hour").add(hours=1)
    if compare_datetimes(end.add(days=LOAD_ADJUSTMENT_STALE_DAYS), now).lt:
        return difference  # It says nothing about the current load
    first = end.subtract(days=LOAD_ADJUSTMENT_DEFAULT_DAYS)
    samples: list[list[list[tuple[float, float]]]] = [[[] for _ in range(24)] for _ in range(2)]
    for start, energy in hours.values():
        if compare_datetimes(start, first).lt:
            continue
        weight = 1 / ((end - start).days + 1)
        kind = int(start.day_of_week >= 5)
        profile = mean_power_w[start.day_of_year - 1, start.hour]
        samples[kind][start.hour].append((energy * 1000 - profile, weight))
    for kind, hourly_samples in enumerate(samples):
        for hour, differences in enumerate(hourly_samples):
            difference[kind, hour] = robust_mean_difference(differences)
    return difference


def legacy_load_forecast(
    year_energy_kwh: float,
    start_datetime: DateTime,
    end_datetime: DateTime,
    now: DateTime,
    hourly_energy_kwh: Iterable[tuple[DateTime, float]] = (),
) -> list[float]:
    """Return the load forecast of the Akkudoktor load profile in hourly steps [W].

    Args:
        year_energy_kwh (float): Yearly energy consumption [kWh].
        start_datetime (DateTime): Start of the forecast in the time zone of the location.
        end_datetime (DateTime): End of the forecast (exclusive).
        now (DateTime): The time of the request.
        hourly_energy_kwh (Iterable[tuple[DateTime, float]]): Start, in the time zone of the
            location, and energy [kWh] of measured hours to adjust the forecast by.

    Returns:
        list[float]: The mean load of every hour [W].
    """
    with np.load(get_config().package_root_path / "data/load_profiles.npz") as profiles:
        mean_power_w = profiles["yearly_profiles"] * year_energy_kwh * 1000
    adjustment = _adjustment(mean_power_w, hourly_energy_kwh, now)
    forecast: list[float] = []
    hour = start_datetime
    while compare_datetimes(hour, end_datetime).lt:
        power_w = mean_power_w[hour.day_of_year - 1, hour.hour]
        power_w += adjustment[int(hour.day_of_week >= 5), hour.hour]
        forecast.append(max(0.0, float(power_w)))
        hour = hour.add(hours=1)
    return forecast
