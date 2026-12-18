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


# One charger as two integrations show it, with an address of the documentation range as its hardware id:
# (integration, name, maker, model, identifier,
#  entities as (domain, object id, device class, unit, name, translation key, category, disabled)).
CHARGER = {
    'evse': ('openevse', 'OpenEVSE 192.0.2.80', 'OpenEVSE', None, '00005e005301', [
        ('binary_sensor', 'fahrzeug_verbunden', 'plug', None, 'Fahrzeug verbunden', 'vehicle', None, False),
        ('number', 'ladegeschwindigkeit', 'current', 'A', 'Ladegeschwindigkeit', 'charge_rate', 'config', False),
        ('sensor', 'ladeleistung', 'power', 'W', 'Ladeleistung', 'charging_power', None, False),
        ('sensor', 'ladezustand_des_fahrzeugs', 'battery', '%', 'Ladezustand des Fahrzeugs', 'vehicle_soc', None, False),
        ('sensor', 'shaper_momentanleistung', 'power', 'W', 'Shaper-Momentanleistung', 'shaper_live_power', None, True),
        ('switch', 'pv_uberschussladen', None, None, 'PV-Überschussladen', 'solar_pv_divert', None, False)]),
    'evse_mqtt': ('mqtt', 'ladepunkt-5301', 'Beispiel Elektronik', 'OpenEVSE V5', 'ladepunkt_00005e005301', [
        ('binary_sensor', 'fahrzeug_verbunden', 'plug', None, 'Fahrzeug verbunden', None, None, False),
        ('number', 'ladestrom', 'current', 'A', 'Ladestrom', None, None, False),
        ('sensor', 'ladeleistung', 'power', 'W', 'Ladeleistung', None, None, False),
        ('sensor', 'ladeleistung_roh', 'power', 'W', 'Ladeleistung', None, None, True),
        ('sensor', 'fahrzeug_soc', 'battery', '%', 'Fahrzeug-SoC', None, None, False),
        ('sensor', 'fahrzeug_reichweite', 'distance', 'km', 'Fahrzeug-Reichweite', None, None, False),
        ('switch', 'laden_erlaubt', None, None, 'Laden erlaubt', None, None, False)]),
}


async def add_charger(hass, devices=CHARGER):
    """Register the devices of ``devices``, each in the config entry of its integration; returns their ids."""
    device_registry, entity_registry = dr.async_get(hass), er.async_get(hass)
    ids = {}
    for key, (platform, name, maker, model, identifier, entities) in devices.items():
        entry = ConfigEntry(domain=platform, data={}, options={}, version=1, minor_version=1, source='user', title=name,
                            unique_id=key, discovery_keys=MappingProxyType({}), subentries_data=[])
        await hass.config_entries.async_add(entry)
        device = device_registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(platform, identifier)},
                                                     manufacturer=maker, model=model, name=name)
        ids[key] = device.id
        start = name.lower().replace(' ', '_').replace('.', '_').replace('-', '_')
        for domain, object_id, device_class, unit, title, translation_key, category, disabled in entities:
            entity_registry.async_get_or_create(
                domain, platform, f'{key}_{object_id}', suggested_object_id=f'{start}_{object_id}', device_id=device.id,
                original_device_class=device_class, unit_of_measurement=unit, original_name=f'{name} {title}',
                translation_key=translation_key, entity_category=er.EntityCategory(category) if category else None,
                disabled_by=er.RegistryEntryDisabler.INTEGRATION if disabled else None)
    return ids
