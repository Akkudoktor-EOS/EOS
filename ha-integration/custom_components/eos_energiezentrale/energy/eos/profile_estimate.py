"""The efficiency curve EOS derives from one known efficiency of a device, estimated for the characteristic map editor.

A device may carry one known efficiency per direction (``profile_adjustment.charge_efficiency`` and the like). EOS
applies it in one of two ways, decided by the profile document:

* ``scale_efficiency_curves`` is true: the losses of the profile curve are scaled so that the curve gives exactly this
  efficiency at the maximum power of the device, before any temporary derating. The shape stays, the values change.
* otherwise (also every EOS that does not know the field): the value replaces the curve, constant at every power.

This module repeats that rule, so that the editor can show the curve before anything is saved. It mirrors
``PrecomputedCurve.with_efficiency_at`` and ``PrecomputedCurve.lookup`` (``devices/profile/profilecurve.py``),
``_device_efficiency_curves`` (``devices/settings/batteryresolution.py``) and ``_adjusted_profile_values``
(``devices/settings/inverterresolution.py``) of EOS. The power a battery is fitted at is the one EOS reports for the
device (``effective_max_charge_power_w``, evaluated at 25 degC and 50 % SoC like the fit); the limit maps of a draft are
not evaluated again, so changed limits show in the estimate once they are saved. Pure functions without network access.
"""
from bisect import bisect_left, bisect_right

# The axis field of each curve of a profile document; the values are always ``efficiency``.
CURVE_AXES = {'charge_efficiency': 'c_rate', 'discharge_efficiency': 'c_rate',
              'dc_to_ac_efficiency': 'load_fraction', 'ac_to_dc_efficiency': 'load_fraction'}
# The known efficiencies of a device by device type; each is named like the curve it belongs to.
SINGLE_VALUES = {'battery': ('charge_efficiency', 'discharge_efficiency'),
                 'electric_vehicle': ('charge_efficiency', 'discharge_efficiency'),
                 'inverter': ('dc_to_ac_efficiency', 'ac_to_dc_efficiency')}
# Of an inverter, 0 for the AC to DC direction switches AC charging off; no other value may be 0.
ZERO_ALLOWED = ('ac_to_dc_efficiency',)
# What an estimate can be: the curve with scaled losses, a constant, AC charging off, a device curve that takes
# precedence (inverter DC to AC) or no way to tell (a capacity or power is missing).
MODES = ('scaled', 'constant', 'off', 'replaced', 'unknown')


def edited_efficiencies(device_type, base, document):
    """The directions whose efficiency curve differs between ``base`` and ``document``, named like their known efficiency.

    Args:
        device_type: ``battery``, ``electric_vehicle`` or ``inverter``; any other type has no efficiency curve here.
        base: The profile document the edit started from.
        document: The document that is about to be saved.
    """
    return [key for key in SINGLE_VALUES.get(device_type, ()) if document.get(key) != base.get(key)]


def keeps_value(key, value):
    """A value of 0 for the AC to DC direction is the switch for AC charging, not an efficiency: no curve edit removes it."""
    return key in ZERO_ALLOWED and value == 0


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float('inf')


def _positive(value):
    return float(value) if _is_number(value) and value > 0 else None


def curve_points(document, key):
    """``(x, y, interpolation, out_of_range)`` of a curve of the document, or None if it is not a usable curve."""
    curve = document.get(key) if isinstance(document, dict) else None
    if not isinstance(curve, dict):
        return None
    xs, ys = curve.get(CURVE_AXES[key]), curve.get('efficiency')
    if not isinstance(xs, list) or not isinstance(ys, list) or len(xs) != len(ys) or len(xs) < 2:
        return None
    if not all(_is_number(value) for value in xs + ys):
        return None
    if any(right <= left for left, right in zip(xs, xs[1:])) or any(not 0 < value <= 1 for value in ys):
        return None
    return [float(value) for value in xs], [float(value) for value in ys], curve.get('interpolation', 'linear'), curve.get('out_of_range_behavior', 'clamp_to_nearest')


def lookup(points, query):
    """The value of a curve at ``query``, or None where EOS gives none (``PrecomputedCurve.lookup``)."""
    xs, ys, interpolation, out_of_range = points
    if query < xs[0] or query > xs[-1]:
        if out_of_range == 'reject':
            return None
        return ys[0] if query < xs[0] else ys[-1]
    if interpolation == 'none':
        index = bisect_left(xs, query)
        return ys[index] if index < len(xs) and xs[index] == query else None
    if interpolation == 'nearest':
        return ys[bisect_left([(left + right) / 2.0 for left, right in zip(xs, xs[1:])], query)]
    if query == xs[-1]:
        return ys[-1]
    index = bisect_right(xs, query) - 1
    slope = (ys[index + 1] - ys[index]) / (xs[index + 1] - xs[index])
    return slope * query + (ys[index] - slope * xs[index])


def fitted(points, reference, efficiency):
    """The values of the curve with its losses scaled to give ``efficiency`` at ``reference``; None if EOS uses a constant.

    This is ``PrecomputedCurve.with_efficiency_at``: all losses are multiplied by one factor, so the relative shape
    stays and the efficiency stays at most one. A lossless point, a missing point or a result outside (0, 1] cannot
    be scaled; EOS then uses the known efficiency as a constant.
    """
    base = lookup(points, reference)
    if reference > 0 and base is not None and 0.0 < base < 1.0:
        factor = (1.0 - efficiency) / (1.0 - base)
        values = [1.0 - factor * (1.0 - value) for value in points[1]]
        if all(0.0 < value <= 1.0 for value in values):
            return values, base, factor
    return None


def battery_reference(key, document, row):
    """The C-rate over the reference capacity at which EOS fits the curve: the maximum power of the direction."""
    effective = row.get('effective') or {}
    capacity = _positive(document.get('efficiency_reference_capacity_wh')) or _positive(effective.get('nominal_capacity_wh'))
    power = effective.get('max_charge_power_w' if key == 'charge_efficiency' else 'max_discharge_power_w')
    if capacity is None or not _is_number(power) or power < 0:
        return None
    return power / capacity


def _inverter_reference(key, document, row):
    """The load fraction of the nominal power at which EOS fits the curve (installed limits, before derating)."""
    adjustment = row.get('adjustment') or {}
    nominal = _positive(adjustment.get('nominal_power_w')) or _positive(document.get('nominal_power_w'))
    if nominal is None:
        return None
    output = min(nominal, _positive(adjustment.get('max_power_w')) or nominal)
    if key == 'dc_to_ac_efficiency':
        return output / nominal
    limits = [output] + [value for value in (document.get('max_ac_charge_power_w'), adjustment.get('max_ac_charge_power_w')) if _is_number(value)]
    return min(limits) / nominal


# What a person may enter as a known efficiency: 100 % would mean a direction without any loss, which does not exist.
MAX_ENTERED_EFFICIENCY = 0.999


def valid_value(key, value, entered=False):
    """Whether ``value`` can be a known efficiency of this direction: in (0, 1], 0 only to switch AC charging off.

    A value that is already stored may be 1 (EOS 0.4.1 migrations write it); one that is entered, at most ``MAX_ENTERED_EFFICIENCY``.
    """
    if not _is_number(value):
        return False
    return 0 < value <= (MAX_ENTERED_EFFICIENCY if entered else 1) or (value == 0 and key in ZERO_ALLOWED)


def estimate(device_type, row, document, values, cleared=()):
    """The curve each known efficiency leads to: ``{key: {'mode': ..., ...}}``.

    Args:
        device_type: ``battery``, ``electric_vehicle`` or ``inverter``.
        row: The device (``profile_maps.device_rows``): what EOS resolved for it and its adjustments.
        document: The profile document, the edited draft or the stored one.
        values: The known efficiencies in force, as fractions by curve key; a missing or None entry has no estimate.
        cleared: Device values that are removed with the next save (only a device curve matters here).

    Returns:
        By curve key: ``{'mode': 'scaled', 'x', 'y', 'reference', 'base', 'factor'}`` (the same breakpoints as the profile
        curve with the scaled values; ``reference`` is where the value applies, ``base`` the profile value there),
        ``{'mode': 'constant', 'value'}`` (``fallback`` is true where EOS had to give up scaling), ``{'mode': 'off'}``,
        ``{'mode': 'replaced'}`` or ``{'mode': 'unknown'}``. A direction without a usable curve has no entry.
    """
    result = {}
    device_curve = (row.get('overrides') or {}).get('dc_to_ac_efficiency_curve') is not None and 'dc_to_ac_efficiency_curve' not in cleared
    for key in SINGLE_VALUES.get(device_type, ()):
        value = values.get(key) if isinstance(values, dict) else None
        if not valid_value(key, value):
            continue
        points = curve_points(document, key)
        if points is None:
            continue
        if value == 0:
            result[key] = {'mode': 'off'}
        elif key == 'dc_to_ac_efficiency' and device_curve:
            result[key] = {'mode': 'replaced'}
        elif document.get('scale_efficiency_curves') is not True:
            result[key] = {'mode': 'constant', 'value': float(value), 'fallback': False}
        else:
            reference = (_inverter_reference if device_type == 'inverter' else battery_reference)(key, document, row)
            scaled = None if reference is None else fitted(points, reference, float(value))
            if reference is None:
                result[key] = {'mode': 'unknown'}
            elif scaled is None:
                result[key] = {'mode': 'constant', 'value': float(value), 'fallback': True}
            else:
                result[key] = {'mode': 'scaled', 'x': points[0], 'y': scaled[0], 'reference': reference, 'base': scaled[1], 'factor': scaled[2]}
    return result
