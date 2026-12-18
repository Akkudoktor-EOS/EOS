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
import re
from types import MappingProxyType

import probatio as vol
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from ..bridge.configuration import APPLIANCE, ENTRY_VERSION, GUIDED_TARIFF, STORAGE, VEHICLE, options_from
from ..energy.control.appliances import validate as validate_appliance
from ..energy.eos import guided
from ..energy.sdk.failures import BackendError
from .subentry_flows import MANUAL, ApplianceFlow, StorageFlow, VehicleFlow, number, option_text
from .translations import _translations, flow_language

_LOGGER = logging.getLogger(__name__)
DIRECTIONS = {'north': 0, 'north_east': 45, 'east': 90, 'south_east': 135, 'south': 180,
              'south_west': 225, 'west': 270, 'north_west': 315}
MAX_PLANES = 6
DEFAULT_ANSWERS = {'annual_kwh': 4000, 'planes': [], 'tariff': {'kind': 'fixed', 'price_ct': 30.0},
                   'feedin': {'kind': 'fixed', 'price_ct': 8.0}, 'grid_fee': {'module': 'none'}}
TARIFF_KINDS = ('fixed', 'dynamic', 'tibber', 'timed')
FEEDIN_KINDS = ('fixed', 'market', 'none')
FEEDIN_SOURCES = ('energycharts', 'smard')
TIMED_CHOICES = ('custom', 'later')
EXAMPLE_KINDS = ('night', 'heat')
# Tariff answers kept in the entry (never the Tibber token), to show them again.
STORED_ANSWERS = ('tariff', 'feedin', 'grid_fee')
GRID_FEE_MODULES = ('none', 'modul1', 'modul2', 'modul3')
# EOS price provider of each kind of tariff; stored answers count while EOS still has that provider.
PROVIDER_KINDS = {'ElecPriceFixed': ('fixed', 'timed'), 'ElecPriceEnergyCharts': ('dynamic',), 'ElecPriceTibber': ('tibber',)}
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
    price = draft.get('price_provider') if draft.get('price_provider') != 'keep' else current.get('elecprice')
    if price == 'ElecPriceEnergyCharts':
        answers['tariff'] = {'kind': 'dynamic', 'bidding_zone': draft.get('bidding_zone') or 'DE-LU',
                             'fee_ct': draft.get('fee_ct') or 0.0, 'vat_percent': draft.get('vat_percent', 19)}
    elif price == 'ElecPriceTibber':
        answers['tariff'] = {'kind': 'tibber', 'home_id': ''}
    elif draft.get('price_zones'):
        zones = draft['price_zones']
        answers['tariff'] = (timed_from_zones(zones) if len(zones) > 1 else None) or {
            'kind': 'fixed', 'price_ct': zones[0].get('price_ct', 30.0)}
    feedin = current.get('feedintariff')
    if feedin in ('FeedInTariffEnergyCharts', 'FeedInTariffSMARD'):
        answers['feedin'] = {'kind': 'market', 'source': 'smard' if feedin == 'FeedInTariffSMARD' else 'energycharts',
                             'bidding_zone': draft.get('feedin_bidding_zone') or 'DE-LU',
                             'fee_ct': round(draft.get('feedin_fee_ct') or 0, 2)}
    elif isinstance(draft.get('feedin_ct'), (int, float)):
        answers['feedin'] = ({'kind': 'none'} if feedin == 'FeedInTariffFixed' and draft['feedin_ct'] == 0
                             else {'kind': 'fixed', 'price_ct': round(draft['feedin_ct'], 2)})
    if isinstance(draft.get('annual_kwh'), (int, float)) and draft['annual_kwh'] > 0:
        answers['annual_kwh'] = draft['annual_kwh']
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


def tariff_text(language, answers):
    """The tariff of the summary in plain words (file access: executor)."""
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
        price = texts['tariff_' + tariff['kind']].format(
            price=f"{tariff.get('price_ct', 0):g}", zone=tariff.get('bidding_zone', ''),
            fee=f"{tariff.get('fee_ct', 0):g}", vat=f"{tariff.get('vat_percent', 0):g}")
    if feedin['kind'] == 'market':
        sold = texts['feedin_market_' + feedin.get('source', 'energycharts')].format(zone=feedin.get('bidding_zone', ''))
        if feedin.get('fee_ct'):
            sold = texts['feedin_marketer_fee'].format(sold=sold, fee=f"{feedin['fee_ct']:g}")
    else:
        sold = texts['feedin_' + feedin['kind']].format(price=f"{feedin.get('price_ct', 0):g}")
    grid = answers.get('grid_fee') or {'module': 'none'}
    if grid['module'] == 'modul3' and grid.get('later'):
        fee = texts['grid_fee_later']
    elif grid['module'] == 'modul3':
        fee = texts['grid_fee_modul3'].format(ht=f"{grid['ht_ct']:g}", st=f"{grid['st_ct']:g}", nt=f"{grid['nt_ct']:g}")
        if tariff['kind'] == 'tibber':
            fee = texts['grid_fee_tibber'].format(fee=fee)
    else:
        fee = texts['grid_fee_' + grid['module']]
    return {'tariff': price, 'feedin': sold, 'grid_fee': fee}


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
            return await self.async_step_has_pv()
        return self.async_show_form(step_id='site', last_step=False, data_schema=vol.Schema({
            vol.Required('location', default={'latitude': self.answers['latitude'], 'longitude': self.answers['longitude']}):
                selector.LocationSelector(selector.LocationSelectorConfig(radius=False)),
            vol.Required('annual_kwh', default=self.answers['annual_kwh']): number(500, 100000, 100, 'kWh')}))

    async def async_step_has_pv(self, user_input=None):
        """"Hast du eine PV-Anlage?" Without one there are no planes, no PV forecast and no feed-in."""
        from .menus import show_menu
        options = ['has_pv_yes', 'has_pv_no']
        if not self.answers['planes'] and self.answers.get('has_pv') is False:
            options.reverse()
        return await show_menu(self, self.translation_section, 'has_pv', options)

    async def async_step_has_pv_yes(self, user_input=None):
        self.answers['has_pv'] = True
        return await self.async_step_pv()

    async def async_step_has_pv_no(self, user_input=None):
        self.answers.update(has_pv=False, planes=[], feedin={'kind': 'none'})
        return await self.after_pv()

    def has_pv(self):
        return bool(self.answers['planes']) or self.answers.get('has_pv') is True

    async def after_pv(self):
        return await self.async_step_tariff()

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
            return await self.after_pv()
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
        return self.async_show_form(step_id='pv', last_step=False, data_schema=vol.Schema(fields), errors=errors,
                                    description_placeholders={'planes': summary})

    tibber_token = ''
    token_stored = False

    def start_answers(self, loaded, stored=None):
        """Answers for a new run of the setup; the Tibber token is never kept."""
        self.answers = answers_from(loaded, self.location(), stored)
        self.token_stored = bool((loaded or {}).get('tibber_token_stored'))
        self.tibber_token = ''

    def run_answers(self):
        """The answers for EOS, with a newly entered Tibber token."""
        return {**self.answers, 'tibber_token': self.tibber_token}

    def stored_tariff(self):
        """Tariff answers to keep in the entry; no token."""
        return {key: self.answers[key] for key in STORED_ANSWERS if key in self.answers}

    async def async_step_tariff(self, user_input=None):
        """What a kWh from the grid costs: a menu of the kinds of tariff."""
        return await self.tariff_menu('tariff', [f'tariff_{kind}' for kind in TARIFF_KINDS], 'tariff_kind',
                                      self.answers['tariff']['kind'])

    async def tariff_menu(self, step, options, labels, current):
        from .menus import show_menu
        language = flow_language(self)
        label = await self.hass.async_add_executor_job(selector_label, language, labels, current)
        return await show_menu(self, self.translation_section, step, options, placeholders={'current': label})

    async def async_step_tariff_fixed(self, user_input=None):
        tariff = self.answers['tariff']
        if user_input is not None:
            self.answers['tariff'] = {'kind': 'fixed', 'price_ct': float(user_input['price_ct'])}
            return await self.after_price()
        return self.async_show_form(step_id='tariff_fixed', last_step=False, data_schema=vol.Schema({
            vol.Required('price_ct', default=tariff.get('price_ct', 30.0)): number(0, 200, 0.01, 'ct/kWh')}))

    async def async_step_tariff_dynamic(self, user_input=None):
        tariff = self.answers['tariff']
        if user_input is not None:
            self.answers['tariff'] = {'kind': 'dynamic', 'bidding_zone': user_input['bidding_zone'],
                                      'fee_ct': float(user_input['fee_ct']), 'vat_percent': float(user_input['vat_percent'])}
            return await self.after_price()
        return self.async_show_form(step_id='tariff_dynamic', last_step=False, data_schema=vol.Schema({
            vol.Required('bidding_zone', default=tariff.get('bidding_zone', 'DE-LU')):
                selector.SelectSelector(selector.SelectSelectorConfig(options=list(guided.BIDDING_ZONES))),
            vol.Required('fee_ct', default=tariff.get('fee_ct', 15.0)): number(0, 200, 0.01, 'ct/kWh'),
            vol.Required('vat_percent', default=tariff.get('vat_percent', 19)): number(0, 30, 1, '%')}))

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
                                    data_schema=vol.Schema({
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
        return self.async_show_form(step_id='tariff_timed_later', last_step=False, data_schema=vol.Schema({
            vol.Required('example', default=tariff.get('example') or 'night'): choice(EXAMPLE_KINDS, 'timed_example'),
            vol.Required('normal_ct', default=tariff.get('default_ct') or tariff.get('price_ct') or 30.0):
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
        return self.async_show_form(step_id='tariff_windows', last_step=False, data_schema=vol.Schema(schema),
                                    errors=errors)

    async def after_price(self):
        return await self.async_step_grid_fee()

    async def async_step_grid_fee(self, user_input=None):
        """§14a EnWG: a controllable heat pump, wallbox or storage with a reduced grid fee."""
        return await self.tariff_menu('grid_fee', [f'grid_fee_{module}' for module in GRID_FEE_MODULES],
                                      'grid_fee_module', self.answers.get('grid_fee', {}).get('module', 'none'))

    async def async_step_grid_fee_none(self, user_input=None):
        self.answers['grid_fee'] = {'module': 'none'}
        return await self.async_step_feedin()

    async def async_step_grid_fee_modul1(self, user_input=None):
        """Module 1: a yearly credit of the grid operator; the price per kWh stays."""
        if user_input is not None:
            self.answers['grid_fee'] = {'module': 'modul1'}
            return await self.async_step_feedin()
        return self.async_show_form(step_id='grid_fee_modul1', last_step=False, data_schema=vol.Schema({}))

    async def async_step_grid_fee_modul2(self, user_input=None):
        """Module 2: the device has its own meter; EOS knows one price for the house."""
        if user_input is not None:
            self.answers['grid_fee'] = {'module': 'modul2'}
            return await self.async_step_feedin()
        return self.async_show_form(step_id='grid_fee_modul2', last_step=False, data_schema=vol.Schema({}))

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
            vol.Required('st_ct', **suggest(grid.get('st_ct'))): number(0, 100, 0.01, 'ct/kWh')}))}
        schema.update(band_sections(FEE_BANDS, shown, 100))
        return self.async_show_form(step_id='grid_fee_windows', last_step=False, data_schema=vol.Schema(schema),
                                    errors=errors)

    async def async_step_feedin(self, user_input=None):
        """What a kWh fed into the grid earns; without PV nothing is fed in."""
        if not self.has_pv():
            self.answers['feedin'] = {'kind': 'none'}
            return await self.after_tariff()
        return await self.tariff_menu('feedin', [f'feedin_{kind}' for kind in FEEDIN_KINDS], 'feedin_kind',
                                      self.answers['feedin']['kind'])

    async def async_step_feedin_fixed(self, user_input=None):
        feedin = self.answers['feedin']
        if user_input is not None:
            self.answers['feedin'] = {'kind': 'fixed', 'price_ct': float(user_input['price_ct'])}
            return await self.after_tariff()
        return self.async_show_form(step_id='feedin_fixed', last_step=False, data_schema=vol.Schema({
            vol.Required('price_ct', default=feedin.get('price_ct', 8.0)): number(0, 100, 0.01, 'ct/kWh')}))

    async def async_step_feedin_market(self, user_input=None):
        feedin = self.answers['feedin']
        if user_input is not None:
            self.answers['feedin'] = {'kind': 'market', 'source': user_input['source'],
                                      'bidding_zone': user_input.get('bidding_zone') or 'DE-LU',
                                      'fee_ct': float(user_input.get('fee_ct') or 0)}
            return await self.after_tariff()
        return self.async_show_form(step_id='feedin_market', last_step=False, data_schema=vol.Schema({
            vol.Required('source', default=feedin.get('source', 'energycharts')): choice(FEEDIN_SOURCES, 'feedin_source'),
            vol.Required('bidding_zone', default=feedin.get('bidding_zone', 'DE-LU')):
                selector.SelectSelector(selector.SelectSelectorConfig(options=list(guided.BIDDING_ZONES))),
            vol.Required('fee_ct', default=feedin.get('fee_ct', 0.0)): number(0, 20, 0.01, 'ct/kWh')}))

    async def async_step_feedin_none(self, user_input=None):
        self.answers['feedin'] = {'kind': 'none'}
        return await self.after_tariff()

    async def after_tariff(self):
        return await self.async_step_summary()

    async def summary_placeholders(self):
        words = await self.hass.async_add_executor_job(tariff_text, flow_language(self), self.answers)
        return {'location': f"{self.answers['latitude']:.3f}, {self.answers['longitude']:.3f}",
                'annual_kwh': str(self.answers['annual_kwh']),
                'pv': ', '.join(f"{row['peakpower']:g} kWp" for row in self.answers['planes']) or '–',
                **words, 'devices': self.device_names() or '–',
                'topology': await self.hass.async_add_executor_job(topology_text, flow_language(self), self.topologies())}

    def device_names(self):
        return ''

    def topologies(self):
        """Answers of "Hängen PV und Speicher an einem Gerät?" of the storages of this setup."""
        return []

    async def async_step_summary(self, user_input=None):
        if user_input is not None:
            self.apply_task = None
            return await self.async_step_apply()
        return self.async_show_form(step_id='summary', last_step=True, data_schema=vol.Schema({}),
                                    description_placeholders=await self.summary_placeholders())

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
            return self.async_show_form(step_id='result', last_step=True, data_schema=vol.Schema({}),
                                        description_placeholders={'devices': self.device_names() or '–'})
        text = await self.hass.async_add_executor_job(reason_text, flow_language(self), outcome)
        from .menus import show_menu
        return await show_menu(self, self.translation_section, 'result_failed', self.fix_steps(),
                               placeholders={'reasons': text})

    async def async_step_result_failed(self, user_input=None):
        return await self.async_step_result()

    def fix_steps(self):
        return ['site', 'has_pv', 'tariff', 'summary', 'finish']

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
# Questions of the first setup after the PV, in this order: "Hast du einen Batteriespeicher?", "… ein E-Auto?",
# "Gibt es Geräte, die EOS zeitlich verschieben darf?"; each with "Noch einen?" after a device was added.
DEVICE_QUESTIONS = (STORAGE, VEHICLE, APPLIANCE)


class FirstSetupDevicesMixin:
    """Devices of the first setup through the forms of the integration page."""

    pending = None
    inner = None
    suggestions = None
    # Found devices per kind (``flow/detect.py``) once the pick list was shown, and those still to add.
    found = None
    queue = None
    added_devices = None

    def global_values(self):
        raise NotImplementedError

    def __getattr__(self, name):
        if name.startswith('async_step_'):
            step = name[len('async_step_'):]
            for kind in DEVICE_QUESTIONS:
                for question in (f'has_{kind}', f'more_{kind}'):
                    if step == question:
                        return partial(self.ask_device, kind, question.startswith('more'))
                    if step == question + '_no':
                        return partial(self.next_question, kind)
                if step == f'found_{kind}':
                    return partial(self.picked, kind)
            for kind, cls in EMBEDDED.items():
                prefix = kind + '_'
                if step.startswith(prefix) and step[len(prefix):] in cls.STEPS:
                    return partial(self.embedded_step, kind, step[len(prefix):])
        raise AttributeError(name)

    def device_names(self):
        return ', '.join(subentry.title for subentry in (self.pending or {}).values())

    def topologies(self):
        return [subentry.data.get('topology', 'separate') for subentry in (self.pending or {}).values()
                if subentry.subentry_type == STORAGE]

    async def after_pv(self):
        return await self.ask_device(DEVICE_QUESTIONS[0])

    async def ask_device(self, kind, more=False, user_input=None):
        """The question for one kind of device: add one (its pages follow) or go on.

        The first time, devices Home Assistant knows are offered as a list to tick instead.
        """
        from .menus import show_menu
        if self.found is None:
            self.found, self.queue = {}, {}
        if not more and kind not in self.found:
            rows = (await self.new_inner(kind).detected())[kind]
            self.found[kind] = {row.key: row for row in rows}
            if rows:
                manual = await self.hass.async_add_executor_job(option_text, flow_language(self), 'detected', MANUAL)
                options = [selector.SelectOptionDict(value=row.key, label=row.name) for row in rows]
                options.append(selector.SelectOptionDict(value=MANUAL, label=manual))
                return self.async_show_form(step_id=f'found_{kind}', last_step=False, data_schema=vol.Schema({
                    vol.Optional('devices', default=[row.key for row in rows if row.confidence == 'high']):
                        selector.SelectSelector(selector.SelectSelectorConfig(
                            options=options, multiple=True, mode=selector.SelectSelectorMode.LIST))}))
        question = f"{'more' if more else 'has'}_{kind}"
        names = ', '.join(subentry.title for subentry in (self.pending or {}).values() if subentry.subentry_type == kind)
        return await show_menu(self, 'config', question, [f'{kind}_user', f'{question}_no'],
                               placeholders={'devices': names or '–'})

    async def picked(self, kind, user_input=None):
        """The ticked devices are added one after the other, then one by hand if that was ticked."""
        if user_input is None or kind not in (self.found or {}):
            return await self.ask_device(kind)
        chosen = [value for value in user_input.get('devices') or () if isinstance(value, str)]
        self.queue[kind] = [*(self.found[kind][key] for key in chosen if key in self.found[kind]),
                            *((False,) if MANUAL in chosen else ())]
        return await self.go_on(kind)

    async def go_on(self, kind):
        """The next ticked device, else "Noch einen?" (or on to the next question when none was added)."""
        queue = (self.queue or {}).get(kind)
        if queue:
            return await self.embedded_step(kind, 'user', seed=queue.pop(0))
        if not self.added(kind) and kind in (self.found or {}) and self.found[kind] and kind in (self.queue or {}):
            # Nothing ticked: no such device.
            return await self.next_question(kind)
        return await self.ask_device(kind, self.added(kind))

    async def next_question(self, kind, user_input=None):
        following = DEVICE_QUESTIONS.index(kind) + 1
        if following < len(DEVICE_QUESTIONS):
            return await self.ask_device(DEVICE_QUESTIONS[following])
        return await self.async_step_tariff()

    def added(self, kind):
        return any(subentry.subentry_type == kind for subentry in (self.pending or {}).values())

    def new_inner(self, kind):
        """The device flow of the integration page for one device of this setup."""
        inner = EMBEDDED[kind]()
        inner.hass, inner.flow_id = self.hass, self.flow_id
        inner.handler = ('setup', kind)
        inner.context = {'source': 'user', 'language': flow_language(self)}
        inner.setup_entry = _SetupEntry(self)
        inner.suggestions = self.suggestions
        # A device with a plugin that talks to it directly keeps no entity in the setup: it is left out by its id.
        inner.added_devices = frozenset(self.added_devices or ())
        if kind == STORAGE and not self.has_pv():
            # Without PV there is nothing to share a device with.
            inner.topology = 'separate'
        return inner

    async def embedded_step(self, kind, step, user_input=None, seed=None):
        cls = EMBEDDED[kind]
        if step == 'user' and (user_input is None or not isinstance(self.inner, cls)):
            self.inner = self.new_inner(kind)
            # A ticked device fills the pages; False: added by hand (the list was shown already).
            self.inner.seed = seed
        if not isinstance(self.inner, cls):
            # A page of a device that is no longer being added (e.g. the browser went back).
            return await self.ask_device(kind, self.added(kind))
        result = await getattr(self.inner, f'async_step_{step}')(user_input)
        if result['type'] == 'create_entry':
            index = len(self.pending)
            self.pending[f'pending{index}'] = _Pending(index, kind, result['title'], dict(result['data']),
                                                       result.get('unique_id'))
            if self.inner.seed:
                self.added_devices = {*(self.added_devices or ()), self.inner.seed.device_id}
            self.inner = None
            return await self.go_on(kind)
        if result['type'] == 'abort':
            self.inner = None
            return await self.go_on(kind)
        if result['type'] == 'menu':
            return self.async_show_menu(step_id=f"{kind}_{result['step_id']}",
                                        menu_options={f'{kind}_{key}': label for key, label in result['menu_options'].items()},
                                        description_placeholders=result.get('description_placeholders'))
        return self.async_show_form(step_id=f"{kind}_{result['step_id']}", last_step=False, data_schema=result.get('data_schema'),
                                    errors=result.get('errors'), description_placeholders=result.get('description_placeholders'))

    def subentries_data(self):
        return [{'subentry_type': subentry.subentry_type, 'title': subentry.title, 'unique_id': subentry.unique_id,
                 'data': dict(subentry.data)} for subentry in self.pending.values()]

    def site_options(self):
        """Options of the energy core with the devices of this setup."""
        return {**options_from(self.global_values(), self.pending), 'timezone': self.hass.config.time_zone}
