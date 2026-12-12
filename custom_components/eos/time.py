"""Abfahrtszeit je E-Auto."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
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
                [EvDepartureTime(coordinator, dev)], config_subentry_id=dev.subentry_id
            )


class EvDepartureTime(EosDeviceEntity, TimeEntity):
    _attr_translation_key = "ev_departure"

    def __init__(self, coordinator: EosCoordinator, dev: EosDevice) -> None:
        super().__init__(coordinator, dev, "departure")

    @property
    def native_value(self) -> time | None:
        return self.dev.departure

    async def async_set_value(self, value: time) -> None:
        await self.coordinator.async_set_ev_departure(self.dev, value)
        self.async_write_ha_state()
