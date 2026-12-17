"""Shared Home Assistant test base; no tests are defined here."""
from datetime import timedelta
import importlib
import json
import logging
from threading import RLock
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import EntityPlatform

from custom_components.eos_energiezentrale.const import DOMAIN
from custom_components.eos_energiezentrale.coordinator import EnergyCoordinator
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from custom_components.eos_energiezentrale.panel.frontend import websocket_request

from helpers.common import DEFAULTS, temporary_project_directory


class HomeAssistantCase(unittest.IsolatedAsyncioTestCase):
    """A real HA core with one config entry in a temporary configuration directory."""

    async def asyncSetUp(self):
        self.directory_context = temporary_project_directory()
        self.directory = self.directory_context.__enter__()
        self.hass = HomeAssistant(str(self.directory))
        self.hass.config_entries = ConfigEntries(self.hass, {})
        self.entry = ConfigEntry(domain=DOMAIN, data=dict(DEFAULTS), options={}, version=1,
            minor_version=1, source="user", title="Energy", unique_id=DOMAIN,
            discovery_keys=MappingProxyType({}), subentries_data=[])
        await self.hass.config_entries.async_initialize()
        # Home Assistant always has its registries; devices and entities are kept there.
        dr.async_setup(self.hass)
        await dr.async_load(self.hass, load_empty=True)
        await er.async_load(self.hass, load_empty=True)
        with patch.object(self.hass.config_entries, "async_setup", new_callable=AsyncMock):
            await self.hass.config_entries.async_add(self.entry)

    async def asyncTearDown(self):
        await self.hass.async_stop(force=True)
        self.directory_context.__exit__(None, None, None)

    def controller(self):
        """A coordinator around a controller double whose snapshot reflects its state."""
        app = Mock(lock=RLock(), armed=False, owned=False)
        app.config.daily = daily_settings({}, 20)
        app.config.options = dict(DEFAULTS)
        app.config.zone = ZoneInfo(DEFAULTS['timezone'])
        app.config.directory = self.directory
        app.config.influx.url = None
        app.errors = {}
        app.history.read.return_value = []
        app.snapshot.side_effect = lambda _: {"armed": app.armed, "live": {}, "errors": dict(app.errors),
                                             "settings": dict(app.config.daily), 'zone':DEFAULTS['timezone']}
        self.entry.runtime_data = EnergyCoordinator(self.hass, self.entry, app)
        return self.entry.runtime_data, app

    async def poll(self, coordinator):
        """One regular poll through HA's public refresh; returns the published snapshot."""
        await coordinator.async_refresh()
        return coordinator.data

    async def add_platforms(self, *names):
        """Set up entity platforms of the integration as Home Assistant does, registries included.

        Returns the platforms by name; ``platform.entities`` holds the entities added so far."""
        names = names or ('sensor', 'binary_sensor', 'switch', 'number', 'select', 'text')
        found = {}
        for name in names:
            platform = EntityPlatform(hass=self.hass, logger=logging.getLogger(__name__), domain=name,
                                      platform_name=DOMAIN, platform=importlib.import_module(
                                          'custom_components.eos_energiezentrale.' + name),
                                      scan_interval=timedelta(seconds=30), entity_namespace=None)
            await platform.async_setup_entry(self.entry)
            found[name] = platform
        await self.settle()
        return found

    async def settle(self):
        """Wait until every task started by the integration, also in the background, is done."""
        await self.hass.async_block_till_done(wait_background_tasks=True)


class WebSocketClient:
    """Sends panel requests through HA's real websocket dispatcher, schema and admin check included."""

    def __init__(self, hass, *, admin=True):
        websocket_api.async_register_command(hass, websocket_request)
        self.hass = hass
        self.messages = []
        user = SimpleNamespace(is_admin=admin, id='user', name='Test')
        self.connection = ActiveConnection(logging.getLogger(__name__), hass, self._send, user, None, None)
        self.next_id = 0

    def _send(self, message):
        self.messages.append(json.loads(message) if isinstance(message, (str, bytes)) else message)

    async def request(self, action=None, values=None, **message):
        """The answer to one request: ``{'success': ..., 'result': ...}`` or ``{'error': {...}}``."""
        self.next_id += 1
        message = {'id': self.next_id, 'type': DOMAIN + '/request', **message}
        if action is not None:
            message['action'] = action
        if values is not None:
            message['values'] = values
        self.connection.async_handle(message)
        await self.hass.async_block_till_done(wait_background_tasks=True)
        answers = [item for item in self.messages if item.get('id') == self.next_id]
        assert len(answers) == 1, answers
        return answers[0]
