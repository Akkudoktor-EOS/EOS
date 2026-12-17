"""Avoided CO2 of the energy the home supplied itself instead of drawing it from the grid.

Every kilowatt-hour from the own PV, directly or through the battery, replaces grid electricity.
It is valued with the CO2 intensity of the grid in that hour: the hourly mean of an optional
intensity sensor (e.g. Electricity Maps), otherwise the configured fixed factor. Battery energy
that was charged from the grid avoids nothing. Feed-in is not credited.
"""
from ..sdk.values import number

# Accepted intensity readings in g CO2-eq per kWh; anything else is a faulty reading.
INTENSITY_RANGE = (0., 3000.)


def own_kwh(amount):
    """PV and PV-charged battery energy of one consumer amount."""
    sources = (amount or {}).get('sources') or {}
    pv = number((sources.get('pv') or {}).get('kwh')) or 0.
    battery = sources.get('battery') or {}
    stored = (number(battery.get('kwh')) or 0.) - (number(battery.get('grid_kwh')) or 0.)
    return max(0., pv) + max(0., stored)


def intensity(value):
    """A plausible intensity reading in g/kWh, or None."""
    value = number(value)
    return value if value is not None and INTENSITY_RANGE[0] <= value <= INTENSITY_RANGE[1] else None


def summary(own_by_hour, intensities, factor_g):
    """Avoided grid energy and CO2 of a period.

    ``own_by_hour`` maps the hour (epoch seconds) to the self-supplied kWh, ``intensities`` the
    hour to its mean measured intensity. ``measured_share`` is the part of the energy valued
    with a measured intensity; the rest uses the fixed factor.
    """
    total = measured = grams = 0.
    for hour, kwh in own_by_hour.items():
        if kwh <= 0:
            continue
        value = intensities.get(hour)
        total += kwh
        if value is not None:
            measured += kwh
            grams += kwh * value
        else:
            grams += kwh * factor_g
    return {'avoided_kwh': total, 'avoided_kg': grams / 1000, 'factor_g': factor_g,
            'measured_share': measured / total if total > 0 else None,
            'average_g': grams / total if total > 0 else None}
