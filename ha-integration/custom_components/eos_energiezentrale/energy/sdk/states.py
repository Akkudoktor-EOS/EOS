"""Home Assistant state rows as plain mappings: entity ids, fresh readings and report times."""
import re

from .values import instant, number

PV_IDLE_MAX_AGE_S = 12 * 3600
ENTITY = re.compile(r"[a-z_]+\.[a-z0-9_]+\Z")


def measurement_max_age(kind, value, max_age, unit='W'):
    """Allow overnight PV noise up to 2 W, after normalizing the sensor unit."""
    if kind != 'solar' or max_age is None:
        return max_age
    numeric = number(value)
    scale = {'W': 1, 'kW': 1000}.get(unit) if isinstance(unit, str) else None
    near_zero = numeric is not None and scale is not None and 0 <= numeric * scale <= 2
    return PV_IDLE_MAX_AGE_S if near_zero else max_age


def reading(states, entity, now, kind, max_age=None):
    row = states.get(entity, {})
    value = number(row.get("state"))
    unit = row.get("attributes", {}).get("unit_of_measurement")
    if value is None:
        return None
    max_age = measurement_max_age(kind, value, max_age, unit)
    if max_age is not None:
        stamp = instant(row.get("last_reported") or row.get("last_updated"))
        if stamp is None or not 0 <= (now - stamp).total_seconds() < max_age:
            return None
    scales = {"power": {"W": 1, "kW": 1000}, "solar": {"W": 1, "kW": 1000},
              "price": {"EUR/kWh": 100, "€/kWh": 100, "ct/kWh": 1, "c/kWh": 1},
              "range": {"km": 1, "mi": 1.609344},
              "co2": {"gCO2eq/kWh": 1, "gCO2e/kWh": 1, "gCO2/kWh": 1, "g/kWh": 1,
                      "kgCO2eq/kWh": 1000, "kgCO2e/kWh": 1000, "kg/kWh": 1000}}
    if kind in scales:
        scale = scales[kind].get(unit)
        return value * scale if scale is not None else None
    return value


def report_time(states, entity):
    """Return the reported observation timestamp, never the snapshot time."""
    state = states.get(entity, {})
    return instant(state.get("last_reported") or state.get("last_updated"))
