"""Akkudoktor-EOS als Energie-Optimierer in Home Assistant."""

from __future__ import annotations

import logging
from pathlib import Path

from aiohttp import web
from homeassistant.components import webhook
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import EosClient
from .const import CARD_URL, CONF_URL, CONF_WEBHOOK_ID, DOMAIN, STATIC_URL
from .coordinator import EosCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BUTTON,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.TIME,
]
_FRONTEND_KEY = f"{DOMAIN}_frontend"

EosConfigEntry = ConfigEntry[EosCoordinator]


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Plan-Karte ausliefern und automatisch laden (keine manuelle Ressource noetig)."""
    if hass.data.get(_FRONTEND_KEY):
        return
    hass.data[_FRONTEND_KEY] = True
    folder = Path(__file__).parent / "frontend"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC_URL, str(folder), cache_headers=False)]
    )
    card = folder / "eos-plan-card.js"
    version = await hass.async_add_executor_job(
        lambda: card.stat().st_mtime_ns if card.exists() else 0
    )
    add_extra_js_url(hass, f"{CARD_URL}?v={version}")


async def async_setup_entry(hass: HomeAssistant, entry: EosConfigEntry) -> bool:
    await _async_register_frontend(hass)
    client = EosClient(async_get_clientsession(hass), entry.data[CONF_URL])
    coordinator = EosCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    if webhook_id := entry.data.get(CONF_WEBHOOK_ID):

        async def _handle_webhook(
            hass: HomeAssistant, _webhook_id: str, request: web.Request
        ) -> web.Response:
            _LOGGER.debug("EOS meldet neue Loesung")
            coordinator.async_webhook_notified()
            return web.Response(status=204)

        webhook.async_register(
            hass, DOMAIN, "Akkudoktor EOS", webhook_id, _handle_webhook, local_only=True
        )

    await coordinator.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    if not hass.services.has_service(DOMAIN, "optimize"):

        async def _optimize(call: ServiceCall) -> None:
            for e in hass.config_entries.async_loaded_entries(DOMAIN):
                await e.runtime_data.async_optimize_now()

        hass.services.async_register(DOMAIN, "optimize", _optimize)
    return True


async def _async_reload(hass: HomeAssistant, entry: EosConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: EosConfigEntry) -> bool:
    await entry.runtime_data.async_stop()
    if webhook_id := entry.data.get(CONF_WEBHOOK_ID):
        webhook.async_unregister(hass, webhook_id)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
