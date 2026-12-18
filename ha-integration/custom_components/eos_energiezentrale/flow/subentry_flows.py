"""Add, change and remove devices on the integration page (config subentries).

Each storage, PV inverter, vehicle and household appliance is a subentry
(``bridge/configuration.py``). A device is added in small pages, each with one or two sentences
what it is for; the first setup runs the same pages embedded (``guided_setup.py``):

- storage / PV inverter: which device → key data → measurements → control (a menu of the control
  styles the plugin supports, then a page with only that style's fields; for the generic battery
  the mapping of its modes),
- vehicle: key data → data source → wallbox → control of the wallbox,
- household appliance: device → consumption → time window → switching.

Entities are suggested from the energy dashboard and from the devices of the matching
integration (``device_pages.py``). "Reconfigure" opens a menu of the same pages; each page saves
on its own. Every change is checked against the whole configuration, as the setup of the entry
would check it, before anything is saved. Device ids derive from the name once and never change,
so devices and entities keep their identity; the stored data keeps its format.
"""
import json
import logging
import re
import unicodedata

import probatio as vol
from homeassistant.config_entries import ConfigSubentryFlow
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from ..bridge.configuration import (
    APPLIANCE, INVERTER, STORAGE, VEHICLE, global_options, legacy_storage, options_from, subentry_rows,
    unique_id,
)
from ..energy.control.appliances import (
    FIELDS as APPLIANCE_FIELDS, KINDS as APPLIANCE_KINDS, MAX_DURATION_MIN, REPEATS, STEP_MIN,
)
from ..energy.control.devices import DeviceSite, REGISTRIES, device_rows
from ..energy.control.drivers import WALLBOX_DRIVERS
from ..energy.sdk.failures import BackendError
from ..energy.sdk.values import number as numeric
from .config_logging import configuration_failure, configuration_success
from .device_pages import (
    CAR_PLATFORMS, CONTROL_NEEDS, HINTS, HYBRID, HYBRID_KEYS, INVERTER_SECTION, SEPARATE, TOPOLOGIES, TOPOLOGY_ANSWERS, MAPPED, Hint, MODES, PLUGIN_PLATFORMS, STYLE_KEYS, affinity,
    appliance_hint, best_entity, candidates, control_styles, current_style, entity_values, inverter_fields, page_fields,
    same_device, sibling, style_fields, suggest_fields, suggest_mode_map, uses_mapping,
)
from .energy_prefs import async_suggestions
from .menus import show_menu
from .plugin_choice import async_default_plugin, async_plugin_choices
from .plugin_forms import (
    configured, page_errors, plugin_configuration_error, plugin_field_errors, plugin_fields, plugin_input,
)
from .translations import _translations, flow_language
from .validation import validate_options

_LOGGER = logging.getLogger(__name__)
DEVICE_ID = re.compile(r'[A-Za-z0-9_-]{1,32}\Z')
# Reasons of the appliance store shown as form errors; others become "invalid_config".
APPLIANCE_ERRORS = frozenset({'invalid_appliance', 'invalid_entity', 'entity_required', 'out_of_range',
                              'window_too_short', 'entity_in_use', 'too_many_appliances', 'appliance_running',
                              'appliances_unreadable'})
RECONFIGURE = ('basics', 'measurements', 'control')
# Plugins whose optional fields are suggested too, because a control style needs them.
SUGGESTED_OPTIONAL = CONTROL_NEEDS
# Release limits of a Victron: today's value of the limit entity they restore.
RELEASE_FROM = {'release_charge_limit': 'charge_limit', 'release_discharge_limit': 'discharge_limit'}


def slug(name, taken, fallback):
    """Readable, stable id from a name, unique among ``taken``."""
    text = unicodedata.normalize('NFKD', str(name).replace('ß', 'ss')).encode('ascii', 'ignore').decode().lower()
    base = re.sub(r'[^a-z0-9]+', '_', text).strip('_')[:24] or fallback
    return next(value for value in (base, *(f'{base}_{index}' for index in range(2, 100))) if value not in taken)


def number(low, high, step=1, unit=None):
    return selector.NumberSelector(selector.NumberSelectorConfig(
        min=low, max=high, step=step, mode=selector.NumberSelectorMode.BOX, unit_of_measurement=unit))


def choice(options, key=None):
    """A selection; up to five options as a list of radio buttons, more as a dropdown."""
    mode = selector.SelectSelectorMode.LIST if len(options) <= 5 else selector.SelectSelectorMode.DROPDOWN
    return selector.SelectSelector(selector.SelectSelectorConfig(
        options=options, mode=mode, **({'translation_key': key} if key else {})))


def entity(domains, device_class=None):
    return selector.EntitySelector(selector.EntitySelectorConfig(
        domain=list(domains), **({'device_class': device_class} if device_class else {})))


def text():
    return selector.TextSelector()


def optional(key, value):
    """An optional picker that can be cleared without the old value coming back."""
    return vol.Optional(key, description={'suggested_value': value} if value else {})


def default_name(language, kind):
    """The name a new device of ``kind`` is offered (file access: executor)."""
    for code in (language, 'en'):
        label = _translations(code).get('selector', {}).get('device_default_name', {}).get('options', {}).get(kind)
        if label:
            return label
    return ''


def entities_of(rows):
    """Entity ids a list of device rows uses (plugin parameters, vehicle sensors, appliances of the first setup)."""
    found = set()
    for row in rows:
        for key in ('parameters', 'wallbox_parameters'):
            values = row.get(key) if isinstance(row.get(key), dict) else {}
            found |= set(entity_values(values))
        appliance = row.get('pending') if isinstance(row.get('pending'), dict) else row
        found |= {source[key] for source, keys in ((row, ('soc_entity', 'range_entity', 'connected_entity')),
                                                   (appliance, ('entity', 'power_entity')))
                  for key in keys if isinstance(source.get(key), str) and '.' in source[key]}
    return found


def section_errors(errors, inside):
    """A field error inside a collapsed section is shown as a form error: the section shows none of its own."""
    keys = {field.key for field in inside}
    return {**{key: value for key, value in errors.items() if key not in keys},
            **({'base': 'advanced_invalid'} if keys & set(errors) else {})}


def house_entities(entry, dashboard):
    """Entities of the whole house: the site settings and the sources of the energy dashboard.

    A vehicle, its wallbox or an appliance is never offered them (the house battery is no car)."""
    site = {value for key, value in global_options(entry).items()
            if key.endswith('_entity') and isinstance(value, str) and '.' in value}
    return site | set(entity_values(dashboard)) | set(dashboard.get('house_entities') or ())


MANUAL = 'manual'


class Detected:
    """"Gefunden – welches soll dazu?": devices Home Assistant knows (``flow/detect.py``) before the pages.

    ``seed`` is the candidate the pages are filled with; False when the list was shown (or the first
    setup asked already) and the device is added by hand.
    """
    detected_kind = None
    seed = None
    found = None
    suggestions = None
    # HA devices added in this setup already (the first setup keeps them until it is finished).
    added_devices = frozenset()

    async def dashboard(self):
        if self.suggestions is None:
            self.suggestions = await async_suggestions(self.hass)
        return self.suggestions or {}

    async def detected(self):
        """Candidates per kind; devices whose entities this setup uses are left out."""
        from .detect import detect, records
        found = detect(*records(self.hass), await self.dashboard(), await self.reserved_entities(),
                       {'battery': REGISTRIES['battery'], 'wallbox': WALLBOX_DRIVERS})
        return {kind: [row for row in rows if row.device_id not in self.added_devices] for kind, rows in found.items()}

    async def ask_found(self):
        """The pick list of found devices, or None when there is none (or it was shown)."""
        if self.seed is not None or self.detected_kind is None:
            return None
        found = (await self.detected())[self.detected_kind]
        if not found:
            self.seed = False
            return None
        self.found = {row.key: row for row in found}
        manual = await self.hass.async_add_executor_job(option_text, flow_language(self), 'detected', MANUAL)
        options = [selector.SelectOptionDict(value=row.key, label=row.name) for row in found]
        options.append(selector.SelectOptionDict(value=MANUAL, label=manual))
        return self.async_show_form(step_id='found', last_step=False, data_schema=vol.Schema({
            vol.Required('device', default=found[0].key): selector.SelectSelector(selector.SelectSelectorConfig(
                options=options, mode=selector.SelectSelectorMode.LIST))}))

    async def async_step_found(self, user_input=None):
        if user_input is None or self.found is None:
            return await self.async_step_user()
        self.seed = self.found.get(user_input.get('device')) or False
        return await self.async_step_user()


def option_text(language, key, value):
    """The translated text of a selector option (executor)."""
    for code in (language, 'en'):
        label = _translations(code).get('selector', {}).get(key, {}).get('options', {}).get(value)
        if label:
            return label
    return value


class DeviceFlow(Detected, ConfigSubentryFlow):
    """Common steps of the device subentries; ``self.data`` is the row being edited.

    ``sequence`` is set while the pages are gone through in order (adding a device, or after
    another plugin was chosen); otherwise each page saves on its own.
    """
    kind = None
    # Suggestions of the energy dashboard (``flow/energy_prefs.py``); read when first needed if None.
    suggestions = None

    def __init__(self):
        self.data = {}
        self.subentry = None
        self.sequence = False

    # Configuration ------------------------------------------------------------------------------
    @property
    def entry(self):
        return self._get_entry()

    def others(self):
        """Subentries of the entry without the one being reconfigured."""
        return {key: subentry for key, subentry in self.entry.subentries.items()
                if self.subentry is None or key != self.subentry.subentry_id}

    def candidate(self, data, extra=()):
        """Options of the energy core as they would be after saving ``data``."""
        subentries = dict(self.others())
        for index, (kind, row) in enumerate(((self._subentry_type, data), *extra)):
            subentries[f'candidate{index}'] = _Candidate(kind, row)
        return options_from(global_options(self.entry), subentries)

    async def checked(self, data, stage, plugin=None, extra=()):
        """Form errors of the whole configuration with this change; empty when it can be saved."""
        try:
            validate_options(self.candidate(data, extra))
        except (ValueError, TypeError, KeyError) as error:
            configuration_failure(self, stage, error, plugin)
            return plugin_configuration_error(getattr(error, 'plugin_identifier', plugin), error)
        configuration_success(self, stage)
        return {}

    def save(self, data, title, extra=()):
        """Create the subentry or update the one being reconfigured; the entry then reloads."""
        for kind, row in extra:
            self.hass.config_entries.async_add_subentry(self.entry, _new_subentry(kind, row))
        if self.subentry is not None:
            return self.async_update_and_abort(self.entry, self.subentry, title=title, data=data)
        return self.async_create_entry(title=title, data=data, unique_id=unique_id(self._subentry_type, data['id']))

    def taken_ids(self, kinds):
        return {row.get('id') for kind in kinds for row in subentry_rows(self.others(), kind)}

    def taken_entities(self):
        """Entities other devices already use; they are not suggested again."""
        rows = [dict(subentry.data) for subentry in self.others().values()]
        return entities_of(rows)

    async def reserved_entities(self):
        """Entities never suggested for this device: those of other devices and, for a vehicle, of the house."""
        taken = self.taken_entities()
        return taken if self.kind in ('battery', 'inverter') else taken | house_entities(self.entry, await self.dashboard())

    def foreign_entities(self):
        """Entities of devices of another sort; one closer to them than to this device is suggested last.

        A storage and an inverter may share an HA device (hybrid inverter), a vehicle shares none with them."""
        consumer = self.kind not in ('battery', 'inverter')
        rows = [dict(subentry.data) for subentry in self.others().values()
                if consumer or subentry.subentry_type in (VEHICLE, APPLIANCE)]
        return entities_of(rows)

    async def name_suggestion(self, kind):
        return await self.hass.async_add_executor_job(default_name, flow_language(self), kind)

    # Reconfigure --------------------------------------------------------------------------------
    async def async_step_reconfigure(self, user_input=None):
        self.subentry = self._get_reconfigure_subentry()
        self.data = self.loaded(dict(self.subentry.data))
        return await show_menu(self, ('config_subentries', self._subentry_type), 'reconfigure',
                               list(self.reconfigure_options()))

    def reconfigure_options(self):
        return RECONFIGURE

    def loaded(self, data):
        return data


class _Candidate:
    """A subentry as it would be saved, for checking the whole configuration."""

    def __init__(self, subentry_type, data):
        self.subentry_type, self.data = subentry_type, data


def _new_subentry(kind, row):
    from types import MappingProxyType
    from homeassistant.config_entries import ConfigSubentry
    return ConfigSubentry(data=MappingProxyType(row), subentry_type=kind, title=row.get('name') or row['id'],
                          unique_id=unique_id(kind, row['id']))


class StorageFlow(DeviceFlow):
    """A storage (battery) of the device list; ``InverterFlow`` the same for a PV inverter."""
    kind = 'battery'
    detected_kind = 'storage'
    STEPS = ('user', 'found', 'topology', *(f'topology_{answer}' for answer in TOPOLOGY_ANSWERS), 'basics', 'measurements', 'control',
             *(f'control_{key}' for key in STYLE_KEYS), 'mode_map')
    # Answer of "Hängen PV und Speicher an einem Gerät?"; the first setup may know it before the storage pages.
    topology = None

    def __init__(self):
        super().__init__()
        self.extra = ()

    @property
    def registry(self):
        return REGISTRIES[self.kind]

    @property
    def factory(self):
        return self.registry[self.data['plugin']]

    def loaded(self, data):
        legacy = legacy_storage(data)
        if legacy is None:
            return data
        # A single storage from before the device list becomes a listed device when it is changed,
        # as the device manager did; further inverters of its plugin become their own subentries.
        from ..const import DEFAULTS
        rows = device_rows({**DEFAULTS, **legacy, 'devices': 'null'})
        first = {**rows[0], 'id': data['id'], 'name': self.subentry.title if self.subentry else rows[0]['name']}
        self.extra = tuple((STORAGE if row['kind'] == 'battery' else INVERTER, row) for row in rows[1:])
        return first

    def reconfigure_options(self):
        return RECONFIGURE if control_styles(self.factory) else RECONFIGURE[:2]

    def entry_value(self, key):
        return global_options(self.entry)[key]

    # 1. Which device ----------------------------------------------------------------------------
    async def async_step_user(self, user_input=None):
        if user_input is None and (shown := await self.ask_found()) is not None:
            return shown
        if user_input is None and self.kind == 'battery' and self.topology is None:
            return await show_menu(self, ('config_subentries', self._subentry_type), 'topology',
                                   [f'topology_{answer}' for answer in TOPOLOGY_ANSWERS])
        if user_input is not None:
            plugin = user_input.get('plugin')
            if plugin not in self.registry:
                configuration_failure(self, 'device_plugin', ValueError('Invalid plugin selection'))
                return self.async_abort(reason='invalid_plugin')
            self.data = {'id': '', 'name': '', 'kind': self.kind, 'plugin': plugin, 'parameters': {}, 'grid_source': False}
            if self.kind == 'battery':
                self.data.update(topology=self.topology or SEPARATE, capacity_wh=0, charge_w=self.entry_value('battery_charge_w'),
                                 discharge_w=self.entry_value('battery_discharge_w'))
            if self.seed and self.seed.plugin == plugin:
                # A found device: its name and entities fill the pages.
                self.data.update(name=self.seed.title, parameters=dict(self.seed.values))
            self.sequence = True
            return await self.async_step_basics()
        if self.seed and self.seed.plugin in self.registry:
            # The plugin of a found device needs no choosing.
            return await self.async_step_user({'plugin': self.seed.plugin})
        shown = await async_default_plugin(self.hass, self.kind, self.registry, await self.dashboard())
        return self.async_show_form(step_id='user', last_step=False, data_schema=vol.Schema({
            vol.Required('plugin', default=shown): choice(await async_plugin_choices(self, self.kind, self.registry, False))}))

    async def async_step_topology(self, user_input=None):
        self.topology = None
        return await self.async_step_user()

    async def async_step_topology_hybrid(self, user_input=None):
        return await self.topology_answer(HYBRID)

    async def async_step_topology_separate(self, user_input=None):
        return await self.topology_answer(SEPARATE)

    async def async_step_topology_unknown(self, user_input=None):
        # Not known: like separate, the PV values stay with the house; it can be changed under "Eckdaten".
        return await self.topology_answer(SEPARATE)

    async def topology_answer(self, answer):
        self.topology = answer
        return await self.async_step_user()

    # 2. Key data --------------------------------------------------------------------------------
    async def async_step_basics(self, user_input=None):
        errors = {}
        if user_input is not None:
            plugin = user_input.get('plugin', self.data['plugin']) if self.subentry is not None else self.data['plugin']
            name = str(user_input.get('name', '')).strip()
            if plugin not in self.registry:
                return self.async_abort(reason='invalid_plugin')
            if not 1 <= len(name) <= 60:
                errors['name'] = 'invalid_name'
            else:
                data = {**self.data, 'name': name}
                if not data.get('id'):
                    data['id'] = slug(name, self.taken_ids((STORAGE, INVERTER)), 'device')
                if plugin != data['plugin']:
                    # Another plugin needs its own connection and entities.
                    data.update(plugin=plugin, parameters={})
                    self.sequence = True
                if self.kind == 'battery' and self.subentry is not None and user_input.get('topology') in TOPOLOGIES:
                    data['topology'] = user_input['topology']
                if self.kind == 'battery':
                    data.update(capacity_wh=round(float(user_input.get('capacity_kwh', 0) or 0) * 1000),
                                charge_w=round(float(user_input.get('charge_kw', 0) or 0) * 1000),
                                discharge_w=round(float(user_input.get('discharge_kw', 0) or 0) * 1000))
                self.data = data
                if self.sequence:
                    return await self.async_step_measurements()
                errors = await self.checked(data, 'device_basics', plugin, self.extra)
                if not errors:
                    return self.save(data, name, self.extra)
        shown = {**self.data, **(user_input or {})}
        name = shown.get('name') or await self.name_suggestion(self.kind)
        fields = {vol.Required('name', default=name): text()}
        if self.subentry is not None:
            fields[vol.Required('plugin', default=self.data['plugin'])] = choice(
                await async_plugin_choices(self, self.kind, self.registry, False))
            if self.kind == 'battery':
                fields[vol.Required('topology', default=self.data.get('topology', SEPARATE))] = choice(
                    list(TOPOLOGIES), 'topology')
        if self.kind == 'battery':
            size = shown.get('capacity_kwh', self.data.get('capacity_wh', 0) / 1000)
            if not size and self.subentry is None:
                # A new storage of unknown size: no made-up default, the dashboard or the data sheet names it.
                found = (await self.dashboard()).get('battery_capacity_kwh')
                fields[vol.Required('capacity_kwh', description={'suggested_value': found} if found else {})] = \
                    number(0.1, 1000, 0.1, 'kWh')
            else:
                fields[vol.Required('capacity_kwh', default=size)] = number(0, 1000, 0.1, 'kWh')
            for key in ('charge', 'discharge'):
                value = shown.get(f'{key}_kw', (self.data.get(f'{key}_w') or 0) / 1000)
                fields[vol.Required(f'{key}_kw', default=value)] = number(0, 1000, 0.1, 'kW')
        return self.async_show_form(step_id='basics', data_schema=vol.Schema(fields), errors=errors,
                                    last_step=not self.sequence)

    # 3. Measurements ----------------------------------------------------------------------------
    async def async_step_measurements(self, user_input=None):
        factory = self.factory
        inverter = inverter_fields(factory, self.data.get('topology') == HYBRID)
        shown = tuple(field for field in page_fields(factory, 'measurements') if field not in inverter)
        errors, submitted = {}, None
        grid = self.data.get('grid_source', False)
        if user_input is not None:
            # The values of the storage's own inverter sit in a collapsed section; one not sent stays as it was.
            extra = user_input.get(INVERTER_SECTION)
            submitted = plugin_input(factory, user_input, shown)
            if isinstance(extra, dict):
                submitted.update(plugin_input(factory, extra, inverter))
                grid = extra.get('grid_source', grid) is True
            elif self.kind != 'battery':
                grid = user_input.get('grid_source', grid) is True
            data = {**self.data, 'parameters': {**self.data['parameters'], **submitted}, 'grid_source': grid}
            if self.sequence and control_styles(factory):
                errors = page_errors(factory, data['parameters'], (*shown, *inverter))
                if not errors:
                    self.data = data
                    return await self.async_step_control()
            else:
                errors, result = await self.complete(data, (*shown, *inverter))
                if result is not None:
                    return result
            errors = section_errors(errors, inverter)
        values = {**self.data['parameters'], **(submitted or {})}
        hybrid = tuple(key for key in HYBRID_KEYS if self.data.get('topology') == HYBRID)
        suggestions = await self.entity_suggestions(shown, values, hybrid) if self.sequence else {}
        fields = plugin_fields(factory, values, shown, suggestions)
        if self.kind == 'battery':
            extra = plugin_fields(factory, values, inverter)
            extra[vol.Required('grid_source', default=grid is True)] = selector.BooleanSelector()
            fields[vol.Optional(INVERTER_SECTION)] = section(vol.Schema(extra), {'collapsed': True})
        else:
            fields[vol.Required('grid_source', default=grid is True)] = selector.BooleanSelector()
        return self.async_show_form(step_id='measurements', data_schema=vol.Schema(fields), errors=errors,
                                    last_step=not (self.sequence and control_styles(factory)))

    # 4. Control ---------------------------------------------------------------------------------
    async def async_step_control(self, user_input=None):
        styles = control_styles(self.factory)
        if not styles:
            return self.async_abort(reason='no_control')
        if len(styles) == 1:
            return await self.style_step(styles[0].key)
        current = current_style(self.factory, self.data['parameters']) if self.subentry is not None else None
        options = [f'control_{style.key}' for style in styles]
        if current is not None:
            # The style in use comes first.
            options.sort(key=lambda option: option != f'control_{current.key}')
        return await show_menu(self, ('config_subentries', self._subentry_type), 'control', options)

    async def async_step_control_observe(self, user_input=None):
        return await self.style_step('observe', user_input)

    async def async_step_control_modes(self, user_input=None):
        return await self.style_step('modes', user_input)

    async def async_step_control_setpoint(self, user_input=None):
        return await self.style_step('setpoint', user_input)

    async def async_step_control_remote(self, user_input=None):
        return await self.style_step('remote', user_input)

    async def async_step_control_device(self, user_input=None):
        return await self.style_step('device', user_input)

    async def style_step(self, key, user_input=None):
        factory = self.factory
        style = next((row for row in control_styles(factory) if row.key == key), None)
        if style is None:
            return self.async_abort(reason='invalid_plugin')
        shown = style_fields(factory, style)
        errors, submitted = {}, None
        if user_input is not None:
            submitted = plugin_input(factory, user_input, shown)
            data = {**self.data, 'parameters': {**self.data['parameters'], **dict(style.fixed), **submitted}}
            if uses_mapping(factory, style):
                errors = page_errors(factory, data['parameters'], shown)
                if not errors:
                    self.data = data
                    return await self.async_step_mode_map()
            else:
                errors, result = await self.complete(data, shown)
                if result is not None:
                    return result
        values = submitted if submitted is not None else self.data['parameters']
        suggestions = await self.entity_suggestions(shown, values, style.fields) if self.sequence else {}
        for target, source in RELEASE_FROM.items():
            if any(field.key == target for field in shown) and values.get(target) is None:
                state = self.hass.states.get(values.get(source) or suggestions.get(source) or '')
                if state is not None and numeric(state.state) is not None:
                    suggestions[target] = float(state.state)
        return self.async_show_form(step_id=f'control_{key}', errors=errors, last_step=not uses_mapping(factory, style),
                                    data_schema=vol.Schema(plugin_fields(factory, values, shown, suggestions)))

    async def async_step_mode_map(self, user_input=None):
        """Which option of the mode selection stands for which battery mode (generic battery)."""
        factory = self.factory
        parameters = self.data['parameters']
        entity_id = parameters.get('mode') or ''
        state = self.hass.states.get(entity_id)
        options = [str(option) for option in (state.attributes.get('options') or [])] if state is not None else []
        current = parameters.get(MAPPED)
        if isinstance(current, str):
            try:
                current = json.loads(current)
            except ValueError:
                current = None
        if not isinstance(current, dict):
            current = next(field.default for field in factory.configuration if field.key == MAPPED)
        errors = {}
        if user_input is not None:
            mapping = {mode: str(user_input.get(mode) or '').strip() for mode in MODES}
            wrong = next((mode for mode in MODES if not mapping[mode] or options and mapping[mode] not in options), None)
            if wrong is not None:
                errors[wrong] = 'pick_choice'
            else:
                errors, result = await self.complete({**self.data, 'parameters': {**parameters, MAPPED: mapping}}, ())
                if result is not None:
                    return result
            current = mapping
        if options:
            shown = current if set(current.values()) <= set(options) else suggest_mode_map(options)
            control = selector.SelectSelector(selector.SelectSelectorConfig(
                options=options, mode=selector.SelectSelectorMode.DROPDOWN))
        else:
            # The selection cannot be read now: its option names are typed as they are shown in Home Assistant.
            shown, control = current, text()
        fields = {vol.Required(mode, description={'suggested_value': shown[mode]} if shown.get(mode) else {}): control
                  for mode in MODES}
        return self.async_show_form(step_id='mode_map', data_schema=vol.Schema(fields), errors=errors, last_step=True,
                                    description_placeholders={'entity': entity_id or '–'})

    # Checking and suggestions -------------------------------------------------------------------
    async def complete(self, data, shown):
        """Check the whole device and save it: (errors, None) or ({}, result)."""
        factory = self.registry[data['plugin']]
        try:
            data = {**data, 'parameters': configured(factory, data['parameters'])}
            DeviceSite(None, json.loads(self.candidate(data, self.extra)['devices']))
        except (ValueError, TypeError, KeyError) as error:
            configuration_failure(self, 'device_parameters', error, factory.info.identifier)
            return plugin_field_errors(factory, data['parameters'], error, shown), None
        errors = await self.checked(data, 'device_parameters', factory.info.identifier, self.extra)
        if errors:
            return errors, None
        self.data = data
        return {}, self.save(data, data['name'], self.extra)

    async def entity_suggestions(self, shown, values, needed=()):
        """Entities for the empty fields of a page that the device needs (required or for the style)."""
        found = await self.dashboard()
        plugin = self.data['plugin']
        wanted = [field for field in shown if field.kind == 'entity' and (
            field.required or field.key in needed or field.key in SUGGESTED_OPTIONAL.get(plugin, ()))]
        if not wanted:
            return {}
        anchors = [found[key] for key in ('battery_soc', 'battery_power') if found.get(key)] if self.kind == 'battery' else []
        taken = await self.reserved_entities()
        preset = {}
        soc = found.get('battery_soc')
        if self.kind == 'battery' and soc and soc not in taken and any(field.key == 'soc' for field in wanted) \
                and not values.get('soc'):
            preset['soc'] = soc
        pv = global_options(self.entry).get('pv_entity')
        if 'solar' in needed and pv and pv not in taken and not values.get('solar') \
                and same_device(self.hass, pv, values.get('soc') or preset.get('soc') or soc):
            # Hybrid: the house PV sensor of the same device is the storage's PV.
            preset['solar'] = pv
        if 'grid' in SUGGESTED_OPTIONAL.get(plugin, ()) and not values.get('grid'):
            grid = global_options(self.entry).get('grid_entity')
            if grid and grid not in taken:
                preset['grid'] = grid
        own = [*anchors, *entity_values(self.data.get('parameters') or {})]
        found = suggest_fields(self.hass, wanted, {**values, **preset}, candidates(self.hass), taken, own,
                               self.foreign_entities(), PLUGIN_PLATFORMS.get(plugin, ()))
        # PV and AC power of a hybrid inverter only from the device of the state of charge: another PV sensor
        # would count the house PV twice.
        anchor = values.get('soc') or preset.get('soc') or found.get('soc')
        found = {key: value for key, value in found.items()
                 if key not in HYBRID_KEYS or same_device(self.hass, value, anchor)}
        return {**found, **preset}


class InverterFlow(StorageFlow):
    kind = 'inverter'
    detected_kind = None


class VehicleFlow(DeviceFlow):
    """A vehicle: with its own wallbox it is a charging point, without one it charges at another."""
    STEPS = ('user', 'found', 'basics', 'measurements', 'wallbox', 'control')
    detected_kind = VEHICLE
    # The wallbox found with the car (``detect.pair``).
    wallbox_seed = None

    def reconfigure_options(self):
        return ('basics', 'measurements', 'wallbox', *(('control',) if self.data.get('wallbox_type', 'none') != 'none' else ()))

    # 1. Key data --------------------------------------------------------------------------------
    async def async_step_user(self, user_input=None):
        if user_input is None and not self.sequence and (shown := await self.ask_found()) is not None:
            return shown
        if not self.sequence:
            self.data = {'id': '', 'name': '', 'wallbox_type': 'none', 'wallbox_parameters': {}, 'capacity_wh': 60000,
                         'charging_efficiency': 0.9, 'max_current_a': 16, 'max_phases': 3,
                         'soc_entity': '', 'soc_scale': 'percent', 'range_entity': '', 'connected_entity': ''}
            if self.seed:
                from .detect import WALLBOX, pair
                self.data.update(name=self.seed.title, **self.seed.values)
                self.wallbox_seed = pair([self.seed], (await self.detected())[WALLBOX]).get(self.seed.key)
            self.sequence = True
        return await self.basics('user', user_input)

    async def async_step_basics(self, user_input=None):
        return await self.basics('basics', user_input)

    async def basics(self, step, user_input):
        errors = {}
        if user_input is not None:
            name = str(user_input.get('name', '')).strip()
            if not 1 <= len(name) <= 60:
                errors['name'] = 'invalid_name'
            else:
                data = {**self.data, 'name': name, 'capacity_wh': round(float(user_input.get('capacity_kwh', 60)) * 1000)}
                if not data.get('id'):
                    data['id'] = slug(name, self.taken_ids((VEHICLE,)), 'vehicle')
                self.data = data
                if self.sequence:
                    return await self.async_step_measurements()
                errors = await self.checked(data, 'vehicle_basics', data.get('wallbox_type'))
                if not errors:
                    return self.save_vehicle()
        name = (user_input or {}).get('name') or self.data.get('name') or await self.name_suggestion('vehicle')
        capacity = (user_input or {}).get('capacity_kwh', self.data.get('capacity_wh', 60000) / 1000)
        return self.async_show_form(step_id=step, errors=errors, last_step=not self.sequence, data_schema=vol.Schema({
            vol.Required('name', default=name): text(),
            vol.Required('capacity_kwh', default=capacity): number(1, 300, 0.1, 'kWh')}))

    # 2. Data source -----------------------------------------------------------------------------
    async def async_step_measurements(self, user_input=None):
        errors = {}
        if user_input is not None:
            data = {**self.data, **{key: user_input.get(key, '') or '' for key in ('soc_entity', 'range_entity', 'connected_entity')},
                    'soc_scale': user_input.get('soc_scale', self.data.get('soc_scale', 'percent'))}
            if self.sequence:
                self.data = data
                return await self.async_step_wallbox()
            errors = await self.checked(data, 'vehicle_measurements', data.get('wallbox_type'))
            if not errors:
                self.data = data
                return self.save_vehicle()
        shown = dict(self.data)
        if self.sequence:
            shown.update({key: value for key, value in (await self.car_suggestions()).items() if not shown.get(key)})
        return self.async_show_form(step_id='measurements', errors=errors, last_step=not self.sequence, data_schema=vol.Schema({
            optional('soc_entity', shown.get('soc_entity')): entity(('sensor',)),
            vol.Required('soc_scale', default=shown.get('soc_scale', 'percent')): choice(['percent', 'factor'], 'soc_scale'),
            optional('range_entity', shown.get('range_entity')): entity(('sensor',)),
            optional('connected_entity', shown.get('connected_entity')): entity(('binary_sensor', 'sensor', 'input_boolean')),
        }))

    async def car_suggestions(self):
        """State of charge, range and plug of a car integration; never the house battery."""
        taken = await self.reserved_entities()
        pool = candidates(self.hass, CAR_PLATFORMS)
        others = affinity(self.hass, self.foreign_entities() | taken)
        result = {}
        for key, domains in (('soc_entity', ('sensor',)), ('range_entity', ('sensor',)),
                             ('connected_entity', ('binary_sensor',))):
            hint = HINTS[key]
            if key == 'soc_entity' and not any(entry.split('.', 1)[0] == 'sensor' and self._car(entry) for entry in pool):
                # Without a car integration only sensors named for a vehicle are suggested.
                hint = Hint('battery', ('%',), ('fahrzeug', 'vehicle', 'car', 'auto', 'ev_'))
            entity_id = best_entity(self.hass, hint, domains, pool, taken | set(result.values()),
                                    affinity(self.hass, result.values(), CAR_PLATFORMS), others)
            if entity_id is not None:
                result[key] = entity_id
        return result

    def _car(self, entity_id):
        from homeassistant.helpers import entity_registry as er
        entry = er.async_get(self.hass).async_get(entity_id)
        return entry is not None and entry.platform in CAR_PLATFORMS

    # 3. Wallbox ---------------------------------------------------------------------------------
    async def async_step_wallbox(self, user_input=None):
        errors = {}
        if user_input is not None:
            wallbox = user_input.get('wallbox_type')
            if wallbox not in WALLBOX_DRIVERS:
                configuration_failure(self, 'vehicle_plugin', ValueError('Invalid wallbox selection'))
                return self.async_abort(reason='invalid_plugin')
            data = dict(self.data)
            if wallbox != data.get('wallbox_type'):
                found = self.wallbox_seed
                data.update(wallbox_type=wallbox, wallbox_parameters=dict(found.values) if found and found.plugin == wallbox else {})
            if wallbox == 'none':
                data.pop('resource', None)
                errors = await self.checked(data, 'vehicle_basics', wallbox)
                if not errors:
                    self.data = data
                    return self.save_vehicle()
            else:
                self.data = data
                self.data.setdefault('resource', self.new_resource())
                return await self.async_step_control()
        shown = self.data.get('wallbox_type', 'none')
        if self.subentry is None and shown == 'none':
            seed = self.wallbox_seed
            shown = seed.plugin if seed and seed.plugin in WALLBOX_DRIVERS else \
                await async_default_plugin(self.hass, 'wallbox', WALLBOX_DRIVERS)
        choices = await async_plugin_choices(self, 'wallbox', WALLBOX_DRIVERS)
        # Usually the control of the wallbox follows; "no own wallbox" saves on this page.
        return self.async_show_form(step_id='wallbox', errors=errors, last_step=False, data_schema=vol.Schema({
            vol.Required('wallbox_type', default=shown): choice(choices)}))

    def new_resource(self):
        """A new EOS resource id for this vehicle; the setup creates it in EOS."""
        options = self.candidate({**self.data, 'resource': ''})
        taken = {options.get('battery_resource')} | {row.get('resource') for row in subentry_rows(self.others(), VEHICLE)}
        return next(f'ev{index}' for index in range(1, 100) if f'ev{index}' not in taken)

    # 4. Control of the wallbox ------------------------------------------------------------------
    async def async_step_control(self, user_input=None):
        wallbox = self.data.get('wallbox_type', 'none')
        if wallbox == 'none':
            return self.async_abort(reason='no_wallbox')
        factory = WALLBOX_DRIVERS[wallbox]
        errors = {}
        resources = await self.resources()
        submitted = None
        if user_input is not None:
            data = dict(self.data)
            submitted = plugin_input(factory, user_input)
            try:
                if user_input.get('resource', data.get('resource')) not in resources:
                    raise ValueError('Unknown EOS resource')
                data.update(wallbox_parameters=configured(factory, submitted),
                            max_current_a=int(user_input.get('max_current_a', data['max_current_a'])),
                            max_phases=int(user_input.get('max_phases', data['max_phases'])),
                            resource=user_input.get('resource', data.get('resource')))
            except (ValueError, TypeError, KeyError) as error:
                configuration_failure(self, 'vehicle_parameters', error, wallbox)
                errors = plugin_field_errors(factory, submitted, error)
            if not errors:
                errors = await self.checked(data, 'vehicle_parameters', wallbox)
            if not errors:
                self.data = data
                return self.save_vehicle()
        values = submitted if submitted is not None else self.data.get('wallbox_parameters', {})
        suggestions = {}
        if self.sequence:
            wanted = [field for field in factory.configuration if field.kind == 'entity' and field.required]
            taken = await self.reserved_entities()
            # The vehicle's own sensors tell which wallbox it is (``ez_auto_`` next to ``ez_wallbox_``).
            own = [self.data.get(key) for key in ('soc_entity', 'range_entity', 'connected_entity')]
            suggestions = suggest_fields(self.hass, wanted, values, candidates(self.hass), taken, own,
                                         self.foreign_entities() | taken, PLUGIN_PLATFORMS.get(wallbox, ()))
        fields = plugin_fields(factory, values, None, suggestions)
        fields[vol.Required('max_current_a', default=self.data.get('max_current_a', 16))] = number(6, 32, 1, 'A')
        fields[vol.Required('max_phases', default=str(self.data.get('max_phases', 3)))] = choice(['1', '3'], 'phases')
        fields[vol.Required('resource', default=self.data.get('resource', resources[0]))] = choice(resources)
        return self.async_show_form(step_id='control', data_schema=vol.Schema(fields), errors=errors, last_step=True,
                                    description_placeholders={'new': resources[0]})

    async def resources(self):
        """The EOS resource for this vehicle: its own (or a new one) first, then those EOS already has."""
        own = self.data.get('resource') or self.new_resource()
        taken = {row.get('resource') for row in subentry_rows(self.others(), VEHICLE)}
        existing = await self.hass.async_add_executor_job(_eos_vehicles, global_options(self.entry))
        return [own, *sorted(name for name in existing if name != own and name not in taken)]

    def save_vehicle(self):
        single = next((subentry for subentry in self.others().values()
                       if subentry.subentry_type == VEHICLE and subentry.data.get('single')), None)
        if single is not None:
            # A second vehicle turns the single wallbox into the first vehicle of the list, as before.
            self.hass.config_entries.async_update_subentry(
                self.entry, single, data={key: value for key, value in single.data.items() if key != 'single'})
        return self.save(self.data, self.data['name'])


def _eos_vehicles(options):
    """Vehicle resources EOS already knows; none when EOS cannot be read (executor)."""
    from ..energy.adapters.eos_api import EOS_TIMEOUT_S, configured_vehicles
    from ..energy.sdk.http import base_url, request
    try:
        configuration = request(base_url(options['eos_url']) + '/v1/config', timeout=min(EOS_TIMEOUT_S, 5))
    except (OSError, ValueError, TypeError) as error:
        _LOGGER.debug('EOS vehicles are not listed: %s', type(error).__name__)
        return []
    vehicles = configured_vehicles(configuration)
    return [name for name in vehicles if isinstance(name, str) and DEVICE_ID.fullmatch(name)] if isinstance(vehicles, dict) else []


# Pages of a household appliance and the order they are gone through when it is added.
APPLIANCE_PAGES = ('basics', 'measurements', 'window', 'control')


class ApplianceFlow(Detected, ConfigSubentryFlow):
    """A household appliance; its settings are stored by the running integration (panel file)."""
    STEPS = ('user', 'found', 'basics', 'measurements', 'window', 'control')
    detected_kind = APPLIANCE

    def __init__(self):
        self.config = {}
        self.subentry = None
        self.sequence = False

    @property
    def coordinator(self):
        coordinator = getattr(self._get_entry(), 'runtime_data', None)
        return coordinator if getattr(coordinator, 'appliance_entries', None) is not None else None

    def available(self):
        return self.coordinator is not None

    def stored(self, identity):
        coordinator = self.coordinator
        from ..bridge.devices import appliance_rows
        return next((row for row in appliance_rows(coordinator.data if coordinator else None) or ()
                     if row['id'] == identity), None)

    @staticmethod
    def defaults():
        return {'name': '', 'kind': 'dishwasher', 'entity': '', 'power_entity': '', 'energy_wh': 1000,
                'duration_min': 120, 'window_start': '00:00', 'window_end': '00:00', 'repeat': 'request', 'auto': False}

    async def async_step_user(self, user_input=None):
        if not self.available():
            return self.async_abort(reason='not_loaded')
        if user_input is None and not self.sequence and (shown := await self.ask_found()) is not None:
            return shown
        if not self.sequence:
            self.config = self.defaults()
            if self.seed:
                self.config.update(self.seed.values)
            self.sequence = True
        return await self.page('user', 'basics', user_input)

    async def async_step_reconfigure(self, user_input=None):
        if self.coordinator is None:
            return self.async_abort(reason='not_loaded')
        self.subentry = self._get_reconfigure_subentry()
        row = self.stored(self.subentry.data.get('appliance_id'))
        if row is None:
            return self.async_abort(reason='appliance_missing')
        self.config = {key: row[key] for key in APPLIANCE_FIELDS if key in row}
        return await show_menu(self, ('config_subentries', APPLIANCE), 'reconfigure', list(APPLIANCE_PAGES))

    async def async_step_basics(self, user_input=None):
        return await self.page('basics', 'basics', user_input)

    async def async_step_measurements(self, user_input=None):
        return await self.page('measurements', 'measurements', user_input)

    async def async_step_window(self, user_input=None):
        return await self.page('window', 'window', user_input)

    async def async_step_control(self, user_input=None):
        return await self.page('control', 'control', user_input)

    @staticmethod
    def read(config, part, user_input):
        config = dict(config)
        if part == 'basics':
            config.update(name=str(user_input.get('name', '')).strip(), kind=user_input.get('kind'))
        elif part == 'measurements':
            config.update(power_entity=user_input.get('power_entity') or '',
                          energy_wh=round(float(user_input.get('energy_kwh', 1)) * 1000),
                          duration_min=int(user_input.get('duration_min', 120)))
        elif part == 'window':
            config.update(window_start=str(user_input.get('window_start', '00:00'))[:5],
                          window_end=str(user_input.get('window_end', '00:00'))[:5], repeat=user_input.get('repeat'))
        else:
            config.update(entity=user_input.get('entity') or '', auto=user_input.get('auto') is True)
        return config

    async def page(self, step, part, user_input):
        errors = {}
        if user_input is not None:
            config = self.read(self.config, part, user_input)
            if part == 'basics' and not config['name'] and config['kind'] in APPLIANCE_KINDS:
                # Without a name the appliance is called after its kind.
                config['name'] = await self.hass.async_add_executor_job(_appliance_name, flow_language(self), config['kind'])
            if part == 'basics' and not 1 <= len(config['name']) <= 60:
                errors['name'] = 'invalid_name'
            elif part == 'basics' and config['kind'] not in APPLIANCE_KINDS:
                errors['kind'] = 'pick_choice'
            elif self.sequence and part != APPLIANCE_PAGES[-1]:
                self.config = config
                following = APPLIANCE_PAGES[APPLIANCE_PAGES.index(part) + 1]
                return await getattr(self, f'async_step_{following}')()
            else:
                errors = await self.store(config)
                if not errors:
                    return self.saved()
            self.config = config
        c = dict(self.config)
        if self.sequence:
            c.update({key: value for key, value in (await self.appliance_suggestions(part)).items() if not c.get(key)})
        fields = {}
        if part == 'basics':
            fields[vol.Required('kind', default=c['kind'])] = choice(list(APPLIANCE_KINDS), 'appliance_kind')
            fields[optional('name', c['name'])] = text()
        elif part == 'measurements':
            fields[optional('power_entity', c.get('power_entity'))] = entity(('sensor',), 'power')
            fields[vol.Required('energy_kwh', default=c['energy_wh'] / 1000)] = number(0.01, 50, 0.01, 'kWh')
            fields[vol.Required('duration_min', default=c['duration_min'])] = number(STEP_MIN, MAX_DURATION_MIN, STEP_MIN, 'min')
        elif part == 'window':
            fields[vol.Required('window_start', default=c['window_start'])] = selector.TimeSelector()
            fields[vol.Required('window_end', default=c['window_end'])] = selector.TimeSelector()
            fields[vol.Required('repeat', default=c['repeat'])] = choice(list(REPEATS), 'appliance_repeat')
        else:
            fields[optional('entity', c.get('entity'))] = entity(('switch', 'input_boolean', 'button', 'input_button'))
            fields[vol.Required('auto', default=c['auto'])] = selector.BooleanSelector()
        return self.async_show_form(step_id=step, data_schema=vol.Schema(fields), errors=errors,
                                    last_step=not self.sequence or part == APPLIANCE_PAGES[-1])

    async def reserved_entities(self):
        """Entities never suggested for this appliance: those of the devices, other appliances and the house."""
        entry = self._get_entry()
        rows = [dict(subentry.data) for key, subentry in entry.subentries.items()
                if self.subentry is None or key != self.subentry.subentry_id]
        coordinator = getattr(entry, 'runtime_data', None)
        stored = getattr(coordinator, 'data', None) if getattr(coordinator, 'appliance_entries', None) is not None else None
        from ..bridge.devices import appliance_rows
        rows += [row for row in appliance_rows(stored) or () if row.get('id') != self.config.get('id')]
        return entities_of(rows) | house_entities(entry, await self.dashboard())

    async def appliance_suggestions(self, part):
        """A power sensor named for the kind of appliance, and a switch on the same device."""
        taken = await self.reserved_entities()
        others = affinity(self.hass, taken)
        if part == 'measurements' and not self.config.get('power_entity'):
            hint = appliance_hint(self.config.get('kind'), 'power')
            found = best_entity(self.hass, hint, ('sensor',), candidates(self.hass), taken, foreign=others) if hint else None
            return {'power_entity': found} if found else {}
        if part == 'control' and not self.config.get('entity'):
            domains = ('switch', 'input_boolean', 'button', 'input_button')
            power = self.config.get('power_entity')
            found = sibling(self.hass, power, domains, appliance_hint(self.config.get('kind')), taken)
            if found is None and (hint := appliance_hint(self.config.get('kind'))) is not None:
                found = best_entity(self.hass, hint, domains, candidates(self.hass), taken | {power},
                                    affinity(self.hass, (power,)), others)
            return {'entity': found} if found else {}
        return {}

    async def store(self, config):
        """Save through the appliance service, like the panel; errors carry fixed reasons only."""
        coordinator = self.coordinator
        if coordinator is None:
            return {'base': 'not_loaded'}
        entries = coordinator.appliance_entries
        before = {row['id'] for row in coordinator.data.get('appliances') or ()} if coordinator.data else set()
        entries.paused += 1
        try:
            result = await coordinator.appliances.async_request({'save': config})
        except BackendError as error:
            configuration_failure(self, 'appliance', error)
            return {'base': error.reason if error.reason in APPLIANCE_ERRORS else 'invalid_config'}
        except (ValueError, OSError) as error:
            configuration_failure(self, 'appliance', error)
            return {'base': 'invalid_config'}
        finally:
            entries.paused -= 1
        configuration_success(self, 'appliance')
        if 'id' not in config:
            added = [row['id'] for row in result['appliances'] if row['id'] not in before]
            config = {**config, 'id': added[0]} if len(added) == 1 else config
        self.config = config
        return {}

    def saved(self):
        identity = self.config.get('id')
        if self.subentry is not None:
            return self.async_update_and_abort(self._get_entry(), self.subentry, title=self.config['name'])
        if identity is None:
            return self.async_abort(reason='invalid_config')
        entries = self.coordinator.appliance_entries
        if entries.known is not None:
            entries.known.add(identity)
        if any(subentry.unique_id == unique_id(APPLIANCE, identity) for subentry in self._get_entry().subentries.values()):
            # Already followed from the snapshot.
            return self.async_abort(reason='appliance_added')
        return self.async_create_entry(title=self.config['name'], data={'appliance_id': identity},
                                       unique_id=unique_id(APPLIANCE, identity))


def _appliance_name(language, kind):
    """The translated name of an appliance kind as the name of a new appliance (executor)."""
    for code in (language, 'en'):
        label = _translations(code).get('selector', {}).get('appliance_kind', {}).get('options', {}).get(kind)
        if label:
            return label
    return ''


SUBENTRY_FLOWS = {STORAGE: StorageFlow, INVERTER: InverterFlow, VEHICLE: VehicleFlow, APPLIANCE: ApplianceFlow}
