"""What the Forecasts page states about the plan and the price, worked out for the panel.

The panel words, formats and draws. Every figure and every decision behind a statement comes from here, so the
panel shows what the backend decided and does not weigh the values itself: what the battery charge at the plan end
saves against an empty battery, the parts of the plan cost with their sum, the price levels (thirds of the hourly
prices), the level of every hour and of the price now, the cheapest stretch of hours and the price as days by
hours. Pure functions of what EOS delivered; malformed input gives no fact, never an error.
"""
from datetime import datetime
from math import floor, inf, isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..sdk.values import number

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
KWH_WH = 1000
# The past days the charts of the page reach back. The panel offers exactly these (BACK_CHOICES in
# frontend/src/stores/forecasts.ts, kept in step by a test); the price facts exist for each of them, because the
# thirds of the price are taken over the hours that are shown.
PAST_DAYS = (1, 3, 7)

# The slope of the worth is read over at least this many kWh: the curve of EOS steps from grid point to grid point.
SMOOTH_KWH = 1.0
# The worth per kWh has to fall by more than this [ct/kWh] from the empty to the full battery to count as falling.
FALL_CT_PER_KWH = 2.0
# A charge that saves less than this [EUR] is worth nothing worth stating.
MIN_WORTH_EUR = 0.005
# The two parts of the credit for the battery must add up to it this closely [EUR] to be shown instead of it.
TAIL_TOLERANCE_EUR = 0.005
# Prices closer than this [ct/kWh] do not differ.
FLAT_PRICE = 1e-9
# The times in ms a date can be made of (1970 to the end of the year 9998, so that every zone can name its local day); a sample outside is not a time.
MAX_TIME_MS = 253_370_764_799_000

# Parts of the objective in the order they are shown: (key at EOS, sign in the sum, id of the line). A credit is
# subtracted, a surcharge added. The balance and the surcharges are costs, the value of the battery and of the
# vehicle are credits (the value of the battery can be negative where the outlook costs more than the charge saves).
COST_PARTS = (
    ('balance_eur', 1, 'balance'),
    ('terminal_value_eur', -1, 'terminal'),
    ('vehicle_value_eur', -1, 'vehicle_value'),
    ('heat_terminal_eur', 1, 'heat_terminal'),
    ('vehicle_target_penalty_eur', 1, 'vehicle_target'),
    ('full_charge_penalty_eur', 1, 'full_charge'),
    ('reserve_penalty_eur', 1, 'reserve'),
    ('ac_break_even_penalty_eur', 1, 'break_even'),
    ('import_limit_penalty_eur', 1, 'import_limit'),
    ('comfort_penalty_eur', 1, 'comfort'),
    ('protection_penalty_eur', 1, 'protection'),
)
TERMINAL_KEY = 'terminal_value_eur'
TOTAL_KEY = 'total_eur'


def clean(value, digits):
    """``value`` rounded half up to ``digits`` decimals, never as negative zero."""
    scale = 10 ** digits
    return floor(value * scale + 0.5) / scale + 0.0


def _ms(value):
    """A time in ms as an int where it is whole."""
    return int(value) if value == int(value) else value


# --- what the charge at the plan end is worth ------------------------------------------------------------------


def _saving_curve(terminal):
    """The worth over the charge: (kWh, EUR) per breakpoint, relative to the first point (the empty battery).

    The value curve of EOS includes the cost of the power in the outlook after the plan end, so its level means
    nothing on its own: only the difference between a charge and an empty battery is a worth. None for a curve that
    does not hold together.
    """
    curve = terminal.get('curve') if isinstance(terminal, dict) else None
    curve = curve if isinstance(curve, dict) else {}
    energy, value = curve.get('energy_wh'), curve.get('value_euro')
    if not isinstance(energy, list) or not isinstance(value, list) or len(energy) < 2 or len(value) != len(energy):
        return None
    numbers = [(number(wh), number(euro)) for wh, euro in zip(energy, value)]
    if any(wh is None or euro is None for wh, euro in numbers):
        return None
    base = numbers[0][1]
    points = [(wh / KWH_WH, euro - base) for wh, euro in numbers]
    return points if all(after[0] >= before[0] for before, after in zip(points, points[1:])) else None


def _worth_at(points, kwh):
    """The worth at a charge, interpolated between the breakpoints; beyond the ends of the curve the nearest end."""
    if kwh <= points[0][0]:
        return points[0][1]
    if kwh >= points[-1][0]:
        return points[-1][1]
    for (from_kwh, from_euro), (to_kwh, to_euro) in zip(points, points[1:]):
        if kwh > to_kwh:
            continue
        width = to_kwh - from_kwh
        return from_euro + (to_euro - from_euro) * (kwh - from_kwh) / width if width > 0 else to_euro
    return points[-1][1]


def _slope_ct(points, low, high):
    """The worth per kWh between two charges [ct/kWh]."""
    return (_worth_at(points, high) - _worth_at(points, low)) / (high - low) * 100


def _falls(points):
    """Whether the worth per kWh clearly falls from the empty to the full battery.

    It is read over windows of at least one kWh (a quarter of the curve for a large battery), so the steps of the
    grid do not decide it.
    """
    span = points[-1][0] - points[0][0]
    if span <= 0:
        return False
    window = min(max(SMOOTH_KWH, span / 4), span / 2)
    first, last = points[0][0], points[-1][0]
    return _slope_ct(points, first, first + window) - _slope_ct(points, last - window, last) > FALL_CT_PER_KWH


def saving(terminal):
    """What the charge the plan leaves in the battery saves against an empty battery; None where it saves nothing.

    ``kwh`` is the charge at the plan end, ``worth_euro`` its savings (read at the end of the curve where the
    charge is beyond it), ``average_ct_per_kwh`` the savings per kWh of that charge, ``falls`` whether every
    further kWh is worth clearly less, and ``curve`` the savings over the charge for the diagram.
    """
    points = _saving_curve(terminal)
    left = number(terminal.get('battery_energy_wh')) if isinstance(terminal, dict) else None
    if points is None or left is None or points[-1][0] <= points[0][0]:
        return None
    kwh = left / KWH_WH
    at = min(max(kwh, points[0][0]), points[-1][0])
    worth = _worth_at(points, at)
    if not worth >= MIN_WORTH_EUR or at <= points[0][0]:
        return None
    return {'kwh': kwh, 'worth_euro': worth, 'average_ct_per_kwh': worth * 100 / (at - points[0][0]),
            'falls': _falls(points), 'curve': [[kwh_, euro] for kwh_, euro in points]}


# --- what the plan cost is made of -------------------------------------------------------------------------------


def _split(tail, credit):
    """The credit for the battery as the power of the outlook and the charge at its end; None where they do not explain it.

    Where the planning looked ahead the two parts add up to the credit. Without an outlook (a fixed price) both
    are 0 and do not.
    """
    if not isinstance(tail, dict):
        return None
    operating, continuation, end = (number(tail.get(key)) for key in ('operating_euro', 'continuation_euro', 'end_hour'))
    if operating is None or continuation is None or end is None:
        return None
    return (operating, continuation, end) if abs(operating + continuation - credit) <= TAIL_TOLERANCE_EUR else None


def cost(plan):
    """The cost split of the plan: signed lines as they add into the sum, and the sum; None without parts.

    A cost is positive, a credit negative. Where the planning looked ahead the credit for the battery is split into
    the power of the outlook after the plan end and the value of the charge at its end, so no credit appears as a
    cost; otherwise it is one line. A part that rounds to 0.00 is left out, and what EOS adds that the panel has no
    line for stays visible as ``other``, so the lines add up to the sum.
    """
    parts = plan.get('objective') if isinstance(plan, dict) else None
    if not isinstance(parts, dict):
        return None
    lines = []

    def add(line, amount, **extra):
        if clean(amount, 2) != 0:
            lines.append({'id': line, 'amount_euro': amount, **extra})

    known = 0.0
    for key, sign, line in COST_PARTS:
        value = number(parts.get(key))
        if value is None:
            continue
        known += sign * value
        split = _split(plan.get('tail'), value) if key == TERMINAL_KEY else None
        if split:
            add('tail_operating', -split[0], hours=split[2])
            add('tail_continuation', -split[1])
        else:
            add(line, sign * value)
    total = number(parts.get(TOTAL_KEY))
    if total is not None:
        add('other', total - known)
    return {'lines': lines, 'total_euro': total} if lines else None


def plan_facts(plan):
    """The facts about the plan from the normalised answer of the optimizer; None without any."""
    if not isinstance(plan, dict):
        return None
    facts = {'saving': saving(plan.get('terminal')), 'cost': cost(plan)}
    return facts if any(facts.values()) else None


# --- the price: levels, the cheapest stretch and the price as days by hours --------------------------------------


def _points(values):
    """The ``[time in ms, value]`` samples of a series that hold a time and a finite number, in their order."""
    samples = []
    for item in values if isinstance(values, list) else ():
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            time, value = number(item[0]), number(item[1])
            if time is not None and 0 <= time <= MAX_TIME_MS and value is not None:
                samples.append((time, value))
    return samples


def _zone(name, fallback):
    """The time zone of the location; the configured one where EOS names none or an unknown one."""
    try:
        return ZoneInfo(name) if isinstance(name, str) and name else fallback
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return fallback


def _local(zone, time):
    """The local date, the local hour and whether it is the second time that hour happens (the clocks went back)."""
    local = datetime.fromtimestamp(time / 1000, zone)
    return local.date().isoformat(), local.hour, bool(local.fold)


def hourly_means(samples, origin):
    """The samples of each full hour as one sample with their mean; the time is the start of the hour.

    The hours are counted from ``origin`` (a local midnight), so a zone with a 30 or 45 minute offset keeps its own
    hours.
    """
    hours = {}
    for time, value in samples:
        hour = origin + floor((time - origin) / HOUR_MS) * HOUR_MS
        known = hours.get(hour)
        if known:
            known[0] += value
            known[1] += 1
        else:
            hours[hour] = [value, 1]
    return [(hour, total / count) for hour, (total, count) in sorted(hours.items())]


def terciles(values):
    """The two limits that split the values into thirds: up to ``low`` the lower, from ``high`` on the upper third.

    None when there are fewer than three values or they do not differ.
    """
    ordered = sorted(value for value in values if isfinite(value))
    if len(ordered) < 3 or ordered[-1] - ordered[0] < FLAT_PRICE:
        return None

    def at(share):
        position = (len(ordered) - 1) * share
        index = floor(position)
        below = ordered[index]
        above = ordered[index + 1] if index + 1 < len(ordered) else below
        return below + (above - below) * (position - index)

    return {'low': at(1 / 3), 'high': at(2 / 3)}


def level_of(value, limits):
    """``low`` up to the lower limit, ``high`` from the upper limit on, ``mid`` between them."""
    return 'low' if value <= limits['low'] else 'high' if value >= limits['high'] else 'mid'


def _extreme(samples, largest):
    """The highest or the lowest sample, the earliest one when several are equal; None without samples."""
    found = None
    for sample in samples:
        if found is None or (sample[1] > found[1] if largest else sample[1] < found[1]):
            found = sample
    return found


def _sample_at(samples, time, step):
    """The sample whose interval ``[time, time + step)`` holds ``time``; None if there is none."""
    found = None
    for sample in samples:
        if sample[0] > time:
            break
        found = sample
    return found if found is not None and time - found[0] < step else None


def _cheapest(upcoming, lowest, limits, zone):
    """The cheapest stretch ahead around the lowest hour; None without a time zone.

    The stretch is the run of hours around the lowest price that belong to the lower third (without levels, the
    hours at the lowest price), within the local day of that price. ``from`` and ``until`` are times in ms,
    ``low`` and ``high`` the lowest and the highest price in the run.
    """
    if zone is None:
        return None
    limit = limits['low'] if limits else lowest[1]
    day = _local(zone, lowest[0])[0]

    def cheap(position):
        return 0 <= position < len(upcoming) and upcoming[position][1] <= limit and _local(zone, upcoming[position][0])[0] == day

    def contiguous(first, last):
        return upcoming[last][0] - upcoming[first][0] == (last - first) * HOUR_MS

    first = last = upcoming.index(lowest)
    while first > 0 and cheap(first - 1) and contiguous(first - 1, first):
        first -= 1
    while cheap(last + 1) and contiguous(last, last + 1):
        last += 1
    run = upcoming[first:last + 1]
    begin = run[0][0]
    values = [value for _, value in run]
    return {'from': _ms(begin), 'until': _ms(begin + len(run) * HOUR_MS), 'low': min(values), 'high': max(values)}


def _heat(samples, zone, estimated_from):
    """The price of every local hour as days by hours: the mean of its samples, its shade (0 for the cheapest
    hour shown, 1 for the dearest), whether it is the cheapest of its day, whether it is estimated and whether the
    hour happens twice that day.

    Hours after the published prices are estimates. When the clocks go back, the hour that happens twice is one cell
    with the mean of both (``repeated``); when they go forward, the hour that is skipped has no cell. None without
    samples or a time zone.
    """
    if not samples or zone is None:
        return None
    sums = {}
    for time, value in samples:
        day, hour, second = _local(zone, time)
        known = sums.get((day, hour))
        if known:
            known[0] += value
            known[1] += 1
            known[3].add(second)
        else:
            sums[(day, hour)] = [value, 1, time, {second}]
    means = {key: total / count for key, (total, count, _, _) in sums.items()}
    low, high = min(means.values()), max(means.values())
    rows = []
    for day in dict.fromkeys(day for day, _ in sums):
        hours = [key for key in sums if key[0] == day]
        cheapest = min(means[key] for key in hours)
        cells = [None] * 24
        for key in hours:
            time = sums[key][2]
            value = means[key]
            cells[key[1]] = {'time': _ms(time), 'value': value, 'level': (value - low) / (high - low) if high > low else 0.5,
                             'cheapest': value == cheapest, 'estimated': time >= estimated_from,
                             'repeated': len(sums[key][3]) == 2}
        rows.append({'day': day, 'time': _ms(min(sums[key][2] for key in hours)), 'cells': cells})
    return {'low': low, 'high': high, 'rows': rows}


def _window(price, today, start, end, generated, back, zone):
    """The price facts for the hours from ``back`` days before today on; None without hours."""
    begin = max(start, today - back * DAY_MS)
    samples = [sample for key in ('price', 'estimate_beyond_horizon') for sample in _points(price.get(key))
               if begin <= sample[0] < end]
    hours = hourly_means(samples, today)
    if not hours:
        return None
    limits = terciles([value for _, value in hours])
    # The price now: the one EOS names, else the mean of the hour that holds the time of the overview.
    now = number(price.get('now'))
    if now is None:
        sample = _sample_at(hours, generated, HOUR_MS)
        now = sample[1] if sample else None
    upcoming = [hour for hour in hours if hour[0] + HOUR_MS > generated]
    # The lowest and the highest hour ahead; where they are the same price it does not change.
    lowest, highest = _extreme(upcoming, False), _extreme(upcoming, True)
    varies = lowest is not None and highest is not None and highest[1] != lowest[1]
    estimated = number(price.get('estimated_from'))
    return {
        'limits': limits,
        'hours': [[_ms(time), value, level_of(value, limits) if limits else None] for time, value in hours],
        'now': {'value': now, 'level': level_of(now, limits) if limits else None} if now is not None else None,
        'cheapest': _cheapest(upcoming, lowest, limits, zone) if varies else None,
        'flat': lowest[1] if lowest is not None and not varies else None,
        'lowest': [_ms(lowest[0]), lowest[1]] if varies else None,
        'highest': [_ms(highest[0]), highest[1]] if varies else None,
        'heat': _heat(samples, zone, inf if estimated is None else estimated),
    }


def price_facts(overview, fallback_zone=None):
    """The price facts of the overview for each window of past days the panel offers, keyed by the number of days.

    A window without price hours has None; the whole answer is None without a price section. ``fallback_zone`` is
    the zone of the installation, used where the overview names none.
    """
    price = overview.get('price') if isinstance(overview, dict) else None
    if not isinstance(price, dict):
        return None
    today, start, end, generated = (number(overview.get(key)) for key in ('today', 'start', 'end', 'generated_at'))
    if today is None or start is None or end is None or generated is None:
        return None
    zone = _zone(overview.get('timezone'), fallback_zone)
    return {str(days): _window(price, today, start, end, generated, days, zone) for days in PAST_DAYS}
