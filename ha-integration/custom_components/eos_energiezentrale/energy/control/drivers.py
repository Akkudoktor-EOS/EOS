"""Plugin classes discovered in the plugins package, grouped by device kind."""
from .plugin_registry import load_plugins

BATTERY_DRIVERS, WALLBOX_DRIVERS, INVERTER_DRIVERS, PLUGIN_ERRORS = load_plugins(include_inverters=True)
