"""Devices Home Assistant already knows, found for the setup: storages, cars, wallboxes, appliances."""
from custom_components.eos_energiezentrale.energy.control.devices import REGISTRIES
from custom_components.eos_energiezentrale.energy.control.drivers import WALLBOX_DRIVERS
from custom_components.eos_energiezentrale.flow.detect import (
    APPLIANCE, HIGH, INTEGRATIONS, LOW, STORAGE, VEHICLE, WALLBOX, DeviceRecord, EntityRecord, detect, pair,
)

PLUGINS = {'battery': REGISTRIES['battery'], 'wallbox': WALLBOX_DRIVERS}


def house():
    """A Huawei hybrid, a VW ID., a go-e Charger, a Home Connect dishwasher, a Shelly plug and decoys."""
    devices = [DeviceRecord('luna', 'LUNA2000', 'Huawei', 'LUNA2000'), DeviceRecord('sun', 'SUN2000', 'Huawei', 'SUN2000-10KTL'),
               DeviceRecord('id3', 'ID.3', 'Volkswagen', 'ID.3'), DeviceRecord('goe', 'go-eCharger', 'go-e', 'Gemini'),
               DeviceRecord('dish', 'Geschirrspüler', 'Bosch', 'SMV6ZCX42E'),
               DeviceRecord('plug', 'Steckdose Waschmaschine', 'Shelly', 'Plug S'),
               DeviceRecord('lamp', 'Stehlampe', 'Shelly', 'Plug S'), DeviceRecord('phone', 'Pixel', 'Google', 'Pixel 9')]
    entities = [
        EntityRecord('sensor.luna_soc', 'luna', 'huawei_solar', 'battery', '%', 'Batteries State of capacity'),
        EntityRecord('sensor.luna_power', 'luna', 'huawei_solar', 'power', 'W', 'Batteries Charge/Discharge power'),
        EntityRecord('sensor.sun_input_power', 'sun', 'huawei_solar', 'power', 'W', 'Input power'),
        EntityRecord('sensor.id3_battery_level', 'id3', 'volkswagen_we_connect_id', 'battery', '%', 'ID.3 Battery level'),
        EntityRecord('sensor.id3_range', 'id3', 'volkswagen_we_connect_id', 'distance', 'km', 'ID.3 Range'),
        EntityRecord('binary_sensor.id3_plug', 'id3', 'volkswagen_we_connect_id', 'plug', None, 'ID.3 Plug connected'),
        EntityRecord('sensor.goe_power', 'goe', 'goecharger_api2', 'power', 'W', 'go-e Power'),
        EntityRecord('switch.dish_power', 'dish', 'home_connect', None, None, 'Geschirrspüler Power'),
        EntityRecord('sensor.dish_program_progress', 'dish', 'home_connect', None, '%', 'Program progress'),
        EntityRecord('switch.plug_relay', 'plug', 'shelly', None, None, 'Steckdose Waschmaschine'),
        EntityRecord('sensor.plug_power', 'plug', 'shelly', 'power', 'W', 'Steckdose Waschmaschine Power'),
        EntityRecord('switch.lamp_relay', 'lamp', 'shelly', None, None, 'Stehlampe'),
        EntityRecord('sensor.lamp_power', 'lamp', 'shelly', 'power', 'W', 'Stehlampe Power'),
        # A phone reports a battery level too; without range or plug it is no car.
        EntityRecord('sensor.pixel_battery_level', 'phone', 'mobile_app', 'battery', '%', 'Pixel Battery level'),
    ]
    return devices, entities


def test_a_house_is_found_with_plugin_mapping_and_confidence():
    found = detect(*house(), registries=PLUGINS)
    (storage,) = found[STORAGE]
    assert (storage.name, storage.plugin, storage.confidence, storage.values) == (
        'Huawei LUNA2000 (Speicher)', 'huawei_modbus', HIGH, {})
    (car,) = found[VEHICLE]
    assert (car.name, car.confidence, car.values) == ('Volkswagen ID.3 (E-Auto)', HIGH, {
        'soc_entity': 'sensor.id3_battery_level', 'range_entity': 'sensor.id3_range',
        'connected_entity': 'binary_sensor.id3_plug'})
    (wallbox,) = found[WALLBOX]
    assert (wallbox.plugin, wallbox.confidence) == ('goe_http_v2', HIGH)
    assert pair(found[VEHICLE], found[WALLBOX]) == {car.key: wallbox}
    appliances = {row.title: (row.values, row.confidence) for row in found[APPLIANCE]}
    # The lamp's names say nothing about an appliance: it is not offered.
    assert appliances == {
        'Bosch SMV6ZCX42E': ({'kind': 'dishwasher', 'entity': 'switch.dish_power'}, HIGH),
        'Shelly Plug S': ({'kind': 'washer', 'power_entity': 'sensor.plug_power', 'entity': 'switch.plug_relay'}, HIGH),
    }


def test_a_storage_of_an_unknown_integration_is_mapped_to_the_generic_battery():
    devices = [DeviceRecord('akku', 'Akku', 'Eigenbau', 'Akku')]
    entities = [EntityRecord('sensor.akku_soc', 'akku', 'modbus', 'battery', '%', 'Akku Ladezustand'),
                EntityRecord('sensor.akku_ladeleistung', 'akku', 'modbus', 'power', 'W', 'Akku Ladeleistung'),
                EntityRecord('sensor.akku_entladeleistung', 'akku', 'modbus', 'power', 'W', 'Akku Entladeleistung'),
                EntityRecord('select.akku_modus', 'akku', 'modbus', None, None, 'Akku Modus'),
                EntityRecord('number.akku_ladegrenze', 'akku', 'modbus', None, 'W', 'Akku Ladegrenze'),
                EntityRecord('number.akku_entladegrenze', 'akku', 'modbus', None, 'W', 'Akku Entladegrenze')]
    (storage,) = detect(devices, entities, registries=PLUGINS)[STORAGE]
    assert (storage.plugin, storage.values) == ('generic', {
        'soc': 'sensor.akku_soc', 'charge_power': 'sensor.akku_ladeleistung',
        'discharge_power': 'sensor.akku_entladeleistung', 'mode': 'select.akku_modus',
        'charge_limit': 'number.akku_ladegrenze', 'discharge_limit': 'number.akku_entladegrenze'})
    # Not a known integration and not the dashboard battery: the user confirms.
    assert storage.confidence == LOW
    dashboard = detect(devices, entities, {'battery_soc': 'sensor.akku_soc'}, registries=PLUGINS)[STORAGE]
    assert dashboard[0].confidence == HIGH


def test_devices_already_in_the_setup_and_empty_houses_give_nothing():
    devices, entities = house()
    found = detect(devices, entities, taken={'sensor.luna_soc', 'sensor.id3_battery_level'}, registries=PLUGINS)
    assert (found[STORAGE], found[VEHICLE]) == ([], [])
    assert detect([], []) == {STORAGE: [], VEHICLE: [], WALLBOX: [], APPLIANCE: []}


def test_appliances_listed_in_the_energy_dashboard_are_offered():
    devices = [DeviceRecord('heat', 'Heizstab', 'Shelly', 'Pro 1PM')]
    entities = [EntityRecord('switch.heat', 'heat', 'shelly', None, None, 'Relais'),
                EntityRecord('sensor.heat_power', 'heat', 'shelly', 'power', 'W', 'Leistung')]
    (row,) = detect(devices, entities, {'device_consumption': ['sensor.heat_power']})[APPLIANCE]
    assert row.values['kind'] == 'water_heater'


def test_every_integration_names_a_kind_and_core_ones_exist_in_home_assistant():
    import homeassistant.components as components
    from pathlib import Path
    folder = Path(components.__path__[0])
    for domain, integration in INTEGRATIONS.items():
        assert integration.kind in (STORAGE, VEHICLE, WALLBOX, APPLIANCE)
        if integration.verified:
            assert (folder / domain).is_dir(), domain
