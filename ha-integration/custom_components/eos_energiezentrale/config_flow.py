"""Guided setup and separate commissioning options; devices are subentries (``flow/subentry_flows.py``)."""
import asyncio
from functools import partial
import ipaddress
import logging
import re
from urllib.parse import urlsplit

import probatio as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .bridge.configuration import DEVICE_OPTIONS, ENTRY_VERSION, global_options, options_from
from .const import DEFAULTS, DOMAIN, GROUPS, LANGUAGES
from .energy.adapters.eos_api import EOS_TIMEOUT_S, eos_timeout
from .energy.sdk.http import request
from .flow.validation import validate_options
from .flow.config_logging import configuration_failure, configuration_success
from .flow.plugin_forms import plugin_configuration_error
from .energy.sdk.measurements import SENSOR_OPTIONS
from .flow.menus import show_menu
from .flow.subentry_flows import SUBENTRY_FLOWS
from .bridge.first_setup import eos_setup, setup_hardware
from .energy.eos import guided
from .energy.sdk.failures import BackendError
from .flow.energy_prefs import async_suggestions
from .flow.guided_setup import FirstSetupDevicesMixin, GuidedSetupMixin, answers_from

_LOGGER = logging.getLogger(__name__)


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


# Where EOS usually runs: the add-on, the same computer, a container named "eos".
URL_CANDIDATES = ('http://homeassistant.local:8503', 'http://localhost:8503', 'http://eos:8503',
                  'http://local-eos:8503', 'http://a0d7b954-eos:8503')
PROBE_TIMEOUT_S = 3
HOUSE_FIELDS = ('pv_entity', 'grid_entity', 'house_entity')


def eos_health(url, timeout=PROBE_TIMEOUT_S):
    """'ok' for an EOS at ``url``, 'not_eos' for another server, None when nothing answers (executor)."""
    try:
        answer = request(url.rstrip('/') + '/v1/health', timeout=timeout)
    except (OSError, ValueError, TypeError):
        return None
    return 'ok' if isinstance(answer, dict) and answer.get('status') == 'alive' else 'not_eos'


async def probe(hass, candidates=URL_CANDIDATES):
    """The first candidate address where EOS answers, or None."""
    found = await asyncio.gather(*(hass.async_add_executor_job(eos_health, url) for url in candidates))
    return next((url for url, state in zip(candidates, found) if state == 'ok'), None)


def discovered_url(discovery_info):
    """Address of an EOS announced via mDNS: IPv4 first, IPv6 in brackets; None without a usable address."""
    usable = [address for address in discovery_info.ip_addresses
              if not (address.is_link_local or address.is_unspecified or address.is_loopback)]
    address = next((address for address in usable if address.version == 4), usable[0] if usable else None)
    if address is None or not discovery_info.port:
        return None
    host = str(address) if address.version == 4 else f'[{address}]'
    return f'http://{host}:{discovery_info.port}'


def same_url(first, second):
    """Whether two EOS addresses name the same server, ignoring case and a trailing slash."""
    return str(first or '').strip().rstrip('/').lower() == str(second or '').strip().rstrip('/').lower()


def follows_address_changes(url):
    """Whether an entry may take a new address from mDNS: only an IP address changes, a name keeps working."""
    try:
        ipaddress.ip_address(urlsplit(str(url)).hostname or '')
    except ValueError:
        return False
    return True


# What any host on the network announces is shown in the frontend, which renders Markdown.
INSTANCE_ID = re.compile(r'[A-Za-z0-9-]{1,64}')
VERSION_TEXT = re.compile(r'[A-Za-z0-9.+-]{1,40}')
NAME_UNSAFE = re.compile(r'[^\w .()-]')


def service_name(discovery_info, host):
    """Card name: the instance name EOS announces ("EOS (<host name>)"), else "EOS (<address>)"."""
    suffix = '.' + discovery_info.type
    name = discovery_info.name[:-len(suffix)] if discovery_info.name.endswith(suffix) else ''
    return NAME_UNSAFE.sub('', name)[:63].strip() or f'EOS ({host})'


def announced_version(properties):
    """The EOS version of the TXT record, or '?' if it is missing or no plain version."""
    version = str(properties.get('version') or '')
    return version if VERSION_TEXT.fullmatch(version) else '?'


class ConfigFlow(FirstSetupDevicesMixin, GuidedSetupMixin, config_entries.ConfigFlow, domain=DOMAIN):
    """Guided first setup: EOS address, house measurements, site, PV, tariff, devices, check of the plan."""
    VERSION = ENTRY_VERSION
    translation_section = 'config'

    def __init__(self):
        self.values = {**{key: value for key, value in DEFAULTS.items() if key not in DEVICE_OPTIONS}}
        self.pending = {}
        self.answers = None
        self.suggestions = {}
        self.discovered = None

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        """Storages, inverters, vehicles and household appliances are added on the integration page."""
        return dict(SUBENTRY_FLOWS)

    def global_values(self):
        return without_devices(self.values)

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        # One entry only; an entry set up from a discovery has the id of its EOS instead.
        if self._async_current_entries(include_ignore=False):
            return self.async_abort(reason='already_configured')
        errors = {}
        discovered = self.discovered_flows()
        if user_input is not None:
            url = str(user_input.get('eos_url', '')).strip().rstrip('/')
            errors = await self.connect(url)
            if not errors:
                found = next((flow for flow in discovered if same_url(flow['context'].get('configuration_url'), url)), None)
                if found is not None:
                    # The discovered EOS: the entry gets its id, Home Assistant closes the discovery card.
                    await self.async_set_unique_id(found['context']['unique_id'], raise_on_progress=False)
                return await self.async_step_house()
            shown = url
        elif discovered:
            # Already found via mDNS and checked there; no need to search the usual addresses.
            shown = discovered[0]['context']['configuration_url']
        else:
            # Only an address where EOS answers is filled in; otherwise the help text says what to enter.
            shown = await probe(self.hass)
        return self.address_form(shown, errors)

    def address_form(self, shown, errors):
        return self.async_show_form(step_id='user', errors=errors, data_schema=vol.Schema({
            vol.Required('eos_url', description={'suggested_value': shown} if shown else {}): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.URL))}))

    def discovered_flows(self):
        """Discoveries of EOS waiting for a confirmation, each with its checked address."""
        return [flow for flow in self._async_in_progress(match_context={'source': config_entries.SOURCE_ZEROCONF})
                if flow['context'].get('configuration_url') and flow['context'].get('unique_id')]

    async def connect(self, url):
        """Errors of the EOS address ``url``; without errors it is taken for the setup."""
        errors = {}
        state = await self.hass.async_add_executor_job(eos_health, url, eos_timeout(self.values['eos_timeout_s']))
        values = {**self.values, 'eos_url': url}
        if state is None:
            configuration_failure(self.hass, 'connection', OSError('EOS not reachable'))
            errors['base'] = 'cannot_connect'
        elif state == 'not_eos':
            configuration_failure(self.hass, 'connection', ValueError('No EOS at this address'))
            errors['base'] = 'not_eos'
        else:
            errors = await check(self.hass, options_from(without_devices(values), self.pending), True, stage='connection')
        if not errors:
            self.values = values
        return errors

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo):
        """EOS announced itself via mDNS (``_akkudoktor-eos._tcp.local.``)."""
        instance_id = str(discovery_info.properties.get('id') or '').strip()
        if not INSTANCE_ID.fullmatch(instance_id):
            return self.async_abort(reason='missing_id')
        url = discovered_url(discovery_info)
        if url is None:
            return self.async_abort(reason='cannot_connect')
        known = await self.async_set_unique_id(instance_id)
        if known is not None and known.source == config_entries.SOURCE_IGNORE:
            self._abort_if_unique_id_configured()
        entries = self._async_current_entries(include_ignore=False)
        if known is None:
            # Set up by hand before discovery existed: the same address is the same EOS.
            known = next((entry for entry in entries if same_url(global_options(entry).get('eos_url'), url)), None)
        if known is None and entries:
            # Another EOS while one is set up: the integration controls one site.
            return self.async_abort(reason='already_configured')
        current = global_options(known).get('eos_url') if known is not None else None
        moved = known is not None and not same_url(current, url) and follows_address_changes(current)
        if known is None or moved:
            state = await self.hass.async_add_executor_job(eos_health, url)
            if state is None:
                return self.async_abort(reason='cannot_connect')
            if state == 'not_eos':
                return self.async_abort(reason='not_eos')
        if known is not None:
            self.update_known(known, instance_id, url if moved else None)
            return self.async_abort(reason='already_configured')
        self.discovered = {'name': service_name(discovery_info, urlsplit(url).hostname),
                           'version': announced_version(discovery_info.properties), 'url': url}
        self.context['title_placeholders'] = {'name': self.discovered['name']}
        self.context['configuration_url'] = url
        return await self.async_step_zeroconf_confirm()

    def update_known(self, entry, instance_id, url):
        """Give the entry the id of its EOS and, if it moved, the new address; the entry reloads itself."""
        changes = {'unique_id': instance_id}
        if url is not None:
            # The options override the data (``entry_options``); the address may be in both.
            changes['data'] = {**entry.data, 'eos_url': url}
            if 'eos_url' in entry.options:
                changes['options'] = {**entry.options, 'eos_url': url}
            _LOGGER.info('EOS has a new address, the entry follows it')
        self.hass.config_entries.async_update_entry(entry, **changes)

    async def async_step_zeroconf_confirm(self, user_input=None):
        """Ask before the setup starts; then it goes on as the manual setup, with the address known."""
        errors = {}
        if user_input is not None:
            if self._async_current_entries(include_ignore=False):
                return self.async_abort(reason='already_configured')
            errors = await self.connect(self.discovered['url'])
            if not errors:
                return await self.async_step_house()
        return self.async_show_form(step_id='zeroconf_confirm', data_schema=vol.Schema({}), errors=errors,
                                    description_placeholders=dict(self.discovered))

    async def async_step_house(self, user_input=None):
        """What the house uses and produces, prefilled from the energy dashboard."""
        errors = {}
        if user_input is not None:
            values = {**self.values, **{key: user_input.get(key) or '' for key in HOUSE_FIELDS}}
            errors = await check(self.hass, options_from(without_devices(values), self.pending), stage='house_sensors')
            if not errors:
                self.values = values
                loaded = await self.hass.async_add_executor_job(self.loaded_draft)
                self.answers = answers_from(loaded, self.location())
                if 'feedin_ct' in self.suggestions:
                    self.answers['feedin_ct'] = self.suggestions['feedin_ct']
                return await self.async_step_site()
        else:
            self.suggestions = await async_suggestions(self.hass)
        shown = {key: (user_input or {}).get(key) or self.values.get(key) or self.suggestions.get(key) for key in HOUSE_FIELDS}
        power = selector.EntitySelector(selector.EntitySelectorConfig(domain='sensor', device_class='power'))
        return self.async_show_form(step_id='house', errors=errors, data_schema=vol.Schema({
            vol.Optional(key, description={'suggested_value': shown[key]} if shown[key] else {}): power
            for key in HOUSE_FIELDS}))

    def loaded_draft(self):
        """What EOS already has, to prefill the answers; nothing when it cannot be read (executor)."""
        try:
            return eos_setup(self.values).load([], self.location())
        except (BackendError, OSError, ValueError, KeyError, TypeError) as error:
            _LOGGER.debug('EOS configuration not read for the setup: %s', type(error).__name__)
            return None

    async def after_tariff(self):
        return await self.async_step_devices()

    def fix_steps(self):
        return ['devices', 'site', 'pv', 'tariff', 'summary', 'finish']

    async def setup_job(self):
        options = self.site_options()
        hardware = await self.hass.async_add_executor_job(setup_hardware, options)
        setup = eos_setup(options)
        return await self.hass.async_add_executor_job(guided.run, setup, setup.eos.url, hardware, self.location(),
                                                      self.answers)

    async def finish(self):
        if self._async_current_entries(include_ignore=False):
            return self.async_abort(reason='already_configured')
        # One entry only: discoveries of other EOS installations are no longer offered.
        for flow in self._async_in_progress(include_uninitialized=True,
                                            match_context={'source': config_entries.SOURCE_ZEROCONF}):
            self.hass.config_entries.flow.async_abort(flow['flow_id'])
        return self.async_create_entry(title='EOS Energiezentrale', data=self.global_values(),
                                       subentries=self.subentries_data())

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OptionsFlow()


class OptionsFlow(GuidedSetupMixin, config_entries.OptionsFlow):
    """Global settings; devices are changed on the integration page (subentries)."""
    translation_section = 'options'

    async def async_step_init(self, user_input=None):
        return await show_menu(self,'options','init',[*GROUPS, 'rerun_setup'])

    async def async_step_rerun_setup(self, user_input=None):
        """The guided setup again, with the devices of the integration page; only with control off."""
        coordinator = getattr(self.config_entry, 'runtime_data', None)
        if coordinator is None or not hasattr(coordinator, 'app') or not hasattr(coordinator.app, 'config'):
            return self.async_abort(reason='not_loaded')
        if coordinator.app.armed or coordinator.app.owned:
            return self.async_abort(reason='control_active')
        from .bridge.commissioning import Commissioning
        self.commissioning = Commissioning(coordinator)
        loaded = await self.hass.async_add_executor_job(self.loaded_draft)
        self.answers = answers_from(loaded, self.location())
        return await self.async_step_site()

    def loaded_draft(self):
        try:
            return self.commissioning.setup.load([], self.location())
        except (BackendError, OSError, ValueError, KeyError, TypeError) as error:
            _LOGGER.debug('EOS configuration not read for the setup: %s', type(error).__name__)
            return None

    async def setup_job(self):
        commissioning = self.commissioning
        app = commissioning.coordinator.app

        def run():
            with app.lock:
                if app.armed or app.owned:
                    return guided.failure(BackendError('Control is active', reason='setup_control_active'))
                hardware = commissioning.hardware()
                return guided.run(commissioning.setup, commissioning.setup.eos.url, hardware, self.location(),
                                  self.answers, commissioning.reset)
        try:
            return await self.hass.async_add_executor_job(run)
        finally:
            await commissioning.coordinator.publish_snapshot()

    async def finish(self):
        # Nothing of the entry changes: the EOS configuration was written.
        return self.async_create_entry(title='', data=dict(self.config_entry.options))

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
