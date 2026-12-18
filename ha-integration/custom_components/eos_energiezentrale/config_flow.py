"""Guided setup and separate commissioning options; devices are subentries (``flow/subentry_flows.py``)."""
import asyncio
from functools import partial
import logging
import re
from urllib.parse import urlsplit

import probatio as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .bridge.configuration import DEVICE_OPTIONS, ENTRY_VERSION, GUIDED_TARIFF, global_options, options_from
from .bridge.discovery import discovered_url, eos_health, instance_id, same_url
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
from .flow.device_pages import HINTS, best_entity, candidates
from .flow.guided_setup import FirstSetupDevicesMixin, GuidedSetupMixin
from .flow.translations import flow_language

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
    """Storage resources EOS has; none when EOS cannot be read (executor).

    Only offered as a choice next to the stored one: nothing is created when the read fails. EOS answers late
    while it plans, so the waiting time is the one set for EOS."""
    try:
        timeout = eos_timeout(values.get("eos_timeout_s", EOS_TIMEOUT_S))
    except ValueError:
        timeout = EOS_TIMEOUT_S
    try:
        configuration = request(values["eos_url"].rstrip("/") + "/v1/config", timeout=timeout)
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
HOUSE_FIELDS = ('pv_entity', 'grid_entity', 'house_entity')
# What a sensor of each house measurement is called, for the page shown without an energy dashboard.
HOUSE_HINTS = {'pv_entity': 'solar', 'grid_entity': 'grid', 'house_entity': 'house_total'}
# Where the installation of EOS is explained, linked when no EOS is found.
EOS_GUIDES = 'https://eos.akkudoktor.net/anleitungen.html'


async def probe(hass, candidates=URL_CANDIDATES):
    """The first candidate address where EOS answers, or None."""
    found = await asyncio.gather(*(hass.async_add_executor_job(eos_health, url) for url in candidates))
    return next((url for url, state in zip(candidates, found) if state == 'ok'), None)


# What any host on the network announces is shown in the frontend, which renders Markdown.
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
    """Guided first setup: EOS address, site, solar system, devices, tariff, check of the plan.

    The measurements of the house come from the energy dashboard without a page; the page is shown only when
    the dashboard names none and Home Assistant has sensors that look like them."""
    VERSION = ENTRY_VERSION
    translation_section = 'config'

    def __init__(self):
        self.values = {**{key: value for key, value in DEFAULTS.items() if key not in DEVICE_OPTIONS}}
        self.pending = {}
        self.answers = None
        self.suggestions = {}
        self.discovered = None
        # Where the house measurements came from: 'dashboard', 'page' or None (none taken).
        self.house_source = None

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        """Storages, inverters, vehicles and household appliances are added on the integration page."""
        return dict(SUBENTRY_FLOWS)

    def global_values(self):
        from .bridge.configuration import STORAGE
        values = without_devices(self.values)
        storages = [subentry.data for subentry in self.of_kind(STORAGE) if subentry.data.get('kind') == 'battery']
        if len(storages) == 1:
            # One storage: its power is what EOS plans with (the core sums several), not the preset of the options.
            values.update({f'battery_{key}': storages[0][key] for key in ('charge_w', 'discharge_w') if storages[0].get(key)})
        return values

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
                return await self.after_address()
            shown = url
        elif discovered:
            # Already found via mDNS and checked there; no need to search the usual addresses.
            shown = discovered[0]['context']['configuration_url']
        else:
            # Only an address where EOS answers is filled in; otherwise the help text says what to enter.
            shown = await probe(self.hass)
        return await self.address_form(shown, errors)

    async def address_form(self, shown, errors):
        """The address of EOS; the text says whether it was found, and where to get EOS when it was not."""
        from .flow.guided_setup import selector_label
        note = await self.hass.async_add_executor_job(
            selector_label, flow_language(self), 'summary_text', 'eos_found' if shown else 'eos_missing')
        return self.async_show_form(step_id='user', errors=errors, last_step=False,
                                    description_placeholders={'found': note.format(guides=EOS_GUIDES)},
                                    data_schema=vol.Schema({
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
        """EOS announced itself via mDNS (``_akkudoktor-eos._tcp.local.``) before the first setup.

        With an entry Home Assistant aborts this flow before it starts (``single_config_entry``); the
        running integration follows the address of its EOS (``bridge/discovery.py``)."""
        identity = instance_id(discovery_info)
        if identity is None:
            return self.async_abort(reason='missing_id')
        url = discovered_url(discovery_info)
        if url is None:
            return self.async_abort(reason='cannot_connect')
        await self.async_set_unique_id(identity)
        # An ignored EOS stays hidden.
        self._abort_if_unique_id_configured()
        if self._async_current_entries(include_ignore=False):
            return self.async_abort(reason='already_configured')
        state = await self.hass.async_add_executor_job(eos_health, url)
        if state is None:
            return self.async_abort(reason='cannot_connect')
        if state == 'not_eos':
            return self.async_abort(reason='not_eos')
        self.discovered = {'name': service_name(discovery_info, urlsplit(url).hostname),
                           'version': announced_version(discovery_info.properties), 'url': url}
        self.context['title_placeholders'] = {'name': self.discovered['name']}
        self.context['configuration_url'] = url
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(self, user_input=None):
        """Ask before the setup starts; then it goes on as the manual setup, with the address known."""
        errors = {}
        if user_input is not None:
            if self._async_current_entries(include_ignore=False):
                return self.async_abort(reason='already_configured')
            errors = await self.connect(self.discovered['url'])
            if not errors:
                return await self.after_address()
        return self.async_show_form(step_id='zeroconf_confirm', last_step=False, data_schema=vol.Schema({}), errors=errors,
                                    description_placeholders=dict(self.discovered))

    async def after_address(self):
        """The measurements of the house from the energy dashboard, without a page; else the page, if Home
        Assistant has sensors that look like them; else none (EOS then plans with the yearly consumption)."""
        self.suggestions = await async_suggestions(self.hass)
        found = {key: self.suggestions[key] for key in HOUSE_FIELDS if self.suggestions.get(key)}
        if found:
            values = {**self.values, **found}
            if not await check(self.hass, options_from(without_devices(values), self.pending), stage='house_sensors'):
                self.values, self.house_source = values, 'dashboard'
                return await self.start_site()
        if self.house_guesses():
            return await self.async_step_house()
        return await self.start_site()

    def house_guesses(self):
        """Sensors named like the PV, the grid meter or the consumption of the house, each used once."""
        pool, found = candidates(self.hass), {}
        for key, hint in HOUSE_HINTS.items():
            entity_id = best_entity(self.hass, HINTS[hint], ('sensor',), pool, set(found.values()), key=hint, kind='house')
            if entity_id is not None:
                found[key] = entity_id
        return found

    async def start_site(self):
        loaded = await self.hass.async_add_executor_job(self.loaded_draft)
        self.start_answers(loaded)
        if 'feedin_ct' in self.suggestions and self.answers['feedin']['kind'] == 'fixed':
            # The energy dashboard knows what a kWh fed in earns.
            self.answers['feedin'] = {'kind': 'fixed', 'price_ct': self.suggestions['feedin_ct']}
        return await self.async_step_site()

    async def async_step_house(self, user_input=None):
        """What the house uses and produces, when the energy dashboard does not say it."""
        errors = {}
        if user_input is not None:
            values = {**self.values, **{key: user_input.get(key) or '' for key in HOUSE_FIELDS}}
            errors = await check(self.hass, options_from(without_devices(values), self.pending), stage='house_sensors')
            if not errors:
                self.values = values
                self.house_source = 'page' if any(values[key] for key in HOUSE_FIELDS) else None
                return await self.start_site()
        guesses = self.house_guesses() if user_input is None else {}
        shown = {key: (user_input or {}).get(key) or self.values.get(key) or guesses.get(key) for key in HOUSE_FIELDS}
        power = selector.EntitySelector(selector.EntitySelectorConfig(domain='sensor', device_class='power'))
        return self.async_show_form(step_id='house', errors=errors, last_step=False, data_schema=vol.Schema({
            vol.Optional(key, description={'suggested_value': shown[key]} if shown[key] else {}): power
            for key in HOUSE_FIELDS}))

    def house_lines(self, texts):
        names = []
        for key in HOUSE_FIELDS:
            entity_id = self.values.get(key)
            state = self.hass.states.get(entity_id) if entity_id else None
            if entity_id:
                names.append(texts['house_' + key].format(name=state.name if state is not None else entity_id))
        if not names:
            return [texts['line_house_none']]
        return [texts['line_house_dashboard' if self.house_source == 'dashboard' else 'line_house'].format(
            values=', '.join(names))]

    def loaded_draft(self):
        """What EOS already has, to prefill the answers; nothing when it cannot be read (executor)."""
        try:
            return eos_setup(self.values).load([], self.location())
        except (BackendError, OSError, ValueError, KeyError, TypeError) as error:
            _LOGGER.debug('EOS configuration not read for the setup: %s', type(error).__name__)
            return None

    async def after_tariff(self):
        return await self.async_step_summary()

    async def setup_job(self):
        options = self.site_options()
        hardware = await self.hass.async_add_executor_job(setup_hardware, options)
        setup = eos_setup(options)
        return await self.hass.async_add_executor_job(guided.run, setup, setup.eos.url, hardware, self.location(),
                                                      self.run_answers())

    async def finish(self):
        if self._async_current_entries(include_ignore=False):
            return self.async_abort(reason='already_configured')
        # One entry only: discoveries of other EOS installations are no longer offered.
        for flow in self._async_in_progress(include_uninitialized=True,
                                            match_context={'source': config_entries.SOURCE_ZEROCONF}):
            self.hass.config_entries.flow.async_abort(flow['flow_id'])
        return self.async_create_entry(title='EOS Energiezentrale',
                                       data={**self.global_values(), GUIDED_TARIFF: self.stored_tariff()},
                                       subentries=self.subentries_data())

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OptionsFlow()


class OptionsFlow(GuidedSetupMixin, config_entries.OptionsFlow):
    """Global settings; devices are changed on the integration page (subentries)."""
    translation_section = 'options'
    rerun = True

    def asks_grid_fee(self):
        """With a storage, a vehicle or a heat pump of the entry."""
        from .bridge.configuration import STORAGE, VEHICLE
        kinds = {subentry.subentry_type for subentry in self.config_entry.subentries.values()}
        return bool(kinds & {STORAGE, VEHICLE}) or bool(global_options(self.config_entry).get('heat_entity'))

    def resource_names(self, resource):
        """Titles of the devices of the integration page behind an EOS resource."""
        from .bridge.configuration import STORAGE, VEHICLE
        options = global_options(self.config_entry)
        subentries = self.config_entry.subentries.values()
        if resource == options.get('battery_resource'):
            names = [subentry.title for subentry in subentries if subentry.subentry_type == STORAGE]
        else:
            names = [subentry.title for subentry in subentries if subentry.subentry_type == VEHICLE
                     and subentry.data.get('resource') == resource]
        return names or [resource]

    async def async_step_init(self, user_input=None):
        # The guided setup first: it is what most people look for here.
        return await show_menu(self,'options','init',['rerun_setup', *GROUPS])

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
        self.start_answers(loaded, global_options(self.config_entry).get(GUIDED_TARIFF))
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
                                  self.run_answers(), commissioning.reset)
        try:
            return await self.hass.async_add_executor_job(run)
        finally:
            await commissioning.coordinator.publish_snapshot()

    async def finish(self):
        # Only the tariff answers change, to show them again; the EOS configuration was written.
        return self.async_create_entry(title='', data={**self.config_entry.options, GUIDED_TARIFF: self.stored_tariff()})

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
        return self.async_show_form(step_id=group, data_schema=schema_for(group, values, resources), errors=errors,
                                    last_step=True)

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
