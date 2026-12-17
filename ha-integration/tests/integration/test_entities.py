"""Native entities follow HA conventions and never present missing data as a measured value."""
import importlib
import json

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

from custom_components.eos_energiezentrale.sensor import EnergySensor, VehicleSensor
from helpers.common import ROOT
from helpers.homeassistant import HomeAssistantCase

PLATFORMS = ('sensor', 'binary_sensor', 'switch', 'number', 'select', 'text')
INTEGRATION = ROOT / 'custom_components' / 'eos_energiezentrale'


class Entities(HomeAssistantCase):
    def controller(self):
        coordinator, app = super().controller()
        app.controllers = []  # a single wallbox without a vehicle fleet
        return coordinator, app

    async def entities(self):
        found = {}
        for platform in PLATFORMS:
            module = importlib.import_module('custom_components.eos_energiezentrale.' + platform)
            added = []
            await module.async_setup_entry(self.hass, self.entry, lambda entities, config_subentry_id=None: added.extend(entities))
            found[platform] = added
        return found

    async def test_every_entity_has_a_stable_unique_id_and_a_translated_name(self):
        self.controller()
        found = await self.entities()
        names = {lang: json.loads((INTEGRATION / 'translations' / f'{lang}.json').read_text(encoding='utf-8'))['entity']
                 for lang in ('de', 'en', 'es')}
        unique = [entity.unique_id for entities in found.values() for entity in entities]
        self.assertEqual(len(unique), len(set(unique)))
        for platform, entities in found.items():
            self.assertTrue(entities, platform)
            for entity in entities:
                with self.subTest(platform=platform, key=entity.translation_key):
                    self.assertTrue(entity.unique_id.startswith(self.entry.entry_id + '_'))
                    self.assertTrue(entity.has_entity_name)
                    for lang in ('de', 'en', 'es'):
                        self.assertTrue(names[lang][platform][entity.translation_key]['name'])

    async def test_power_sensors_report_kilowatts_as_measurements(self):
        self.controller()
        sensors = (await self.entities())['sensor']
        power = [entity for entity in sensors if entity.device_class == SensorDeviceClass.POWER]
        self.assertTrue(power)
        for entity in power:
            with self.subTest(key=entity.key):
                self.assertEqual(entity.native_unit_of_measurement, 'kW')
                self.assertEqual(entity.state_class, SensorStateClass.MEASUREMENT)

    async def test_missing_values_are_unknown_not_zero(self):
        coordinator, _ = self.controller()
        sensors = (await self.entities())['sensor']
        for data in (None, {}, {'live': {}}):
            coordinator.data = data
            for entity in sensors:
                with self.subTest(data=data, key=getattr(entity, 'key', None)):
                    self.assertIsNone(entity.native_value)

    async def test_values_are_converted_to_the_advertised_units(self):
        coordinator, _ = self.controller()
        coordinator.data = {'live': {'grid': -1500, 'car_soc': 64.5, 'battery_soc': 80}}
        self.assertEqual(EnergySensor(coordinator, 'grid').native_value, -1.5)
        self.assertEqual(EnergySensor(coordinator, 'car_soc').native_value, 64.5)
        self.assertEqual(EnergySensor(coordinator, 'car_soc_factor').native_value, .645)
        self.assertEqual(EnergySensor(coordinator, 'battery_soc').native_value, 80)

    async def test_a_vehicle_sensor_of_an_unknown_vehicle_is_unknown(self):
        coordinator, _ = self.controller()
        coordinator.data = {'vehicles': [{'id': 'ev2', 'live': {'car_soc': 50}}]}
        sensor = VehicleSensor(coordinator, 'ev1', 'Car', 'car_soc')
        self.assertIsNone(sensor.native_value)
        self.assertEqual(sensor.extra_state_attributes, {'vehicle_id': 'ev1', 'source': None})
        self.assertEqual(VehicleSensor(coordinator, 'ev2', 'Car', 'car_soc').native_value, 50)

    async def test_only_warnings_and_errors_count_as_a_problem(self):
        coordinator, _ = self.controller()
        problem = next(entity for entity in (await self.entities())['binary_sensor'] if entity.key == 'problem')
        coordinator.data = {'notices': [{'id': 'a', 'severity': 'info'}]}
        self.assertFalse(problem.is_on)
        coordinator.data = {'notices': [{'id': 'a', 'severity': 'info'}, {'id': 'b', 'severity': 'warning'}]}
        self.assertTrue(problem.is_on)
        # Before the first presented snapshot, raw errors decide.
        coordinator.data = {'errors': {'eos': 'TimeoutError'}}
        self.assertTrue(problem.is_on)

    async def test_entities_become_unavailable_while_the_integration_stops(self):
        coordinator, _ = self.controller()
        await self.poll(coordinator)
        found = await self.entities()
        everything = [entity for entities in found.values() for entity in entities]
        # Backup power, schedule and departure have their own conditions; all others follow the poll.
        self.assertGreater(sum(entity.available for entity in everything), len(everything) - 5)
        coordinator.closing = True
        self.assertFalse(any(entity.available for entities in found.values() for entity in entities))
