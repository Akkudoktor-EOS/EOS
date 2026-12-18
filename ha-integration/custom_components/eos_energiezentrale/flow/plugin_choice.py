"""The device list of a plugin choice: plain names, sorted, with a sensible preselection.

Names come from the translations (``selector.plugin_choice_<kind>``), with the plugin's own
name for plugins without a translation. A storage is asked by its maker (``MAKERS``); which
plugin of the maker fits follows from what Home Assistant already has: the integration of the
battery the detection found (``flow/detect.py``, also the table of the known integrations), else
an installed integration of the maker, else the plugin that talks to the device itself. A PV
inverter of another maker never decides for the storage. A wallbox is preselected from a known
wallbox integration, otherwise "no own wallbox".
"""
import logging

from homeassistant.helpers import entity_registry as er

from .energy_prefs import async_suggestions
from .translations import _translations, flow_language

_LOGGER = logging.getLogger(__name__)
DEFAULTS = {'battery': 'generic', 'inverter': 'generic', 'wallbox': 'none'}
# "Von welchem Hersteller ist dein Speicher?": the plugins of each maker, the one talking to the device itself last.
MAKERS = {'deye': ('deye_modbus',), 'fronius': ('fronius', 'fronius_modbus'), 'huawei': ('huawei_modbus',),
          'victron': ('victron_gx', 'victron_ha', 'victron_modbus'), 'other': ('generic',)}


def platform_plugins(kind):
    """Integration (entity platform) -> plugin for that hardware, from the table of the detection."""
    from .detect import INTEGRATIONS
    return {platform: row.plugin for platform, row in INTEGRATIONS.items()
            if row.kind == kind and row.plugin and row.plugin != 'generic'}


def makers(registry):
    """The makers whose plugins are installed, and the plugins of no known maker by their id."""
    listed = {plugin for plugins in MAKERS.values() for plugin in plugins}
    found = [maker for maker, plugins in MAKERS.items() if maker != 'other' and any(plugin in registry for plugin in plugins)]
    return [*found, *sorted(plugin for plugin in registry if plugin not in listed), *(('other',) if 'generic' in registry else ())]


def maker_of(plugin):
    return next((maker for maker, plugins in MAKERS.items() if plugin in plugins), plugin)


def found_storages(hass, suggestions, registry):
    """Plugins of the storages the detection finds in Home Assistant, surest first."""
    from .detect import STORAGE, detect, records
    rows = detect(*records(hass), suggestions or {}, registries={'battery': registry})[STORAGE]
    return list(dict.fromkeys(row.plugin for row in rows if row.plugin in registry))


def maker_plugins(hass, maker, registry, suggestions=None):
    """The plugins that fit a maker here: the one of the battery found in Home Assistant, else of an installed
    integration of the maker, else the one talking to the device itself.

    Several are returned only when Home Assistant cannot tell (two integrations of the maker)."""
    plugins = [plugin for plugin in MAKERS.get(maker, (maker,)) if plugin in registry]
    if len(plugins) <= 1:
        return plugins
    found = [plugin for plugin in found_storages(hass, suggestions, registry) if plugin in plugins]
    if found:
        return found
    platforms = {entry.platform for entry in er.async_get(hass).entities.values()}
    installed = [plugin for platform, plugin in platform_plugins('storage').items()
                 if platform in platforms and plugin in plugins]
    return list(dict.fromkeys(installed)) or plugins[-1:]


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
    """The storage plugin that fits the battery of this Home Assistant, or None.

    The integration of the dashboard battery decides, else the battery the detection finds; an installed
    integration without a battery (a PV inverter of another maker) says nothing about the storage."""
    entities = er.async_get(hass)
    table = platform_plugins('storage')
    battery = suggestions.get('battery_soc') or suggestions.get('battery_power')
    entry = entities.async_get(battery) if battery else None
    if entry is not None and table.get(entry.platform) in registry:
        return table[entry.platform]
    return next((plugin for plugin in found_storages(hass, suggestions, registry) if plugin != 'generic'), None)


def detected_wallbox(hass, registry):
    """The wallbox plugin of a charger integration of this Home Assistant, or None."""
    platforms = {row.platform for row in er.async_get(hass).entities.values()}
    return next((plugin for platform, plugin in platform_plugins('wallbox').items()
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
