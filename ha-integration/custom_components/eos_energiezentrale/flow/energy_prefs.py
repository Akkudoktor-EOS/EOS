"""Suggestions for the first setup from the energy dashboard of Home Assistant.

The dashboard names power sensors (``stat_rate``) for the grid, PV, the battery and the house,
the battery's state of charge and size and the export price. Only sensors that exist are suggested;
statistics of other integrations (``domain:id``) are no entities.
"""
import logging

_LOGGER = logging.getLogger(__name__)


# Usable size of a home storage that is suggested; outside it the number is more likely Wh or a typo.
CAPACITY_KWH = (0.5, 200)
ENERGY_UNITS = {'Wh': 0.001, 'kWh': 1, 'MWh': 1000}


def _capacity(hass, source):
    """Usable size in kWh of a dashboard battery: its ``capacity`` (kWh) or its ``entity_capacity`` sensor.

    Only a number in a plausible range is suggested; otherwise the form stays empty."""
    value = source.get('capacity')
    if isinstance(source.get('entity_capacity'), str):
        state = hass.states.get(source['entity_capacity'])
        factor = ENERGY_UNITS.get(state.attributes.get('unit_of_measurement')) if state is not None else None
        try:
            value = float(state.state) * factor if factor is not None else None
        except ValueError:
            value = None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    value = round(float(value), 2)
    return value if CAPACITY_KWH[0] <= value <= CAPACITY_KWH[1] else None


def _sensor(hass, statistic):
    if not isinstance(statistic, str) or ':' in statistic or not statistic.startswith('sensor.'):
        return None
    return statistic if hass.states.get(statistic) is not None else None


async def async_preferences(hass):
    """The saved energy dashboard, or None without one."""
    try:
        from homeassistant.components.energy.data import async_get_manager
    except ImportError:
        return None
    try:
        manager = await async_get_manager(hass)
    except Exception as error:  # noqa: BLE001 - the energy component may not be set up
        _LOGGER.debug('Energy dashboard not available: %s', type(error).__name__)
        return None
    return manager.data


def _source_sensors(hass, source):
    """Every existing sensor a dashboard source names, also in ``power_config`` and older ``power`` rows."""
    rows = [source, *(row for row in source.get('power') or () if isinstance(row, dict))]
    if isinstance(source.get('power_config'), dict):
        rows.append(source['power_config'])
    return {sensor for row in rows for value in row.values() if (sensor := _sensor(hass, value))}


def suggestions(hass, preferences):
    """Entity suggestions: ``pv_entity``, ``grid_entity``, ``house_entity``, ``battery_soc``,
    ``battery_power``, ``battery_capacity_kwh`` and ``feedin_ct``; ``house_entities`` lists every sensor
    of the dashboard's sources (house battery, grid, PV), which no vehicle or appliance is offered."""
    found = {}
    house = set()
    for source in (preferences or {}).get('energy_sources', []) or []:
        if not isinstance(source, dict):
            continue
        house |= _source_sensors(hass, source)
        kind = source.get('type')
        rate = _sensor(hass, source.get('stat_rate'))
        if kind == 'grid':
            if not rate:
                # Older format: one power sensor in a list.
                rate = next((_sensor(hass, row.get('stat_rate')) for row in source.get('power') or ()
                             if _sensor(hass, row.get('stat_rate'))), None)
            if rate:
                found.setdefault('grid_entity', rate)
            price = source.get('number_energy_price_export')
            if price is None:
                price = next((row.get('number_energy_price') for row in source.get('flow_to') or ()
                              if row.get('number_energy_price') is not None), None)
            if isinstance(price, (int, float)) and 0 <= price < 10:
                found.setdefault('feedin_ct', round(price * 100, 2))
        elif kind == 'solar' and rate:
            found.setdefault('pv_entity', rate)
        elif kind == 'home' and rate:
            found.setdefault('house_entity', rate)
        elif kind == 'battery':
            if rate:
                found.setdefault('battery_power', rate)
            if soc := _sensor(hass, source.get('stat_soc')):
                found.setdefault('battery_soc', soc)
            if (capacity := _capacity(hass, source)) is not None:
                found.setdefault('battery_capacity_kwh', capacity)
    if house:
        found['house_entities'] = sorted(house)
    # Devices whose consumption the dashboard lists: candidates for household appliances (``flow/detect.py``).
    listed = sorted({entity for row in (preferences or {}).get('device_consumption', []) or [] if isinstance(row, dict)
                     for entity in (row.get('stat_consumption'), row.get('stat_rate'))
                     if isinstance(entity, str) and entity.startswith('sensor.')})
    if listed:
        found['device_consumption'] = listed
    return found


async def async_suggestions(hass):
    return suggestions(hass, await async_preferences(hass))
