"""EOS Energiezentrale custom integration."""
from pathlib import Path
import logging

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.event import async_track_utc_time_change
from homeassistant.helpers import config_validation as cv

from .bridge.adapter import HomeAssistantAdapter
from .bridge.configuration import ENTRY_VERSION, entry_options, migrated
from .bridge.devices import DeviceSync
from .bridge.discovery import async_follow_announcements
from .const import DOMAIN
from .coordinator import EnergyCoordinator
from .energy.control.fleet import create_controller
from .panel.frontend import async_register_frontend, async_remove_panel
from .flow.validation import validate_options
from .flow.config_logging import configuration_failure, configuration_success

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.SWITCH,
             Platform.NUMBER, Platform.SELECT, Platform.TEXT]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def remove_superseded_password(hass, entry):
    """Remove the obsolete original only when an overriding value is persisted."""
    if "influx_password" in entry.data and "influx_password" in entry.options:
        data = {key: value for key, value in entry.data.items() if key != "influx_password"}
        hass.config_entries.async_update_entry(entry, data=data)


async def async_migrate_entry(hass, entry):
    """Version 1 kept the devices in the options; version 2 keeps each in a subentry."""
    if entry.version > ENTRY_VERSION:
        # Written by a newer release: its subentries are unknown here.
        return False
    if entry.version < ENTRY_VERSION:
        migrated(hass, entry)
        _LOGGER.info("Devices of the configuration moved into subentries (version %s)", ENTRY_VERSION)
    return True


async def async_setup_entry(hass, entry):
    remove_superseded_password(hass, entry)
    options = {**entry_options(entry), "timezone": hass.config.time_zone}
    if options.get("influx_user") and (options.get("influx_password") or options.get("influx_password_env")) and options.get("influx_url", "").startswith("http://"):
        _LOGGER.warning("InfluxDB credentials use unencrypted HTTP; configure HTTPS where supported")
    adapter = HomeAssistantAdapter(hass)
    directory = Path(hass.config.path(".storage", DOMAIN, entry.entry_id))

    def create():
        validate_options(options)
        directory.mkdir(parents=True, exist_ok=True)
        return create_controller(adapter, options, directory)

    try:
        app = await hass.async_add_executor_job(create)
    except (ValueError, TypeError, KeyError) as error:
        configuration_failure(hass, 'entry_setup', error)
        raise ConfigEntryError("Invalid energy controller configuration") from error
    except OSError as error:
        configuration_failure(hass, 'entry_setup', error)
        raise ConfigEntryNotReady("Cannot initialize energy controller") from error
    configuration_success(hass, 'entry_setup')
    coordinator = EnergyCoordinator(hass, entry, app)
    # The update listener reloads only when these change, not for a renamed subentry or an appliance.
    coordinator.entry_options = entry_options(entry)
    entry.runtime_data = coordinator
    try:
        # A failed first refresh must also close listeners a plugin opened while reading.
        await coordinator.async_config_entry_first_refresh()
        # Subentries and devices first: the entities then find their device below the hub, in the area
        # of the hub and in its subentry. The platforms listen after this, so a household appliance
        # added in the panel has its subentry and device before its entities are added.
        devices = DeviceSync(hass, coordinator)
        appliances = coordinator.appliance_entries

        @callback
        def follow():
            appliances.sync()
            devices.update()

        follow()
        entry.async_on_unload(coordinator.async_add_listener(follow))
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        await async_register_frontend(hass)
    except Exception:
        await coordinator.async_stop()
        await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        raise

    @callback
    def refresh(_now):
        if not coordinator.closing:
            entry.async_create_background_task(hass, coordinator.async_request_refresh(), "EOS refresh")

    entry.async_on_unload(async_track_utc_time_change(hass, refresh, second=list(range(0, 60, 5))))
    if appliances.pending():
        # Household appliances entered in the first setup are stored once the control runs.
        entry.async_create_background_task(hass, appliances.async_entry_changed(), "EOS appliances from setup")

    async def shutdown(_event):
        await coordinator.async_stop()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown))
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    # One entry only: Home Assistant no longer runs discovery flows, the integration follows its EOS.
    await async_follow_announcements(hass, entry)
    return True


async def async_reload_entry(hass, entry):
    """Reload after a change of the configuration; appliance subentries need none.

    Household appliances live in the panel's file; their subentries only name them
    (``bridge/appliance_entries.py``) and are followed without a restart of the control."""
    coordinator = getattr(entry, 'runtime_data', None)
    if coordinator is not None and getattr(coordinator, 'entry_options', None) == entry_options(entry):
        await coordinator.appliance_entries.async_entry_changed()
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    coordinator = entry.runtime_data
    try:
        await coordinator.async_stop()
    except Exception:
        # Retain the integration and its off switch so an unconfirmed release can be retried.
        coordinator.closing = False
        return False
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        async_remove_panel(hass)
    else:
        coordinator.closing = False
    return unloaded
