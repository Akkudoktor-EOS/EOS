"""Explicit controller ownership and everyday charging switches."""
from homeassistant.components.switch import SwitchEntity
from homeassistant.exceptions import HomeAssistantError

from .entity import ApplianceEntity, EnergyEntity, add_entities, track_appliances


# Separate control areas; a switch exists only with a matching controllable device.
AREAS = {"control_battery": "battery", "control_vehicle": "vehicle"}


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    controllable = getattr(coordinator.app, "controllable", None)
    areas = [key for key, area in AREAS.items() if callable(controllable) and controllable(area)]
    add_entities(async_add_entities, [EnergySwitch(coordinator, key) for key in
                                      ("control", *areas, "pv", "fast", "battery_pv_support", "battery_pv_start", "phase_auto")])
    track_appliances(coordinator, entry, async_add_entities, lambda row: [ApplianceAutomatic(coordinator, row, "auto")])


class EnergySwitch(EnergyEntity, SwitchEntity):
    @property
    def is_on(self):
        data = self.coordinator.data or {}
        if self.key in AREAS:
            return bool(((data.get("control") or {}).get(AREAS[self.key]) or {}).get("enabled"))
        return bool(data.get("armed") if self.key == "control" else data.get("settings", {}).get(self.key))

    async def _set(self, enabled):
        try:
            if self.key == "control":
                await self.coordinator.async_change(enabled=enabled, source=self.change_source())
            elif self.key in AREAS:
                await self.coordinator.async_change(control={AREAS[self.key]: enabled}, source=self.change_source())
            else:
                await self.coordinator.async_change(settings={self.key: enabled}, source=self.change_source())
        except (ValueError, OSError, TimeoutError) as error:
            raise HomeAssistantError("Control change was not confirmed") from error

    async def async_turn_on(self, **kwargs):
        await self._set(True)

    async def async_turn_off(self, **kwargs):
        await self._set(False)


class ApplianceAutomatic(ApplianceEntity, SwitchEntity):
    """Allows the appliance to start on its own at the time EOS plans; switching off all control ends it."""

    @property
    def is_on(self):
        row = self.row
        return None if row is None else bool(row.get("auto"))

    async def async_turn_on(self, **kwargs):
        await self.change(auto=True)

    async def async_turn_off(self, **kwargs):
        await self.change(auto=False)
