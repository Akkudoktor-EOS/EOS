"""Schalter je Geraet: „Automatisch steuern“ (aus = Probelauf)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import EosConfigEntry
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
        if dev.control != "none":
            async_add_entities(
                [AutoControlSwitch(coordinator, dev)], config_subentry_id=dev.subentry_id
            )


class AutoControlSwitch(EosDeviceEntity, SwitchEntity, RestoreEntity):
    _attr_translation_key = "auto_control"

    def __init__(self, coordinator: EosCoordinator, dev: EosDevice) -> None:
        super().__init__(coordinator, dev, "auto_control")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        # Sicherheitsvoreinstellung: aus (Probelauf), bis jemand bewusst einschaltet.
        self.coordinator.controller.state(self.dev).auto = bool(last and last.state == STATE_ON)
        # Vorgabe-Text sofort passend zum wiederhergestellten Schalter berechnen
        self.hass.async_create_task(self.coordinator._async_apply_controls())  # noqa: SLF001

    @property
    def is_on(self) -> bool:
        return self.coordinator.controller.state(self.dev).auto

    async def _set(self, value: bool) -> None:
        st = self.coordinator.controller.state(self.dev)
        st.auto = value
        st.last_key = None  # beim Einschalten sofort senden
        self.async_write_ha_state()
        if not value:
            # Sicher zuruecklassen: Leistungs-/Netz-Sollwert auf Normalbetrieb
            await self.coordinator.controller.async_release(self.dev)
        await self.coordinator._async_apply_controls()  # noqa: SLF001

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
