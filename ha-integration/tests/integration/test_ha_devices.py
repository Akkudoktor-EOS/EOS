"""Devices in Home Assistant: the EOS hub, every storage and every vehicle, read from HA's registries."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

from custom_components.eos_energiezentrale import async_setup_entry, async_unload_entry
from custom_components.eos_energiezentrale.bridge.devices import DeviceSync
from custom_components.eos_energiezentrale.const import DOMAIN
from custom_components.eos_energiezentrale.sensor import TileSensor
from helpers.homeassistant import HomeAssistantCase

STORAGE = {'battery', 'battery_charge', 'battery_discharge', 'battery_soc', 'battery_mode', 'battery_limits_confirmed',
           'control_battery', 'battery_pv_support', 'battery_pv_start', 'battery_min_soc', 'battery_max_soc',
           'battery_pv_min_soc', 'battery_pv_wait_s', 'battery_pv_surplus_w'}
VEHICLE = {'car', 'car_soc', 'car_soc_factor', 'car_mode', 'car_status', 'control_vehicle', 'pv', 'fast', 'phase_auto',
           'target_soc', 'pv_target_soc', 'schedule', 'departure', 'departure_time'}
HUB = {'solar', 'house', 'heat', 'grid', 'house_total', 'price', 'plan_current', 'problem', 'release_pending',
       'backup_power', 'control', 'reserve_w', 'regulation_interval_s'}
# What each vehicle of a fleet has; the daily settings without a vehicle id change the first one.
FLEET_PRIMARY = {'target_soc', 'pv_target_soc', 'pv', 'fast', 'phase_auto', 'schedule', 'departure', 'departure_time'}
FLEET_HUB = {'car', 'car_soc', 'car_soc_factor', 'car_mode', 'car_status', 'control_vehicle'}
VEHICLE_SENSORS = ('car', 'car_soc', 'car_soc_factor', 'car_mode', 'car_status')


class DeviceCase(HomeAssistantCase):
    def controller(self, **options):
        coordinator, app = super().controller()
        app.config.options.update(options)
        app.controllers = []
        coordinator.data = {}
        return coordinator, app

    def fleet(self, app, vehicles):
        """A fleet: every vehicle row with a wallbox is a charging point with its own controller."""
        app.global_options = {**app.config.options, 'vehicles': json.dumps(vehicles)}
        app.config.options = {**app.config.options, 'vehicles': '[]', 'vehicle_name': vehicles[0]['name']}
        app.controllers = [(row['id'], SimpleNamespace(config=SimpleNamespace(options={'vehicle_name': row['name']})),
                            None) for row in vehicles if row.get('wallbox_type') != 'none']

    async def setup(self, coordinator):
        """Devices, then the entities, in the order of the integration's setup; again like a reload."""
        for platform in getattr(self, 'platforms', {}).values():
            await platform.async_reset()
        DeviceSync(self.hass, coordinator).update()
        self.platforms = await self.add_platforms()

    def removals(self):
        """Entity ids the entity registry deletes from now on."""
        removed = []

        @callback
        def listen(event):
            if event.data['action'] == 'remove':
                removed.append(event.data['entity_id'])
        self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, listen)
        return removed

    def device(self, identifier):
        return next((device for device in dr.async_entries_for_config_entry(dr.async_get(self.hass), self.entry.entry_id)
                     if (DOMAIN, identifier) in device.identifiers), None)

    def devices(self):
        """Identifier of every device of the entry."""
        return {next(value for domain, value in device.identifiers if domain == DOMAIN)
                for device in dr.async_entries_for_config_entry(dr.async_get(self.hass), self.entry.entry_id)}

    def placement(self):
        """Device identifier per unique id, as Home Assistant stored it."""
        registry = dr.async_get(self.hass)
        result = {}
        for entry in er.async_entries_for_config_entry(er.async_get(self.hass), self.entry.entry_id):
            device = registry.async_get(entry.device_id)
            result[entry.unique_id] = next(value for domain, value in device.identifiers if domain == DOMAIN)
        return result

    def key(self, name):
        return f'{self.entry.entry_id}_{name}'


class SingleWallbox(DeviceCase):
    async def test_setting_up_the_entry_registers_the_devices_of_the_configuration(self):
        # Real controller; EOS stays offline and the platforms are not loaded.
        self.entry._async_set_state(self.hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
        with (patch('custom_components.eos_energiezentrale.energy.adapters.eos_api.request', side_effect=OSError('offline')),
              patch.object(self.hass.config_entries, 'async_forward_entry_setups', new_callable=AsyncMock),
              patch('custom_components.eos_energiezentrale.async_register_frontend', new_callable=AsyncMock)):
            self.assertTrue(await async_setup_entry(self.hass, self.entry))
            await asyncio.gather(*self.entry.runtime_data.eos_sync.poll_tasks.values())
        hub = self.device(self.entry.entry_id)
        self.assertEqual({device.via_device_id for device in (self.device(self.key('storage_primary')),
                                                              self.device(self.key('vehicle')))}, {hub.id})
        with (patch.object(self.hass.config_entries, 'async_unload_platforms', new_callable=AsyncMock, return_value=True),
              patch('custom_components.eos_energiezentrale.async_remove_panel')):
            self.assertTrue(await async_unload_entry(self.hass, self.entry))
        await self.entry._async_process_on_unload(self.hass)

    async def test_storage_and_vehicle_are_devices_below_the_unchanged_hub(self):
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        hub = self.device(self.entry.entry_id)
        self.assertEqual((hub.name, hub.manufacturer, hub.model, hub.via_device_id),
                         ('EOS Energiezentrale', 'Community', 'Energiemanager für Akkudoktor-EOS', None))
        storage, vehicle = self.device(self.key('storage_primary')), self.device(self.key('vehicle'))
        self.assertEqual((storage.name, storage.model, storage.via_device_id),
                         ('Fronius GEN24 / BYD', 'Fronius GEN24 / BYD', hub.id))
        self.assertEqual((vehicle.name, vehicle.model, vehicle.via_device_id), ('E-Auto', 'NRGkick', hub.id))
        self.assertIsNone(storage.configuration_url)

    async def test_every_entity_is_on_the_device_it_describes(self):
        coordinator, _ = self.controller()
        coordinator.data = {'features': {'car': True}}
        await self.setup(coordinator)
        placement = self.placement()
        expected = {**dict.fromkeys(STORAGE, self.key('storage_primary')), **dict.fromkeys(VEHICLE, self.key('vehicle')),
                    **dict.fromkeys(HUB, self.entry.entry_id)}
        for name, device in expected.items():
            with self.subTest(key=name):
                self.assertEqual(placement[self.key(name)], device)
        tiles = {unique_id[len(self.key('tile_')):]: device for unique_id, device in placement.items()
                 if unique_id.startswith(self.key('tile_'))}
        self.assertTrue(tiles)
        # Tiles of the storage and of the vehicle sit on that device; the site evaluations on the hub.
        for tile, device in tiles.items():
            with self.subTest(tile=tile):
                expected = (self.key('storage_primary') if tile.startswith(('battery_energy:', 'battery_cost:', 'battery_outlook:'))
                            else self.key('vehicle') if tile.startswith('vehicle:') or tile.endswith(':car')
                            else self.entry.entry_id)
                self.assertEqual(device, expected)
        self.assertEqual(tiles['battery_outlook::'], self.key('storage_primary'))
        self.assertEqual(tiles['cost:day:car'], self.key('vehicle'))

    async def test_entities_of_an_existing_installation_move_without_a_new_entity_id(self):
        # Before devices per storage and vehicle, every entity hung on the hub.
        devices, entities = dr.async_get(self.hass), er.async_get(self.hass)
        hub = devices.async_get_or_create(config_entry_id=self.entry.entry_id, identifiers={(DOMAIN, self.entry.entry_id)},
                                          name='EOS Energiezentrale')
        before = {name: entities.async_get_or_create(platform, DOMAIN, self.key(name), config_entry=self.entry,
                                                      device_id=hub.id, suggested_object_id=f'old_{name}').entity_id
                  for platform, name in (('sensor', 'battery_soc'), ('number', 'target_soc'), ('sensor', 'grid'),
                                         ('switch', 'fast'), ('binary_sensor', 'battery_limits_confirmed'))}
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        self.assertEqual(self.device(self.entry.entry_id).id, hub.id)
        for name, entity_id in before.items():
            with self.subTest(key=name):
                entry = entities.async_get(entity_id)
                self.assertEqual(entry.unique_id, self.key(name))
                self.assertEqual(entities.async_get_entity_id(entry.domain, DOMAIN, self.key(name)), entity_id)
        placement = self.placement()
        self.assertEqual(placement[self.key('battery_soc')], self.key('storage_primary'))
        self.assertEqual(placement[self.key('target_soc')], self.key('vehicle'))
        self.assertEqual(placement[self.key('grid')], self.entry.entry_id)

    async def test_new_devices_start_in_the_area_of_the_hub(self):
        await ar.async_load(self.hass)
        utility, garage = (ar.async_get(self.hass).async_create(name).id for name in ('Utility room', 'Garage'))
        devices = dr.async_get(self.hass)
        hub = devices.async_get_or_create(config_entry_id=self.entry.entry_id, identifiers={(DOMAIN, self.entry.entry_id)},
                                          name='EOS Energiezentrale')
        devices.async_update_device(hub.id, area_id=utility)
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        self.assertEqual(self.device(self.key('storage_primary')).area_id, utility)
        # A device moved by the user stays where it is.
        devices.async_update_device(self.device(self.key('vehicle')).id, area_id=garage)
        DeviceSync(self.hass, coordinator).update()
        self.assertEqual(self.device(self.key('vehicle')).area_id, garage)

    async def test_a_change_to_a_vehicle_list_keeps_the_entity_ids_of_the_daily_settings(self):
        coordinator, app = self.controller()
        await self.setup(coordinator)
        entities = er.async_get(self.hass)
        before = {name: entities.async_get_entity_id(platform, DOMAIN, self.key(name)) for platform, name in
                  (('number', 'target_soc'), ('switch', 'fast'), ('sensor', 'car_soc'))}
        removed = self.removals()
        # The single wallbox becomes the first vehicle of a vehicle list; the entry is reloaded.
        self.fleet(app, [{'id': 'vehicle1', 'name': 'E-Auto', 'wallbox_type': 'nrgkick'}])
        await self.setup(coordinator)
        # Never deleted in between, not even for Home Assistant to restore them from its deleted entities.
        self.assertFalse(set(before.values()) & set(removed))
        self.assertIsNone(self.device(self.key('vehicle')))
        placement = self.placement()
        for name, entity_id in before.items():
            with self.subTest(key=name):
                self.assertEqual(entities.async_get_entity_id(entity_id.split('.')[0], DOMAIN, self.key(name)), entity_id)
        self.assertEqual(placement[self.key('target_soc')], self.key('vehicle_vehicle1'))
        self.assertEqual(placement[self.key('car_soc')], self.entry.entry_id)

    async def test_a_replaced_storage_keeps_the_entity_ids_of_the_storage_values(self):
        rows = [{'id': 'garage', 'name': 'Garage', 'kind': 'battery', 'plugin': 'victron_modbus'}]
        coordinator, app = self.controller(devices=json.dumps(rows))
        await self.setup(coordinator)
        entities = er.async_get(self.hass)
        soc = entities.async_get_entity_id('sensor', DOMAIN, self.key('battery_soc'))
        removed = self.removals()
        app.config.options['devices'] = json.dumps([{**rows[0], 'id': 'cellar', 'name': 'Cellar'}])
        await self.setup(coordinator)
        self.assertNotIn(soc, removed)
        self.assertEqual(entities.async_get_entity_id('sensor', DOMAIN, self.key('battery_soc')), soc)
        self.assertEqual(self.placement()[self.key('battery_soc')], self.key('storage_cellar'))
        self.assertIsNone(self.device(self.key('storage_garage')))

    async def test_without_a_wallbox_the_vehicle_settings_stay_on_the_hub(self):
        coordinator, _ = self.controller(wallbox_type='none')
        await self.setup(coordinator)
        self.assertEqual(self.devices(), {self.entry.entry_id, self.key('storage_primary')})
        self.assertEqual(self.placement()[self.key('target_soc')], self.entry.entry_id)

    async def test_a_storage_group_stays_on_the_hub_and_each_storage_is_a_device(self):
        rows = [{'id': 'garage', 'name': 'Garage', 'kind': 'battery', 'plugin': 'victron_modbus'},
                {'id': 'roof', 'name': 'Roof', 'kind': 'inverter', 'plugin': 'generic'},
                {'id': 'cellar', 'name': 'Cellar', 'kind': 'battery', 'plugin': 'huawei_modbus'}]
        coordinator, _ = self.controller(devices=json.dumps(rows))
        await self.setup(coordinator)
        self.assertEqual(self.devices(), {self.entry.entry_id, self.key('storage_garage'), self.key('storage_cellar'),
                                          self.key('vehicle')})
        self.assertEqual(self.device(self.key('storage_cellar')).model, 'Huawei SUN2000 with LUNA2000 / Modbus TCP')
        # The values of a group describe all storages together.
        self.assertEqual(self.placement()[self.key('battery_soc')], self.entry.entry_id)

    async def test_a_single_listed_storage_takes_the_storage_entities(self):
        rows = [{'id': 'garage', 'name': 'Garage', 'kind': 'battery', 'plugin': 'victron_modbus'}]
        coordinator, _ = self.controller(devices=json.dumps(rows))
        await self.setup(coordinator)
        self.assertEqual(self.device(self.key('storage_garage')).name, 'Garage')
        self.assertEqual(self.placement()[self.key('battery_min_soc')], self.key('storage_garage'))

    async def test_without_a_listed_storage_there_is_no_storage_device(self):
        rows = [{'id': 'roof', 'name': 'Roof', 'kind': 'inverter', 'plugin': 'generic'}]
        coordinator, _ = self.controller(devices=json.dumps(rows))
        await self.setup(coordinator)
        self.assertEqual(self.devices(), {self.entry.entry_id, self.key('vehicle')})
        self.assertEqual(self.placement()[self.key('battery_soc')], self.entry.entry_id)


class Fleet(DeviceCase):
    VEHICLES = [{'id': 'ev1', 'name': 'Leaf', 'wallbox_type': 'nrgkick'},
                {'id': 'ev2', 'name': 'Zoe', 'wallbox_type': 'goe_http_v2'},
                {'id': 'guest', 'name': 'Guest', 'wallbox_type': 'none'}]

    async def test_every_vehicle_is_a_device_with_its_wallbox_as_model(self):
        coordinator, app = self.controller()
        self.fleet(app, self.VEHICLES)
        await self.setup(coordinator)
        hub = self.device(self.entry.entry_id)
        rows = {name: self.device(self.key(f'vehicle_{name}')) for name in ('ev1', 'ev2')}
        self.assertEqual({name: (device.name, device.model, device.via_device_id) for name, device in rows.items()},
                         {'ev1': ('Leaf', 'NRGkick', hub.id), 'ev2': ('Zoe', 'go-e Charger – lokale HTTP-API v2', hub.id)})
        self.assertIsNone(self.device(self.key('vehicle')))

    async def test_a_vehicle_without_its_own_wallbox_gets_no_empty_device(self):
        coordinator, app = self.controller()
        self.fleet(app, self.VEHICLES)
        await self.setup(coordinator)
        self.assertIsNone(self.device(self.key('vehicle_guest')))
        self.assertEqual(self.devices(), {self.entry.entry_id, self.key('storage_primary'), self.key('vehicle_ev1'),
                                          self.key('vehicle_ev2')})

    async def test_cost_and_consumption_of_each_vehicle_are_on_that_vehicle(self):
        coordinator, app = self.controller()
        self.fleet(app, self.VEHICLES)
        coordinator.data = {'features': {'car': True}, 'vehicles': [{'id': 'ev1', 'name': 'Leaf'}, {'id': 'ev2', 'name': 'Zoe'}]}
        await self.setup(coordinator)
        placement = self.placement()
        for identity in ('ev1', 'ev2'):
            for kind in ('consumption', 'cost', 'savings'):
                with self.subTest(vehicle=identity, tile=kind):
                    self.assertEqual(placement[self.key(f'tile_{kind}:month:car/{identity}')], self.key(f'vehicle_{identity}'))
        # All vehicles together, and the whole home, stay on the hub.
        self.assertEqual(placement[self.key('tile_cost:month:car')], self.entry.entry_id)
        self.assertEqual(placement[self.key('tile_cost:month:total')], self.entry.entry_id)

    async def test_vehicle_sensors_keep_their_ids_on_their_vehicle(self):
        coordinator, app = self.controller()
        self.fleet(app, self.VEHICLES)
        coordinator.data = {'features': {'car': True}, 'vehicles': [{'id': 'ev1', 'name': 'Leaf'}, {'id': 'ev2', 'name': 'Zoe'}]}
        await self.setup(coordinator)
        placement = self.placement()
        for identity in ('ev1', 'ev2'):
            for name in VEHICLE_SENSORS:
                with self.subTest(vehicle=identity, key=name):
                    self.assertEqual(placement[self.key(f'vehicle_{identity}_{name}')], self.key(f'vehicle_{identity}'))
            self.assertEqual(placement[self.key(f'tile_vehicle::car/{identity}_range_km')], self.key(f'vehicle_{identity}'))
        for name in FLEET_PRIMARY:
            with self.subTest(key=name):
                self.assertEqual(placement[self.key(name)], self.key('vehicle_ev1'))
        for name in FLEET_HUB:
            with self.subTest(key=name):
                self.assertEqual(placement[self.key(name)], self.entry.entry_id)

    async def test_a_removed_vehicle_loses_its_device_and_entities(self):
        coordinator, app = self.controller()
        self.fleet(app, self.VEHICLES)
        await self.setup(coordinator)
        entities = er.async_get(self.hass)
        removed = entities.async_get_entity_id('sensor', DOMAIN, self.key('vehicle_ev2_car_soc'))
        kept = entities.async_get_entity_id('sensor', DOMAIN, self.key('vehicle_ev1_car_soc'))
        self.assertIsNotNone(removed)
        # The options are changed and the entry is reloaded without the second vehicle.
        self.fleet(app, [self.VEHICLES[0]])
        DeviceSync(self.hass, coordinator).update()
        await self.settle()
        self.assertEqual(self.devices(), {self.entry.entry_id, self.key('storage_primary'), self.key('vehicle_ev1')})
        self.assertIsNone(entities.async_get(removed))
        self.assertIsNotNone(entities.async_get(kept))
        self.assertIsNone(self.hass.states.get(removed))


class Categories(DeviceCase):
    CONFIG = {'battery_min_soc', 'battery_max_soc', 'battery_pv_support', 'battery_pv_start', 'battery_pv_min_soc',
              'battery_pv_wait_s', 'battery_pv_surplus_w', 'reserve_w', 'regulation_interval_s', 'phase_auto'}
    DIAGNOSTIC = {'battery_limits_confirmed', 'release_pending', 'plan_current', 'car_soc_factor'}

    async def test_rare_settings_are_configuration_and_technical_status_is_diagnostic(self):
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        categories = {entry.unique_id[len(self.entry.entry_id) + 1:]: entry.entity_category for entry in
                      er.async_entries_for_config_entry(er.async_get(self.hass), self.entry.entry_id)}
        expected = {**dict.fromkeys(self.CONFIG, EntityCategory.CONFIG),
                    **dict.fromkeys(self.DIAGNOSTIC, EntityCategory.DIAGNOSTIC)}
        for key, category in categories.items():
            with self.subTest(key=key):
                self.assertEqual(category, expected.get(key))
        # Daily controls stay on the device page as controls.
        for key in ('control', 'control_battery', 'control_vehicle', 'target_soc', 'pv_target_soc', 'pv', 'fast',
                    'schedule', 'departure', 'departure_time', 'problem'):
            self.assertIsNone(categories[key], key)

    async def test_vehicle_sensors_of_a_fleet_follow_the_same_categories(self):
        coordinator, app = self.controller()
        self.fleet(app, Fleet.VEHICLES)
        await self.setup(coordinator)
        registry = er.async_get(self.hass)
        factor = registry.async_get_entity_id('sensor', DOMAIN, self.key('vehicle_ev2_car_soc_factor'))
        soc = registry.async_get_entity_id('sensor', DOMAIN, self.key('vehicle_ev2_car_soc'))
        self.assertEqual(registry.async_get(factor).entity_category, EntityCategory.DIAGNOSTIC)
        self.assertIsNone(registry.async_get(soc).entity_category)


class Names(DeviceCase):
    """Home Assistant puts the device name in front of the entity name (``has_entity_name``)."""

    def strings(self, language='de', platform='sensor'):
        from helpers.common import ROOT
        path = ROOT / 'custom_components/eos_energiezentrale/translations' / f'{language}.json'
        return json.loads(path.read_text(encoding='utf-8'))['entity'][platform]

    def friendly(self, entity, device, language='de'):
        name = self.strings(language, entity.platform.domain if entity.platform else 'sensor')[entity.translation_key]['name']
        for key, value in (entity.translation_placeholders or {}).items():
            name = name.replace('{' + key + '}', value)
        return f'{device.name} {name}'

    def sensor(self, unique_id, platform='sensor'):
        entities = self.platforms[platform].entities.values()
        found = [entity for entity in entities if entity.unique_id == unique_id]
        self.assertEqual(len(found), 1, sorted(entity.unique_id for entity in entities))
        return found[0]

    # Names on the device of the only storage ("Fronius GEN24 / BYD" in the tests, e.g. "Hausakku").
    STORAGE_NAMES = {
        ('sensor', 'battery'): 'Laden / Entladen', ('sensor', 'battery_charge'): 'Ladeleistung',
        ('sensor', 'battery_discharge'): 'Entladeleistung', ('sensor', 'battery_soc'): 'Ladestand',
        ('sensor', 'battery_mode'): 'EOS-Modus', ('binary_sensor', 'battery_limits_confirmed'): 'EOS-Grenzen bestätigt',
        ('switch', 'control_battery'): 'Steuerung', ('switch', 'battery_pv_support'): 'Unterstützung beim PV-Laden',
        ('switch', 'battery_pv_start'): 'Gestützter PV-Ladestart', ('number', 'battery_min_soc'): 'Mindest-Ladestand',
        ('number', 'battery_max_soc'): 'Maximaler Ladestand',
        ('number', 'battery_pv_min_soc'): 'Untergrenze für PV-Ladestart',
        ('sensor', 'tile_battery_outlook::'): 'Voll oder leer um',
    }

    async def test_entities_on_the_storage_device_do_not_repeat_the_device_kind(self):
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        storage = self.device(self.key('storage_primary'))
        for (platform, key), expected in self.STORAGE_NAMES.items():
            with self.subTest(key=key):
                self.assertEqual(self.friendly(self.sensor(self.key(key), platform), storage), f'{storage.name} {expected}')
        for item, expected in (({'id': 'battery_energy', 'period': 'day'}, 'Abgegebene Energie heute'),
                               ({'id': 'battery_cost', 'period': 'month'}, 'Kosten der Entladung diesen Monat')):
            with self.subTest(tile=item['id']):
                self.assertEqual(self.friendly(TileSensor(coordinator, item), storage), f'{storage.name} {expected}')
        # Every short name exists in all languages and differs from the name on the hub.
        for (platform, key), _ in self.STORAGE_NAMES.items():
            entity = self.sensor(self.key(key), platform)
            for language in ('en', 'es'):
                with self.subTest(key=key, language=language):
                    strings = self.strings(language, platform)
                    self.assertNotEqual(strings[entity.translation_key]['name'],
                                        strings[entity.translation_key.removeprefix('own_')]['name'])

    async def test_the_charging_control_on_the_vehicle_device_does_not_repeat_the_vehicle(self):
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        vehicle = self.device(self.key('vehicle'))
        self.assertEqual(self.friendly(self.sensor(self.key('control_vehicle'), 'switch'), vehicle), 'E-Auto Ladesteuerung')

    async def test_a_storage_group_on_the_hub_keeps_the_storage_in_its_names(self):
        coordinator, _ = self.controller(devices=json.dumps(StorageGroup.ROWS))
        await self.setup(coordinator)
        hub, garage = self.device(self.entry.entry_id), self.device(self.key('storage_garage'))
        self.assertEqual(self.friendly(self.sensor(self.key('battery_soc')), hub), 'EOS Energiezentrale Speicher-SoC')
        self.assertEqual(self.friendly(self.sensor(self.key('battery_max_soc'), 'number'), hub),
                         'EOS Energiezentrale Speicher Maximal-SoC')
        self.assertEqual(self.friendly(self.sensor(self.key('control_battery'), 'switch'), hub),
                         'EOS Energiezentrale Speichersteuerung')
        self.assertEqual(self.friendly(self.sensor(self.key('storage_garage_battery_soc')), garage), 'Garage Ladestand')

    async def test_entities_on_a_vehicle_device_do_not_repeat_the_vehicle_name(self):
        coordinator, _ = self.controller()
        coordinator.data = {'features': {'car': True}}
        await self.setup(coordinator)
        vehicle = self.device(self.key('vehicle'))
        for key, expected in (('car', 'E-Auto Ladeleistung'), ('car_soc', 'E-Auto SoC'), ('car_mode', 'E-Auto EOS-Modus'),
                              ('tile_vehicle::car_range_km', 'E-Auto Reichweite')):
            with self.subTest(key=key):
                self.assertEqual(self.friendly(self.sensor(self.key(key)), vehicle), expected)
        # Disabled by default, so built here as the platform would build it.
        cost = TileSensor(coordinator, {'id': 'cost', 'period': 'day', 'consumer': 'car'})
        self.assertEqual(self.friendly(cost, vehicle), 'E-Auto Kosten heute')

    async def test_each_vehicle_of_a_fleet_is_named_once_and_the_group_on_the_hub_keeps_its_name(self):
        coordinator, app = self.controller()
        self.fleet(app, Fleet.VEHICLES)
        coordinator.data = {'features': {'car': True}, 'vehicles': [{'id': 'ev1', 'name': 'Leaf', 'live': {}},
                                                                     {'id': 'ev2', 'name': 'Zoe', 'live': {}}]}
        await self.setup(coordinator)
        leaf, hub = self.device(self.key('vehicle_ev1')), self.device(self.entry.entry_id)
        self.assertEqual(self.friendly(self.sensor(self.key('vehicle_ev1_car')), leaf), 'Leaf Ladeleistung')
        cost = TileSensor(coordinator, {'id': 'cost', 'period': 'month', 'consumer': 'car/ev1'})
        self.assertEqual(self.friendly(cost, leaf), 'Leaf Kosten diesen Monat')
        self.assertEqual(self.friendly(self.sensor(self.key('car')), hub), 'EOS Energiezentrale E-Autos Ladeleistung')

    async def test_renamed_entities_keep_their_entity_ids(self):
        entities = er.async_get(self.hass)
        old = entities.async_get_or_create('sensor', DOMAIN, self.key('car'), config_entry=self.entry,
                                           suggested_object_id='e_auto_e_auto_ladeleistung').entity_id
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        self.assertEqual(entities.async_get_entity_id('sensor', DOMAIN, self.key('car')), old)

    async def test_storage_entities_named_before_keep_their_entity_ids(self):
        entities = er.async_get(self.hass)
        old = {(platform, key): entities.async_get_or_create(platform, DOMAIN, self.key(key), config_entry=self.entry,
                                                             suggested_object_id=f'hausakku_speicher_{key}').entity_id
               for platform, key in (('sensor', 'battery_soc'), ('number', 'battery_max_soc'),
                                     ('switch', 'control_battery'))}
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        for (platform, key), entity_id in old.items():
            with self.subTest(key=key):
                self.assertEqual(entities.async_get_entity_id(platform, DOMAIN, self.key(key)), entity_id)
                self.assertIsNotNone(self.hass.states.get(entity_id))


class StorageGroup(DeviceCase):
    ROWS = [{'id': 'garage', 'name': 'Garage', 'kind': 'battery', 'plugin': 'victron_modbus'},
            {'id': 'cellar', 'name': 'Cellar', 'kind': 'battery', 'plugin': 'huawei_modbus'}]

    async def test_each_storage_of_a_group_shows_its_own_soc_and_power_on_its_device(self):
        coordinator, _ = self.controller(devices=json.dumps(self.ROWS))
        coordinator.data = {'battery_group': {'devices': [
            {'id': 'garage', 'soc': 40.0, 'charge': 1500, 'discharge': 0},
            {'id': 'cellar', 'soc': None, 'charge': 0, 'discharge': 800}]}}
        await self.setup(coordinator)
        placement = self.placement()
        for storage in ('garage', 'cellar'):
            for key in ('battery_soc', 'battery_charge', 'battery_discharge'):
                with self.subTest(storage=storage, key=key):
                    self.assertEqual(placement[self.key(f'storage_{storage}_{key}')], self.key(f'storage_{storage}'))
        values = {entity.unique_id: entity.native_value for entity in self.platforms['sensor'].entities.values()}
        self.assertEqual(values[self.key('storage_garage_battery_soc')], 40.0)
        self.assertEqual(values[self.key('storage_garage_battery_charge')], 1.5)
        self.assertEqual(values[self.key('storage_cellar_battery_discharge')], 0.8)
        # An unreadable value stays unknown, never zero.
        self.assertIsNone(values[self.key('storage_cellar_battery_soc')])
        # The group values stay on the hub.
        self.assertEqual(placement[self.key('battery_soc')], self.entry.entry_id)

    async def test_a_single_storage_has_only_the_values_it_always_had(self):
        coordinator, _ = self.controller(devices=json.dumps(self.ROWS[:1]))
        await self.setup(coordinator)
        self.assertFalse([unique_id for unique_id in self.placement() if unique_id.startswith(self.key('storage_'))])

    async def test_a_removed_storage_loses_its_own_values(self):
        coordinator, app = self.controller(devices=json.dumps(self.ROWS))
        await self.setup(coordinator)
        entities = er.async_get(self.hass)
        soc = entities.async_get_entity_id('sensor', DOMAIN, self.key('storage_cellar_battery_soc'))
        self.assertIsNotNone(soc)
        app.config.options['devices'] = json.dumps(self.ROWS[:1])
        await self.setup(coordinator)
        self.assertIsNone(entities.async_get(soc))


class Subentries(DeviceCase):
    """Each storage, vehicle and appliance is shown in its own subentry card on the integration page.

    Home Assistant lists a device in the card of the subentry it belongs to; the hub card keeps only
    the devices without a subentry ("Geräte, die nicht zu einem Untereintrag gehören")."""
    GARAGE = {'id': 'garage', 'name': 'Garage', 'kind': 'battery', 'plugin': 'victron_modbus'}
    CELLAR = {'id': 'cellar', 'name': 'Cellar', 'kind': 'battery', 'plugin': 'huawei_modbus'}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.hass.config_entries.async_update_entry(self.entry, version=2)

    def add(self, kind, data):
        from types import MappingProxyType
        from homeassistant.config_entries import ConfigSubentry
        subentry = ConfigSubentry(data=MappingProxyType(data), subentry_type=kind, title=data.get('name') or data['id'],
                                  unique_id=f"{kind}:{data['id']}")
        self.hass.config_entries.async_add_subentry(self.entry, subentry)
        return subentry.subentry_id

    def single(self):
        """A single storage and a single wallbox, as an installation from before the device lists."""
        return (self.add('storage', {'id': 'primary', 'name': '', 'legacy': {'battery_type': 'fronius',
                                                                             'battery_parameters': '{}'}}),
                self.add('vehicle', {'id': 'vehicle1', 'single': True, 'name': 'E-Auto', 'wallbox_type': 'nrgkick',
                                     'wallbox_parameters': {}}))

    def subentry_of(self):
        """Subentry of every entity of the entry by its unique id, as Home Assistant stored it."""
        return {entry.unique_id: entry.config_subentry_id
                for entry in er.async_entries_for_config_entry(er.async_get(self.hass), self.entry.entry_id)}

    def hub_card(self):
        """Devices the integration page shows under "not belonging to a subentry"."""
        return {next(value for domain, value in device.identifiers if domain == DOMAIN)
                for device in dr.async_entries_for_config_entry(dr.async_get(self.hass), self.entry.entry_id)
                if device.config_subentry_id is None}

    async def test_storage_and_vehicle_are_shown_in_their_subentry_and_only_the_hub_outside(self):
        storage, vehicle = self.single()
        coordinator, _ = self.controller()
        coordinator.data = {'features': {'car': True}}
        await self.setup(coordinator)
        self.assertEqual(self.hub_card(), {self.entry.entry_id})
        self.assertEqual(self.device(self.key('storage_primary')).config_subentry_id, storage)
        self.assertEqual(self.device(self.key('vehicle')).config_subentry_id, vehicle)
        # Every entity belongs to the subentry of its device, so no device is listed twice.
        subentries = {self.entry.entry_id: None, self.key('storage_primary'): storage, self.key('vehicle'): vehicle}
        placement, subentry_of = self.placement(), self.subentry_of()
        for unique_id, device in placement.items():
            with self.subTest(entity=unique_id):
                self.assertEqual(subentry_of[unique_id], subentries[device])
        self.assertEqual(subentry_of[self.key('battery_soc')], storage)
        self.assertEqual(subentry_of[self.key('target_soc')], vehicle)
        self.assertIsNone(subentry_of[self.key('grid')])

    async def test_an_existing_installation_moves_into_the_subentries_without_new_entity_ids(self):
        storage, vehicle = self.single()
        devices, entities = dr.async_get(self.hass), er.async_get(self.hass)
        # Devices and entities of an earlier version, all outside of any subentry.
        hub = devices.async_get_or_create(config_entry_id=self.entry.entry_id, identifiers={(DOMAIN, self.entry.entry_id)},
                                          name='EOS Energiezentrale')
        old = {name: devices.async_get_or_create(config_entry_id=self.entry.entry_id, via_device_id=hub.id,
                                                 identifiers={(DOMAIN, self.key(name))}, name=name)
               for name in ('storage_primary', 'vehicle')}
        before = {name: entities.async_get_or_create(platform, DOMAIN, self.key(name), config_entry=self.entry,
                                                      device_id=old[device].id, suggested_object_id=f'old_{name}')
                  for platform, name, device in (('sensor', 'battery_soc', 'storage_primary'),
                                                 ('number', 'battery_min_soc', 'storage_primary'),
                                                 ('number', 'target_soc', 'vehicle'), ('switch', 'fast', 'vehicle'))}
        entities.async_update_entity(before['battery_soc'].entity_id, name='Hausakku SoC')
        removed = self.removals()
        coordinator, _ = self.controller()
        with self.assertNoLogs('homeassistant.helpers.frame', level='WARNING'):
            await self.setup(coordinator)
        # Never deleted and created again: the registry entry, its entity id and its settings stay.
        self.assertEqual(removed, [])
        self.assertEqual(self.hub_card(), {self.entry.entry_id})
        self.assertEqual({name: self.device(self.key(name)).id for name in old}, {name: device.id for name, device in old.items()})
        subentry_of = self.subentry_of()
        for name, entry in before.items():
            with self.subTest(key=name):
                now = entities.async_get(entry.entity_id)
                self.assertEqual((now.id, now.unique_id), (entry.id, entry.unique_id))
                self.assertEqual(subentry_of[self.key(name)], storage if name.startswith('battery') else vehicle)
        self.assertEqual(entities.async_get(before['battery_soc'].entity_id).name, 'Hausakku SoC')

    async def test_a_storage_group_stays_on_the_hub_and_each_storage_in_its_subentry(self):
        garage, cellar = self.add('storage', self.GARAGE), self.add('storage', self.CELLAR)
        coordinator, _ = self.controller(devices=json.dumps([self.GARAGE, self.CELLAR]), wallbox_type='none')
        await self.setup(coordinator)
        self.assertEqual(self.hub_card(), {self.entry.entry_id})
        subentry_of = self.subentry_of()
        self.assertIsNone(subentry_of[self.key('battery_soc')])
        self.assertEqual(subentry_of[self.key('storage_garage_battery_soc')], garage)
        self.assertEqual(subentry_of[self.key('storage_cellar_battery_discharge')], cellar)

    async def test_in_a_fleet_the_daily_settings_are_in_the_first_vehicle_and_the_sums_on_the_hub(self):
        first = self.add('vehicle', Fleet.VEHICLES[0])
        second = self.add('vehicle', Fleet.VEHICLES[1])
        self.add('vehicle', Fleet.VEHICLES[2])
        coordinator, app = self.controller()
        self.fleet(app, Fleet.VEHICLES)
        await self.setup(coordinator)
        subentry_of = self.subentry_of()
        for name in FLEET_PRIMARY:
            with self.subTest(key=name):
                self.assertEqual(subentry_of[self.key(name)], first)
        for name in FLEET_HUB:
            with self.subTest(key=name):
                self.assertIsNone(subentry_of[self.key(name)])
        self.assertEqual(subentry_of[self.key('vehicle_ev2_car_soc')], second)
        self.assertEqual(self.device(self.key('vehicle_ev2')).config_subentry_id, second)

    async def test_a_deleted_storage_subentry_takes_its_device_and_the_values_return_with_their_entity_id(self):
        storage = self.add('storage', self.GARAGE)
        coordinator, app = self.controller(devices=json.dumps([self.GARAGE]))
        await self.setup(coordinator)
        entities = er.async_get(self.hass)
        soc = entities.async_get_entity_id('sensor', DOMAIN, self.key('battery_soc'))
        self.hass.config_entries.async_remove_subentry(self.entry, storage)
        await self.settle()
        self.assertIsNone(self.device(self.key('storage_garage')))
        # The entry is reloaded without a listed storage; the site values wait on the hub.
        app.config.options['devices'] = json.dumps([])
        await self.setup(coordinator)
        self.assertEqual(entities.async_get_entity_id('sensor', DOMAIN, self.key('battery_soc')), soc)
        self.assertIsNone(self.subentry_of()[self.key('battery_soc')])
        self.assertEqual(self.placement()[self.key('battery_soc')], self.entry.entry_id)



class BatteryOutlook(DeviceCase):
    """"Voll oder leer um" is a timestamp: every new state is a logbook entry of the storage device."""
    START = datetime(2026, 12, 17, 12, 0, 7, tzinfo=timezone.utc)

    async def changes(self, polls):
        """Poll once per ``(seconds after START, forecast SoC by minutes after START)``.

        Returns the written states and every state change after the first poll."""
        coordinator, _ = self.controller()
        await self.setup(coordinator)
        entity_id = er.async_get(self.hass).async_get_entity_id('sensor', DOMAIN, self.key('tile_battery_outlook::'))
        changes = []

        @callback
        def listen(event):
            if event.data['entity_id'] == entity_id and event.data['old_state'] is not None \
                    and event.data['old_state'].state != event.data['new_state'].state:
                changes.append(event.data['new_state'].state)
        self.hass.bus.async_listen('state_changed', listen)
        states = []
        with patch('custom_components.eos_energiezentrale.bridge.overview.datetime') as clock, \
                patch('custom_components.eos_energiezentrale.sensor.datetime') as own_clock:
            for seconds, forecast in polls:
                now = self.START + timedelta(seconds=seconds)
                clock.now.side_effect = own_clock.now.side_effect = lambda zone=None, now=now: now.astimezone(zone)
                rows = [{'time': (self.START + timedelta(minutes=minutes)).isoformat(), 'battery_soc': soc}
                        for minutes, soc in forecast]
                coordinator.async_set_updated_data({'live': {'battery_soc': 50.0 + seconds / 1000},
                                                    'settings': {'battery_min_soc': 10, 'battery_max_soc': 95},
                                                    'forecast': rows})
                await self.hass.async_block_till_done()
                states.append(self.hass.states.get(entity_id))
                if len(states) == 1:
                    # From "unknown" at the start to the first value.
                    changes.clear()
        return states, changes

    def at(self, minutes):
        return (self.START.replace(second=0) + timedelta(minutes=minutes)).isoformat(timespec='seconds')

    async def test_a_time_that_follows_the_clock_does_not_change_the_state_every_poll(self):
        # Full within the current forecast row (from minute -10): the time is "now" at every poll, 15 s apart.
        states, changes = await self.changes([(15 * poll, [(-10, 95)]) for poll in range(60)])
        self.assertEqual(changes, [])
        self.assertEqual(states[0].state, self.at(0))
        self.assertEqual(states[0].attributes['state'], 'full')

    async def test_a_forecast_that_moves_by_minutes_keeps_its_time(self):
        states, changes = await self.changes([(0, [(120, 95)]), (15, [(124, 95)]), (30, [(117, 95)])])
        self.assertEqual(changes, [])
        self.assertEqual(states[-1].state, self.at(120))

    async def test_a_real_move_and_a_flip_between_full_and_empty_are_written(self):
        states, changes = await self.changes([(0, [(120, 95)]), (15, [(150, 95)]), (30, [(151, 10)]), (45, [(60, 50)]),
                                              (60, [(120, 95)])])
        self.assertEqual(changes, [self.at(150), self.at(151), 'unknown', self.at(120)])
        self.assertEqual(states[2].attributes['state'], 'empty')

    async def test_the_changing_state_of_charge_of_a_steady_storage_writes_nothing(self):
        states, _ = await self.changes([(seconds, [(60, 50)]) for seconds in (0, 15, 30)])
        self.assertEqual({state.last_updated for state in states}, {states[0].last_updated})
        self.assertEqual(states[0].attributes['state'], 'steady')
        self.assertNotIn('soc', states[0].attributes)
