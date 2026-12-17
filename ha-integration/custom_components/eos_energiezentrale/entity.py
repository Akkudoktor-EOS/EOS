"""Shared identity for native Home Assistant entities."""
from homeassistant.const import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .bridge.devices import device_info, site_devices

# Settings changed rarely appear under "Configuration" on the device page, technical status under
# "Diagnostic". Daily controls (control, target SoC, departure, PV and fast charging) stay controls.
CATEGORIES = {
    **dict.fromkeys(('battery_min_soc', 'battery_max_soc', 'battery_pv_support', 'battery_pv_start',
                     'battery_pv_min_soc', 'battery_pv_wait_s', 'battery_pv_surplus_w', 'reserve_w',
                     'regulation_interval_s', 'phase_auto'), EntityCategory.CONFIG),
    **dict.fromkeys(('battery_limits_confirmed', 'release_pending', 'plan_current', 'car_soc_factor'),
                    EntityCategory.DIAGNOSTIC),
}


class EnergyEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, key, device=None):
        """``device`` overrides the device that follows from the key (see ``bridge/devices.py``)."""
        super().__init__(coordinator)
        self.key = key
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_entity_category = CATEGORIES.get(key)
        devices = site_devices(coordinator)
        self._attr_device_info = device_info(device or devices.for_key(key), devices.hub)

    def change_source(self):
        """Who triggered the running service call: a person, an automation or script, or HA itself.

        Only the kind is reported, never a user identity."""
        context = self._context
        if context is not None and context.parent_id:
            return 'entity:automation'
        return 'entity:user' if context is not None and context.user_id else 'entity:system'

    @property
    def available(self):
        return super().available and not self.coordinator.closing
