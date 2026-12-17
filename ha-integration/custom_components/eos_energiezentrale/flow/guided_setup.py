"""Steps of the guided setup shared by the first setup and "Einrichtung erneut ausführen".

The setup asks only what EOS needs for a plan: location and yearly consumption, the PV planes
and the tariff. It then writes the EOS configuration (``energy/eos/guided.py``), lets EOS plan
once and shows in plain words whether the plan is valid or what is missing.

In the first setup the devices are added in the same flow: the device forms of the integration
page (``subentry_flows.py``) run embedded, on a list of devices that become subentries when
the entry is created.
"""
import asyncio
from functools import partial
import logging
from types import MappingProxyType

import probatio as vol
from homeassistant.helpers import selector

from ..bridge.configuration import APPLIANCE, ENTRY_VERSION, STORAGE, VEHICLE, options_from
from ..energy.control.appliances import validate as validate_appliance
from ..energy.eos import guided
from ..energy.sdk.failures import BackendError
from .subentry_flows import ApplianceFlow, StorageFlow, VehicleFlow, number
from .translations import _translations, flow_language

_LOGGER = logging.getLogger(__name__)
DIRECTIONS = {'north': 0, 'north_east': 45, 'east': 90, 'south_east': 135, 'south': 180,
              'south_west': 225, 'west': 270, 'north_west': 315}
MAX_PLANES = 6
DEFAULT_ANSWERS = {'annual_kwh': 4000, 'planes': [], 'tariff': {'kind': 'fixed', 'price_ct': 30.0}, 'feedin_ct': 8.0}


def direction(azimuth):
    """The direction closest to an azimuth (clockwise from north)."""
    return min(DIRECTIONS, key=lambda name: min(abs(DIRECTIONS[name] - azimuth) % 360, 360 - abs(DIRECTIONS[name] - azimuth) % 360))


def choice(options, key):
    return selector.SelectSelector(selector.SelectSelectorConfig(options=list(options), translation_key=key,
                                                                 mode=selector.SelectSelectorMode.DROPDOWN))


def answers_from(loaded, location):
    """Answers prefilled from what EOS already has, else from Home Assistant."""
    draft = (loaded or {}).get('draft') or {}
    answers = {**DEFAULT_ANSWERS, 'latitude': location['latitude'], 'longitude': location['longitude']}
    if draft.get('latitude') is not None and draft.get('longitude') is not None:
        answers.update(latitude=draft['latitude'], longitude=draft['longitude'])
    answers['planes'] = [guided.plane(row.get('name') or f'PV {index}', row['peakpower'], row['surface_azimuth'], row['surface_tilt'])
                         for index, row in enumerate(draft.get('planes') or (), 1)
                         if all(isinstance(row.get(key), (int, float)) for key in ('peakpower', 'surface_azimuth', 'surface_tilt'))]
    if draft.get('price_provider') == 'ElecPriceEnergyCharts' or (loaded or {}).get('current_providers', {}).get('elecprice') == 'ElecPriceEnergyCharts':
        answers['tariff'] = {'kind': 'dynamic', 'bidding_zone': draft.get('bidding_zone') or 'DE-LU',
                             'fee_ct': draft.get('fee_ct') or 0.0, 'vat_percent': draft.get('vat_percent', 19)}
    elif draft.get('price_zones'):
        answers['tariff'] = {'kind': 'fixed', 'price_ct': draft['price_zones'][0].get('price_ct', 30.0)}
    if isinstance(draft.get('feedin_ct'), (int, float)):
        answers['feedin_ct'] = round(draft['feedin_ct'], 2)
    if isinstance(draft.get('annual_kwh'), (int, float)) and draft['annual_kwh'] > 0:
        answers['annual_kwh'] = draft['annual_kwh']
    return answers


class GuidedSetupMixin:
    """Site, PV, tariff, summary, apply and result; subclasses provide ``setup_job`` and ``finish``."""

    answers = None
    apply_task = None
    outcome = None

    def location(self):
        return {'latitude': self.hass.config.latitude, 'longitude': self.hass.config.longitude,
                'timezone': self.hass.config.time_zone}

    async def async_step_site(self, user_input=None):
        if user_input is not None:
            place = user_input.get('location') or {}
            self.answers.update(latitude=float(place.get('latitude', self.answers['latitude'])),
                                longitude=float(place.get('longitude', self.answers['longitude'])),
                                annual_kwh=round(float(user_input.get('annual_kwh', self.answers['annual_kwh']))))
            return await self.async_step_pv()
        return self.async_show_form(step_id='site', data_schema=vol.Schema({
            vol.Required('location', default={'latitude': self.answers['latitude'], 'longitude': self.answers['longitude']}):
                selector.LocationSelector(selector.LocationSelectorConfig(radius=False)),
            vol.Required('annual_kwh', default=self.answers['annual_kwh']): number(500, 100000, 100, 'kWh')}))

    async def async_step_pv(self, user_input=None):
        planes = self.answers['planes']
        errors = {}
        if user_input is not None:
            kwp = float(user_input.get('kwp', 0) or 0)
            if user_input.get('replace'):
                planes.clear()
            if kwp > 0:
                planes.append(guided.plane(f'PV {len(planes) + 1}', kwp, DIRECTIONS.get(user_input.get('direction'), 180),
                                           user_input.get('tilt', 30)))
            if user_input.get('more') and kwp > 0 and len(planes) < MAX_PLANES:
                return self.pv_form({})
            return await self.async_step_tariff()
        return self.pv_form(errors)

    def pv_form(self, errors):
        planes = self.answers['planes']
        fields = {vol.Required('kwp', default=0 if planes else 0): number(0, 1000, 0.1, 'kWp'),
                  vol.Required('direction', default='south'): choice(DIRECTIONS, 'direction'),
                  vol.Required('tilt', default=30): number(0, 90, 1, '°'),
                  vol.Required('more', default=False): selector.BooleanSelector()}
        if planes:
            fields[vol.Required('replace', default=False)] = selector.BooleanSelector()
        summary = ', '.join(f"{row['peakpower']:g} kWp {round(row['surface_azimuth'])}°" for row in planes) or '–'
        return self.async_show_form(step_id='pv', data_schema=vol.Schema(fields), errors=errors,
                                    description_placeholders={'planes': summary})

    async def async_step_tariff(self, user_input=None):
        tariff = self.answers['tariff']
        if user_input is not None:
            self.answers['feedin_ct'] = float(user_input.get('feedin_ct', self.answers['feedin_ct']))
            if user_input.get('kind') == 'dynamic':
                return await self.async_step_tariff_dynamic()
            return await self.async_step_tariff_fixed()
        return self.async_show_form(step_id='tariff', data_schema=vol.Schema({
            vol.Required('kind', default=tariff['kind']): choice(('fixed', 'dynamic'), 'tariff_kind'),
            vol.Required('feedin_ct', default=self.answers['feedin_ct']): number(0, 100, 0.01, 'ct/kWh')}))

    async def async_step_tariff_fixed(self, user_input=None):
        if user_input is not None:
            self.answers['tariff'] = {'kind': 'fixed', 'price_ct': float(user_input['price_ct'])}
            return await self.after_tariff()
        return self.async_show_form(step_id='tariff_fixed', data_schema=vol.Schema({
            vol.Required('price_ct', default=self.answers['tariff'].get('price_ct', 30.0)): number(0, 200, 0.01, 'ct/kWh')}))

    async def async_step_tariff_dynamic(self, user_input=None):
        tariff = self.answers['tariff']
        if user_input is not None:
            self.answers['tariff'] = {'kind': 'dynamic', 'bidding_zone': user_input['bidding_zone'],
                                      'fee_ct': float(user_input['fee_ct']), 'vat_percent': float(user_input['vat_percent'])}
            return await self.after_tariff()
        return self.async_show_form(step_id='tariff_dynamic', data_schema=vol.Schema({
            vol.Required('bidding_zone', default=tariff.get('bidding_zone', 'DE-LU')):
                selector.SelectSelector(selector.SelectSelectorConfig(options=list(guided.BIDDING_ZONES))),
            vol.Required('fee_ct', default=tariff.get('fee_ct', 15.0)): number(0, 200, 0.01, 'ct/kWh'),
            vol.Required('vat_percent', default=tariff.get('vat_percent', 19)): number(0, 30, 1, '%')}))

    async def after_tariff(self):
        return await self.async_step_summary()

    def summary_placeholders(self):
        tariff = self.answers['tariff']
        return {'location': f"{self.answers['latitude']:.3f}, {self.answers['longitude']:.3f}",
                'annual_kwh': str(self.answers['annual_kwh']),
                'pv': ', '.join(f"{row['peakpower']:g} kWp" for row in self.answers['planes']) or '–',
                'tariff': (f"{tariff['price_ct']:g} ct/kWh" if tariff['kind'] == 'fixed'
                           else f"{tariff['bidding_zone']} + {tariff['fee_ct']:g} ct/kWh, {tariff['vat_percent']:g} %"),
                'feedin': f"{self.answers['feedin_ct']:g} ct/kWh", 'devices': self.device_names() or '–'}

    def device_names(self):
        return ''

    async def async_step_summary(self, user_input=None):
        if user_input is not None:
            self.apply_task = None
            return await self.async_step_apply()
        return self.async_show_form(step_id='summary', data_schema=vol.Schema({}),
                                    description_placeholders=self.summary_placeholders())

    async def async_step_apply(self, user_input=None):
        if self.apply_task is None:
            self.apply_task = self.hass.async_create_task(self.setup_job(), 'eos_energiezentrale guided setup')
        if not self.apply_task.done():
            return self.async_show_progress(step_id='apply', progress_action='apply', progress_task=self.apply_task)
        try:
            self.outcome = self.apply_task.result()
        except (BackendError, OSError, ValueError, asyncio.CancelledError) as error:
            self.outcome = guided.failure(error)
        return self.async_show_progress_done(next_step_id='result')

    async def async_step_result(self, user_input=None):
        outcome = self.outcome or {'valid': False, 'reasons': ['setup_rejected'], 'missing': []}
        if outcome['valid']:
            if user_input is not None:
                return await self.finish()
            return self.async_show_form(step_id='result', data_schema=vol.Schema({}),
                                        description_placeholders={'devices': self.device_names() or '–'})
        text = await self.hass.async_add_executor_job(reason_text, flow_language(self), outcome)
        from .menus import show_menu
        return await show_menu(self, self.translation_section, 'result_failed', self.fix_steps(),
                               placeholders={'reasons': text})

    async def async_step_result_failed(self, user_input=None):
        return await self.async_step_result()

    def fix_steps(self):
        return ['site', 'pv', 'tariff', 'summary', 'finish']

    async def async_step_finish(self, user_input=None):
        return await self.finish()


def reason_text(language, outcome):
    """The reasons of a failed check as plain lines (file access: executor)."""
    english = _translations('en')['config']['error']
    texts = _translations(language).get('config', {}).get('error', {})
    lines = []
    for reason in dict.fromkeys(outcome.get('reasons') or ['setup_rejected']):
        key = 'reason_' + reason
        line = texts.get(key) or english.get(key) or reason
        if reason == 'devices_without_instructions':
            line = line.replace('{devices}', ', '.join(outcome.get('missing') or ()))
        lines.append('- ' + line)
    if outcome.get('detail'):
        lines.append('- EOS: ' + str(outcome['detail'])[:300])
    return '\n'.join(lines)


# Devices of the first setup ---------------------------------------------------------------------
class _Pending:
    """A device of the first setup; it becomes a subentry when the entry is created."""

    def __init__(self, index, subentry_type, title, data, unique_id):
        self.subentry_id, self.subentry_type, self.title, self.unique_id = f'pending{index}', subentry_type, title, unique_id
        self.data = MappingProxyType(data)


class _SetupEntry:
    """What the device forms read of their entry: global settings and the devices so far."""
    entry_id = 'setup'
    version = ENTRY_VERSION
    options = MappingProxyType({})

    def __init__(self, flow):
        self.flow = flow

    @property
    def data(self):
        return self.flow.global_values()

    @property
    def subentries(self):
        return self.flow.pending


class _Embedded:
    setup_entry = None

    def _get_entry(self):
        return self.setup_entry


class SetupStorage(_Embedded, StorageFlow):
    suggestions = None
    seeded = False

    async def async_step_device(self, user_input=None):
        if user_input is None and not self.seeded:
            # The battery of the energy dashboard, when it names one.
            self.seeded = True
            found = self.suggestions or {}
            if self.data.get('plugin') == 'generic' and found.get('battery_soc') and not self.data.get('parameters'):
                self.data['parameters'] = {'soc': found['battery_soc']}
            if self.kind == 'battery' and found.get('battery_capacity_kwh'):
                self.data['capacity_wh'] = round(found['battery_capacity_kwh'] * 1000)
        return await super().async_step_device(user_input)


class SetupVehicle(_Embedded, VehicleFlow):
    pass


class SetupAppliance(_Embedded, ApplianceFlow):
    """Checked here, stored by the running integration (``bridge/appliance_entries.py``)."""

    async def async_step_user(self, user_input=None):
        self.config = {'name': '', 'kind': 'dishwasher', 'entity': '', 'power_entity': '', 'energy_wh': 1000,
                       'duration_min': 120, 'window_start': '00:00', 'window_end': '00:00', 'repeat': 'request',
                       'auto': False}
        return await self.form('user', ('basics', 'measurements', 'control'), user_input)

    async def store(self, config):
        try:
            checked = validate_appliance(config)
        except BackendError as error:
            return {'base': error.reason if error.reason != 'invalid_type' else 'invalid_config'}
        taken = {subentry.data.get('pending', {}).get('entity') for subentry in self.setup_entry.subentries.values()
                 if subentry.subentry_type == APPLIANCE}
        if checked['entity'] and checked['entity'] in taken:
            return {'base': 'entity_in_use'}
        self.config = checked
        return {}

    def saved(self):
        return self.async_create_entry(title=self.config['name'], data={'pending': dict(self.config)})


EMBEDDED = {STORAGE: (SetupStorage, ('user', 'device')), VEHICLE: (SetupVehicle, ('user', 'measurements', 'control')),
            APPLIANCE: (SetupAppliance, ('user',))}


class FirstSetupDevicesMixin:
    """Devices of the first setup through the forms of the integration page."""

    pending = None
    inner = None
    suggestions = None

    def global_values(self):
        raise NotImplementedError

    def __getattr__(self, name):
        if name.startswith('async_step_'):
            step = name[len('async_step_'):]
            for kind, (_, steps) in EMBEDDED.items():
                prefix = kind + '_'
                if step.startswith(prefix) and step[len(prefix):] in steps:
                    return partial(self.embedded_step, kind, step[len(prefix):])
        raise AttributeError(name)

    def device_names(self):
        return ', '.join(subentry.title for subentry in (self.pending or {}).values())

    async def async_step_devices(self, user_input=None):
        from .menus import show_menu
        return await show_menu(self, 'config', 'devices', ['storage_user', 'vehicle_user', 'appliance_user', 'summary'],
                               placeholders={'devices': self.device_names() or '–'})

    async def embedded_step(self, kind, step, user_input=None):
        cls = EMBEDDED[kind][0]
        if step == 'user' and (user_input is None or not isinstance(self.inner, cls)):
            self.inner = cls()
            self.inner.hass, self.inner.flow_id = self.hass, self.flow_id
            self.inner.handler = ('setup', kind)
            self.inner.context = {'source': 'user', 'language': flow_language(self)}
            self.inner.setup_entry = _SetupEntry(self)
            if isinstance(self.inner, SetupStorage):
                self.inner.suggestions = self.suggestions
        result = await getattr(self.inner, f'async_step_{step}')(user_input)
        if result['type'] == 'create_entry':
            index = len(self.pending)
            self.pending[f'pending{index}'] = _Pending(index, kind, result['title'], dict(result['data']),
                                                       result.get('unique_id'))
            self.inner = None
            return await self.async_step_devices()
        if result['type'] == 'abort':
            self.inner = None
            return await self.async_step_devices()
        return self.async_show_form(step_id=f"{kind}_{result['step_id']}", data_schema=result.get('data_schema'),
                                    errors=result.get('errors'), description_placeholders=result.get('description_placeholders'))

    def subentries_data(self):
        return [{'subentry_type': subentry.subentry_type, 'title': subentry.title, 'unique_id': subentry.unique_id,
                 'data': dict(subentry.data)} for subentry in self.pending.values()]

    def site_options(self):
        """Options of the energy core with the devices of this setup."""
        return {**options_from(self.global_values(), self.pending), 'timezone': self.hass.config.time_zone}
