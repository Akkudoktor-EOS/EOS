"""Configurable start page: which tiles and blocks it shows, in which order, and their values.

The layout is one ordered list for the installation. Blocks (energy flow, EOS plan) keep their
full width; tiles have one fixed size and flow in the key-figure grid between them. Live tiles
present the snapshot; period tiles present the same accounting reports as the usage pages.
"""
from datetime import date, datetime, timedelta
import json
import re

from ..sdk.values import instant, number
from ..sdk.failures import BackendError
from ..adapters.storage import save_json

BLOCKS = ('flow', 'plan')
# Live tiles without parameters. Most show the snapshot as it is; cheapest window, PV tomorrow and
# battery outlook get their values here from forecast and plan.
LIVE_TILES = ('pv_today', 'grid', 'battery', 'price_now', 'house_power', 'heat_power',
              'cheapest_window', 'pv_tomorrow', 'next_event', 'battery_outlook')
COMPUTED_LIVE = ('cheapest_window', 'pv_tomorrow', 'battery_outlook')
# State of charge and range of one vehicle ('car' or 'car/<id>').
VEHICLE_TILE = 'vehicle'
# Period tiles; the first three can show one consumer instead of the whole home. The others
# describe the whole home.
CONSUMER_TILES = ('consumption', 'cost', 'savings')
HOME_TILES = ('pv_energy', 'grid_energy', 'grid_price', 'grid_cost', 'battery_energy', 'battery_cost',
              'autarky', 'self_consumption', 'feed_in', 'net_cost', 'savings_split', 'cost_compare', 'cost_forecast',
              'co2_savings')
PERIOD_TILES = (*CONSUMER_TILES, *HOME_TILES)
PERIODS = ('day', 'month', 'year')
# A projection of a single day would only scale a few hours; it needs at least a month.
TILE_PERIODS = {'cost_forecast': ('month', 'year')}
MAX_ITEMS = 24
# Whole home, the fixed consumers or one vehicle ('car/<id>'); ids are opaque but printable.
CONSUMER = re.compile(r'total|house|heat|car|car/[^\x00-\x1f\x7f]{1,100}')
VEHICLE = re.compile(r'car|car/[^\x00-\x1f\x7f]{1,100}')
# The cheapest window is one hour within the next day.
WINDOW_S, OUTLOOK_S = 3600, 86400
# A projection needs this share of the period to be meaningful.
MIN_PROJECTION_SHARE = 1 / 31

DEFAULT_LAYOUT = ({'id': 'pv_today'}, {'id': 'grid'}, {'id': 'battery'},
                  {'id': 'savings', 'period': 'day', 'consumer': 'total'},
                  {'id': 'flow'}, {'id': 'plan'})


def default_layout():
    return [dict(item) for item in DEFAULT_LAYOUT]


def _invalid(field='layout'):
    raise BackendError('Invalid start page layout', reason='invalid_layout', fields=(field,))


def _item(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get('id'), str):
        _invalid()
    kind = raw['id']
    if kind in BLOCKS or kind in LIVE_TILES:
        if raw.keys() != {'id'}:
            _invalid()
        return {'id': kind}
    if kind == VEHICLE_TILE:
        if raw.keys() != {'id', 'consumer'} or not isinstance(raw['consumer'], str) or not VEHICLE.fullmatch(raw['consumer']):
            _invalid()
        return {'id': kind, 'consumer': raw['consumer']}
    if kind not in PERIOD_TILES:
        _invalid()
    expected = {'id', 'period', 'consumer'} if kind in CONSUMER_TILES else {'id', 'period'}
    if raw.keys() != expected or raw['period'] not in TILE_PERIODS.get(kind, PERIODS):
        _invalid()
    if kind in CONSUMER_TILES and (not isinstance(raw['consumer'], str) or not CONSUMER.fullmatch(raw['consumer'])):
        _invalid()
    return {key: raw[key] for key in ('id', 'period', 'consumer') if key in expected}


def validate_layout(raw):
    """Checked layout; each block at most once and no tile twice."""
    if not isinstance(raw, list) or len(raw) > MAX_ITEMS:
        _invalid()
    result, seen = [], set()
    for entry in raw:
        item = _item(entry)
        key = tile_key(item)
        if key in seen:
            _invalid()
        seen.add(key)
        result.append(item)
    return result


def tile_key(item):
    """Stable identity of an item; the panel uses the same key for the values."""
    return ':'.join((item['id'], item.get('period', ''), item.get('consumer', '')))


def load_layout(path):
    """Stored layout, or the default with the reason why the stored one was not used."""
    if not path.exists():
        return default_layout(), None
    try:
        return validate_layout(json.loads(path.read_text(encoding='utf-8'))), None
    except (OSError, ValueError) as error:
        return default_layout(), error


def save_layout(path, layout):
    save_json(path, layout)


def periods(layout):
    return sorted({item['period'] for item in layout if 'period' in item}, key=PERIODS.index)


def needs_period_reports(item):
    """Whether a value needs a month or year report or the previous period (not in every poll)."""
    return item.get('period') in ('month', 'year') or item['id'] == 'cost_compare'


def previous_periods(layout):
    """Periods whose previous period a comparison tile needs."""
    return sorted({item['period'] for item in layout if item['id'] == 'cost_compare'}, key=PERIODS.index)


def previous_date(period, today):
    """First day of the period before the one containing ``today``."""
    if period == 'day':
        return today - timedelta(days=1)
    if period == 'month':
        return (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    return date(today.year - 1, 1, 1)


def _amount(report, consumer):
    if consumer == 'total':
        return ((report.get('total') or {}).get('total'))
    return ((report.get('consumers') or {}).get(consumer) or {}).get('total')


def _total_cost(report):
    amount = _amount(report, 'total') if isinstance(report, dict) else None
    # Consumption without any known price has no cost; its sum of 0 EUR is not a price.
    if not isinstance(amount, dict) or amount.get('cost_available', True) is False:
        return None
    return number(amount.get('cost_eur'))


def _partial_cost(report):
    amount = _amount(report, 'total') if isinstance(report, dict) else None
    return bool(isinstance(amount, dict) and amount.get('cost_partial'))


def _projection(report, now):
    """Share of the report's period that has passed at ``now`` (local dates of the report)."""
    start, end = report.get('date'), report.get('end')
    if not isinstance(start, str) or not isinstance(end, str) or now is None:
        return None
    try:
        zone = now.tzinfo
        first = datetime.combine(date.fromisoformat(start), datetime.min.time(), zone)
        last = datetime.combine(date.fromisoformat(end), datetime.min.time(), zone)
    except ValueError:
        return None
    total = (last - first).total_seconds()
    return min(1., max(0., (now - first).total_seconds() / total)) if total > 0 else None


def _value(item, report, previous=None, now=None):
    if not isinstance(report, dict):
        return {'available': False}
    kind, consumer = item['id'], item.get('consumer')
    balance = report.get('balance') or {}
    if kind == 'co2_savings':
        # Self-supplied energy valued with the grid CO2 intensity (measured per hour or fixed factor).
        co2 = report.get('co2') or {}
        kg = number(co2.get('avoided_kg'))
        return {'available': kg is not None, 'kg': kg, 'kwh': number(co2.get('avoided_kwh')),
                'measured_share': number(co2.get('measured_share')), 'average_g': number(co2.get('average_g')),
                'factor_g': number(co2.get('factor_g'))}
    if kind == 'autarky':
        percent = number(balance.get('autarky_percent'))
        return {'available': percent is not None, 'percent': percent}
    if kind == 'self_consumption':
        percent = number(balance.get('self_consumption_percent'))
        return {'available': percent is not None, 'percent': percent, 'kwh': number(balance.get('pv_kwh'))}
    if kind == 'feed_in':
        kwh = number(balance.get('export_kwh'))
        # Feed-in without any known tariff has no credit; its sum of 0 EUR is not one.
        eur = number(balance.get('export_eur')) if balance.get('export_available', True) is not False else None
        return {'available': kwh is not None, 'kwh': kwh, 'eur': eur,
                'price_ct': number(balance.get('feed_in_price_ct'))}
    if kind == 'net_cost':
        # Import cost and base price minus the feed-in credit.
        net = number(balance.get('net_eur'))
        return {'available': net is not None, 'eur': net, 'base_eur': number(balance.get('base_eur')),
                'partial': bool(balance.get('cost_partial'))}
    if kind == 'savings_split':
        savings = report.get('savings') or {}
        saving = number(savings.get('saving_eur'))
        return ({'available': False} if saving is None else
                {'available': True, 'eur': saving, 'car_eur': number(savings.get('car_eur')),
                 'other_eur': number(savings.get('other_eur')), 'estimated': bool(savings.get('estimated'))})
    if kind == 'cost_compare':
        # The running period against the whole previous one; no percentage for an unfinished period.
        cost, before = _total_cost(report), _total_cost(previous)
        return {'available': cost is not None, 'eur': cost, 'previous_eur': before,
                **({'partial': True} if _partial_cost(report) else {}),
                **({'previous_partial': True} if before is not None and _partial_cost(previous) else {})}
    if kind == 'cost_forecast':
        cost, share = _total_cost(report), _projection(report, now)
        if cost is None or share is None or share < MIN_PROJECTION_SHARE:
            return {'available': False}
        return {'available': True, 'eur': cost / share, 'so_far_eur': cost, 'estimated': True,
                **({'partial': True} if _partial_cost(report) else {})}
    if kind == 'pv_energy':
        kwh = number(balance.get('pv_kwh'))
        return {'available': kwh is not None, 'kwh': kwh}
    if kind == 'grid_energy':
        # Import of consumers and battery charging; the feed-in is the context.
        kwh = number(balance.get('grid_import_kwh'))
        return {'available': kwh is not None, 'kwh': kwh, 'export_kwh': number(balance.get('export_kwh')),
                'estimated': bool(balance.get('estimated'))}
    if kind == 'grid_cost':
        cost = number(balance.get('grid_import_cost_eur'))
        return {'available': cost is not None, 'eur': cost, 'price_ct': number(balance.get('grid_import_price_ct')),
                'partial': bool(balance.get('grid_cost_partial', balance.get('cost_partial')))}
    if kind == 'grid_price':
        price = number(balance.get('grid_import_price_ct'))
        return {'available': price is not None, 'price_ct': price, 'eur': number(balance.get('grid_import_cost_eur')),
                'partial': bool(balance.get('grid_cost_partial', balance.get('cost_partial')))}
    if kind in ('battery_energy', 'battery_cost'):
        # Energy the house battery supplied to the consumers (whole home) and its cost at the
        # price of the stored energy.
        total = _amount(report, 'total')
        if not isinstance(total, dict) or number(total.get('kwh')) is None:
            return {'available': False}
        battery = (total.get('sources') or {}).get('battery') or {}
        kwh = number(battery.get('kwh')) or 0.
        result = {'available': True, 'kwh': kwh, 'price_ct': number(battery.get('average_price_ct')),
                  'estimated': bool(battery.get('estimated'))}
        if kind == 'battery_energy':
            return result
        cost = number(battery.get('cost_eur'))
        if cost is None and kwh > 0:
            return {'available': False}
        return {**result, 'eur': cost or 0., 'partial': bool(battery.get('cost_partial'))}
    if kind == 'savings':
        savings = report.get('savings') or {}
        entry = savings if consumer == 'total' else (savings.get('consumers') or {}).get(consumer)
        saving = number((entry or {}).get('saving_eur'))
        if saving is None:
            return {'available': False}
        return {'available': True, 'eur': saving, 'percent': number(entry.get('percent')),
                'estimated': bool(entry.get('estimated'))}
    amount = _amount(report, consumer)
    if not isinstance(amount, dict) or number(amount.get('kwh')) is None:
        return {'available': False}
    estimated = bool(amount.get('estimated') or amount.get('energy_estimated'))
    if kind == 'consumption':
        return {'available': True, 'kwh': number(amount['kwh']), 'estimated': estimated}
    cost = number(amount.get('cost_eur'))
    return {'available': cost is not None and amount.get('cost_available', True) is not False,
            'eur': cost, 'partial': bool(amount.get('cost_partial')), 'estimated': estimated,
            'price_ct': number(amount.get('average_price_ct'))}


def _cheapest_window(forecast, now):
    """Cheapest one-hour import window that starts within the next day, from the price forecast."""
    rows = sorted((begin, end, price) for begin, end, price in
                  ((instant(row.get('time')), instant(row.get('end')), number(row.get('price'))) for row in forecast or [])
                  if None not in (begin, end, price) and end > now and begin < now + timedelta(seconds=OUTLOOK_S) and end > begin)
    best = None
    for index, (begin, _, _) in enumerate(rows):
        start = max(begin, now)
        covered = weighted = 0.
        last = start
        for row_begin, row_end, price in rows[index:]:
            if row_begin > last:
                break  # a gap in the forecast
            part = (min(row_end, start + timedelta(seconds=WINDOW_S)) - max(row_begin, start)).total_seconds()
            if part > 0:
                covered += part
                weighted += price * part
            last = row_end
            if covered >= WINDOW_S - 1:
                break
        if covered >= WINDOW_S - 1 and (best is None or weighted / covered < best[2] - 1e-9):
            best = (start, start + timedelta(seconds=WINDOW_S), weighted / covered)
    current = next((price for begin, end, price in rows if begin <= now < end), None)
    if best is None:
        return {'available': False}
    return {'available': True, 'start': best[0].isoformat(), 'end': best[1].isoformat(), 'price_ct': best[2],
            'now_price_ct': current}


def _battery_outlook(data, now):
    """When the forecast battery SoC next reaches its maximum or its minimum within a day."""
    settings = data.get('settings') or {}
    high, low = number(settings.get('battery_max_soc')), number(settings.get('battery_min_soc'))
    current = number((data.get('live') or {}).get('battery_soc'))
    for row in sorted(data.get('forecast') or [], key=lambda row: str(row.get('time'))):
        stamp, soc = instant(row.get('time')), number(row.get('battery_soc'))
        if stamp is None or soc is None or stamp < now - timedelta(hours=1):
            continue
        if stamp > now + timedelta(seconds=OUTLOOK_S):
            break
        if high is not None and soc >= high - .5 and (current is None or current < high - .5):
            return {'available': True, 'state': 'full', 'time': max(stamp, now).isoformat(), 'soc': high}
        if low is not None and soc <= low + .5 and (current is None or current > low + .5):
            return {'available': True, 'state': 'empty', 'time': max(stamp, now).isoformat(), 'soc': low}
    if current is None and not data.get('forecast'):
        return {'available': False}
    return {'available': True, 'state': 'steady', 'soc': current}


def _pv_tomorrow(data):
    totals = data.get('pv_forecast_totals') or []
    tomorrow = number((totals[1] if len(totals) > 1 else {}).get('kwh'))
    today = number((totals[0] if totals else {}).get('total_kwh'))
    return {'available': tomorrow is not None, 'kwh': tomorrow, 'today_kwh': today}


def _vehicle(data, consumer):
    """State of charge, range, connection and goal of one vehicle of the snapshot."""
    vehicles = data.get('vehicles') or []
    if consumer.startswith('car/'):
        vehicle = next((row for row in vehicles if isinstance(row, dict) and row.get('id') == consumer[4:]), None)
    else:
        vehicle = vehicles[0] if len(vehicles) == 1 and isinstance(vehicles[0], dict) else data
    if not isinstance(vehicle, dict) or not (data.get('features') or {}).get('car', True):
        return {'available': False}
    live = vehicle.get('live') or {}
    plan = vehicle.get('charge_plan') or {}
    return {'available': True, 'name': vehicle.get('name') or data.get('vehicle_name'),
            'soc': number(live.get('car_soc')), 'range_km': number(live.get('car_range')),
            'range_estimated': live.get('car_range_source') == 'estimate',
            'connected': live.get('car_connected'), 'charging_w': number(live.get('car')),
            'target_soc': number(plan.get('target_soc', vehicle.get('charge_target_soc'))),
            'reached_at': plan.get('reached_at') if isinstance(plan.get('reached_at'), str) else None,
            'plan_state': plan.get('state') if isinstance(plan.get('state'), str) else None}


def _next_event(data):
    """First upcoming plan event (presentation.plan_events) with its fixed fields."""
    event = next(iter(data.get('plan_events') or []), None)
    if not isinstance(event, dict) or not isinstance(event.get('time'), str):
        return {'available': False}
    return {'available': True, **{key: event.get(key) for key in ('time', 'kind', 'device', 'mode', 'effect', 'soc', 'price_ct', 'vehicle_name')}}


def live_values(layout, data, now):
    """Values of the live tiles the snapshot does not show directly."""
    result = {}
    for item in layout:
        kind = item['id']
        if kind == 'pv_today':
            kwh = number(data.get('pv_today_kwh'))
            result[tile_key(item)] = {'available': kwh is not None, 'kwh': kwh}
        elif kind == 'next_event':
            result[tile_key(item)] = _next_event(data)
        elif kind == 'cheapest_window':
            result[tile_key(item)] = _cheapest_window(data.get('forecast'), now)
        elif kind == 'pv_tomorrow':
            result[tile_key(item)] = _pv_tomorrow(data)
        elif kind == 'battery_outlook':
            result[tile_key(item)] = _battery_outlook(data, now)
        elif kind == VEHICLE_TILE:
            result[tile_key(item)] = _vehicle(data, item['consumer'])
    return result


def tile_values(layout, reports, previous=None, now=None):
    """Values of the period tiles from the report of each period (None when it is unavailable).

    ``previous`` holds the reports of the periods before, for comparison tiles; ``now`` is the
    local time of the installation for projections.
    """
    previous = previous or {}
    return {tile_key(item): _value(item, reports.get(item['period']), previous.get(item['period']), now)
            for item in layout if item['id'] in PERIOD_TILES and item['period'] in reports}


# Entities enabled when the integration is added; all others can be enabled in Home Assistant.
DEFAULT_ENTITIES = frozenset({'savings:day:total', 'savings:month:total', 'savings:year:total', 'cost:month:total',
                              'net_cost:month:', 'autarky:month:', 'feed_in:month:', 'cheapest_window::',
                              'pv_tomorrow::', 'battery_outlook::', 'pv_today::', 'co2_savings:month:',
                              'co2_savings:year:'})


def entity_items(features, vehicles):
    """Every value a tile can show, as items for native sensors; vehicles by id."""
    consumers = [option['key'] for option in consumer_options(features, vehicles)]
    items = [{'id': kind} for kind in ('pv_today', 'cheapest_window', 'pv_tomorrow', 'next_event', 'battery_outlook')]
    for kind in CONSUMER_TILES:
        items += [{'id': kind, 'period': period, 'consumer': consumer} for period in PERIODS for consumer in consumers]
    for kind in HOME_TILES:
        items += [{'id': kind, 'period': period} for period in TILE_PERIODS.get(kind, PERIODS)]
    if (features or {}).get('car'):
        vehicle_keys = [key for key in consumers if key.startswith('car/')] or ['car']
        items += [{'id': VEHICLE_TILE, 'consumer': key} for key in vehicle_keys]
    return items


def consumer_options(features, vehicles):
    """Consumers a period or vehicle tile can show, for the editor: fixed keys and each vehicle by name."""
    result = [{'key': 'total'}, {'key': 'house'}]
    if (features or {}).get('heat'):
        result.append({'key': 'heat'})
    if (features or {}).get('car', False):
        result.append({'key': 'car'})
        for vehicle in vehicles or []:
            identity = vehicle.get('id') if isinstance(vehicle, dict) else None
            key = f'car/{identity}' if isinstance(identity, str) else None
            if key and CONSUMER.fullmatch(key) and len(vehicles) > 1:
                result.append({'key': key, 'name': str(vehicle.get('name') or identity)})
    return result
