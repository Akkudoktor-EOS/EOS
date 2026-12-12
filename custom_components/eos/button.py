"""Knopf: sofort neu optimieren."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EosConfigEntry
from .sensor import EosEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([EosOptimizeButton(entry.runtime_data, "optimize")])


class EosOptimizeButton(EosEntity, ButtonEntity):
    _attr_translation_key = "optimize"

    def __init__(self, coordinator, key: str) -> None:
        super().__init__(coordinator, key)

    async def async_press(self) -> None:
        await self.coordinator.async_optimize_now()
