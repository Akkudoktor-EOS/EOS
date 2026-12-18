"""Steps of the guided setup shared by the first setup and "Einrichtung erneut ausführen".

The setup asks only what EOS needs for a plan, one topic per page: location and yearly
consumption, the solar system (empty: none), the price of electricity, and what is paid for
feeding in. What can be derived is not asked: bidding zone and VAT follow the country of Home
Assistant, the reduced grid fee (§14a) is asked only with a storage, a wallbox or a heat pump.
The setup then writes the EOS configuration (``energy/eos/guided.py``), lets EOS plan once and
says per device whether EOS planned it, or in plain words what is missing.

In the first setup the devices are added in the same flow: one list of what Home Assistant
knows (all kinds, to tick), then one page per ticked device (``async_step_quick`` of the forms
of the integration page, ``subentry_flows.py``). The devices become subentries when the entry
is created; until then they can be removed again.
"""
import asyncio
from functools import partial
import logging
import re
from types import MappingProxyType

import probatio as vol
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from ..bridge.configuration import APPLIANCE, ENTRY_VERSION, GUIDED_TARIFF, STORAGE, VEHICLE, options_from
from ..energy.control.appliances import validate as validate_appliance
from ..energy.eos import guided
from ..energy.sdk.failures import BackendError
from .plugin_forms import FoldedSchema, needed
from .subentry_flows import ApplianceFlow, StorageFlow, VehicleFlow, number, option_texts
from .translations import _translations, flow_language

_LOGGER = logging.getLogger(__name__)
DIRECTIONS = {'north': 0, 'north_east': 45, 'east': 90, 'south_east': 135, 'south': 180,
              'south_west': 225, 'west': 270, 'north_west': 315}
MAX_PLANES = 6
# No price is made up: the bill names it. The yearly consumption is the usual one of a household of four.
DEFAULT_ANSWERS = {'annual_kwh': 4000, 'planes': [], 'tariff': {'kind': 'fixed'},
                   'feedin': {'kind': 'fixed'}, 'grid_fee': {'module': 'none'}}
# Bidding zone and VAT on electricity by the country of Home Assistant; shown under "Erweitert".
COUNTRY_ZONES = {'DE': 'DE-LU', 'LU': 'DE-LU', 'AT': 'AT', 'CH': 'CH', 'FR': 'FR', 'NL': 'NL', 'BE': 'BE',
                 'DK': 'DK1', 'PL': 'PL', 'CZ': 'CZ'}
COUNTRY_VAT = {'DE': 19, 'LU': 8, 'AT': 20, 'CH': 8.1, 'FR': 20, 'NL': 21, 'BE': 6, 'DK': 25, 'PL': 23, 'CZ': 21}
DEFAULT_ZONE, DEFAULT_VAT = 'DE-LU', 19
ADVANCED = 'advanced'
MARKET = 'market'

TARIFF_KINDS = ('fixed', 'dynamic', 'tibber', 'timed')
FEEDIN_KINDS = ('fixed', 'market', 'none')
FEEDIN_SOURCES = ('energycharts', 'smard')
TIMED_CHOICES = ('custom', 'later')
EXAMPLE_KINDS = ('night', 'heat')
# Tariff answers kept in the entry (never the Tibber token), to show them again.
STORED_ANSWERS = ('tariff', 'feedin', 'grid_fee')
GRID_FEE_MODULES = ('none', 'modul1', 'modul2', 'modul3')
# EOS price provider of each kind of tariff; stored answers count while EOS still has that provider.
PROVIDER_KINDS = {'ElecPriceFixed': ('fixed', 'timed'), 'ElecPriceTibber': ('tibber',),
                  **{name: ('dynamic',) for name in guided.MARKET_PRICE_PROVIDERS}}
# EOS feed-in providers of the direct marketing page, and the source each one is shown as.
FEEDIN_MARKET = {'FeedInTariffEnergyCharts': 'energycharts', 'FeedInTariffSMARD': 'smard'}
TIBBER_TOKEN = re.compile(r'[A-Za-z0-9_.:+/=-]{8,512}\Z')
TIBBER_HOME = re.compile(r'[A-Za-z0-9-]{0,64}\Z')


def direction(azimuth):
    """The direction closest to an azimuth (clockwise from north)."""
    return min(DIRECTIONS, key=lambda name: min(abs(DIRECTIONS[name] - azimuth) % 360, 360 - abs(DIRECTIONS[name] - azimuth) % 360))


def choice(options, key):
    """A selection; up to five options as a list of radio buttons, more as a dropdown."""
    options = list(options)
    mode = selector.SelectSelectorMode.LIST if len(options) <= 5 else selector.SelectSelectorMode.DROPDOWN
    return selector.SelectSelector(selector.SelectSelectorConfig(options=options, translation_key=key, mode=mode))


def timed_from_zones(zones):
    """A time-variable tariff from daily price zones: the longest price is the default."""
    starts = [guided.minutes(zone['start']) for zone in zones]
    lengths = [((starts[(index + 1) % len(starts)] - start) % guided.DAY_MIN) or guided.DAY_MIN
               for index, start in enumerate(starts)]
    totals = {}
    for zone, length in zip(zones, lengths):
        totals[zone['price_ct']] = totals.get(zone['price_ct'], 0) + length
    default = max(totals, key=totals.get)
    windows = [{'start': zone['start'], 'end': zones[(index + 1) % len(zones)]['start'], 'price_ct': zone['price_ct']}
               for index, zone in enumerate(zones) if zone['price_ct'] != default]
    if len(windows) > guided.MAX_WINDOWS:
        return None
    return {'kind': 'timed', 'default_ct': default, 'windows': windows}


def stored_answers(value):
    """Tariff answers of the entry, as far as they are well formed."""
    value = value if isinstance(value, dict) else {}
    result = {}
    tariff, feedin = value.get('tariff'), value.get('feedin')
    if isinstance(tariff, dict) and tariff.get('kind') in TARIFF_KINDS:
        # Typed times may hold more windows than the former four pickers; EOS's zone limit checks them.
        if tariff['kind'] != 'timed' or isinstance(tariff.get('windows'), list):
            result['tariff'] = tariff
    if isinstance(feedin, dict) and feedin.get('kind') in FEEDIN_KINDS:
        result['feedin'] = feedin
    grid = value.get('grid_fee')
    if isinstance(grid, dict) and grid.get('module') in GRID_FEE_MODULES:
        result['grid_fee'] = grid
    return result


def answers_from(loaded, location, stored=None):
    """Answers prefilled from what EOS already has, else from Home Assistant.

    Stored answers of an earlier guided setup add what EOS cannot show (example values to adapt later)
    as long as they still describe the tariff EOS has.
    """
    loaded = loaded or {}
    draft = loaded.get('draft') or {}
    current = loaded.get('current_providers') or {}
    answers = {**DEFAULT_ANSWERS, 'latitude': location['latitude'], 'longitude': location['longitude']}
    if draft.get('latitude') is not None and draft.get('longitude') is not None:
        answers.update(latitude=draft['latitude'], longitude=draft['longitude'])
    answers['planes'] = [guided.plane(row.get('name') or f'PV {index}', row['peakpower'], row['surface_azimuth'], row['surface_tilt'])
                         for index, row in enumerate(draft.get('planes') or (), 1)
                         if all(isinstance(row.get(key), (int, float)) for key in ('peakpower', 'surface_azimuth', 'surface_tilt'))]
    # Without a price source in EOS the draft only holds what the setup of EOS would start with
    # (exchange price, 30 ct, 8.2 ct, 5000 kWh): nobody chose that, so it is not shown as an answer.
    price = (draft.get('price_provider') if draft.get('price_provider') != 'keep' else current.get('elecprice')
             ) if current.get('elecprice') else None
    if price in guided.MARKET_PRICE_PROVIDERS:
        answers['tariff'] = {'kind': 'dynamic', 'bidding_zone': draft.get('bidding_zone') or 'DE-LU',
                             'fee_ct': draft.get('fee_ct') or 0.0, 'vat_percent': draft.get('vat_percent', 19)}
    elif price == 'ElecPriceTibber':
        answers['tariff'] = {'kind': 'tibber', 'home_id': ''}
    elif price and price != 'ElecPriceFixed':
        # An import or a provider this setup does not know: shown as it is, and left alone unless another kind is picked.
        answers['tariff'] = {'kind': guided.CURRENT, 'provider': price}
    elif price and draft.get('price_zones'):
        zones = draft['price_zones']
        answers['tariff'] = (timed_from_zones(zones) if len(zones) > 1 else None) or {
            'kind': 'fixed', **({'price_ct': zones[0]['price_ct']} if isinstance(zones[0].get('price_ct'), (int, float)) else {})}
    feedin = current.get('feedintariff')
    if feedin in FEEDIN_MARKET:
        answers['feedin'] = {'kind': 'market', 'source': FEEDIN_MARKET[feedin],
                             'bidding_zone': draft.get('feedin_bidding_zone') or 'DE-LU',
                             'fee_ct': round(draft.get('feedin_fee_ct') or 0, 2)}
    elif feedin == 'FeedInTariffFixed' and isinstance(draft.get('feedin_ct'), (int, float)):
        answers['feedin'] = ({'kind': 'none'} if draft['feedin_ct'] == 0
                             else {'kind': 'fixed', 'price_ct': round(draft['feedin_ct'], 2)})
    elif feedin:
        # Direct marketing by another provider, an import: shown as it is and left alone unless another kind is picked.
        answers['feedin'] = {'kind': guided.CURRENT, 'provider': feedin}
    if current.get('load') and isinstance(draft.get('annual_kwh'), (int, float)) and draft['annual_kwh'] > 0:
        answers['annual_kwh'] = draft['annual_kwh']
    if isinstance(loaded.get('inverter_power_w'), (int, float)) and loaded['inverter_power_w'] > 0:
        answers['inverter_kw'] = round(loaded['inverter_power_w'] / 1000, 2)
    stored = stored_answers(stored)
    # A fixed price with the time-variable grid fee comes back from EOS as zones: the stored answers
    # hold the price without it, so it is not added twice.
    if 'tariff' in stored and stored['tariff']['kind'] in PROVIDER_KINDS.get(price, ()):
        answers['tariff'] = stored['tariff']
    if 'feedin' in stored and stored['feedin']['kind'] == answers['feedin']['kind']:
        answers['feedin'] = stored['feedin']
    if 'grid_fee' in stored:
        answers['grid_fee'] = stored['grid_fee']
    return answers


def tariff_text(language, answers, price_provider=None):
    """The tariff of the summary in plain words (file access: executor).

    ``price_provider`` is the provider EOS gets for an exchange price: the residual-load forecast is said."""
    texts = {**_translations('en')['selector']['summary_text']['options'],
             **_translations(language).get('selector', {}).get('summary_text', {}).get('options', {})}
    tariff, feedin = answers['tariff'], answers['feedin']
    if tariff['kind'] == 'timed':
        windows = ', '.join(texts['window'].format(start=row['start'][:5], end=row['end'][:5], price=f"{row['price_ct']:g}")
                            for row in tariff['windows'])
        price = texts['tariff_timed'].format(price=f"{tariff['default_ct']:g}", windows=windows)
        if tariff.get('example'):
            price = texts['example'].format(tariff=price)
    else:
        forecast = tariff['kind'] == 'dynamic' and price_provider == guided.RESIDUAL_LOAD
        price = texts['tariff_dynamic_forecast' if forecast else 'tariff_' + tariff['kind']].format(
            price=f"{tariff.get('price_ct') or 0:g}", zone=tariff.get('bidding_zone', ''),
            fee=f"{tariff.get('fee_ct', 0):g}", vat=f"{tariff.get('vat_percent', 0):g}", provider=tariff.get('provider', ''))
    if feedin['kind'] == 'market':
        sold = texts['feedin_market_' + feedin.get('source', 'energycharts')].format(zone=feedin.get('bidding_zone', ''))
        if feedin.get('fee_ct'):
            sold = texts['feedin_marketer_fee'].format(sold=sold, fee=f"{feedin['fee_ct']:g}")
    else:
        sold = texts['feedin_' + feedin['kind']].format(price=f"{feedin.get('price_ct') or 0:g}",
                                                        provider=feedin.get('provider', ''))
    grid = answers.get('grid_fee') or {'module': 'none'}
    if grid['module'] == 'modul3' and grid.get('later'):
        fee = texts['grid_fee_later']
    elif grid['module'] == 'modul3':
        fee = texts['grid_fee_modul3'].format(ht=f"{grid['ht_ct']:g}", st=f"{grid['st_ct']:g}", nt=f"{grid['nt_ct']:g}")
        if tariff['kind'] == 'tibber':
            fee = texts['grid_fee_tibber'].format(fee=fee)
    else:
        fee = texts['grid_fee_' + grid['module']]
    return {'tariff': decimal(language, price), 'feedin': decimal(language, sold), 'grid_fee': decimal(language, fee)}


def decimal(language, text):
    """Numbers of a text with the decimal comma where the language writes one ("7.86 ct" -> "7,86 ct")."""
    return re.sub(r'(?<=\d)\.(?=\d)', ',', text) if language[:2] in ('de', 'es') else text


def named(template, name, **values):
    """A summary line without its kind when the name already says it: 'E-Auto: 60 kWh', not 'E-Auto E-Auto: …'."""
    kind = template.partition('{name}')[0]
    line = template.format(name=name, **values)
    return line[len(kind):] if kind.strip() and kind.strip().casefold() in name.casefold() else line


def planes_text(language, planes):
    """The planes in plain words: '6 kWp nach Osten, 3,8 kWp nach Westen' (file access: executor)."""
    texts = option_texts(language, 'summary_text')
    directions = option_texts(language, 'direction')
    return decimal(language, ', '.join(texts['plane'].format(
        kwp=f"{round(row['peakpower'], 2):g}", direction=directions[direction(row['surface_azimuth'])]) for row in planes))


class GuidedSetupMixin:
    """Site, PV, tariff, summary, apply and result; subclasses provide ``setup_job`` and ``finish``."""

    answers = None
    apply_task = None
    outcome = None

    def location(self):
        return {'latitude': self.hass.config.latitude, 'longitude': self.hass.config.longitude,
                'timezone': self.hass.config.time_zone}

    # "Einrichtung erneut ausführen": what is set is shown ("Zurzeit: …"), planes can be replaced.
    rerun = False

    async def async_step_site(self, user_input=None):
        if user_input is not None:
            place = user_input.get('location') or {}
            self.answers.update(latitude=float(place.get('latitude', self.answers['latitude'])),
                                longitude=float(place.get('longitude', self.answers['longitude'])),
                                annual_kwh=round(float(user_input.get('annual_kwh', self.answers['annual_kwh']))))
            return await self.async_step_pv()
        return self.async_show_form(step_id='site', last_step=False, data_schema=FoldedSchema({
            vol.Required('location', default={'latitude': self.answers['latitude'], 'longitude': self.answers['longitude']}):
                selector.LocationSelector(selector.LocationSelectorConfig(radius=False)),
            vol.Required('annual_kwh', default=self.answers['annual_kwh']): number(500, 100000, 100, 'kWh')}))

    def has_pv(self):
        return bool(self.answers['planes'])

    async def after_pv(self):
        return await self.async_step_tariff()

    async def async_step_pv(self, user_input=None):
        """The solar system on one page: its size, empty without one; a further page per further roof."""
        planes = self.answers['planes']
        adding = bool(getattr(self, 'adding_plane', False))
        if user_input is not None:
            kwp = user_input.get('kwp')
            if not adding:
                self.answers['inverter_kw'] = float(user_input['inverter_kw']) if user_input.get('inverter_kw') else None
            if user_input.get('replace'):
                planes.clear()
            if kwp in (None, ''):
                if adding or user_input.get('more'):
                    # A further roof was announced: without its size it cannot be planned.
                    return await self.pv_form({'kwp': 'kwp_missing'}, user_input)
            elif not float(kwp) > 0:
                return await self.pv_form({'kwp': 'kwp_missing'}, user_input)
            else:
                planes.append(guided.plane(f'PV {len(planes) + 1}', float(kwp), DIRECTIONS.get(user_input.get('direction'), 180),
                                           user_input.get('tilt', 30)))
            self.adding_plane = bool(user_input.get('more')) and len(planes) < MAX_PLANES
            if self.adding_plane:
                return await self.pv_form({})
            if not planes:
                # No solar system: no PV forecast and nothing to feed in.
                self.answers['feedin'] = {'kind': 'none'}
            return await self.after_pv()
        self.adding_plane = False
        return await self.pv_form({})

    async def pv_form(self, errors, given=None):
        planes = self.answers['planes']
        given = given or {}
        fields = {vol.Optional('kwp', description={'suggested_value': given['kwp']} if given.get('kwp') else {}):
                  number(0, 1000, 0.1, 'kWp'),
                  vol.Required('direction', default=given.get('direction', 'south')): choice(DIRECTIONS, 'direction'),
                  vol.Required('tilt', default=given.get('tilt', 30)): number(0, 90, 1, '°')}
        if not getattr(self, 'adding_plane', False):
            # The rated power is a fixed number of the type plate, not a reading: asked here, never as an entity.
            fields[vol.Optional('inverter_kw', **suggest(given.get('inverter_kw') or self.answers.get('inverter_kw')))] = (
                number(0.1, 1000, 0.1, 'kW'))
        fields[vol.Required('more', default=False)] = selector.BooleanSelector()
        if planes and self.rerun and not getattr(self, 'adding_plane', False):
            fields[vol.Required('replace', default=False)] = selector.BooleanSelector()
        language = flow_language(self)
        so_far = await self.hass.async_add_executor_job(planes_text, language, planes) if planes else ''
        note = await self.hass.async_add_executor_job(
            selector_label, language, 'summary_text', 'planes_so_far' if planes else 'planes_none')
        return self.async_show_form(step_id='pv', last_step=False, data_schema=FoldedSchema(fields), errors=errors,
                                    description_placeholders={'planes': note.format(planes=so_far)})

    tibber_token = ''
    token_stored = False
    # The price providers EOS lists and has now: what an exchange price is written with (``guided.market_provider``).
    price_sources = {}

    def start_answers(self, loaded, stored=None):
        """Answers for a new run of the setup; the Tibber token is never kept."""
        self.answers = answers_from(loaded, self.location(), stored)
        self.price_sources = {key: (loaded or {}).get(key) for key in ('providers', 'current_providers')}
        self.token_stored = bool((loaded or {}).get('tibber_token_stored'))
        self.tibber_token = ''

    def exchange_provider(self):
        """The price provider an exchange tariff is written with, else None."""
        tariff = self.answers['tariff']
        return guided.market_provider(self.price_sources, tariff.get('bidding_zone')) if tariff['kind'] == 'dynamic' else None

    def run_answers(self):
        """The answers for EOS, with a newly entered Tibber token."""
        return {**self.answers, 'tibber_token': self.tibber_token}

    def stored_tariff(self):
        """Tariff answers to keep in the entry; no token."""
        return {key: self.answers[key] for key in STORED_ANSWERS if key in self.answers}

    def country(self):
        return str(getattr(self.hass.config, 'country', None) or '').upper()

    async def current_note(self, labels, current):
        """'Zurzeit: …' of a page, only when the setup runs again: in the first setup nothing was chosen yet."""
        if not self.rerun:
            return ''
        language = flow_language(self)
        label = await self.hass.async_add_executor_job(selector_label, language, labels, current)
        note = await self.hass.async_add_executor_job(selector_label, language, 'summary_text', 'current')
        return note.format(current=label)

    async def async_step_tariff(self, user_input=None):
        """How electricity is paid for: the kind of tariff and, for a fixed price, the price on one page."""
        tariff = self.answers['tariff']
        errors = {}
        if user_input is not None:
            kind = user_input.get('kind')
            price = user_input.get('price_ct')
            if kind == 'fixed' and price in (None, ''):
                errors['price_ct'] = 'price_needed'
            elif kind == 'fixed':
                self.answers['tariff'] = {'kind': 'fixed', 'price_ct': float(price)}
                return await self.after_price()
            elif kind == guided.CURRENT and tariff['kind'] == guided.CURRENT:
                return await self.after_price()
            elif kind in TARIFF_KINDS:
                return await getattr(self, f'async_step_tariff_{kind}')()
            else:
                errors['kind'] = 'pick_choice'
        given = user_input or {}
        price = given.get('price_ct', tariff.get('price_ct') if tariff['kind'] == 'fixed' else None)
        # "As set in EOS" is offered only while EOS has a price the setup cannot ask for.
        kinds = (*TARIFF_KINDS, guided.CURRENT) if tariff['kind'] == guided.CURRENT else TARIFF_KINDS
        return self.async_show_form(step_id='tariff', last_step=False, errors=errors, data_schema=FoldedSchema({
            vol.Required('kind', default=given.get('kind') or tariff['kind']): choice(kinds, 'tariff_kind'),
            vol.Optional('price_ct', **suggest(price)): number(0, 200, 0.01, 'ct/kWh')}),
            description_placeholders={'current': await self.current_note('tariff_kind', tariff['kind'])})

    async def tariff_menu(self, step, options, labels, current):
        from .menus import show_menu
        return await show_menu(self, self.translation_section, step, options,
                               placeholders={'current': await self.current_note(labels, current)})

    async def async_step_tariff_fixed(self, user_input=None):
        """Kept for flows opened before an update: the price is asked on the tariff page."""
        return await self.async_step_tariff()

    async def async_step_tariff_dynamic(self, user_input=None):
        """The exchange price EOS fetches itself; asked is only what the supplier adds per kWh."""
        tariff = self.answers['tariff'] if self.answers['tariff']['kind'] == 'dynamic' else {}
        country = self.country()
        errors = {}
        if user_input is not None:
            more = user_input.get(ADVANCED) if isinstance(user_input.get(ADVANCED), dict) else {}
            if user_input.get('fee_ct') in (None, ''):
                errors['fee_ct'] = 'fee_needed'
            else:
                self.answers['tariff'] = {
                    'kind': 'dynamic', 'fee_ct': float(user_input['fee_ct']),
                    'bidding_zone': more.get('bidding_zone') or tariff.get('bidding_zone') or COUNTRY_ZONES.get(country, DEFAULT_ZONE),
                    'vat_percent': float(more.get('vat_percent', tariff.get('vat_percent', COUNTRY_VAT.get(country, DEFAULT_VAT))))}
                return await self.after_price()
        fee = (user_input or {}).get('fee_ct', tariff.get('fee_ct'))
        return self.async_show_form(step_id='tariff_dynamic', last_step=False, errors=errors, data_schema=FoldedSchema({
            needed('fee_ct', fee or None): number(0, 200, 0.01, 'ct/kWh'),
            vol.Optional(ADVANCED): section(vol.Schema({
                vol.Required('bidding_zone', default=tariff.get('bidding_zone') or COUNTRY_ZONES.get(country, DEFAULT_ZONE)):
                    selector.SelectSelector(selector.SelectSelectorConfig(options=list(guided.BIDDING_ZONES))),
                vol.Required('vat_percent', default=tariff.get('vat_percent', COUNTRY_VAT.get(country, DEFAULT_VAT))):
                    number(0, 30, 0.1, '%')}), {'collapsed': True})}))

    async def async_step_tariff_tibber(self, user_input=None):
        """Tibber: EOS reads the prices with the token; it goes to EOS only, never into Home Assistant."""
        tariff = self.answers['tariff']
        errors = {}
        if user_input is not None:
            token = str(user_input.get('tibber_token') or '').strip()
            home = str(user_input.get('home_id') or '').strip()
            if token and not TIBBER_TOKEN.fullmatch(token):
                errors['tibber_token'] = 'tibber_token_invalid'
            elif not token and not self.token_stored and not self.tibber_token:
                errors['tibber_token'] = 'tibber_token_missing'
            if not TIBBER_HOME.fullmatch(home):
                errors['home_id'] = 'tibber_home_invalid'
            if not errors:
                self.tibber_token = token or self.tibber_token
                self.answers['tariff'] = {'kind': 'tibber', 'home_id': home}
                return await self.after_price()
        known = self.token_stored or bool(self.tibber_token)
        note = await self.hass.async_add_executor_job(selector_label, flow_language(self), 'summary_text',
                                                      'token_stored' if known else 'token_missing')
        home = tariff.get('home_id') if tariff.get('kind') == 'tibber' else ''
        return self.async_show_form(step_id='tariff_tibber', last_step=False, errors=errors, description_placeholders={'token': note},
                                    data_schema=FoldedSchema({
            # Never prefilled: the token is not read back from EOS.
            vol.Optional('tibber_token'): selector.TextSelector(selector.TextSelectorConfig(
                type=selector.TextSelectorType.PASSWORD)),
            vol.Optional('home_id', description={'suggested_value': home} if home else {}): selector.TextSelector()}))

    async def async_step_tariff_timed(self, user_input=None):
        """Time-variable tariff: own windows now, or example values to adapt later."""
        return await self.tariff_menu('tariff_timed', [f'tariff_timed_{choice}' for choice in TIMED_CHOICES],
                                      'tariff_kind', 'timed')

    async def async_step_tariff_timed_custom(self, user_input=None):
        tariff = self.answers['tariff']
        self.timed = (tariff if tariff.get('kind') == 'timed' and not tariff.get('example')
                      else {'kind': 'timed', 'default_ct': None, 'windows': []})
        return await self.async_step_tariff_windows()

    async def async_step_tariff_timed_later(self, user_input=None):
        """Example windows around the normal price, marked as examples until the user adapts them."""
        tariff = self.answers['tariff']
        if user_input is not None:
            example, normal = user_input['example'], float(user_input['normal_ct'])
            cheap, expensive = user_input.get('cheap_ct'), user_input.get('expensive_ct')
            prices = {-10: max(0.0, normal - 10) if cheap in (None, '') else float(cheap),
                      10: normal + 10 if expensive in (None, '') else float(expensive)}
            self.answers['tariff'] = {'kind': 'timed', 'example': example, 'default_ct': normal, 'windows': [
                {'start': start, 'end': end, 'price_ct': prices[offset]} for start, end, offset in guided.EXAMPLES[example]]}
            return await self.after_price()
        return self.async_show_form(step_id='tariff_timed_later', last_step=False, data_schema=FoldedSchema({
            vol.Required('example', default=tariff.get('example') or 'night'): choice(EXAMPLE_KINDS, 'timed_example'),
            vol.Required('normal_ct', **suggest(tariff.get('default_ct') or tariff.get('price_ct'))):
                number(0, 200, 0.01, 'ct/kWh'),
            vol.Optional('cheap_ct'): number(0, 200, 0.01, 'ct/kWh'),
            vol.Optional('expensive_ct'): number(0, 200, 0.01, 'ct/kWh')}))

    async def async_step_tariff_windows(self, user_input=None):
        """Normal price, and the cheap and expensive times of a time-variable tariff, each in its section."""
        timed = getattr(self, 'timed', None) or {'kind': 'timed', 'default_ct': None, 'windows': []}
        errors = {}
        if user_input is not None:
            default = (user_input.get('normal') or {}).get('default_ct')
            bands, errors = read_bands(user_input, TARIFF_BANDS)
            if not errors and not bands:
                errors['base'] = 'no_windows'
            if not errors:
                windows = [{**row, 'price_ct': price} for band in TARIFF_BANDS for price, rows in bands.get(band, ())
                           for row in rows]
                tariff = {'kind': 'timed', 'default_ct': float(default), 'windows': windows}
                try:
                    guided.timed_zones(tariff)
                except ValueError as error:
                    errors['base'] = str(error)
                else:
                    self.answers['tariff'] = tariff
                    return await self.after_price()
        default = timed.get('default_ct')
        shown = tariff_bands(timed.get('windows') or [], default)
        schema = {vol.Required('normal'): section(vol.Schema({
            vol.Required('default_ct', **suggest(default)): number(0, 200, 0.01, 'ct/kWh')}))}
        schema.update(band_sections(TARIFF_BANDS, shown, 200))
        return self.async_show_form(step_id='tariff_windows', last_step=False, data_schema=FoldedSchema(schema),
                                    errors=errors)

    async def after_price(self):
        return await self.async_step_grid_fee()

    def asks_grid_fee(self):
        """§14a is about a controllable storage, wallbox or heat pump; without one there is nothing to ask."""
        return self.answers['tariff']['kind'] != guided.CURRENT

    async def async_step_grid_fee(self, user_input=None):
        """§14a EnWG: a controllable heat pump, wallbox or storage with a reduced grid fee."""
        if not self.asks_grid_fee():
            self.answers['grid_fee'] = {'module': 'none'}
            return await self.async_step_feedin()
        return await self.tariff_menu('grid_fee', [f'grid_fee_{module}' for module in GRID_FEE_MODULES],
                                      'grid_fee_module', self.answers.get('grid_fee', {}).get('module', 'none'))

    async def async_step_grid_fee_none(self, user_input=None):
        self.answers['grid_fee'] = {'module': 'none'}
        return await self.async_step_feedin()

    async def async_step_grid_fee_modul1(self, user_input=None):
        """Module 1: a yearly credit of the grid operator; the price per kWh stays."""
        self.answers['grid_fee'] = {'module': 'modul1'}
        return await self.async_step_feedin()

    async def async_step_grid_fee_modul2(self, user_input=None):
        """Module 2: the device has its own meter; EOS knows one price for the house."""
        self.answers['grid_fee'] = {'module': 'modul2'}
        return await self.async_step_feedin()

    async def async_step_grid_fee_modul3(self, user_input=None):
        """Module 3: the grid fee by time of day; entered now or later."""
        from .menus import show_menu
        note = ''
        if self.answers['tariff']['kind'] == 'tibber':
            note = await self.hass.async_add_executor_job(selector_label, flow_language(self), 'summary_text', 'grid_fee_tibber_note')
        return await show_menu(self, self.translation_section, 'grid_fee_modul3',
                               ['grid_fee_modul3_windows', 'grid_fee_modul3_later'], placeholders={'note': note})

    async def async_step_grid_fee_modul3_later(self, user_input=None):
        self.answers['grid_fee'] = {'module': 'modul3', 'later': True}
        return await self.async_step_feedin()

    async def async_step_grid_fee_modul3_windows(self, user_input=None):
        return await self.async_step_grid_fee_windows()

    async def async_step_grid_fee_windows(self, user_input=None):
        """The grid fees of module 3 from the price sheet of the grid operator: ST, and NT and HT with their times."""
        grid = self.answers.get('grid_fee') or {}
        grid = grid if grid.get('module') == 'modul3' and not grid.get('later') else {}
        errors = {}
        if user_input is not None:
            bands, errors = read_bands(user_input, FEE_BANDS)
            if not errors and not bands:
                errors['base'] = 'no_windows'
            if not errors and (user_input.get('st') or {}).get('st_ct') in (None, ''):
                errors['base'] = 'st_needed'
            if not errors:
                st = float((user_input.get('st') or {}).get('st_ct'))
                # A band that is not used keeps the standard fee: it adds nothing.
                candidate = {'module': 'modul3', 'st_ct': st}
                for band in FEE_BANDS:
                    price, rows = (bands.get(band) or [(st, [])])[0]
                    candidate.update({f'{band}_ct': price, f'{band}_windows': rows})
                try:
                    guided.grid_fee_patch({**self.answers, 'grid_fee': candidate})
                except ValueError as error:
                    errors['base'] = str(error)
                else:
                    self.answers['grid_fee'] = candidate
                    return await self.async_step_feedin()
        shown = {band: (grid.get(f'{band}_ct'), grid.get(f'{band}_windows') or []) for band in FEE_BANDS}
        schema = {vol.Required('st'): section(vol.Schema({
            needed('st_ct', grid.get('st_ct') or None): number(0, 100, 0.01, 'ct/kWh')}))}
        schema.update(band_sections(FEE_BANDS, shown, 100))
        return self.async_show_form(step_id='grid_fee_windows', last_step=False, data_schema=FoldedSchema(schema),
                                    errors=errors)

    async def async_step_feedin(self, user_input=None):
        """What a kWh fed into the grid earns, on one page; without a solar system nothing is fed in."""
        if not self.has_pv():
            # Without a solar system nothing is fed in; a feed-in provider the setup cannot ask for stays as it is.
            if self.answers['feedin']['kind'] != guided.CURRENT:
                self.answers['feedin'] = {'kind': 'none'}
            return await self.after_tariff()
        feedin = self.answers['feedin']
        country = self.country()
        errors = {}
        if user_input is not None:
            kind = user_input.get('kind')
            more = user_input.get(MARKET) if isinstance(user_input.get(MARKET), dict) else {}
            if kind == 'fixed' and user_input.get('price_ct') in (None, ''):
                errors['price_ct'] = 'feedin_price_needed'
            elif kind == 'fixed':
                self.answers['feedin'] = {'kind': 'fixed', 'price_ct': float(user_input['price_ct'])}
            elif kind == 'market':
                self.answers['feedin'] = {
                    'kind': 'market', 'source': more.get('source') or feedin.get('source') or 'energycharts',
                    'bidding_zone': more.get('bidding_zone') or feedin.get('bidding_zone') or COUNTRY_ZONES.get(country, DEFAULT_ZONE),
                    'fee_ct': float(more.get('fee_ct') or 0)}
            elif kind == 'none':
                self.answers['feedin'] = {'kind': 'none'}
            elif kind == guided.CURRENT and feedin['kind'] == guided.CURRENT:
                pass
            else:
                errors['kind'] = 'pick_choice'
            if not errors:
                return await self.after_tariff()
        given = user_input or {}
        price = given.get('price_ct', feedin.get('price_ct') if feedin['kind'] == 'fixed' else None)
        kinds = (*FEEDIN_KINDS, guided.CURRENT) if feedin['kind'] == guided.CURRENT else FEEDIN_KINDS
        return self.async_show_form(step_id='feedin', last_step=False, errors=errors, data_schema=FoldedSchema({
            vol.Required('kind', default=given.get('kind') or feedin['kind']): choice(kinds, 'feedin_kind'),
            vol.Optional('price_ct', **suggest(price)): number(0, 100, 0.01, 'ct/kWh'),
            vol.Optional(MARKET): section(vol.Schema({
                vol.Required('source', default=feedin.get('source', 'energycharts')): choice(FEEDIN_SOURCES, 'feedin_source'),
                vol.Required('bidding_zone', default=feedin.get('bidding_zone') or COUNTRY_ZONES.get(country, DEFAULT_ZONE)):
                    selector.SelectSelector(selector.SelectSelectorConfig(options=list(guided.BIDDING_ZONES))),
                vol.Required('fee_ct', default=feedin.get('fee_ct', 0.0)): number(0, 20, 0.01, 'ct/kWh')}),
                {'collapsed': True})}),
            description_placeholders={'current': await self.current_note('feedin_kind', feedin['kind'])})

    async def after_tariff(self):
        return await self.async_step_summary()

    async def summary_placeholders(self):
        language = flow_language(self)
        words = await self.hass.async_add_executor_job(tariff_text, language, self.answers, self.exchange_provider())
        texts = await self.hass.async_add_executor_job(option_texts, language, 'summary_text')
        planes = self.answers['planes']
        pv = await self.hass.async_add_executor_job(planes_text, language, planes) if planes else ''
        here = (round(self.answers['latitude'], 4), round(self.answers['longitude'], 4)) == (
            round(self.hass.config.latitude, 4), round(self.hass.config.longitude, 4))
        lines = [texts['line_site'].format(
                     location=texts['location_ha'] if here
                     else f"{self.answers['latitude']:.2f}° / {self.answers['longitude']:.2f}°",
                     annual_kwh=self.answers['annual_kwh']),
                 texts['line_pv'].format(pv=texts['pv_inverter'].format(pv=pv, kw=f"{self.answers['inverter_kw']:g}")
                                         if self.answers.get('inverter_kw') else pv)
                 if planes else texts['line_no_pv'],
                 *self.device_lines(texts),
                 texts['line_tariff'].format(tariff=words['tariff'])]
        if self.asks_grid_fee():
            lines.append(texts['line_grid_fee'].format(grid_fee=words['grid_fee']))
        if planes:
            lines.append(texts['line_feedin'].format(feedin=words['feedin']))
        lines += self.house_lines(texts)
        return {'summary': decimal(language, '\n'.join('- ' + line for line in lines))}

    def device_lines(self, texts):
        """A line per device of this setup: 'Hausspeicher, 10 kWh, nur anzeigen'."""
        return []

    def house_lines(self, texts):
        """What the setup took over without asking (measurements of the house)."""
        return []

    async def async_step_summary(self, user_input=None):
        if user_input is not None:
            self.apply_task = None
            return await self.async_step_apply()
        return self.async_show_form(step_id='summary', last_step=True, data_schema=FoldedSchema({}),
                                    description_placeholders=await self.summary_placeholders())

    async def async_step_apply(self, user_input=None):
        if self.apply_task is None:
            # Not started eagerly: a job that is done at once would skip the progress, and Home Assistant would
            # hand the answer of the summary on to the result page, which then finishes unseen.
            self.apply_task = self.hass.async_create_task(self.setup_job(), 'eos_energiezentrale guided setup',
                                                          eager_start=False)
        if not self.apply_task.done():
            return self.async_show_progress(step_id='apply', progress_action='apply', progress_task=self.apply_task)
        try:
            self.outcome = self.apply_task.result()
        except (BackendError, OSError, ValueError, asyncio.CancelledError) as error:
            self.outcome = guided.failure(error)
        return self.async_show_progress_done(next_step_id='result')

    def planned_devices(self, outcome):
        """([(name, planned)], [(name, reason)]) of the devices: those EOS plans, and those it does not with the
        reason code ('no_wallbox', 'on_request'). Default: the devices EOS was given, by their resource."""
        planned = set(outcome.get('planned') or ())
        return [(', '.join(self.resource_names(resource)), resource in planned)
                for resource in outcome.get('resources') or ()], []

    def resource_names(self, resource):
        """The names the user gave the devices of an EOS resource."""
        return [resource]

    async def async_step_result(self, user_input=None):
        outcome = self.outcome or {'valid': False, 'reasons': ['setup_rejected'], 'missing': []}
        language = flow_language(self)
        if outcome['valid']:
            if user_input is not None:
                return await self.finish()
            texts = await self.hass.async_add_executor_job(option_texts, language, 'result_text')
            checked, others = self.planned_devices(outcome)
            lines = [texts['planned' if planned else 'unplanned'].format(name=name) for name, planned in checked]
            lines += [texts[reason].format(name=name) for name, reason in others]
            # The forecast of the residual-load price learns first on a fresh EOS: said, so nobody waits for it.
            note = '\n\n' + texts['price_forecast'] if self.exchange_provider() == guided.RESIDUAL_LOAD else ''
            return self.async_show_form(step_id='result', last_step=True, data_schema=FoldedSchema({}),
                                        description_placeholders={'devices': '\n'.join('- ' + line for line in lines)
                                                                  or '- ' + texts['no_devices'], 'price_note': note})
        names = {name: ', '.join(self.resource_names(resource))
                 for name, resource in zip(outcome.get('missing') or (), outcome.get('missing_resources') or ())}
        text = await self.hass.async_add_executor_job(reason_text, language, outcome, names)
        from .menus import show_menu
        return await show_menu(self, self.translation_section, 'result_failed', self.fix_steps(),
                               placeholders={'reasons': text})

    async def async_step_result_failed(self, user_input=None):
        return await self.async_step_result()

    async def async_step_retry(self, user_input=None):
        """"Noch einmal versuchen": write and plan again with the same answers."""
        self.apply_task = None
        return await self.async_step_apply()

    async def async_step_change(self, user_input=None):
        """"Angaben ändern": the topics of the setup."""
        from .menus import show_menu
        return await show_menu(self, self.translation_section, 'change', self.change_steps())

    def change_steps(self):
        return ['site', 'pv', 'tariff', 'result_failed']

    def fix_steps(self):
        return ['retry', 'change', 'finish']

    async def async_step_finish(self, user_input=None):
        return await self.finish()


# Sections of the price pages with a price and its times: (section, price field, times field).
TARIFF_BANDS = ('cheap', 'expensive')
FEE_BANDS = ('nt', 'ht')


def band_sections(bands, shown, highest):
    """An expanded section per band with its price and its times as text ('10-14, 22-24')."""
    result = {}
    for band in bands:
        price, rows = shown.get(band) or (None, [])
        result[vol.Optional(band)] = section(vol.Schema({
            vol.Optional(f'{band}_ct', **suggest(price if rows else None)): number(0, highest, 0.01, 'ct/kWh'),
            vol.Optional(f'{band}_times', **suggest(guided.times_text(rows) if rows else None)): selector.TextSelector(),
        }))
    return result


def read_bands(user_input, bands):
    """({band: [(price, rows)]}, errors) of the band sections; an empty section is not used.

    Errors name the section: a price without times or times without a price, a wrong time format and
    windows overlapping within a band or with another band."""
    found, errors, taken = {}, {}, set()
    for band in bands:
        values = user_input.get(band) or {}
        price, text = values.get(f'{band}_ct'), str(values.get(f'{band}_times') or '').strip()
        if price in (None, '') and not text:
            continue
        if not text:
            errors[band] = 'times_missing'
            continue
        if price in (None, ''):
            errors[band] = 'price_missing'
            continue
        try:
            rows = guided.parse_times(text)
            minutes = guided.covered(rows)
        except ValueError as error:
            errors[band] = str(error)
            continue
        if taken & minutes:
            errors[band] = 'band_overlap'
            continue
        taken |= minutes
        found[band] = [(float(price), rows)]
    return found, errors


def tariff_bands(windows, default):
    """Stored windows of a time-variable tariff as the cheap and expensive band of the page.

    Older answers may hold windows with several prices; each band shows its windows with the price
    of its first window."""
    bands = {}
    for row in windows:
        band = 'cheap' if default is None or row['price_ct'] <= default else 'expensive'
        price, rows = bands.get(band, (row['price_ct'], []))
        bands[band] = (price, [*rows, {'start': row['start'], 'end': row['end']}])
    return bands


def topology_text(language, answers):
    """'ein Gerät (Hybrid)' or 'getrennt' for the storages of the setup, '–' without one (file access: executor)."""
    texts = {**_translations('en')['selector']['summary_text']['options'],
             **_translations(language).get('selector', {}).get('summary_text', {}).get('options', {})}
    return ', '.join(dict.fromkeys(texts[f'topology_{answer}'] for answer in answers)) or '–'


def suggest(value):
    """Marker arguments that offer a value without forcing it."""
    return {'description': {'suggested_value': value}} if value not in (None, '') else {}


def selector_label(language, key, option):
    """The translated label of a selector option (file access: executor)."""
    english = _translations('en').get('selector', {}).get(key, {}).get('options', {})
    texts = _translations(language).get('selector', {}).get(key, {}).get('options', {})
    return texts.get(option) or english.get(option) or option


def reason_text(language, outcome, names=None):
    """The reasons of a failed check as plain lines (file access: executor).

    ``names`` gives the devices without instructions the names the user knows them by."""
    english = _translations('en')['config']['error']
    texts = _translations(language).get('config', {}).get('error', {})
    lines = []
    for reason in dict.fromkeys(outcome.get('reasons') or ['setup_rejected']):
        key = 'reason_' + reason
        line = texts.get(key) or english.get(key) or reason
        if reason == 'devices_without_instructions':
            line = line.replace('{devices}', ', '.join(dict.fromkeys(
                (names or {}).get(name) or name for name in outcome.get('missing') or ())))
        lines.append('- ' + line)
    if outcome.get('detail'):
        lines.append('- EOS: ' + str(outcome['detail'])[:300])
    return '\n'.join(lines)


# Devices of the first setup ---------------------------------------------------------------------
class _Pending:
    """A device of the first setup; it becomes a subentry when the entry is created."""

    def __init__(self, index, subentry_type, title, data, unique_id, device_id=None):
        self.subentry_id, self.subentry_type, self.title, self.unique_id = f'pending{index}', subentry_type, title, unique_id
        self.data = MappingProxyType(data)
        # The HA device it was found as; offered again once the device is removed from the setup.
        self.device_id = device_id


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
    # One page per device (``async_step_quick``).
    quick = True

    def _get_entry(self):
        return self.setup_entry


class SetupStorage(_Embedded, StorageFlow):
    """A storage of the first setup; suggestions come from the dashboard the setup read."""


class SetupVehicle(_Embedded, VehicleFlow):
    pass


class SetupAppliance(_Embedded, ApplianceFlow):
    """Checked here, stored by the running integration (``bridge/appliance_entries.py``)."""

    def available(self):
        return True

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


EMBEDDED = {STORAGE: SetupStorage, VEHICLE: SetupVehicle, APPLIANCE: SetupAppliance}
# Kinds of devices on the list of the first setup, in this order.
DEVICE_KINDS = (STORAGE, VEHICLE, APPLIANCE)
MANUAL_PREFIX = 'manual_'


class FirstSetupDevicesMixin:
    """Devices of the first setup: one list for all kinds, then one page per ticked device."""

    pending = None
    inner = None
    suggestions = None
    # Found devices by their key (``flow/detect.py``) while the list is shown, and those still to add.
    found = None
    found_texts = None
    queue = None
    counter = 0
    # Found devices the list has shown: preselected only the first time, never again after a change.
    offered = frozenset()

    def global_values(self):
        raise NotImplementedError

    def __getattr__(self, name):
        if name.startswith('async_step_'):
            step = name[len('async_step_'):]
            for kind, cls in EMBEDDED.items():
                prefix = kind + '_'
                if step.startswith(prefix) and step[len(prefix):] in cls.STEPS:
                    return partial(self.embedded_step, kind, step[len(prefix):])
        raise AttributeError(name)

    def of_kind(self, *kinds):
        return [subentry for subentry in (self.pending or {}).values() if subentry.subentry_type in kinds]

    def asks_grid_fee(self):
        return self.answers['tariff']['kind'] != guided.CURRENT and bool(self.of_kind(STORAGE, VEHICLE))

    async def after_pv(self):
        return await self.async_step_devices()

    async def async_step_devices(self, user_input=None):
        """What Home Assistant knows, of every kind, to tick; and one entry per kind to add a device by hand."""
        if user_input is not None and self.found is not None:
            chosen = [value for value in user_input.get('devices') or () if isinstance(value, str)]
            self.queue = [(row.kind, row) for key, row in self.found.items() if key in chosen]
            self.queue += [(kind, False) for kind in DEVICE_KINDS if MANUAL_PREFIX + kind in chosen]
            self.found = None
            return await self.go_on()
        found = await self.new_inner(STORAGE).detected()
        rows = [row for kind in DEVICE_KINDS for row in found.get(kind, ())]
        self.found = {row.key: row for row in rows}
        texts = self.found_texts = await self.hass.async_add_executor_job(option_texts, flow_language(self), 'detected')
        from .subentry_flows import found_label
        options = [selector.SelectOptionDict(value=row.key, label=found_label(self.hass, row, texts, True)) for row in rows]
        options += [selector.SelectOptionDict(value=MANUAL_PREFIX + kind, label=texts[MANUAL_PREFIX + kind])
                    for kind in DEVICE_KINDS]
        preselected = [row.key for row in rows if row.confidence == 'high' and row.key not in self.offered]
        self.offered = self.offered | set(self.found)
        names = ', '.join(subentry.title for subentry in (self.pending or {}).values())
        note = texts['added'].format(devices=names) if names else texts['found' if rows else 'nothing_found']
        return self.async_show_form(step_id='devices', last_step=False, description_placeholders={'found': note},
                                    data_schema=FoldedSchema({
            vol.Optional('devices', default=preselected):
                selector.SelectSelector(selector.SelectSelectorConfig(
                    options=options, multiple=True, mode=selector.SelectSelectorMode.LIST))}))

    async def go_on(self):
        """The page of the next ticked device, else on to the price of electricity."""
        if self.queue:
            kind, seed = self.queue.pop(0)
            return await self.embedded_step(kind, 'user', seed=seed)
        return await self.async_step_tariff()

    def new_inner(self, kind):
        """The device flow of the integration page for one device of this setup."""
        inner = EMBEDDED[kind]()
        inner.hass, inner.flow_id = self.hass, self.flow_id
        inner.handler = ('setup', kind)
        inner.context = {'source': 'user', 'language': flow_language(self)}
        inner.setup_entry = _SetupEntry(self)
        inner.suggestions = self.suggestions
        inner.found_texts = self.found_texts
        # A device with a plugin that talks to it directly keeps no entity in the setup: it is left out by its id.
        inner.added_devices = frozenset(subentry.device_id for subentry in (self.pending or {}).values()
                                        if subentry.device_id)
        if kind == STORAGE and not self.has_pv():
            # Without PV there is nothing to share a device with.
            inner.topology = 'separate'
        return inner

    async def embedded_step(self, kind, step, user_input=None, seed=None):
        cls = EMBEDDED[kind]
        if step == 'user' and (user_input is None or not isinstance(self.inner, cls)):
            self.inner = self.new_inner(kind)
            # A ticked device fills the page; False: added by hand (the list was shown already).
            self.inner.seed = seed
        if not isinstance(self.inner, cls):
            # A page of a device that is no longer being added (e.g. the browser went back).
            return await self.go_on()
        result = await getattr(self.inner, f'async_step_{step}')(user_input)
        if result['type'] == 'create_entry':
            self.counter += 1
            seed = self.inner.seed
            self.pending[f'pending{self.counter}'] = _Pending(
                self.counter, kind, result['title'], dict(result['data']), result.get('unique_id'),
                seed.device_id if seed else None)
            self.inner = None
            return await self.go_on()
        if result['type'] == 'abort':
            self.inner = None
            return await self.go_on()
        if result['type'] == 'menu':
            return self.async_show_menu(step_id=f"{kind}_{result['step_id']}",
                                        menu_options={f'{kind}_{key}': label for key, label in result['menu_options'].items()},
                                        description_placeholders=result.get('description_placeholders'))
        return self.async_show_form(step_id=f"{kind}_{result['step_id']}", last_step=False, data_schema=result.get('data_schema'),
                                    errors=result.get('errors'), description_placeholders=result.get('description_placeholders'))

    async def async_step_remove_devices(self, user_input=None):
        """Take devices out of the setup again; to change one it is removed and added again."""
        if user_input is not None:
            for key in user_input.get('devices') or ():
                self.pending.pop(key, None)
            return await self.async_step_change()
        options = [selector.SelectOptionDict(value=key, label=subentry.title) for key, subentry in self.pending.items()]
        return self.async_show_form(step_id='remove_devices', last_step=False, data_schema=FoldedSchema({
            vol.Optional('devices', default=[]): selector.SelectSelector(selector.SelectSelectorConfig(
                options=options, multiple=True, mode=selector.SelectSelectorMode.LIST))}))

    def change_steps(self):
        return ['site', 'pv', 'devices', *(('remove_devices',) if self.pending else ()), 'tariff', 'result_failed']

    # What the summary and the result say about the devices ---------------------------------------
    def device_lines(self, texts):
        from ..energy.control.devices import REGISTRIES
        from .device_pages import current_style
        lines = []
        for subentry in (self.pending or {}).values():
            data = subentry.data
            if subentry.subentry_type == STORAGE:
                factory = REGISTRIES['battery'].get(data.get('plugin'))
                style = current_style(factory, data.get('parameters') or {}) if factory is not None else None
                key = 'device_storage_observe' if style is not None and style.key == 'observe' else 'device_storage'
                lines.append(named(texts[key], subentry.title, size=f"{data.get('capacity_wh', 0) / 1000:g}"))
            elif subentry.subentry_type == VEHICLE:
                key = 'device_vehicle_none' if data.get('wallbox_type', 'none') == 'none' else 'device_vehicle'
                lines.append(named(texts[key], subentry.title, size=f"{data.get('capacity_wh', 0) / 1000:g}"))
            else:
                lines.append(named(texts['device_appliance'], subentry.title))
        return lines

    def resource_names(self, resource):
        battery = self.site_options().get('battery_resource')
        if resource == battery:
            return [subentry.title for subentry in self.of_kind(STORAGE)] or [resource]
        return [subentry.title for subentry in self.of_kind(VEHICLE) if subentry.data.get('resource') == resource] \
            or [resource]

    def planned_devices(self, outcome):
        planned = set(outcome.get('planned') or ())
        battery = self.site_options().get('battery_resource')
        checked = [(subentry.title, battery in planned) for subentry in self.of_kind(STORAGE)]
        others = []
        for subentry in self.of_kind(VEHICLE):
            if subentry.data.get('wallbox_type', 'none') == 'none':
                # EOS knows no vehicle without a wallbox: it is shown, never planned.
                others.append((subentry.title, 'no_wallbox'))
            else:
                checked.append((subentry.title, subentry.data.get('resource') in planned))
        # Appliances are planned by the running integration when a run is asked for.
        others += [(subentry.title, 'on_request') for subentry in self.of_kind(APPLIANCE)]
        return checked, others

    def subentries_data(self):
        return [{'subentry_type': subentry.subentry_type, 'title': subentry.title, 'unique_id': subentry.unique_id,
                 'data': dict(subentry.data)} for subentry in self.pending.values()]

    def site_options(self):
        """Options of the energy core with the devices of this setup."""
        return {**options_from(self.global_values(), self.pending), 'timezone': self.hass.config.time_zone}
