"""Devices of other integrations in Home Assistant's registries, for the found-device lists; no tests here."""
from types import MappingProxyType

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import device_registry as dr, entity_registry as er

# Device: (maker, model, name, entities as (domain, platform, object id, device class, unit, name)).
HOUSE = {
    'luna': ('Huawei', 'LUNA2000', 'LUNA2000', [
        ('sensor', 'huawei_solar', 'luna_soc', 'battery', '%', 'Batteries State of capacity'),
        ('sensor', 'huawei_solar', 'luna_power', 'power', 'W', 'Batteries Charge/Discharge power')]),
    'sun': ('Huawei', 'SUN2000-10KTL', 'SUN2000', [
        ('sensor', 'huawei_solar', 'sun_input_power', 'power', 'W', 'Input power')]),
    'id3': ('Volkswagen', 'ID.3', 'ID.3', [
        ('sensor', 'volkswagen_we_connect_id', 'id3_battery_level', 'battery', '%', 'ID.3 Battery level'),
        ('sensor', 'volkswagen_we_connect_id', 'id3_range', 'distance', 'km', 'ID.3 Range'),
        ('binary_sensor', 'volkswagen_we_connect_id', 'id3_plug', 'plug', None, 'ID.3 Plug connected')]),
    'goe': ('go-e', 'Gemini', 'go-eCharger', [
        ('sensor', 'goecharger_api2', 'goe_power', 'power', 'W', 'go-e Power')]),
    'dish': ('Bosch', 'SMV6ZCX42E', 'Geschirrspüler', [
        ('switch', 'home_connect', 'dish_power', None, None, 'Geschirrspüler Power'),
        ('sensor', 'home_connect', 'dish_program_progress', None, '%', 'Program progress')]),
    'plug': ('Shelly', 'Plug S', 'Steckdose Waschmaschine', [
        ('switch', 'shelly', 'plug_relay', None, None, 'Steckdose Waschmaschine'),
        ('sensor', 'shelly', 'plug_power', 'power', 'W', 'Steckdose Waschmaschine Power')]),
    'lamp': ('Shelly', 'Plug S', 'Stehlampe', [
        ('switch', 'shelly', 'lamp_relay', None, None, 'Stehlampe'),
        ('sensor', 'shelly', 'lamp_power', 'power', 'W', 'Stehlampe Power')]),
}


async def add_house(hass, devices=HOUSE):
    """Register the devices of ``devices``; returns their device ids by key."""
    entry = ConfigEntry(domain='demo', data={}, options={}, version=1, minor_version=1, source='user', title='Demo',
                        unique_id='demo', discovery_keys=MappingProxyType({}), subentries_data=[])
    await hass.config_entries.async_add(entry)
    device_registry, entity_registry = dr.async_get(hass), er.async_get(hass)
    ids = {}
    for key, (maker, model, name, entities) in devices.items():
        device = device_registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={('demo', key)},
                                                     manufacturer=maker, model=model, name=name)
        ids[key] = device.id
        for domain, platform, object_id, device_class, unit, title in entities:
            entity_registry.async_get_or_create(domain, platform, object_id, suggested_object_id=object_id,
                                                device_id=device.id, original_device_class=device_class,
                                                unit_of_measurement=unit, original_name=title)
    return ids
