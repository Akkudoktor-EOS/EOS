"""The device list of a plugin choice: plain names, sorted, with a sensible preselection.

Names come from the translations (``selector.plugin_choice_<kind>``), with the plugin's own
name for plugins without a translation. A storage is preselected best effort from what Home
Assistant already has: the integration of the energy dashboard battery, else a known
integration with entities; otherwise the plugin for any storage through Home Assistant. A
wallbox is preselected from a known wallbox integration, otherwise "no own wallbox".
"""
import logging

from homeassistant.helpers import entity_registry as er

from .energy_prefs import async_suggestions
from .translations import _translations, flow_language

_LOGGER = logging.getLogger(__name__)
# Integration (entity platform) -> storage plugin for that hardware.
STORAGE_PLATFORMS = {'huawei_solar': 'huawei_modbus', 'victron_gx': 'victron_gx', 'victron_mqtt': 'victron_ha',
                     'fronius_modbus': 'fronius', 'fronius': 'fronius_modbus'}
# Integration -> wallbox plugin for that charger.
WALLBOX_PLATFORMS = {'nrgkick': 'nrgkick', 'goecharger_api2': 'goe_http_v2', 'goecharger': 'goe_http_v2'}
DEFAULTS = {'battery': 'generic', 'inverter': 'generic', 'wallbox': 'none'}


def choice_labels(language, kind):
    """Translated names of the plugins of a kind (file access: executor)."""
    labels = {}
    for code in ('en', language):
        labels.update(_translations(code).get('selector', {}).get(f'plugin_choice_{kind}', {}).get('options', {}))
    return {key: label for key, label in labels.items() if label}


async def async_plugin_choices(flow, kind, registry, include_none=True):
    """Options of the plugin choice, sorted by their name in the flow language."""
    labels = await flow.hass.async_add_executor_job(choice_labels, flow_language(flow), kind)
    rows = [{'value': key, 'label': labels.get(key) or factory.info.name} for key, factory in registry.items()
            if include_none or key != 'none']
    return sorted(rows, key=lambda row: row['label'].casefold())


def detected_storage(hass, suggestions, registry):
    """The storage plugin that fits the integrations of this Home Assistant, or None."""
    entities = er.async_get(hass)
    battery = suggestions.get('battery_soc') or suggestions.get('battery_power')
    entry = entities.async_get(battery) if battery else None
    if entry is not None and STORAGE_PLATFORMS.get(entry.platform) in registry:
        return STORAGE_PLATFORMS[entry.platform]
    platforms = {row.platform for row in entities.entities.values()}
    return next((plugin for platform, plugin in STORAGE_PLATFORMS.items()
                 if platform in platforms and plugin in registry), None)


def detected_wallbox(hass, registry):
    """The wallbox plugin of a charger integration of this Home Assistant, or None."""
    platforms = {row.platform for row in er.async_get(hass).entities.values()}
    return next((plugin for platform, plugin in WALLBOX_PLATFORMS.items()
                 if platform in platforms and plugin in registry), None)


async def async_default_plugin(hass, kind, registry, suggestions=None):
    """The preselected plugin of a new device."""
    fallback = DEFAULTS[kind] if DEFAULTS[kind] in registry else next(iter(registry))
    if kind == 'wallbox':
        return detected_wallbox(hass, registry) or fallback
    if kind != 'battery':
        return fallback
    if suggestions is None:
        suggestions = await async_suggestions(hass)
    return detected_storage(hass, suggestions or {}, registry) or fallback
