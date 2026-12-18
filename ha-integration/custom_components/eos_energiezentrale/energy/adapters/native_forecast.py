"""Forecast rows from the native answers of the EOS optimizer OHMRAKEL42 (EOS 0.4.0rc4 and newer).

Unlike the GENETIC compatibility format they cover any number of batteries and vehicles, carry
absolute slot times and describe plans with a partial discharge limit. No network access here.
"""
from datetime import timedelta
import re

from ..sdk.values import instant, number

ALGORITHM = 'OHMRAKEL42'
# A plan is used for an hour after its generation (see model.domain.current_instruction).
MAX_AGE = timedelta(hours=1)
FORECAST_HOURS = 72
# Raw prediction points hold until the next one, the last one for its usual distance, and no
# point longer than this; a longer gap stays unknown.
OUTLOOK_HOLD = timedelta(hours=1)
# Prediction key -> (row field, factor to its unit). Beyond the planned slots only these are known.
OUTLOOK = {'pvforecast_ac_power': ('solar', 1), 'loadforecast_power_w': ('house_total', 1),
           'elecprice_marketprice_wh': ('price', 100000)}


def is_native(solution):
    return isinstance(solution, dict) and solution.get('algorithm') == ALGORITHM


def frame(solution, name):
    """Slots of a data frame of the general solution by instant; invalid times are left out."""
    block = solution.get(name)
    data = block.get('data') if isinstance(block, dict) else None
    rows = {}
    for stamp, values in (data.items() if isinstance(data, dict) else ()):
        when = instant(stamp)
        if when is not None and isinstance(values, dict):
            rows[when] = values
    return rows


def percent(value):
    """State of charge in percent from the EOS factor; None outside 0-1."""
    value = number(value)
    return min(100, max(0, value * 100)) if value is not None and -1e-6 <= value <= 1 + 1e-6 else None


def storage_limits(solution, resource):
    """Figures EOS planned a storage with; empty when unknown."""
    native = solution.get('native') if is_native(solution) else None
    limits = native.get('storage_limits') if isinstance(native, dict) else None
    storage = limits.get(resource) if isinstance(limits, dict) else None
    return storage if isinstance(storage, dict) else {}


def planned_discharge_w(solution, resource):
    """Discharge power behind the planned share of a storage; None when unknown."""
    power = number(storage_limits(solution, resource).get('max_discharge_power_w'))
    return power if power is not None and power > 0 else None


def planned_charge_w(solution, resource):
    """Charging power behind the planned share of a storage or vehicle; None when unknown."""
    power = number(storage_limits(solution, resource).get('max_charge_power_w'))
    return power if power is not None and power > 0 else None


def planned_powers(solution, resource):
    """Powers [W] behind the factors of a native plan, with the id of that plan; empty for other solutions."""
    if not is_native(solution) or not isinstance(solution.get('native'), dict):
        return {}
    ceiling = number(storage_limits(solution, resource).get('max_grid_charge_power_dc_w'))
    return {'plan': solution['native'].get('energy_management_plan_id'),
            'vehicles': {key: planned_charge_w(solution, key) for key in solution['native'].get('vehicle_ids') or []},
            'eos_charge_w': planned_charge_w(solution, resource),
            'eos_discharge_w': planned_discharge_w(solution, resource),
            'eos_grid_charge_w': ceiling if ceiling is not None and ceiling >= 0 else None}


def mean(intervals, start, end):
    """Time-weighted mean of a slot; None unless all of it is known."""
    parts = [((min(stop, end) - max(begin, start)).total_seconds(), value)
             for begin, stop, value in intervals if begin < end and stop > start]
    length = (end - start).total_seconds()
    if sum(seconds for seconds, _ in parts) < length - 1:
        return None
    return sum(seconds * value for seconds, value in parts) / length


def held(points):
    """Sorted (start, end, value) intervals of a raw prediction series."""
    data = points.get('data') if isinstance(points, dict) else None
    known = sorted((when, number(value)) for stamp, value in (data.items() if isinstance(data, dict) else ())
                   if (when := instant(stamp)) is not None)
    times = [when for when, _ in known]
    cadence = times[-1] - times[-2] if len(times) > 1 else OUTLOOK_HOLD
    return [(when, min(when + OUTLOOK_HOLD, times[index + 1] if index + 1 < len(times) else when + cadence), value)
            for index, (when, value) in enumerate(known) if value is not None]


def outlook_rows(outlook, first, last, step):
    """PV, load and price after the planned slots, as far as EOS really predicts them."""
    series = {field: (held(outlook.get(key)), factor) for key, (field, factor) in OUTLOOK.items()}
    rows, start = [], first
    while start <= last:
        row = {'time': start, 'end': start + step}
        for field, (intervals, factor) in series.items():
            value = mean(intervals, start, start + step)
            if value is not None:
                row[field] = value * factor
        if len(row) > 2:
            rows.append(row)
        start += step
    return rows


def native_rows(solution, now, battery=None):
    """Chart rows of the native solution; ``battery`` is the EOS resource shown as the storage.

    Every row carries the curves of all planned vehicles by EOS resource under ``vehicles``.
    """
    native = solution.get('native') if isinstance(solution.get('native'), dict) else {}
    start, generated = instant(native.get('start_datetime')), instant(native.get('generated_at'))
    seconds, fraction = number(native.get('interval_seconds')), number(native.get('first_slot_fraction'))
    if start is None or generated is None or seconds is None or not 60 <= seconds <= 3600:
        raise ValueError('EOS solution is incomplete')
    if start > now or now - generated >= MAX_AGE:
        return []
    step, hours = timedelta(seconds=seconds), seconds / 3600
    fraction = fraction if fraction is not None and 0 < fraction <= 1 else 1
    planned, inputs = frame(solution, 'solution'), frame(solution, 'prediction')
    if start not in planned:
        raise ValueError('EOS solution does not cover its start')
    vehicles = [item for item in native.get('vehicle_ids') or [] if isinstance(item, str)]
    storage = storage_limits(solution, battery)
    capacity, efficiency = number(storage.get('capacity_wh')), number(storage.get('discharging_efficiency'))
    last = now + timedelta(hours=FORECAST_HOURS)

    def rate(value, duration):
        return None if value is None else value / duration

    rows = []
    for when, values in sorted(planned.items()):
        if when + step <= now or when > last:
            continue
        # The run started within slot 0: its planned energy covers only the rest of the slot,
        # while the predictions describe the whole slot.
        duration = hours * fraction if when == start else hours
        known, following = inputs.get(when, {}), planned.get(when + step, {})
        soc, next_soc = (percent(item.get(f'{battery}_soc_factor')) for item in (values, following))
        power = None
        if soc is not None and next_soc is not None and capacity is not None and capacity > 0:
            power = (next_soc - soc) / 100 * capacity / duration
            # The household receives the discharged energy minus the losses.
            if power < 0 and efficiency is not None and 0 < efficiency <= 1:
                power *= efficiency
        imported, exported = number(values.get('grid_consumption_energy_wh')), number(values.get('grid_feedin_energy_wh'))
        price = number(known.get('elec_price_amt_kwh'))
        rows.append({
            'time': max(now, when).isoformat(), 'end': (when + step).isoformat(),
            'solar': rate(number(known.get('pvforecast_ac_energy_wh')), hours),
            'house_total': rate(number(known.get('loadforecast_energy_wh')), hours),
            'price': price * 100 if price is not None else None,
            'grid': (imported - exported) / duration if imported is not None and exported is not None else None,
            'battery': power, 'battery_soc': soc,
            'vehicles': {item: {'car': rate(number(values.get(f'{item}_energy_wh')), duration),
                                'car_soc': percent(values.get(f'{item}_soc_factor'))} for item in vehicles}})
    outlook = solution.get('outlook')
    if isinstance(outlook, dict):
        for row in outlook_rows(outlook, max(planned) + step, last, step):
            if row['end'] > now:
                rows.append({**row, 'time': max(now, row['time']).isoformat(), 'end': row['end'].isoformat()})
    return rows


# The value curve of EOS has about a hundred points; a longer list is not what EOS sends.
MAX_CURVE_POINTS = 1000
MAX_OBJECTIVE_PARTS = 30


def _numbers(values):
    """A list of finite numbers as floats; None when it is no list, is too long or holds anything else."""
    if not isinstance(values, list) or len(values) > MAX_CURVE_POINTS:
        return None
    result = [number(value) for value in values]
    return None if None in result else result


def _terminal_value(report):
    """The battery charge at the plan end and the value curve that tells what a charge is worth afterwards.

    ``curve.value_euro`` holds the value of the charge at each breakpoint of ``curve.energy_wh``; it
    includes the cost of the power in the outlook, so only differences between two charges mean
    something. A report without such a curve is of no use for the diagram and is left out.
    """
    curve = report.get('curve') if isinstance(report, dict) else None
    if not isinstance(curve, dict):
        return None
    energy, value = _numbers(curve.get('energy_wh')), _numbers(curve.get('value_euro'))
    left = number(report.get('battery_energy_wh'))
    if (energy is None or value is None or len(energy) < 2 or len(value) != len(energy)
            or energy != sorted(energy) or left is None):
        return None
    return {'battery_energy_wh': left, 'curve': {'energy_wh': energy, 'value_euro': value}}


def _tail(report):
    """How the credit for the battery splits into the power of the outlook and the charge at its end.

    ``tail_operating_euro`` is the (negative) cost of the power between the plan end and ``tail_end_hour``
    and ``continuation_value_euro`` the value of the charge at the end of that outlook; they add up to
    ``credited_euro`` where the planning looked ahead. Without an outlook (a fixed price) both are 0 and
    the panel sees from the sum that they do not explain the credit.
    """
    if not isinstance(report, dict):
        return None
    operating, continuation = number(report.get('tail_operating_euro')), number(report.get('continuation_value_euro'))
    end = number(report.get('tail_end_hour'))
    if operating is None or continuation is None or end is None:
        return None
    return {'operating_euro': operating, 'continuation_euro': continuation, 'end_hour': end}


def plan_value(solution):
    """The worth of the battery left at the plan end and the parts of the objective of a native OHMRAKEL42 answer.

    Returns None without either. The parts are the keys of ``objective`` that hold a number; the panel names
    the ones it knows and sums up the rest. The battery path of the tail and the other curves stay behind: the
    panel does not draw them.
    """
    if not is_native(solution):
        return None
    report = solution.get('terminal_value')
    terminal = _terminal_value(report)
    parts = solution.get('objective')
    objective = {}
    for key, value in (parts.items() if isinstance(parts, dict) else ()):
        if isinstance(key, str) and re.fullmatch(r'[a-z0-9_]{1,60}', key) and number(value) is not None and len(objective) < MAX_OBJECTIVE_PARTS:
            objective[key] = number(value)
    if not terminal and not objective:
        return None
    return {'terminal': terminal, 'tail': _tail(report), 'objective': objective}
