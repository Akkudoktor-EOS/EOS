"""The pools the pages suggest entities from never hold the entities of this integration itself."""
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.eos_energiezentrale.const import DOMAIN
from custom_components.eos_energiezentrale.flow import device_pages
from custom_components.eos_energiezentrale.flow.device_pages import CAR_PLATFORMS, HINTS, best_entity, candidates


def entry(entity_id, platform, device_class=None, unit=None, name=''):
    """A row of the entity registry with what the pools read."""
    return SimpleNamespace(entity_id=entity_id, platform=platform, device_id=None, device_class=None,
                           original_device_class=device_class, unit_of_measurement=unit, name=None, original_name=name,
                           entity_category=None)


def home(*rows, states=()):
    """A Home Assistant with these registry rows and, besides them, states of entities without a registry row."""
    entities = {row.entity_id: row for row in rows}
    registry = SimpleNamespace(entities=entities, async_get=entities.get)
    hass = SimpleNamespace(states=SimpleNamespace(async_entity_ids=lambda: [*entities, *states], get=lambda entity_id: None))
    return hass, patch.object(device_pages.er, 'async_get', return_value=registry)


OWN_SOC = entry('sensor.ez_tesla_car_soc', DOMAIN, 'battery', '%', 'Tesla Ladestand')
OWN_POWER = entry('sensor.ez_tesla_car', DOMAIN, 'power', 'kW', 'Tesla Ladeleistung')
OTHER_SOC = entry('sensor.tesla_ladestand', 'mqtt', 'battery', '%', 'Ladestand')


def test_the_sensors_of_this_integration_are_no_candidates():
    hass, registry = home(OWN_SOC, OWN_POWER, OTHER_SOC, states=['input_number.helper', 'sensor.ez_tesla_car_soc'])
    with registry:
        # The state of an own entity is there too: left out as well. A helper without a registry row stays.
        assert candidates(hass) == ['input_number.helper', 'sensor.tesla_ladestand']


def test_the_entities_of_the_integrations_asked_for_are_taken_when_there_are_any():
    car = entry('sensor.id3_battery', sorted(CAR_PLATFORMS)[0], 'battery', '%', 'ID.3 Battery')
    hass, registry = home(OWN_SOC, OTHER_SOC, car)
    with registry:
        assert candidates(hass, CAR_PLATFORMS) == ['sensor.id3_battery']
    hass, registry = home(OWN_SOC, OTHER_SOC)
    with registry:
        # None of them: all the others, still without the own ones.
        assert candidates(hass, CAR_PLATFORMS) == ['sensor.tesla_ladestand']


def test_an_own_sensor_is_never_the_best_entity_even_when_it_is_the_only_one_that_fits():
    hass, registry = home(OWN_SOC, OTHER_SOC)
    pool = ['sensor.ez_tesla_car_soc', 'sensor.tesla_ladestand']
    with registry:
        assert best_entity(hass, HINTS['soc'], ('sensor',), pool) == 'sensor.tesla_ladestand'
        assert best_entity(hass, HINTS['soc'], ('sensor',), pool[:1]) is None
