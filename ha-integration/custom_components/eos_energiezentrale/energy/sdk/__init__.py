"""Plugin SDK: the public, versioned API for device plugins.

Device plugins import only from this package (``from ..sdk import ...``) and from
``plugins._transport``. Everything else in ``energy`` is internal and may change
without notice. ``API_VERSION`` changes when a plugin has to be adapted.
"""
from .contracts import (
    API_VERSION, BatteryCommand, BatteryDriver, BatteryFeatures, BatteryReading, InverterDriver,
    InverterReading, Measurement, PluginContractError, PluginField, PluginInfo, PowerSupplyReading,
    UnsupportedFeature, WallboxDriver, WallboxFeatures, WallboxReading,
)
from .device_io import DeviceConfirmationError, DeviceNotReady, PendingStart, confirmed_state, entities
from .diagnostics import entity_reading, partial_read_failure, plugin_operation, report_plugin_read
from .entity_wallbox import EntityWallbox
from .failures import DeviceReadError, GridChargeUnavailable, HardwareAPIError, PluginParameterError
from .http import NoRedirect, RequestDeadline, base_url, request
from .parameters import parameters
from .power_supply import aggregate_supply, checked_supply, fronius_entity_supply
from .sanitiser import bounded
from .states import reading, report_time
from .storage_pool import distribute, total
from .values import instant, number

__all__ = [
    'API_VERSION', 'BatteryCommand', 'BatteryDriver', 'BatteryFeatures', 'BatteryReading', 'InverterDriver',
    'InverterReading', 'Measurement', 'PluginContractError', 'PluginField', 'PluginInfo', 'PowerSupplyReading',
    'UnsupportedFeature', 'WallboxDriver', 'WallboxFeatures', 'WallboxReading',
    'DeviceConfirmationError', 'DeviceNotReady', 'PendingStart', 'confirmed_state', 'entities',
    'entity_reading', 'partial_read_failure', 'plugin_operation', 'report_plugin_read',
    'EntityWallbox', 'DeviceReadError', 'GridChargeUnavailable', 'HardwareAPIError', 'PluginParameterError',
    'NoRedirect', 'RequestDeadline', 'base_url', 'request', 'parameters',
    'aggregate_supply', 'checked_supply', 'fronius_entity_supply', 'bounded', 'reading', 'report_time',
    'distribute', 'total', 'instant', 'number',
]
