"""Reviewed EOS commissioning through its configuration API, without device commands.

API reference: Akkudoktor-EOS/EOS openapi.json, SettingsEOS and /v1/config/file.
Only a server-built patch is accepted. Configuration, secrets and GPS coordinates
never enter diagnostics; previews expire and are checked again before writing.
"""
from copy import deepcopy
from hashlib import sha256
import json
import re
import secrets
from time import monotonic
from urllib.error import HTTPError
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..sdk.http import request
from ..sdk.values import number
from ..sdk.failures import BackendError
from .battery_profile import confirmed, limits_patch

TTL = 600
NAME = re.compile(r'[A-Za-z0-9_.-]{1,64}\Z')
PROVIDERS = {
    'pvforecast': ('PVForecastAkkudoktor', 'PVForecastForecastSolar'),
    # EOS weather provider ids carry no 'Weather' prefix (provider_id() of the EOS classes).
    'weather': ('ClearOutside', 'BrightSky', 'OpenMeteo'),
    'elecprice': ('ElecPriceEnergyCharts', 'ElecPriceAkkudoktor', 'ElecPriceSMARD', 'ElecPriceResidualLoad', 'ElecPriceFixed',
                  'ElecPriceTibber'),
    'load': ('LoadAkkudoktor',),
}
# Feed-in: a fixed tariff, or the exchange price for direct marketing.
FEEDIN_PROVIDERS = ('FeedInTariffFixed', 'FeedInTariffEnergyCharts', 'FeedInTariffSMARD')
BIDDING_ZONES = ('DE-LU', 'AT', 'CH', 'FR', 'NL', 'BE', 'DK1', 'DK2', 'PL', 'CZ')
# The SMARD regions the residual-load price works with (it fills gaps of SMARD from Energy-Charts for DE-LU).
SMARD_REGIONS = ('DE', 'DE-LU')
# Draft fields an older panel does not send; build() writes them only when given.
OPTIONAL_FIELDS = {'feedin_bidding_zone', 'feedin_fee_ct', 'direct_marketing', 'tibber_token', 'tibber_home_id', 'fee_zones'}
# EOS masks secrets in every configuration response (server/rest/secrets.py).
MASK = '***'
SECRET_NAMES = {'token', 'access_token', 'api_key', 'apikey', 'password', 'passwd', 'secret'}
SECRET_SUFFIXES = ('_token', '_password', '_secret', '_api_key', '_apikey')
TIBBER_TOKEN = re.compile(r'[A-Za-z0-9_.:+/=-]{8,512}\Z')
TIBBER_HOME = re.compile(r'[A-Za-z0-9-]{0,64}\Z')
PLANE_FIELDS = ('name', 'peakpower', 'surface_tilt', 'surface_azimuth', 'inverter_paco', 'loss')
MAX_PRICE_ZONES = 12
DAY_S = 86400
ZONE_START = re.compile(r'([01][0-9]|2[0-3]):[0-5][0-9]\Z')
# EOS returns times as HH:MM:SS.ffffff and durations in words ("5 hours 30 minutes").
CLOCK = re.compile(r'([0-9]{1,2}):([0-9]{2})(?::([0-9]{2})(?:\.[0-9]+)?)?\Z')
ISO_DURATION = re.compile(r'P(?:([0-9]+)D)?(?:T(?:([0-9]+)H)?(?:([0-9]+)M)?(?:([0-9]+)S)?)?\Z')
DURATION_UNITS = {'week': 604800, 'day': DAY_S, 'hour': 3600, 'minute': 60, 'second': 1}
WINDOW_FILTERS = ('date', 'month', 'day_of_week', 'locale', 'end_time')


def secret(key):
    """True for a configuration key that holds a secret, as EOS decides it."""
    key = str(key).lower()
    return key in SECRET_NAMES or key.endswith(SECRET_SUFFIXES)


def rejected(reason, *fields):
    raise BackendError('EOS setup request rejected', reason=reason, fields=fields)


def numeric(value, low, high, field, *, integer=False):
    parsed = number(value) if type(value) in (int, float) else None
    if parsed is None or not low <= parsed <= high or integer and parsed != int(parsed):
        rejected('out_of_range', field)
    return int(parsed) if integer else parsed


def identifier(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        rejected('invalid_type', 'resource')
    return value


def window(value):
    return {'windows': [{'start_time': '00:00:00', 'duration': 'P1D', 'value': value}]}


def time_of_day(value):
    """Seconds after midnight of an EOS window start, or None."""
    match = CLOCK.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return None
    hour, minute, second = int(match[1]), int(match[2]), int(match[3] or 0)
    return hour * 3600 + minute * 60 + second if hour < 24 and minute < 60 and second < 60 else None


def duration_seconds(value):
    """Seconds of an ISO 8601 or EOS word duration, or None."""
    if not isinstance(value, str):
        return None
    match = ISO_DURATION.fullmatch(value)
    if match and value not in ('P', 'PT') and not value.endswith('T'):
        days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
        return days * DAY_S + hours * 3600 + minutes * 60 + seconds
    words = value.split()
    if not words or len(words) % 2:
        return None
    total = 0
    for amount, unit in zip(words[::2], words[1::2]):
        unit = unit.removesuffix('s')
        if not amount.isdigit() or unit not in DURATION_UNITS:
            return None
        total += int(amount) * DURATION_UNITS[unit]
    return total


def clock(seconds):
    return '24:00' if seconds == DAY_S else f'{seconds // 3600 % 24:02d}:{seconds // 60 % 60:02d}'


def iso_duration(seconds):
    hours, minutes = divmod(seconds // 60, 60)
    return 'PT' + (f'{hours}H' if hours else '') + (f'{minutes}M' if minutes else '')


def price_zones(value):
    """Daily price zones of a fixed EOS tariff that repeats every day, or None.

    Each zone applies from its start until the next one; the last continues past midnight.
    """
    if type(value) in (int, float):
        return [{'start': '00:00', 'price_ct': value * 100}]
    rows = value.get('windows') if isinstance(value, dict) else None
    if not isinstance(rows, list) or not rows or len(rows) > MAX_PRICE_ZONES + 1:
        return None
    spans = []
    for row in rows:
        if not isinstance(row, dict) or any(row.get(key) is not None for key in WINDOW_FILTERS):
            return None
        start, length, price = time_of_day(row.get('start_time')), duration_seconds(row.get('duration')), number(row.get('value'))
        if start is None or not length or price is None or start % 60 or length % 60:
            return None
        spans.append((start, start + length, price))
    spans.sort()
    if spans[0][0] or spans[-1][1] != DAY_S or any(left[1] != right[0] for left, right in zip(spans, spans[1:])):
        return None
    zones = []
    for start, _, price in spans:
        if not zones or zones[-1][1] != price:
            zones.append((start, price))
    if len(zones) > 1 and zones[0][1] == zones[-1][1]:
        zones.pop(0)  # The window before the first start belongs to the zone running past midnight.
    if len(zones) > MAX_PRICE_ZONES:
        return None
    return [{'start': clock(start), 'price_ct': round(price * 100, 6)} for start, price in zones]


def price_windows(zones, key='price_ct', field='price_zones'):
    """EOS time windows for daily zones ``{start, <key>}`` in ct; windows never cross midnight."""
    if not isinstance(zones, list) or not 1 <= len(zones) <= MAX_PRICE_ZONES:
        rejected('out_of_range', field)
    parsed = []
    for zone in zones:
        if (not isinstance(zone, dict) or zone.keys() != {'start', key}
                or not isinstance(zone['start'], str) or not ZONE_START.fullmatch(zone['start'])):
            rejected('invalid_type', field)
        hour, minute = zone['start'].split(':')
        # EOS takes no negative window values (ValueTimeWindow.value >= 0).
        parsed.append((int(hour) * 3600 + int(minute) * 60, numeric(zone[key], 0, 1000, field) / 100))
    parsed.sort()
    if len({start for start, _ in parsed}) != len(parsed):
        rejected('out_of_range', field)
    if len(parsed) == 1:
        return window(parsed[0][1])
    spans = [(0, parsed[0][0], parsed[-1][1])] if parsed[0][0] else []
    spans += [(start, end, price) for (start, price), (end, _) in zip(parsed, parsed[1:] + [(DAY_S, None)])]
    return {'windows': [{'start_time': f'{start // 3600:02d}:{start // 60 % 60:02d}:00',
                         'duration': iso_duration(end - start), 'value': price} for start, end, price in spans]}


def window_rows(rows):
    """Comparable start, end and value of time windows for the review."""
    result = []
    for row in rows if isinstance(rows, list) else []:
        row = row if isinstance(row, dict) else {}
        start, length = time_of_day(row.get('start_time')), duration_seconds(row.get('duration'))
        if (start is None or length is None or start + length > DAY_S
                or any(row.get(key) is not None for key in WINDOW_FILTERS)):
            result.append({key: row.get(key) for key in ('start_time', 'duration', 'value')})
        else:
            result.append({'start': clock(start), 'end': clock(start + length), 'value': row.get('value')})
    return result


def constant(value):
    if type(value) in (int, float):
        return value
    rows = value.get('windows', []) if isinstance(value, dict) else []
    if len(rows) == 1 and isinstance(rows[0], dict):
        row = rows[0]
        if (time_of_day(row.get('start_time')) == 0 and duration_seconds(row.get('duration')) == DAY_S
                and not any(row.get(key) is not None for key in WINDOW_FILTERS)):
            return number(row.get('value'))
    return None


def resolve(schema, api):
    if '$ref' in schema:
        return api.get('components', {}).get('schemas', {}).get(schema['$ref'].rsplit('/', 1)[-1], {})
    return next((resolve(row, api) for row in schema.get('anyOf', []) if row.get('type') != 'null'), schema)


def checked_schema(patch, schema, api):
    """Do not send unsupported fields or read-only outputs to another EOS version."""
    schema = resolve(schema, api)
    if isinstance(patch, dict):
        properties = schema.get('properties', {})
        for key, value in patch.items():
            child = properties.get(key, schema.get('additionalProperties'))
            if not isinstance(child, dict) or child.get('readOnly'):
                rejected('setup_unsupported')
            checked_schema(value, child, api)
    elif isinstance(patch, list):
        for value in patch:
            checked_schema(value, schema.get('items', {}), api)


def optimization_layout(schema, api):
    """Where this EOS keeps the optimization horizon, read from its schema.

    Up to 0.4.0rc3 it belongs to the GENETIC algorithm settings; from 0.4.0rc4
    (OHMRAKEL42) it is a general optimization setting.
    """
    section = resolve(resolve(schema, api).get('properties', {}).get('optimization', {}), api)
    properties = section.get('properties', {})
    if 'genetic' in properties and 'algorithm' in properties:
        return 'genetic'
    if 'horizon_hours' in properties:
        return 'general'
    rejected('setup_unsupported')


def horizon_settings(optimization):
    """Configured horizon and tail hours, in either layout."""
    optimization = optimization if isinstance(optimization, dict) else {}
    genetic = optimization.get('genetic') if isinstance(optimization.get('genetic'), dict) else {}
    return (genetic.get('horizon_hours') or optimization.get('horizon_hours'),
            genetic.get('tail_horizon_hours') or optimization.get('tail_horizon_hours') or 0)


def basis(current, patch):
    """What a preview depends on: the values it changes and which inverter holds which battery."""
    inverters = current.get('devices', {}).get('inverters') or {}
    return digest([projection(current, patch), {key: (row or {}).get('battery_id') for key, row in inverters.items()}])


def projection(current, patch):
    if isinstance(patch, dict):
        source = current if isinstance(current, dict) else {}
        return {key: projection(source.get(key), value) for key, value in patch.items()}
    return current


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def contains(actual, expected):
    """EOS adds defaults to time windows and PV planes; verify every submitted value."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        # A written secret comes back masked.
        return all(contains(actual.get(key), value) or secret(key) and isinstance(value, str) and actual.get(key) == MASK
                   for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(contains(a, b) for a, b in zip(actual, expected))
    if isinstance(expected, str) and CLOCK.fullmatch(expected):
        return time_of_day(expected) is not None and time_of_day(actual) == time_of_day(expected)
    if isinstance(expected, str) and expected.startswith('P') and duration_seconds(expected) is not None:
        return duration_seconds(actual) == duration_seconds(expected)
    return actual == expected


class EOSSetup:
    def __init__(self, eos):
        self.eos = eos
        self.pending = None

    def get(self, path):
        return request(self.eos.url + path)

    def schema(self):
        api = self.get('/openapi.json')
        try:
            schema = api['paths']['/v1/config']['put']['requestBody']['content']['application/json']['schema']
            api['paths']['/v1/config/file']['put']
            if not resolve(schema, api).get('properties'):
                raise KeyError('properties')
        except (KeyError, TypeError):
            rejected('setup_unsupported')
        return api, schema

    def configuration(self):
        current = self.get('/v1/config')
        sections = ('general', 'devices', 'pvforecast', 'weather', 'elecprice', 'elecfee', 'feedintariff',
                    'load', 'optimization', 'prediction', 'ems', 'adapter')
        if not isinstance(current, dict) or any(not isinstance(current.get(key), dict) for key in sections):
            rejected('setup_unsupported')
        return current

    def profiles(self, kind):
        try:
            rows = self.get('/v1/profile/' + kind)
        except HTTPError as error:
            if error.code == 404:
                return []
            raise
        if not isinstance(rows, list):
            rejected('setup_unsupported')
        return sorted({row['name'] for row in rows if isinstance(row, dict)
                       and isinstance(row.get('name'), str) and NAME.fullmatch(row['name'])})

    def load(self, hardware, location):
        with self.eos._configuration_lock:
            self.pending = None
            current = self.configuration()
            api, schema = self.schema()
            checked_schema({'general': {'latitude': 0, 'longitude': 0, 'timezone_override': 'UTC'},
                            'devices': {}, 'ems': {'mode': 'OPTIMIZATION'}}, schema, api)
            devices = current.get('devices', {})
            rows = []
            for supplied in hardware:
                kind, resource = supplied['kind'], supplied['resource']
                device = (devices.get(kind) or {}).get(resource, {}) or {}
                adjustment = device.get('profile_adjustment') or {}
                # Charge rates come from the local plugin only; the browser neither sees nor edits them.
                row = {**{key: value for key, value in supplied.items() if key not in ('charge_rates', 'initial_charge_rates')},
                       'capacity_wh': supplied.get('capacity_wh') or device.get('effective_nominal_capacity_wh') or device.get('capacity_wh') or 10000,
                       'charge_w': supplied['charge_w'] if supplied.get('charge_w') is not None else device.get('effective_max_charge_power_w') or device.get('max_charge_power_w') or 5000,
                       'profile': device.get('battery_profile', 'generic-lfp'),
                       'min_soc': supplied.get('min_soc', device.get('min_soc_percentage', 20)),
                       'max_soc': supplied.get('max_soc', device.get('max_soc_percentage', 100)),
                       'locked': [key for key in ('capacity_wh', 'charge_w', 'discharge_w')
                                  if number(supplied.get(key)) is not None and supplied[key] >= 0]}
                if kind == 'batteries':
                    row['discharge_w'] = supplied['discharge_w'] if supplied.get('discharge_w') is not None else adjustment.get('max_discharge_power_w') or device.get('max_discharge_power_w') or 5000
                rows.append(row)
            general = current.get('general', {})
            pv = current.get('pvforecast', {})
            planes = [{**{key: row.get(key) for key in PLANE_FIELDS}, 'source': digest(row)} for row in pv.get('planes') or []]
            tariff = current.get('elecprice', {})
            zones = price_zones(tariff.get('elecpricefixed', {}).get('elecprice_marketprice_amt_kwh'))
            feedin = current.get('feedintariff', {})
            feedprice = constant(feedin.get('feedintarifffixed', {}).get('feed_in_tariff_amt_kwh'))
            fees = current.get('elecfee', {}).get('elecfeefixed', {})
            fee, percent = constant(fees.get('consumption_amt_kwh')), constant(fees.get('consumption_percent_amt'))
            feedin_fee = constant(fees.get('feedin_amt_kwh')) if current.get('elecfee', {}).get('provider') == 'ElecFeeFixed' else 0
            # Consumption fees by time of day (e.g. a time-variable grid fee) are kept as zones.
            fee_zones = price_zones(fees.get('consumption_amt_kwh')) if fee is None else None
            inverters = devices.get('inverters') or {}
            battery = next((row for row in rows if row['kind'] == 'batteries'), None)
            inverter_id = next((key for key, row in inverters.items() if row.get('battery_id') == (battery or {}).get('resource')), None)
            if inverter_id is None:
                inverter_id = next('inverter' + str(i) for i in range(1, 101) if 'inverter' + str(i) not in inverters)
            inverter = inverters.get(inverter_id, {})
            options = {kind: [name for name in names if name in current.get(kind, {}).get('providers', names)]
                       for kind, names in PROVIDERS.items()}
            # A fixed tariff the wizard can show again opens with its zones. Only when
            # applying it unchanged rewrites nothing: gross prices without extra fees.
            fixed_tariff = (tariff.get('provider') == 'ElecPriceFixed' and zones is not None
                            and 'ElecPriceFixed' in options['elecprice']
                            and current.get('elecfee', {}).get('provider') == 'ElecFeeFixed' and fee == 0 and percent == 0)
            draft = {
                'latitude': general.get('latitude') if general.get('latitude') is not None else location.get('latitude'),
                'longitude': general.get('longitude') if general.get('longitude') is not None else location.get('longitude'),
                'timezone': location['timezone'],
                'pv_provider': 'keep',
                'planes': planes,
                'weather_provider': 'keep' if current.get('weather', {}).get('provider') else (options['weather'][:1] or ['keep'])[0],
                'price_provider': ('ElecPriceFixed' if fixed_tariff else 'keep' if tariff.get('provider')
                                   else (options['elecprice'][:1] or ['keep'])[0]),
                'price_zones': zones or [{'start': '00:00', 'price_ct': 30}],
                'fee_ct': fee * 100 if fee is not None else 0,
                'vat_percent': percent if percent is not None else 19,
                'bidding_zone': tariff.get('energycharts', {}).get('bidding_zone') or 'DE-LU',
                'feedin_provider': 'keep' if feedin.get('provider') else 'FeedInTariffFixed',
                'feedin_ct': feedprice * 100 if feedprice is not None else 8.2,
                'feedin_bidding_zone': feedin.get('energycharts', {}).get('bidding_zone') or 'DE-LU',
                'feedin_fee_ct': feedin_fee * 100 if feedin_fee is not None else 0,
                'direct_marketing': feedin.get('direct_marketing_enabled') is True,
                **({'fee_zones': [{'start': zone['start'], 'fee_ct': zone['price_ct']} for zone in fee_zones]}
                   if fee_zones and len(fee_zones) > 1 else {}),
                'load_provider': 'keep' if current.get('load', {}).get('provider') else 'LoadAkkudoktor',
                'annual_kwh': current.get('load', {}).get('loadakkudoktor', {}).get('loadakkudoktor_year_energy_kwh') or 5000,
                'devices': rows,
                'inverter_id': inverter_id,
                'inverter_profile': inverter.get('inverter_profile', 'generic-hybrid'),
                'inverter_power_w': inverter.get('effective_nominal_power_w') or 10000,
                'horizon_hours': horizon_settings(current.get('optimization'))[0] or 24,
                'prediction_hours': max(72, current.get('prediction', {}).get('hours') or 0),
                'interval_seconds': current.get('ems', {}).get('interval') or 300,
            }
            # Whether EOS holds a Tibber token; the token itself never leaves EOS.
            stored_token = tariff.get('tibber', {}).get('access_token') if isinstance(tariff.get('tibber'), dict) else None
            options['feedintariff'] = [name for name in FEEDIN_PROVIDERS if name in feedin.get('providers', FEEDIN_PROVIDERS)]
            return {'draft': draft, 'providers': options, 'tibber_token_stored': bool(stored_token),
                    'profiles': {'battery': self.profiles('battery'), 'inverter': self.profiles('inverter')},
                    'current_providers': {key: current.get(key, {}).get('provider') for key in (*PROVIDERS, 'feedintariff')},
                    # None without an inverter in EOS: the draft then only holds the starting value.
                    'inverter_power_w': inverter.get('effective_nominal_power_w'),
                    'ha_location': location}

    def build(self, draft, current, hardware, layout='genetic'):
        fields = {'latitude', 'longitude', 'timezone', 'pv_provider', 'planes', 'weather_provider', 'price_provider',
                  'price_zones', 'fee_ct', 'vat_percent', 'bidding_zone', 'feedin_provider', 'feedin_ct',
                  'load_provider', 'annual_kwh', 'devices', 'inverter_id', 'inverter_profile', 'inverter_power_w',
                  'horizon_hours', 'prediction_hours', 'interval_seconds'}
        if not isinstance(draft, dict) or not fields <= draft.keys() or draft.keys() - fields - OPTIONAL_FIELDS:
            rejected('unknown_fields')
        d = draft
        try:
            if not isinstance(d['timezone'], str):
                raise ValueError('timezone')
            ZoneInfo(d['timezone'])
        except (ValueError, ZoneInfoNotFoundError):
            rejected('invalid_type', 'timezone')
        patch = {'general': {'latitude': numeric(d['latitude'], -90, 90, 'latitude'),
                             'longitude': numeric(d['longitude'], -180, 180, 'longitude'), 'timezone_override': d['timezone']},
                 'ems': {'mode': 'OPTIMIZATION', 'interval': numeric(d['interval_seconds'], 60, 3600, 'interval_seconds')},
                 'optimization': {},
                 'prediction': {'hours': numeric(d['prediction_hours'], 24, 168, 'prediction_hours', integer=True)},
                 'adapter': {'provider': []}}
        horizon = numeric(d['horizon_hours'], 1, 48, 'horizon_hours', integer=True)
        if layout == 'genetic':
            patch['optimization'] = {'algorithm': 'GENETIC', 'genetic': {'horizon_hours': horizon}}
        else:
            patch['optimization'] = {'horizon_hours': horizon}
        tail = horizon_settings(current.get('optimization'))[1]
        if patch['prediction']['hours'] < horizon + tail:
            rejected('out_of_range', 'prediction_hours')
        for field, kind in (('pv_provider', 'pvforecast'), ('weather_provider', 'weather'),
                            ('price_provider', 'elecprice'), ('load_provider', 'load')):
            value = d[field]
            if value == 'keep':
                if not current.get(kind, {}).get('provider') and not (kind == 'pvforecast' and not d['planes']):
                    rejected('provider_missing', field)
                continue
            # The provider EOS has now is accepted although the setup does not offer it (e.g. the residual-load price).
            known = value in PROVIDERS[kind] or value == current.get(kind, {}).get('provider')
            if not known or value not in current.get(kind, {}).get('providers', PROVIDERS[kind]):
                rejected('invalid_type', field)
            patch[kind] = {'provider': value}
        if not isinstance(d['planes'], list) or not len(d['planes']) <= 20:
            rejected('out_of_range', 'planes')
        old_planes = current.get('pvforecast', {}).get('planes') or []
        originals = {digest(plane): plane for plane in old_planes}
        used = set()
        planes = []
        for plane in d['planes']:
            if not isinstance(plane, dict) or plane.keys() != set(PLANE_FIELDS) | {'source'}:
                rejected('unknown_fields', 'planes')
            source = plane['source']
            if not isinstance(source, str) or source and (source not in originals or source in used):
                rejected('setup_conflict', 'planes')
            if source:
                used.add(source)
            name = plane['name']
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60 or any(ord(c) < 32 for c in name):
                rejected('invalid_type', 'planes')
            planes.append({**originals.get(source, {}), 'name': name,
                **{key: numeric(plane[key], low, high, 'planes', integer=key == 'inverter_paco')
                   for key, low, high in (('peakpower', .01, 1000), ('surface_tilt', 0, 90),
                                         ('surface_azimuth', 0, 360), ('inverter_paco', 1, 1000000), ('loss', 0, 100))}})
        if [{key: row.get(key) for key in PLANE_FIELDS} for row in d['planes']] != [{key: row.get(key) for key in PLANE_FIELDS} for row in old_planes]:
            patch.setdefault('pvforecast', {}).update(planes=planes, max_planes=len(planes))
        pv_provider = patch.get('pvforecast', {}).get('provider', current.get('pvforecast', {}).get('provider'))
        if pv_provider in PROVIDERS['pvforecast'] and not d['planes']:
            rejected('out_of_range', 'planes')
        if 'elecprice' in patch:
            if d['price_provider'] == 'ElecPriceFixed':
                patch['elecprice']['elecpricefixed'] = {'elecprice_marketprice_amt_kwh': price_windows(d['price_zones'])}
                fee, vat = 0, 0  # The entered fixed price is already gross.
            else:
                fee, vat = numeric(d['fee_ct'], 0, 1000, 'fee_ct') / 100, numeric(d['vat_percent'], 0, 100, 'vat_percent')
                if d['price_provider'] in ('ElecPriceEnergyCharts', 'ElecPriceResidualLoad'):
                    if d['bidding_zone'] not in BIDDING_ZONES:
                        rejected('invalid_type', 'bidding_zone')
                    patch['elecprice']['energycharts'] = {'bidding_zone': d['bidding_zone']}
                    region = (current.get('elecprice', {}).get('smard') or {}).get('region')
                    if d['price_provider'] == 'ElecPriceResidualLoad' and isinstance(region, str) and region not in SMARD_REGIONS:
                        # Only a region EOS already has set that does not fit; a default one stays untouched.
                        patch['elecprice']['smard'] = {'region': 'DE'}
                elif d['price_provider'] == 'ElecPriceTibber':
                    patch['elecprice'].update(self.tibber(d, current))
            # Zones of the consumption fee replace the single fee, e.g. for a time-variable grid fee.
            consumption = (price_windows(d['fee_zones'], 'fee_ct', 'fee_zones') if d.get('fee_zones') is not None
                           else window(fee))
            patch['elecfee'] = {'provider': 'ElecFeeFixed', 'elecfeefixed': {
                'consumption_amt_kwh': consumption, 'consumption_percent_amt': window(vat)}}
        self.feedin(d, current, patch)
        if 'load' in patch:
            patch['load']['loadakkudoktor'] = {'loadakkudoktor_year_energy_kwh': numeric(d['annual_kwh'], 1, 1000000, 'annual_kwh')}
        if not isinstance(d['devices'], list) or len(d['devices']) != len(hardware):
            rejected('invalid_type', 'resource')
        for row, supplied in zip(d['devices'], hardware):
            allowed = {'kind', 'resource', 'name', 'capacity_wh', 'charge_w', 'profile', 'min_soc', 'max_soc', 'discharge_w', 'locked'}
            if (not isinstance(row, dict) or row.keys() - allowed
                    or not {'capacity_wh', 'charge_w', 'profile'} <= row.keys() or row.get('kind') != supplied['kind']
                    or row.get('resource') != supplied['resource']):
                rejected('invalid_type', 'resource')
            kind, resource = supplied['kind'], identifier(supplied['resource'])
            existing = (current.get('devices', {}).get(kind) or {}).get(resource, {})
            desired = {'capacity_wh': numeric(row['capacity_wh'], 100, 1000000, 'capacity_wh', integer=True),
                       'max_charge_power_w': numeric(row['charge_w'], 1, 1000000, 'max_charge_power_w')}
            for field in ('capacity_wh', 'charge_w', 'discharge_w'):
                if number(supplied.get(field)) is not None and supplied[field] >= 0 and row.get(field) != supplied[field]:
                    rejected('out_of_range', {'charge_w': 'max_charge_power_w', 'discharge_w': 'max_discharge_power_w'}.get(field, field))
            if kind == 'batteries':
                if 'discharge_w' not in row:
                    rejected('invalid_type', 'max_discharge_power_w')
                desired['max_discharge_power_w'] = numeric(row['discharge_w'], 1, 1000000, 'max_discharge_power_w')
                # These are the bounds used by the local controller; do not create conflicting settings.
                if row.get('min_soc') != supplied['min_soc'] or row.get('max_soc') != supplied['max_soc']:
                    rejected('battery_bounds', 'battery_min_soc', 'battery_max_soc')
                desired.update(min_soc_percentage=supplied['min_soc'], max_soc_percentage=supplied['max_soc'])
            # The wizard targets the profile API; older incompatible servers fail the schema check before writing.
            base = {**existing, 'battery_profile': identifier(row['profile'])}
            desired = {'device_id': resource, 'battery_profile': base['battery_profile'], **limits_patch(base, desired)}
            rates = None
            if kind == 'electric_vehicles':
                # Without any positive rate EOS can never charge the vehicle.
                blocked = not existing or existing.get('charge_rates') is not None and not any(existing['charge_rates'])
                # A charger with a fixed current can only be off or at full power.
                rates = supplied.get('charge_rates', supplied.get('initial_charge_rates') if blocked else None)
                if not existing and rates is None:
                    rates = [0.]  # Released by the running synchronisation of the charger's limits.
            if rates is not None:
                if (not isinstance(rates, list) or not rates
                        or any(isinstance(rate, bool) or number(rate) is None or not 0 <= rate <= 1 for rate in rates)):
                    rejected('invalid_type', 'charge_rates')
                desired['charge_rates'] = [float(rate) for rate in rates]
            patch.setdefault('devices', {}).setdefault(kind, {})[resource] = desired
        # EOS plans nothing without an inverter, not even a vehicle or an appliance.
        if any(row['kind'] == 'batteries' for row in hardware) or d['planes'] or not current.get('devices', {}).get('inverters'):
            resource = identifier(d['inverter_id'])
            battery = next((row['resource'] for row in hardware if row['kind'] == 'batteries'), None)
            existing = (current.get('devices', {}).get('inverters') or {}).get(resource, {})
            # EOS plans nothing with two inverters on one battery, for example after a changed id.
            taken = battery is not None and any(
                key != resource and (row or {}).get('battery_id') == battery
                for key, row in (current.get('devices', {}).get('inverters') or {}).items())
            if taken or existing and existing.get('battery_id') != battery:
                rejected('invalid_type', 'resource')
            patch.setdefault('devices', {})['inverters'] = {resource: {
                'device_id': resource, 'inverter_profile': identifier(d['inverter_profile']),
                'battery_id': battery, 'profile_adjustment': {
                    'nominal_power_w': numeric(d['inverter_power_w'], 1, 1000000, 'inverter_power_w')}}}
        return patch

    @staticmethod
    def tibber(d, current):
        """Tibber settings: a new token, else the one EOS holds; never logged or shown."""
        token, home = d.get('tibber_token') or '', d.get('tibber_home_id') or ''
        if not isinstance(token, str) or token and not TIBBER_TOKEN.fullmatch(token):
            rejected('invalid_type', 'tibber_token')
        if not isinstance(home, str) or not TIBBER_HOME.fullmatch(home):
            rejected('invalid_type', 'tibber_home_id')
        stored = (current.get('elecprice', {}).get('tibber') or {}).get('access_token')
        if not token and not stored:
            rejected('provider_missing', 'tibber_token')
        settings = {**({'access_token': token} if token else {}), **({'home_id': home} if home else {})}
        return {'tibber': settings} if settings else {}

    @staticmethod
    def feedin(d, current, patch):
        """Feed-in tariff, the deduction of a direct marketer and the direct marketing switch."""
        provider = d['feedin_provider']
        feedin = current.get('feedintariff', {})
        if provider == 'FeedInTariffFixed':
            patch['feedintariff'] = {'provider': provider, 'feedintarifffixed': {
                'feed_in_tariff_amt_kwh': window(numeric(d['feedin_ct'], 0, 1000, 'feedin_ct') / 100)}}
        elif provider in FEEDIN_PROVIDERS:
            if provider not in feedin.get('providers', FEEDIN_PROVIDERS):
                rejected('invalid_type', 'feedin_provider')
            patch['feedintariff'] = {'provider': provider}
            if provider == 'FeedInTariffEnergyCharts':
                zone = d.get('feedin_bidding_zone', d['bidding_zone'])
                if zone not in BIDDING_ZONES:
                    rejected('invalid_type', 'feedin_bidding_zone')
                patch['feedintariff']['energycharts'] = {'bidding_zone': zone}
        elif provider != 'keep' or not feedin.get('provider'):
            rejected('invalid_type', 'feedin_ct')
        direct = d.get('direct_marketing')
        if direct is not None:
            if type(direct) is not bool:
                rejected('invalid_type', 'direct_marketing')
            # Older EOS has no switch; it is only written to turn it on or where EOS has it.
            if direct or 'direct_marketing_enabled' in feedin:
                patch.setdefault('feedintariff', {})['direct_marketing_enabled'] = direct
        if d.get('feedin_fee_ct') is not None:
            # The marketer deducts this per kWh, from every feed-in provider. EOS takes no negative
            # window values (ValueTimeWindow.value >= 0), so a bonus cannot be expressed.
            amount = numeric(d['feedin_fee_ct'], 0, 100, 'feedin_fee_ct') / 100
            if 'elecfee' not in patch and current.get('elecfee', {}).get('provider') != 'ElecFeeFixed':
                if amount:
                    rejected('provider_missing', 'feedin_fee_ct')
                return
            fees = patch.setdefault('elecfee', {'provider': 'ElecFeeFixed', 'elecfeefixed': {}})['elecfeefixed']
            fees.update(feedin_amt_kwh=window(amount), feedin_percent_amt=window(0))

    def preview(self, draft, hardware):
        with self.eos._configuration_lock:
            current = self.configuration()
            api, schema = self.schema()
            patch = self.build(draft, current, hardware, optimization_layout(schema, api))
            checked_schema(patch, schema, api)
            for kind, profile_kind in (('batteries', 'battery'), ('electric_vehicles', 'battery'), ('inverters', 'inverter')):
                rows = patch.get('devices', {}).get(kind, {})
                if rows:
                    available = self.profiles(profile_kind)
                    for row in rows.values():
                        if row[profile_kind + '_profile'] not in available:
                            rejected('invalid_type', 'resource')
            changes = []

            def collect(value, old, path=''):
                for key, desired in value.items():
                    before = old.get(key) if isinstance(old, dict) else None
                    name = path + '/' + key if path else key
                    if isinstance(desired, dict):
                        collect(desired, before, name)
                    elif key == 'windows' and contains(before, desired):
                        continue
                    elif before != desired:
                        if secret(key):
                            before, desired = (MASK if before else before), MASK
                        elif key == 'planes':
                            before = [{field: plane.get(field) for field in PLANE_FIELDS} for plane in before or []]
                            desired = [{field: plane.get(field) for field in PLANE_FIELDS} for plane in desired]
                        elif key == 'windows':
                            before, desired = window_rows(before), window_rows(desired)
                        changes.append({'path': name, 'before': before, 'after': desired})

            collect(patch, current)
            token = secrets.token_urlsafe(32)
            self.pending = {'token': token, 'at': monotonic(), 'patch': patch,
                            'basis': basis(current, patch), 'hardware': digest(hardware)}
            return {'token': token, 'changes': changes, 'expires_seconds': TTL}

    def apply(self, token, hardware, before_write=lambda: None):
        with self.eos._configuration_lock:
            pending = self.pending
            if (not isinstance(token, str) or not pending or not secrets.compare_digest(token, pending['token'])
                    or monotonic() - pending['at'] > TTL or digest(hardware) != pending['hardware']):
                rejected('setup_preview_expired')
            current = self.configuration()
            patch = pending['patch']
            if basis(current, patch) != pending['basis']:
                self.pending = None
                rejected('setup_conflict')
            # Consume before the first write. A timed-out write is never blindly repeated.
            self.pending = None
            before_write()
            request(self.eos.url + '/v1/config', method='PUT', payload=patch)
            returned = self.get('/v1/config')
            if not contains(returned, patch):
                rejected('settings_unconfirmed')
            for kind in ('batteries', 'electric_vehicles'):
                for resource, desired in patch.get('devices', {}).get(kind, {}).items():
                    confirmed(returned.get('devices', {}).get(kind, {}).get(resource), desired)
            for resource, desired in patch.get('devices', {}).get('inverters', {}).items():
                if number(returned.get('devices', {}).get('inverters', {}).get(resource, {}).get('effective_nominal_power_w')) != desired['profile_adjustment']['nominal_power_w']:
                    rejected('settings_unconfirmed', 'inverter_power_w')
            try:
                saved = request(self.eos.url + '/v1/config/file', method='PUT')
            except Exception as error:
                raise BackendError('EOS configuration persistence was not confirmed', reason='setup_save_failed') from error
            if not contains(saved, patch):
                rejected('setup_save_failed')
            return {'ok': True, 'state': 'configured'}
