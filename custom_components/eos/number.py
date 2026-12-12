"""Ladeziel je E-Auto."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EosConfigEntry
from .const import SUBENTRY_EV
from .coordinator import EosCoordinator
from .devices import EosDevice
from .sensor import EosDeviceEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    for dev in coordinator.devices:
        if dev.kind == SUBENTRY_EV:
            async_add_entities(
                [EvTargetNumber(coordinator, dev)], config_subentry_id=dev.subentry_id
            )


class EvTargetNumber(EosDeviceEntity, NumberEntity):
    _attr_translation_key = "ev_target"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: EosCoordinator, dev: EosDevice) -> None:
        super().__init__(coordinator, dev, "target_soc")

    @property
    def native_value(self) -> float | None:
        return self.dev.target_soc

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_ev_target(self.dev, value)
        self.async_write_ha_state()
