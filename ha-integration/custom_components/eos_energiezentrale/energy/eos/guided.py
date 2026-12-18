"""Guided first setup: write the answers to EOS, let EOS plan once and check the plan.

The answers of the setup (location, PV planes, tariff, yearly consumption) fill the draft of
``EOSSetup``; preview and apply then write it exactly as the commissioning in the panel does. A
plan is valid when EOS planned without error and every configured storage and vehicle has
instructions. Failures carry fixed reason codes, which the setup shows in plain words; the text
EOS gives for a failed planning is shown as it is, as a detail.
"""
from datetime import datetime
import json
import logging
import re
from time import monotonic, sleep
from urllib.error import HTTPError

from ..sdk.failures import BackendError
from ..sdk.http import request
from .setup import BIDDING_ZONES, MAX_PRICE_ZONES

_LOGGER = logging.getLogger(__name__)
# Planning with OHMRAKEL42 takes seconds to a minute on small computers.
RUN_TIMEOUT_S = 60
# Without the run endpoint (older EOS) the plan of the next automatic run is awaited.
POLL_TIMEOUT_S = 180
POLL_INTERVAL_S = 10
PLANE_LOSS_PERCENT = 14
# EOS price providers that follow the exchange price. The setup shows them as the dynamic tariff and keeps the
# provider EOS already has; only Energy-Charts takes the bidding zone of the setup, the others bring their own.
MARKET_PRICE_PROVIDERS = ('ElecPriceEnergyCharts', 'ElecPriceResidualLoad', 'ElecPriceSMARD', 'ElecPriceAkkudoktor')
# The exchange price with a forecast of the coming days from the weather and the residual load; only for DE-LU.
RESIDUAL_LOAD = 'ElecPriceResidualLoad'
# A price or feed-in provider the setup cannot ask for (an import, an unknown one): what EOS has stays as it is.
CURRENT = 'current'


class PlanningFailed(BackendError):
    """EOS answered the run with an error; ``detail`` is its own explanation."""

    def __init__(self, message, *, reason, detail=None):
        super().__init__(message, reason=reason)
        self.detail = detail
DAY_MIN = 1440
# Example windows for a time-variable tariff set up later: (start, end, offset from the normal price in ct).
# They are placeholders, shown as example values, never as the tariff of a supplier.
EXAMPLES = {'night': (('00:00', '05:00', -10),),
            'heat': (('02:00', '06:00', -10), ('12:00', '16:00', -10), ('17:00', '21:00', 10))}
MAX_WINDOWS = 4
GERMAN_VAT_PERCENT = 19
# Words in the error of a failed planning and what is missing then.
HINTS = (('location', ('latitude', 'longitude', 'location')),
         ('pv', ('pvforecast', 'pv forecast', 'planes', 'peakpower')),
         ('prices', ('elecprice', 'price')),
         ('inverter', ('inverter',)),
         ('weather', ('weather',)),
         ('load', ('load',)))
# Setup fields named by a rejected draft and the topic to fix.
FIELD_TOPICS = {'latitude': 'location', 'longitude': 'location', 'timezone': 'location', 'planes': 'pv',
                'pv_provider': 'pv', 'price_provider': 'prices', 'price_zones': 'prices', 'fee_ct': 'prices',
                'vat_percent': 'prices', 'bidding_zone': 'prices', 'feedin_ct': 'prices', 'feedin_provider': 'prices',
                'feedin_bidding_zone': 'prices', 'feedin_fee_ct': 'prices', 'direct_marketing': 'prices',
                'tibber_token': 'tibber', 'tibber_home_id': 'tibber', 'fee_zones': 'prices', 'weather_provider': 'weather',
                'load_provider': 'load', 'annual_kwh': 'load', 'inverter_power_w': 'inverter'}


def plane(name, kwp, azimuth, tilt):
    """One PV plane as EOS reads it; azimuth clockwise from north (south = 180)."""
    return {'name': name, 'peakpower': float(kwp), 'surface_tilt': float(tilt), 'surface_azimuth': float(azimuth),
            'inverter_paco': max(1, round(float(kwp) * 1000)), 'loss': PLANE_LOSS_PERCENT}


def provider(available, preferred):
    """The preferred provider when EOS offers it, else the first EOS offers."""
    return preferred if preferred in available else (available[:1] or [preferred])[0]


def market_provider(loaded, zone):
    """The price provider for an exchange price. One EOS has already stays. Else, for DE-LU, the residual-load
    price forecast when EOS lists it, otherwise Energy-Charts."""
    available = (loaded.get('providers') or {}).get('elecprice', [])
    now = (loaded.get('current_providers') or {}).get('elecprice')
    if now in MARKET_PRICE_PROVIDERS:
        return now
    if zone == 'DE-LU' and RESIDUAL_LOAD in available:
        return RESIDUAL_LOAD
    return provider(available, 'ElecPriceEnergyCharts')


def minutes(text):
    """Minutes after midnight of 'HH:MM' or 'HH:MM:SS'; ValueError otherwise."""
    parts = str(text).split(':')
    if len(parts) not in (2, 3) or not all(part.isdigit() for part in parts):
        raise ValueError('window_time')
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValueError('window_time')
    return hour * 60 + minute


TIME_RANGE = re.compile(r'(\d{1,2})(?::(\d{2}))?-(\d{1,2})(?::(\d{2}))?\Z')


def parse_times(text):
    """Time ranges of a text such as ``10-14`` or ``10:00-14:00, 22-24``: a list of ``{start, end}`` 'HH:MM'.

    Ranges are separated by commas, semicolons, spaces or "und"; an en dash and "bis" work like ``-``, and
    "Uhr" after a time is left out ("22 Uhr bis 6 Uhr"; also "to", "and", "h"). ``24`` (``24:00``) ends the
    day and is stored as 00:00; a range may run over midnight (``22-06``), as ``day_values`` reads it.
    Raises ValueError('times_format') for anything else and 'window_empty' for e.g. ``10-10``.
    """
    normal = re.sub(r'(?<=\d)\s*(?:uhr|h)\b', '', str(text or '').strip().lower())
    normal = re.sub(r'\s*(?:[-\u2013\u2014]|\b(?:bis|to)\b)\s*', '-', normal)
    rows = []
    for part in (piece for piece in re.split(r'(?:[,;\s]|\b(?:und|and)\b)+', normal) if piece):
        match = TIME_RANGE.match(part)
        if match is None:
            raise ValueError('times_format')
        start_hour, start_minute, end_hour, end_minute = (int(value or 0) for value in match.groups())
        if start_hour > 23 or end_hour > 24 or start_minute > 59 or end_minute > 59 or end_hour == 24 and end_minute:
            raise ValueError('times_format')
        start, end = start_hour * 60 + start_minute, end_hour % 24 * 60 + end_minute
        if start == end and not (start == 0 and end_hour == 24):
            raise ValueError('window_empty')
        if start == end:
            raise ValueError('times_format')  # 0-24 is the whole day: that is the normal price.
        rows.append({'start': f'{start // 60:02d}:{start % 60:02d}', 'end': f'{end // 60:02d}:{end % 60:02d}'})
    return rows


def times_text(rows):
    """``parse_times`` backwards: '10-14, 22-24' of ``{start, end}`` rows."""
    def short(value, end=False):
        hour, minute = (int(part) for part in str(value)[:5].split(':'))
        hour = 24 if end and hour == minute == 0 else hour
        return f'{hour}' if not minute else f'{hour}:{minute:02d}'
    return ', '.join(f"{short(row['start'])}-{short(row['end'], True)}" for row in rows)


def covered(rows):
    """Minutes of the day the windows ``{start, end}`` hold; ValueError('window_overlap') when two overlap."""
    taken = set()
    for row in rows:
        span = day_values(False, [(row['start'], row['end'], True)])
        minutes_of = {minute for minute, inside in enumerate(span) if inside}
        if taken & minutes_of:
            raise ValueError('window_overlap')
        taken |= minutes_of
    return taken


def day_values(default, windows):
    """Value of each minute of a day: the default, or the window (start, end, value) holding it.

    A window may cross midnight (end before start); an end of 00:00 is midnight. Windows must not
    overlap. Raises ValueError with a reason code for an empty or overlapping window.
    """
    day = [None] * DAY_MIN
    for start, end, value in windows:
        first, last = minutes(start), minutes(end)
        if first == last:
            raise ValueError('window_empty')
        span = range(first, last) if first < last else [*range(first, DAY_MIN), *range(0, last)]
        for minute in span:
            if day[minute] is not None:
                raise ValueError('window_overlap')
            day[minute] = value
    return [default if value is None else value for value in day]


def zones_of(values, key='price_ct'):
    """Daily zones ``{start, <key>}`` of the value of each minute."""
    zones = []
    for minute, value in enumerate(values):
        value = round(value, 4)
        if not zones or zones[-1][1] != value:
            zones.append((minute, value))
    if len(zones) > 1 and zones[0][1] == zones[-1][1]:
        zones.pop(0)  # The zone before the first start runs on from the evening.
    if len(zones) > MAX_PRICE_ZONES:
        raise ValueError('too_many_windows')
    return [{'start': f'{minute // 60:02d}:{minute % 60:02d}', key: value} for minute, value in zones]


def day_zones(default, windows, key='price_ct'):
    """Daily zones of a default value and windows ``(start, end, value)``."""
    return zones_of(day_values(default, windows), key)


def tariff_values(tariff):
    """Gross price of each minute of a fixed or time-variable tariff, in ct."""
    if tariff['kind'] == 'timed':
        return day_values(tariff['default_ct'], [(row['start'], row['end'], row['price_ct']) for row in tariff['windows']])
    return [tariff['price_ct']] * DAY_MIN


def timed_zones(tariff):
    """Price zones of a time-variable tariff (default price and its windows)."""
    return zones_of(tariff_values(tariff))


def grid_fee_values(grid):
    """§14a EnWG module 3: net difference of each minute to the standard grid fee (ST), in ct.

    The standard fee is part of the price the user entered; only the difference in the high (HT)
    and low (NT) tariff windows is added, so the grid fee is never counted twice.
    """
    windows = [(row['start'], row['end'], grid['ht_ct'] - grid['st_ct']) for row in grid.get('ht_windows', ())]
    windows += [(row['start'], row['end'], grid['nt_ct'] - grid['st_ct']) for row in grid.get('nt_windows', ())]
    return day_values(0, windows)


def grid_fee_active(answers):
    """Whether the time-variable grid fee changes the prices EOS plans with."""
    grid = answers.get('grid_fee') or {}
    return grid.get('module') == 'modul3' and not grid.get('later') and answers['tariff']['kind'] not in ('tibber', CURRENT)


def grid_fee_patch(answers):
    """Draft fields for the time-variable grid fee: folded into a gross price, or fee zones on top.

    Fixed and time-variable prices are gross, so the net difference gets German VAT; EOS adds the
    VAT of a dynamic price itself. Tibber's price is used as it is. ValueError when a price or fee
    would fall below zero (EOS takes no negative values) or the day has too many zones.
    """
    if not grid_fee_active(answers):
        return {}
    tariff, deltas = answers['tariff'], grid_fee_values(answers['grid_fee'])
    if tariff['kind'] == 'dynamic':
        values = [tariff['fee_ct'] + delta for delta in deltas]
        result = {'fee_zones': zones_of(values, 'fee_ct')}
    else:
        values = [price + delta * (100 + GERMAN_VAT_PERCENT) / 100 for price, delta in zip(tariff_values(tariff), deltas)]
        result = {'price_zones': zones_of(values)}
    if min(values) < 0:
        raise ValueError('grid_fee_below_zero')
    return result


def fill_draft(loaded, answers):
    """Draft of ``EOSSetup.load`` with the answers of the setup."""
    draft = dict(loaded['draft'])
    providers = loaded.get('providers', {})
    draft.update(latitude=answers['latitude'], longitude=answers['longitude'])
    planes = answers.get('planes') or []
    draft['planes'] = [{**row, 'source': ''} for row in planes]
    if planes:
        draft['pv_provider'] = provider(providers.get('pvforecast', []), 'PVForecastAkkudoktor')
    if answers.get('inverter_kw'):
        draft['inverter_power_w'] = round(float(answers['inverter_kw']) * 1000)
    elif planes and not loaded.get('inverter_power_w'):
        # No inverter in EOS yet and no rated power given: as large as the solar system, so its yield is not cut.
        draft['inverter_power_w'] = max(1000, round(sum(float(row['peakpower']) for row in planes) * 1000))
    tariff = answers['tariff']
    if tariff['kind'] == CURRENT:
        # Nothing of the price is written: the provider, its zone, fees and taxes stay as they are.
        draft['price_provider'] = 'keep'
    elif tariff['kind'] in ('fixed', 'timed'):
        # Gross prices: EOS adds no fees on top.
        zones = timed_zones(tariff) if tariff['kind'] == 'timed' else [{'start': '00:00', 'price_ct': tariff['price_ct']}]
        draft.update(price_provider=provider(providers.get('elecprice', []), 'ElecPriceFixed'), price_zones=zones,
                     fee_ct=0, vat_percent=0)
    elif tariff['kind'] == 'tibber':
        # Tibber's price already holds taxes, levies and grid fees.
        draft.update(price_provider='ElecPriceTibber', fee_ct=0, vat_percent=0,
                     tibber_token=answers.get('tibber_token') or '', tibber_home_id=tariff.get('home_id') or '')
    else:
        # An exchange price EOS already has from another source (residual load, SMARD, Akkudoktor) stays that source;
        # a new one is the residual-load forecast for DE-LU (``market_provider``).
        draft.update(price_provider=market_provider(loaded, tariff['bidding_zone']),
                     bidding_zone=tariff['bidding_zone'], fee_ct=tariff['fee_ct'], vat_percent=tariff['vat_percent'])
    # Fee zones of an earlier run are replaced; only the current answers write them.
    draft.pop('fee_zones', None)
    draft.update(grid_fee_patch(answers))
    feedin = answers['feedin']
    if feedin['kind'] == CURRENT:
        # A feed-in provider the setup cannot ask for stays as it is, with its marketing switch and fee.
        draft['feedin_provider'] = 'keep'
    elif feedin['kind'] == 'market':
        source = 'FeedInTariffSMARD' if feedin.get('source') == 'smard' else 'FeedInTariffEnergyCharts'
        draft.update(feedin_provider=source, feedin_bidding_zone=feedin.get('bidding_zone') or 'DE-LU',
                     feedin_fee_ct=feedin.get('fee_ct') or 0, direct_marketing=True)
    else:
        # No payment (zero feed-in) is a fixed tariff of 0.
        draft.update(feedin_provider='FeedInTariffFixed', feedin_fee_ct=0, direct_marketing=False,
                     feedin_ct=feedin['price_ct'] if feedin['kind'] == 'fixed' else 0)
    if answers.get('annual_kwh'):
        draft.update(load_provider=provider(providers.get('load', []), 'LoadAkkudoktor'), annual_kwh=answers['annual_kwh'])
    if draft.get('weather_provider') == 'keep' and not loaded.get('current_providers', {}).get('weather'):
        draft['weather_provider'] = provider(providers.get('weather', []), 'BrightSky')
    return draft


def configure(setup, hardware, location, answers, before_write=lambda: None):
    """Write the answers to EOS through preview and apply (blocking, executor)."""
    loaded = setup.load(hardware, location)
    token = setup.preview(fill_draft(loaded, answers), hardware)['token']
    return setup.apply(token, hardware, before_write)


def http_detail(error):
    """The ``detail`` of an EOS problem response, if any."""
    try:
        body = json.loads(error.read(65536) or b'{}')
    except (ValueError, OSError, AttributeError):
        return None
    detail = body.get('detail') if isinstance(body, dict) else None
    return detail if isinstance(detail, str) else None


def generated(plan):
    try:
        return datetime.fromisoformat(plan['generated_at'])
    except (KeyError, TypeError, ValueError):
        return None


def optimize(url, clock=monotonic, wait=sleep):
    """Let EOS plan once and return its plan (blocking, executor).

    Raises ``BackendError`` with reason ``planning_failed`` (and EOS's detail), ``no_plan`` or
    ``run_timeout``; an unreachable EOS raises ``OSError``.
    """
    try:
        return request(url + '/v1/energy-management/run', method='POST', payload={}, timeout=RUN_TIMEOUT_S)
    except HTTPError as error:
        if error.code == 422:
            raise PlanningFailed('EOS planning failed', reason='planning_failed', detail=http_detail(error)) from error
        if error.code == 503:
            raise PlanningFailed('EOS produced no plan', reason='no_plan') from error
        if error.code not in (404, 405):
            raise
    # Older EOS: wait for the plan of the next automatic run after the new configuration.
    before = None
    try:
        before = generated(request(url + '/v1/energy-management/plan'))
    except HTTPError as error:
        if error.code != 404:
            raise
    started = clock()
    while clock() - started < POLL_TIMEOUT_S:
        wait(POLL_INTERVAL_S)
        try:
            plan = request(url + '/v1/energy-management/plan')
        except HTTPError as error:
            if error.code == 404:
                continue
            raise
        stamp = generated(plan)
        if stamp is not None and (before is None or stamp > before):
            return plan
    raise PlanningFailed('No new EOS plan in time', reason='run_timeout')


def check_plan(plan, hardware):
    """Result of the check: ``valid``, the reason codes and the devices without instructions.

    ``resources`` are the EOS resources of the devices EOS was given, ``planned`` those with an instruction
    and ``missing_resources`` those without (next to their names in ``missing``)."""
    instructions = plan.get('instructions') if isinstance(plan, dict) else None
    if not isinstance(instructions, list):
        return {'valid': False, 'reasons': ['no_plan'], 'missing': [], 'detail': None}
    planned = {row.get('resource_id') for row in instructions if isinstance(row, dict)}
    absent = [row for row in hardware if row['resource'] not in planned]
    missing = [row.get('name') or row['resource'] for row in absent]
    reasons = ['devices_without_instructions'] if missing else []
    if not instructions and not hardware:
        # Nothing to plan is no error, but nothing would be controlled either.
        reasons = []
    resources = [row['resource'] for row in hardware]
    return {'valid': not reasons, 'reasons': reasons, 'missing': missing, 'detail': None,
            'instructions': len(instructions), 'resources': resources,
            'planned': [resource for resource in resources if resource in planned],
            'missing_resources': [row['resource'] for row in absent]}


def topics(text):
    """What a planning error is about, from the words EOS uses."""
    lowered = (text or '').lower()
    return [topic for topic, words in HINTS if any(word in lowered for word in words)]


def failure(error):
    """Result of a failed setup or planning, with reason codes only."""
    if isinstance(error, BackendError):
        reason = error.reason or 'setup_rejected'
        detail = getattr(error, 'detail', None)
        if reason == 'planning_failed':
            return {'valid': False, 'reasons': ['planning_failed', *topics(detail)], 'missing': [], 'detail': detail}
        fields = [field for field in getattr(error, 'fields', ()) or () if isinstance(field, str)]
        named = [FIELD_TOPICS[field] for field in fields if field in FIELD_TOPICS]
        if reason in ('no_plan', 'run_timeout', 'setup_unsupported', 'setup_save_failed', 'settings_unconfirmed',
                      'setup_conflict', 'setup_control_active'):
            return {'valid': False, 'reasons': [reason, *named], 'missing': [], 'detail': None}
        return {'valid': False, 'reasons': ['setup_rejected', *dict.fromkeys(named)], 'missing': [], 'detail': None}
    if isinstance(error, (OSError, TimeoutError)):
        return {'valid': False, 'reasons': ['eos_unreachable'], 'missing': [], 'detail': None}
    return {'valid': False, 'reasons': ['setup_rejected'], 'missing': [], 'detail': None}


def run(setup, url, hardware, location, answers, before_write=lambda: None):
    """Apply, plan and check (blocking, executor); never raises for EOS failures."""
    try:
        configure(setup, hardware, location, answers, before_write)
        plan = optimize(url)
    except (BackendError, OSError, ValueError) as error:
        _LOGGER.warning('Guided setup did not end with a plan: reason=%s',
                        getattr(error, 'reason', None) or type(error).__name__)
        return failure(error)
    result = check_plan(plan, hardware)
    _LOGGER.info('Guided setup plan check: valid=%s instructions=%s missing=%d', result['valid'],
                 result.get('instructions'), len(result['missing']))
    return result
