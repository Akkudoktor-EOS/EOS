"""Add, change and remove devices on the integration page (config subentries).

Each storage, PV inverter, vehicle and household appliance is a subentry
(``bridge/configuration.py``). Adding asks only what the device needs; "reconfigure" opens a
small menu: basics, measurements and control. Every change is checked against the whole
configuration, as the setup of the entry would check it, before anything is saved. Device ids
derive from the name once and never change, so devices and entities keep their identity.
"""
import json
import logging
import re
import unicodedata

import probatio as vol
from homeassistant.config_entries import ConfigSubentryFlow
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
from .config_logging import configuration_failure, configuration_success
from .menus import show_menu
from .plugin_choice import async_default_plugin, async_plugin_choices
from .plugin_forms import configured, plugin_configuration_error, plugin_field_errors, plugin_fields, plugin_input
from .validation import validate_options

_LOGGER = logging.getLogger(__name__)
DEVICE_ID = re.compile(r'[A-Za-z0-9_-]{1,32}\Z')
# Reasons of the appliance store shown as form errors; others become "invalid_config".
APPLIANCE_ERRORS = frozenset({'invalid_appliance', 'invalid_entity', 'entity_required', 'out_of_range',
                              'window_too_short', 'entity_in_use', 'too_many_appliances', 'appliance_running',
                              'appliances_unreadable'})
RECONFIGURE = ('basics', 'measurements', 'control')


def slug(name, taken, fallback):
    """Readable, stable id from a name, unique among ``taken``."""
    text = unicodedata.normalize('NFKD', str(name).replace('ß', 'ss')).encode('ascii', 'ignore').decode().lower()
    base = re.sub(r'[^a-z0-9]+', '_', text).strip('_')[:24] or fallback
    return next(value for value in (base, *(f'{base}_{index}' for index in range(2, 100))) if value not in taken)


def number(low, high, step=1, unit=None):
    return selector.NumberSelector(selector.NumberSelectorConfig(
        min=low, max=high, step=step, mode=selector.NumberSelectorMode.BOX, unit_of_measurement=unit))


def choice(options, key=None):
    return selector.SelectSelector(selector.SelectSelectorConfig(
        options=options, **({'translation_key': key} if key else {})))


def entity(domains, device_class=None):
    return selector.EntitySelector(selector.EntitySelectorConfig(
        domain=list(domains), **({'device_class': device_class} if device_class else {})))


def text():
    return selector.TextSelector()


def optional(key, value):
    """An optional picker that can be cleared without the old value coming back."""
    return vol.Optional(key, description={'suggested_value': value} if value else {})


class DeviceFlow(ConfigSubentryFlow):
    """Common steps of the device subentries; ``self.data`` is the row being edited."""
    kind = None

    def __init__(self):
        self.data = {}
        self.subentry = None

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

    # Reconfigure --------------------------------------------------------------------------------
    async def async_step_reconfigure(self, user_input=None):
        self.subentry = self._get_reconfigure_subentry()
        self.data = self.loaded(dict(self.subentry.data))
        return await show_menu(self, ('config_subentries', self._subentry_type), 'reconfigure', list(RECONFIGURE))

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
    # Suggestions of the energy dashboard (``flow/energy_prefs.py``); read when the form opens if None.
    suggestions = None

    def __init__(self):
        super().__init__()
        self.extra = ()

    @property
    def registry(self):
        return REGISTRIES[self.kind]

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

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            plugin, name = user_input.get('plugin'), str(user_input.get('name', '')).strip()
            if plugin not in self.registry:
                configuration_failure(self, 'device_plugin', ValueError('Invalid plugin selection'))
                return self.async_abort(reason='invalid_plugin')
            if not 1 <= len(name) <= 60:
                errors['name'] = 'invalid_name'
            else:
                taken = self.taken_ids((STORAGE, INVERTER))
                self.data = {'id': slug(name, taken, 'device'), 'name': name, 'kind': self.kind, 'plugin': plugin,
                             'parameters': {}, 'grid_source': False}
                if self.kind == 'battery':
                    self.data.update(capacity_wh=0, charge_w=self.entry_value('battery_charge_w'),
                                     discharge_w=self.entry_value('battery_discharge_w'))
                return await self.async_step_device()
        shown = (user_input or {}).get('plugin')
        if shown not in self.registry:
            shown = await async_default_plugin(self.hass, self.kind, self.registry, self.suggestions)
        return self.async_show_form(step_id='user', errors=errors, data_schema=vol.Schema({
            vol.Required('name', default=(user_input or {}).get('name', '')): text(),
            vol.Required('plugin', default=shown):
                choice(await async_plugin_choices(self, self.kind, self.registry, False))}))

    def entry_value(self, key):
        return global_options(self.entry)[key]

    async def async_step_device(self, user_input=None):
        """Everything else of a new device in one form."""
        return await self.edit('device', ('capacity', 'parameters', 'control'), user_input)

    async def async_step_basics(self, user_input=None):
        errors = {}
        if user_input is not None:
            plugin, name = user_input.get('plugin'), str(user_input.get('name', '')).strip()
            if plugin not in self.registry:
                return self.async_abort(reason='invalid_plugin')
            if not 1 <= len(name) <= 60:
                errors['name'] = 'invalid_name'
            else:
                changed = plugin != self.data['plugin']
                self.data = {**self.data, 'name': name, 'plugin': plugin,
                             **({'parameters': {}} if changed else {})}
                if self.kind == 'battery':
                    self.data['capacity_wh'] = round(user_input.get('capacity_kwh', 0) * 1000)
                if changed:
                    # Another plugin needs its own connection and entities.
                    return await self.async_step_measurements()
                errors = await self.checked(self.data, 'device_basics', plugin, self.extra)
                if not errors:
                    return self.save(self.data, name, self.extra)
        fields = {vol.Required('name', default=self.data.get('name', '')): text(),
                  vol.Required('plugin', default=self.data['plugin']):
                      choice(await async_plugin_choices(self, self.kind, self.registry, False))}
        if self.kind == 'battery':
            fields[vol.Required('capacity_kwh', default=self.data.get('capacity_wh', 0) / 1000)] = number(0, 1000, 0.1, 'kWh')
        return self.async_show_form(step_id='basics', data_schema=vol.Schema(fields), errors=errors)

    async def async_step_measurements(self, user_input=None):
        return await self.edit('measurements', ('parameters',), user_input)

    async def async_step_control(self, user_input=None):
        return await self.edit('control', ('control',), user_input)

    async def edit(self, step, parts, user_input):
        factory = self.registry[self.data['plugin']]
        errors = {}
        submitted = {}
        if user_input is not None:
            data = dict(self.data)
            try:
                if 'capacity' in parts and self.kind == 'battery':
                    data['capacity_wh'] = round(user_input.get('capacity_kwh', 0) * 1000)
                if 'parameters' in parts:
                    submitted = plugin_input(factory, user_input)
                    data['parameters'] = configured(factory, submitted)
                if 'control' in parts:
                    data['grid_source'] = user_input.get('grid_source', False) is True
                    if self.kind == 'battery':
                        data.update(charge_w=user_input['charge_w'], discharge_w=user_input['discharge_w'])
                DeviceSite(None, json.loads(self.candidate(data, self.extra)['devices']))
            except (ValueError, TypeError, KeyError) as error:
                configuration_failure(self, 'device_parameters', error, factory.info.identifier)
                errors = plugin_field_errors(factory, submitted, error)
            if not errors:
                errors = await self.checked(data, 'device_parameters', factory.info.identifier, self.extra)
            if not errors:
                self.data = data
                return self.save(data, data['name'], self.extra)
        shown = {**self.data, **(user_input or {})}
        fields = {}
        if 'capacity' in parts and self.kind == 'battery':
            size = shown.get('capacity_kwh', self.data.get('capacity_wh', 0) / 1000)
            if step == 'device' and not size:
                # A new storage of unknown size: no made-up default, the data sheet names it.
                fields[vol.Required('capacity_kwh')] = number(0.1, 1000, 0.1, 'kWh')
            else:
                fields[vol.Required('capacity_kwh', default=size)] = number(0, 1000, 0.1, 'kWh')
        if 'parameters' in parts:
            fields.update(plugin_fields(factory, submitted if user_input is not None else self.data['parameters']))
        if 'control' in parts:
            fields[vol.Required('grid_source', default=shown.get('grid_source', False))] = selector.BooleanSelector()
            if self.kind == 'battery':
                for key in ('charge_w', 'discharge_w'):
                    fields[vol.Required(key, default=shown.get(key, 0))] = number(0, 1000000, 1, 'W')
        return self.async_show_form(step_id=step, data_schema=vol.Schema(fields), errors=errors)



class InverterFlow(StorageFlow):
    kind = 'inverter'


class VehicleFlow(DeviceFlow):
    """A vehicle: with its own wallbox it is a charging point, without one it charges at another."""

    def __init__(self):
        super().__init__()
        self.adding = False

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            name, wallbox = str(user_input.get('name', '')).strip(), user_input.get('wallbox_type')
            if wallbox not in WALLBOX_DRIVERS:
                configuration_failure(self, 'vehicle_plugin', ValueError('Invalid wallbox selection'))
                return self.async_abort(reason='invalid_plugin')
            if not 1 <= len(name) <= 60:
                errors['name'] = 'invalid_name'
            else:
                taken = self.taken_ids((VEHICLE,))
                self.data = {'id': slug(name, taken, 'vehicle'), 'name': name, 'wallbox_type': wallbox,
                             'wallbox_parameters': {}, 'capacity_wh': round(user_input.get('capacity_kwh', 60) * 1000),
                             'charging_efficiency': 0.9, 'max_current_a': 16, 'max_phases': 3,
                             'soc_entity': '', 'soc_scale': 'percent', 'range_entity': '', 'connected_entity': ''}
                if wallbox != 'none':
                    self.data['resource'] = self.new_resource()
                self.adding = True
                return await self.async_step_measurements()
        return self.async_show_form(step_id='user', errors=errors, data_schema=await self.basics_schema(user_input or {
            'name': 'E-Auto', 'wallbox_type': 'none', 'capacity_kwh': 60}))

    async def basics_schema(self, shown):
        choices = await async_plugin_choices(self, 'wallbox', WALLBOX_DRIVERS)
        return vol.Schema({vol.Required('name', default=shown.get('name', '')): text(),
                           vol.Required('wallbox_type', default=shown.get('wallbox_type', 'none')): choice(choices),
                           vol.Required('capacity_kwh', default=shown.get('capacity_kwh', 60)): number(1, 300, 0.1, 'kWh')})

    def new_resource(self):
        """A new EOS resource id for this vehicle; the setup creates it in EOS."""
        options = self.candidate({**self.data, 'resource': ''})
        taken = {options.get('battery_resource')} | {row.get('resource') for row in subentry_rows(self.others(), VEHICLE)}
        return next(f'ev{index}' for index in range(1, 100) if f'ev{index}' not in taken)

    async def async_step_basics(self, user_input=None):
        errors = {}
        if user_input is not None:
            name, wallbox = str(user_input.get('name', '')).strip(), user_input.get('wallbox_type')
            if wallbox not in WALLBOX_DRIVERS:
                return self.async_abort(reason='invalid_plugin')
            if not 1 <= len(name) <= 60:
                errors['name'] = 'invalid_name'
            else:
                changed = wallbox != self.data.get('wallbox_type')
                self.data = {**self.data, 'name': name, 'wallbox_type': wallbox,
                             'capacity_wh': round(user_input.get('capacity_kwh', 60) * 1000)}
                if changed:
                    self.data['wallbox_parameters'] = {}
                    if wallbox == 'none':
                        self.data.pop('resource', None)
                    else:
                        self.data.setdefault('resource', self.new_resource())
                        return await self.async_step_control()
                errors = await self.checked(self.data, 'vehicle_basics', wallbox)
                if not errors:
                    return self.save_vehicle()
        shown = {'name': self.data.get('name', ''), 'wallbox_type': self.data.get('wallbox_type', 'none'),
                 'capacity_kwh': self.data.get('capacity_wh', 60000) / 1000}
        return self.async_show_form(step_id='basics', errors=errors, data_schema=await self.basics_schema(shown))

    async def async_step_measurements(self, user_input=None):
        errors = {}
        if user_input is not None:
            data = {**self.data, **{key: user_input.get(key, '') or '' for key in ('soc_entity', 'range_entity', 'connected_entity')},
                    'soc_scale': user_input.get('soc_scale', self.data.get('soc_scale', 'percent'))}
            if self.adding and data['wallbox_type'] != 'none':
                self.data = data
                return await self.async_step_control()
            errors = await self.checked(data, 'vehicle_measurements', data.get('wallbox_type'))
            if not errors:
                self.data = data
                return self.save_vehicle()
        return self.async_show_form(step_id='measurements', errors=errors, data_schema=vol.Schema({
            optional('soc_entity', self.data.get('soc_entity')): entity(('sensor',)),
            vol.Required('soc_scale', default=self.data.get('soc_scale', 'percent')): choice(['percent', 'factor'], 'soc_scale'),
            optional('range_entity', self.data.get('range_entity')): entity(('sensor',)),
            optional('connected_entity', self.data.get('connected_entity')): entity(('binary_sensor', 'sensor', 'input_boolean')),
        }))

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
        fields = plugin_fields(factory, submitted if submitted is not None else self.data.get('wallbox_parameters', {}))
        fields[vol.Required('max_current_a', default=self.data.get('max_current_a', 16))] = number(6, 32, 1, 'A')
        fields[vol.Required('max_phases', default=str(self.data.get('max_phases', 3)))] = choice(['1', '3'], 'phases')
        fields[vol.Required('resource', default=self.data.get('resource', resources[0]))] = choice(resources)
        return self.async_show_form(step_id='control', data_schema=vol.Schema(fields), errors=errors,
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


class ApplianceFlow(ConfigSubentryFlow):
    """A household appliance; its settings are stored by the running integration (panel file)."""

    def __init__(self):
        self.config = {}
        self.subentry = None

    @property
    def coordinator(self):
        coordinator = getattr(self._get_entry(), 'runtime_data', None)
        return coordinator if getattr(coordinator, 'appliance_entries', None) is not None else None

    def stored(self, identity):
        coordinator = self.coordinator
        from ..bridge.devices import appliance_rows
        return next((row for row in appliance_rows(coordinator.data if coordinator else None) or ()
                     if row['id'] == identity), None)

    async def async_step_user(self, user_input=None):
        if self.coordinator is None:
            return self.async_abort(reason='not_loaded')
        self.config = {'name': '', 'kind': 'dishwasher', 'entity': '', 'power_entity': '', 'energy_wh': 1000,
                       'duration_min': 120, 'window_start': '00:00', 'window_end': '00:00', 'repeat': 'request',
                       'auto': False}
        return await self.form('user', ('basics', 'measurements', 'control'), user_input)

    async def async_step_reconfigure(self, user_input=None):
        if self.coordinator is None:
            return self.async_abort(reason='not_loaded')
        self.subentry = self._get_reconfigure_subentry()
        row = self.stored(self.subentry.data.get('appliance_id'))
        if row is None:
            return self.async_abort(reason='appliance_missing')
        self.config = {key: row[key] for key in APPLIANCE_FIELDS if key in row}
        return await show_menu(self, ('config_subentries', APPLIANCE), 'reconfigure', list(RECONFIGURE))

    async def async_step_basics(self, user_input=None):
        return await self.form('basics', ('basics',), user_input)

    async def async_step_measurements(self, user_input=None):
        return await self.form('measurements', ('measurements',), user_input)

    async def async_step_control(self, user_input=None):
        return await self.form('control', ('control',), user_input)

    async def form(self, step, parts, user_input):
        errors = {}
        if user_input is not None:
            config = dict(self.config)
            if 'basics' in parts:
                config.update(name=str(user_input.get('name', '')).strip(), kind=user_input.get('kind'))
            if 'measurements' in parts:
                config.update(power_entity=user_input.get('power_entity') or '',
                              energy_wh=round(float(user_input.get('energy_kwh', 1)) * 1000),
                              duration_min=int(user_input.get('duration_min', 120)))
            if 'control' in parts:
                config.update(entity=user_input.get('entity') or '', repeat=user_input.get('repeat'),
                              auto=user_input.get('auto') is True,
                              window_start=str(user_input.get('window_start', '00:00'))[:5],
                              window_end=str(user_input.get('window_end', '00:00'))[:5])
            errors = await self.store(config)
            if not errors:
                return self.saved()
            self.config = config
        c = self.config
        fields = {}
        if 'basics' in parts:
            fields[vol.Required('name', default=c['name'])] = text()
            fields[vol.Required('kind', default=c['kind'])] = choice(list(APPLIANCE_KINDS), 'appliance_kind')
        if 'measurements' in parts:
            fields[optional('power_entity', c.get('power_entity'))] = entity(('sensor',), 'power')
            fields[vol.Required('energy_kwh', default=c['energy_wh'] / 1000)] = number(0.01, 50, 0.01, 'kWh')
            fields[vol.Required('duration_min', default=c['duration_min'])] = number(STEP_MIN, MAX_DURATION_MIN, STEP_MIN, 'min')
        if 'control' in parts:
            fields[optional('entity', c.get('entity'))] = entity(('switch', 'input_boolean', 'button', 'input_button'))
            fields[vol.Required('window_start', default=c['window_start'])] = selector.TimeSelector()
            fields[vol.Required('window_end', default=c['window_end'])] = selector.TimeSelector()
            fields[vol.Required('repeat', default=c['repeat'])] = choice(list(REPEATS), 'appliance_repeat')
            fields[vol.Required('auto', default=c['auto'])] = selector.BooleanSelector()
        return self.async_show_form(step_id=step, data_schema=vol.Schema(fields), errors=errors)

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


SUBENTRY_FLOWS = {STORAGE: StorageFlow, INVERTER: InverterFlow, VEHICLE: VehicleFlow, APPLIANCE: ApplianceFlow}
