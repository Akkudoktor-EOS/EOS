"""Guided setup and separate commissioning options; devices are subentries (``flow/subentry_flows.py``)."""
from functools import partial
import probatio as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .bridge.configuration import DEVICE_OPTIONS, ENTRY_VERSION, global_options
from .const import DEFAULTS, DOMAIN, EXPERT_GROUPS, GROUPS, LANGUAGES
from .energy.adapters.eos_api import EOS_TIMEOUT_S, eos_timeout
from .energy.sdk.http import request
from .flow.validation import validate_options
from .flow.config_logging import configuration_failure, configuration_success
from .flow.plugin_forms import plugin_configuration_error
from .energy.sdk.measurements import SENSOR_OPTIONS
from .flow.menus import show_menu
from .flow.subentry_flows import SUBENTRY_FLOWS


class OptionalWeatherSelector(selector.EntitySelector):
    """Keep the native weather picker while accepting a cleared optional selection."""

    def __call__(self, value):
        return "" if value == "" else super().__call__(value)


def schema_for(group, values, resources=None):
    """Form of one topic; ``resources`` lists the EOS storages for ``battery_resource``."""
    fields = {}
    for key in GROUPS[group]:
        default = values[key]
        if key == 'battery_resource':
            # Picked from what EOS has, never typed: an unknown id would leave the storage without a plan.
            choices = list(dict.fromkeys([default, *(resources or ())]))
            fields[vol.Required(key, default=default)] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=choices, mode=selector.SelectSelectorMode.DROPDOWN))
            continue
        if key.endswith("_entity"):
            field = (OptionalWeatherSelector(selector.EntitySelectorConfig(domain="weather"))
                     if key == 'weather_entity' else OptionalWeatherSelector(selector.EntitySelectorConfig(domain=['binary_sensor','sensor']))
                     if key == 'backup_mode_entity' else OptionalWeatherSelector(selector.EntitySelectorConfig(domain="sensor")))
        elif isinstance(default, bool):
            field = selector.BooleanSelector()
        elif key in {"language", "heat_load_scale"}:
            choices = {"language": list(LANGUAGES), "heat_load_scale": ["percent","factor"]}[key]
            field = selector.SelectSelector(selector.SelectSelectorConfig(options=choices))
        elif isinstance(default, (int, float)):
            field = vol.Coerce(type(default))
        else:
            field = selector.TextSelector(selector.TextSelectorConfig(
                type=selector.TextSelectorType.PASSWORD if key == "influx_password"
                else selector.TextSelectorType.TEXT))
        optional_source = key in SENSOR_OPTIONS or key in ('weather_entity', 'backup_mode_entity')
        marker = vol.Optional if optional_source or key in {"influx_url", "influx_user", "influx_password", "influx_password_env"} else vol.Required
        # Password fields must not send the saved credential back as a form default.
        omit_default = key == "influx_password" or (optional_source and not default)
        if key in SENSOR_OPTIONS or key == 'backup_mode_entity':
            # Suggested values remain visible, but clearing an optional picker
            # must not reinsert the old entity through schema defaults.
            fields[vol.Optional(key, description={"suggested_value": default} if default else {})] = field
        else:
            fields[marker(key, **({} if omit_default else {"default": default}))] = field
    return vol.Schema(fields)


def eos_batteries(values):
    """Storage resources EOS has; none when EOS cannot be read (executor)."""
    try:
        configuration = request(values["eos_url"].rstrip("/") + "/v1/config", timeout=min(EOS_TIMEOUT_S, 5))
    except (OSError, ValueError, TypeError):
        return []
    devices = configuration.get('devices') if isinstance(configuration, dict) else None
    batteries = devices.get('batteries') if isinstance(devices, dict) else None
    if isinstance(batteries, dict):
        batteries = list(batteries)
    names = [row.get('device_id') if isinstance(row, dict) else row for row in batteries or ()]
    return [name for name in names if isinstance(name, str) and name.replace('_', '').replace('-', '').isalnum()]


def without_devices(values):
    """Global settings only: the devices are subentries."""
    return {key: value for key, value in values.items() if key not in DEVICE_OPTIONS}


async def check(hass, values, connection=False, stage='validation'):
    try:
        validate_options(values)
        if connection:
            await hass.async_add_executor_job(partial(request, values["eos_url"].rstrip("/") + "/v1/config",
                                                       timeout=eos_timeout(values.get("eos_timeout_s", EOS_TIMEOUT_S))))
    except (ValueError, TypeError, KeyError) as error:
        configuration_failure(hass, stage, error)
        return plugin_configuration_error(getattr(error,'plugin_identifier',None),error)
    except OSError as error:
        configuration_failure(hass, stage, error)
        return {"base": "cannot_connect"}
    configuration_success(hass, stage)
    return {}


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = ENTRY_VERSION

    def __init__(self):
        self.values = {**DEFAULTS, "devices":"[]", "wallbox_type":"none", "vehicle_resource":"", "heat_entity":"", "car_soc_entity":""}

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        """Storages, inverters, vehicles and household appliances are added on the integration page."""
        return dict(SUBENTRY_FLOWS)

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self._step("connection", user_input)

    async def _step(self, group, user_input):
        errors = {}
        if user_input is not None:
            if group == "house_sensors":
                user_input = {**dict.fromkeys((*SENSOR_OPTIONS,'backup_mode_entity'), ""), "weather_entity":"", **user_input}
            if group == "history" and user_input.get("influx_password_env") and not user_input.get("influx_password"):
                user_input = {**user_input, "influx_password": ""}
            values = {**self.values, **user_input}
            errors = await check(self.hass, values, group == "connection", stage=group)
            if not errors:
                self.values = values
                groups = [name for name in GROUPS if name not in EXPERT_GROUPS]
                position = groups.index(group) + 1
                if position == len(groups):
                    return self.async_create_entry(title="EOS Energiezentrale", data=without_devices(self.values))
                return await self._step(groups[position], None)
        return self.async_show_form(step_id="user" if group == "connection" else group,
                                    data_schema=schema_for(group, {**self.values, **(user_input or {})}),
                                    errors=errors)

    async def async_step_house_sensors(self, user_input=None):
        return await self._step("house_sensors", user_input)

    async def async_step_grid_limits(self, user_input=None):
        return await self._step("grid_limits", user_input)

    async def async_step_history(self, user_input=None):
        return await self._step("history", user_input)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OptionsFlow()


class OptionsFlow(config_entries.OptionsFlow):
    """Global settings; devices are changed on the integration page (subentries)."""

    async def async_step_init(self, user_input=None):
        return await show_menu(self,'options','init',list(GROUPS))

    async def _step(self, group, user_input):
        if group == "house_sensors" and user_input is not None:
            user_input = {**dict.fromkeys((*SENSOR_OPTIONS,'backup_mode_entity'), ""), "weather_entity":"", **user_input}
        if group == "history" and user_input and user_input.get("influx_password_env") and not user_input.get("influx_password"):
            user_input = {**user_input, "influx_password": ""}
        from .bridge.configuration import entry_options
        base = entry_options(self.config_entry)
        values = {**base, **(user_input or {})}
        errors = {}
        if user_input is not None:
            errors = await check(self.hass, values, group == "connection", stage=group)
            if not errors:
                return self.async_create_entry(title="", data=without_devices(
                    {**global_options(self.config_entry), **user_input}))
        resources = await self.hass.async_add_executor_job(eos_batteries, values) if group == 'connection' else None
        return self.async_show_form(step_id=group, data_schema=schema_for(group, values, resources), errors=errors)

    async def async_step_connection(self, user_input=None):
        return await self._step("connection", user_input)

    async def async_step_house_sensors(self, user_input=None):
        return await self._step("house_sensors", user_input)

    async def async_step_grid_limits(self, user_input=None):
        return await self._step("grid_limits", user_input)

    async def async_step_regulation(self, user_input=None):
        return await self._step("regulation", user_input)

    async def async_step_history(self, user_input=None):
        return await self._step("history", user_input)

    async def async_step_language_timeout(self, user_input=None):
        return await self._step("language_timeout", user_input)
