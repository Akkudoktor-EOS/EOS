"""The efficiency curves of a device as the characteristic map editor shows them.

Each direction (charging, discharging, DC to AC, AC to DC) is one physical loss model (``profile_loss``). The view fits it to
what EOS really uses for the device, so that a person sees one curve, the five handles that move it, the three values it
consists of and the facts that follow: the stored curve of the profile, with the known efficiency of the device applied by
the rule of EOS (``profile_estimate``), or the points or the three values the person just entered. Pure functions.
"""
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from .profile_estimate import CURVE_AXES, SINGLE_VALUES, battery_reference, curve_points, estimate, valid_value
from .profile_loss import (
    Fit, Loss, facts, fit_loss, handle_loads, is_lossless, loss_from_shown, sample_curve, start_loss, usable_points, values_shown)

# The limit map that tells whether a battery direction exists at all (a vehicle that cannot discharge has an all-zero map).
LIMIT_MAPS = {'charge_efficiency': 'charge_limit_crate', 'discharge_efficiency': 'discharge_limit_crate'}
# The values of the handles are rounded like the stored curve.
Y_DIGITS = 6
# The highest C-rate a stored battery curve may reach and still define the axis; above it (a flat profile ends at 1000 C) the devices count.
MAX_UNKNOWN_C_RATE = 3.0


def _positive(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and 0 < value < float('inf') else None


def is_battery(key: str) -> bool:
    """A curve of a battery or vehicle has the C-rate as its axis; one of an inverter or charger the load fraction."""
    return CURVE_AXES[key] == 'c_rate'


def power_scale(device_type: str, document: Mapping[str, Any], row: Mapping[str, Any]) -> float | None:
    """The watt that one unit of the axis stands for: the rated power of an inverter, the reference capacity of a battery."""
    effective = row.get('effective') or {}
    adjustment = row.get('adjustment') or {}
    if device_type == 'inverter':
        return _positive(effective.get('nominal_power_w')) or _positive(adjustment.get('nominal_power_w')) or _positive(document.get('nominal_power_w'))
    return _positive(document.get('efficiency_reference_capacity_wh')) or _positive(effective.get('nominal_capacity_wh'))


def axis_end(key: str, document: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], stored_last: float) -> float:
    """The highest load of the axis a curve is drawn and stored on.

    A converter: the last stored load fraction. A battery: the highest C-rate any device that uses the curve really reaches
    (its maximum charge or discharge power over its capacity), so that the shape of the curve lies where the devices work and
    not at the 1000 C of a flat profile. A last stored point up to ``MAX_UNKNOWN_C_RATE`` is kept in the picture (the axis
    ends at the higher of the two); one above it is not (a flat profile): then the real C-rate counts, and without any
    device value ``MAX_UNKNOWN_C_RATE``.
    """
    if not is_battery(key):
        return stored_last
    rates = [rate for rate in (battery_reference(key, document, row) for row in rows) if rate is not None and rate > 0]
    real = max(rates) if rates else None
    if stored_last <= MAX_UNKNOWN_C_RATE:
        return max(real or 0.0, stored_last)
    return real if real is not None else MAX_UNKNOWN_C_RATE


def unused(document: Mapping[str, Any], key: str) -> bool:
    """A battery direction its limit map forbids everywhere (a vehicle that only charges): there is no curve to edit."""
    limit = document.get(LIMIT_MAPS.get(key, ''))
    values = limit.get('values') if isinstance(limit, dict) else None
    flat = [item for line in values for item in (line if isinstance(line, list) else [None])] if isinstance(values, list) else []
    return bool(flat) and all(isinstance(item, (int, float)) and not isinstance(item, bool) and item == 0 for item in flat)


def known_values(device_type: str, row: Mapping[str, Any]) -> dict[str, float]:
    """The known efficiencies of the device in force, by curve key."""
    overrides = row.get('overrides') or {}
    return {key: float(overrides[key]) for key in SINGLE_VALUES.get(device_type, ())
            if isinstance(overrides.get(key), (int, float)) and not isinstance(overrides.get(key), bool)}


def _description(loss: Loss) -> str:
    return (f'Loss model fitted in the Energiezentrale editor: efficiency = x / (x + a + b*x + c*x^2) with '
            f'a = {loss.a:.6g}, b = {loss.b:.6g}, c = {loss.c:.6g}.')


def _effective(device_type: str, key: str, document: Mapping[str, Any], row: Mapping[str, Any], value: float | None,
               cleared: Collection[str], loads: list[float]) -> tuple[str, list[tuple[float, float]], str | None]:
    """What EOS uses for the device before any edit: ``(source, points, how the known efficiency applies)``.

    The source is ``stored`` (the profile curve), ``scaled`` (its losses scaled to the known efficiency), ``constant``
    (the known efficiency for every power), ``device`` (an own curve of the device takes precedence) or ``off`` (AC charging
    switched off). The last element is the mode of the known efficiency, None while none is in force.
    """
    stored = curve_points(document, key)
    xs, ys = stored[0], stored[1]  # type: ignore[index]
    if device_type == 'inverter' and key == 'dc_to_ac_efficiency':
        curve = (row.get('overrides') or {}).get('dc_to_ac_efficiency_curve')
        if isinstance(curve, list) and 'dc_to_ac_efficiency_curve' not in cleared:
            return 'device', usable_points([(item[0], item[1]) for item in curve if isinstance(item, (list, tuple)) and len(item) == 2]), 'replaced'
    entry = estimate(device_type, row, document, {key: value}, cleared).get(key) if value is not None and valid_value(key, value) else None
    if entry is None:
        return 'stored', list(zip(xs, ys)), None
    if entry['mode'] == 'off':
        return 'off', [], 'off'
    if entry['mode'] == 'scaled':
        return 'scaled', list(zip(entry['x'], entry['y'])), 'scaled'
    if entry['mode'] == 'constant':
        return 'constant', [(load, entry['value']) for load in loads], 'fallback' if entry.get('fallback') else 'constant'
    return 'stored', list(zip(xs, ys)), entry['mode']


def curve_view(device_type: str, key: str, document: Mapping[str, Any], row: Mapping[str, Any], value: float | None = None,
               cleared: Collection[str] = (), points: list[tuple[float, float]] | None = None,
               shown: Mapping[str, float] | None = None, peers: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """One direction of a device as the editor shows it.

    Args:
        device_type: ``battery``, ``electric_vehicle`` or ``inverter``.
        key: The curve: ``charge_efficiency``, ``discharge_efficiency``, ``dc_to_ac_efficiency`` or ``ac_to_dc_efficiency``.
        document: The profile document (the draft): it holds the stored curve, and where a curve ends and which power
            the axis stands for.
        row: The device (``profile_maps.device_rows``).
        value: The known efficiency of the device in force for this direction (a fraction), if any. It only matters
            while the curve is not edited: a drawn curve applies as drawn.
        cleared: Device values that are removed with the next save.
        points: The handles after a drag, ``(x, efficiency)``: the curve is fitted to them.
        shown: The three values a person typed (``idle``, ``proportional``, ``full``, in the units the view names): the
            curve is exactly that model.
        peers: The other devices that use the same profile. The axis of a battery curve ends at the highest C-rate any of
            them (and the device itself) reaches.

    Returns:
        A dict with ``mode``: ``fitted`` (and the curve, the handles, the dots of the points it was fitted to, the three
        values, the facts and the deviation), ``few`` (fewer than three distinct loads: no fit; ``start`` holds the values to
        start from, derived from the stored efficiency), ``lossless`` (the curve has no loss at all; ``start`` as for ``few``),
        ``off`` (AC charging is switched off), ``unused`` (the device cannot do this direction) or ``invalid`` (the document
        holds no usable curve).
    """
    battery = is_battery(key)
    if battery and unused(document, key):
        return {'key': key, 'mode': 'unused'}
    stored = curve_points(document, key)
    if stored is None or stored[0][-1] <= 0:
        return {'key': key, 'mode': 'invalid'}
    rows = [row, *(peer for peer in peers if (peer.get('type'), peer.get('id')) != (row.get('type'), row.get('id')))]
    last = axis_end(key, document, rows, stored[0][-1])
    scale_w = power_scale(device_type, document, row)
    loads = handle_loads(battery, last)
    known: str | None = None
    dots: list[tuple[float, float]] | None = None
    ignored: list[float] = []
    basis: list[tuple[float, float]] = list(zip(stored[0], stored[1]))
    fit: Fit | None
    if shown is not None:
        loss = loss_from_shown(shown['idle'], shown['proportional'], shown['full'], battery, last, scale_w)
        fit, source = Fit(loss, 0.0, 0.0, 0), 'typed'
    elif points is not None:
        fit, source = fit_loss(points), 'handles'
        basis = points
    else:
        source, effective, known = _effective(device_type, key, document, row, value, cleared, loads)
        if source == 'off':
            return {'key': key, 'mode': 'off'}
        fit, basis = fit_loss(effective), effective
        # The known efficiency alone gives no stored points: the dots would be made up. Points at a load of zero or below are not used.
        dots = usable_points(effective) if source != 'constant' else None
        ignored = [x for x, _ in effective if x <= 0] if source != 'constant' else []
    if fit is None or is_lossless(fit.loss):
        mode = 'few' if fit is None else 'lossless'
        return {'key': key, 'mode': mode, 'known': known, 'start': values_shown(start_loss(basis), battery, last, scale_w)}
    loss = fit.loss
    first = min((x for x in stored[0] if x > 0), default=None)
    xs, ys = sample_curve(loss, battery, last, first)
    deviation, worst = (fit.deviation_pp, fit.worst_x) if shown is None else (None, None)
    return {
        'key': key, 'mode': 'fitted', 'source': source, 'known': known, 'battery': battery, 'last': last, 'scale_w': scale_w,
        'loss': {'a': loss.a, 'b': loss.b, 'c': loss.c},
        'shown': values_shown(loss, battery, last, scale_w),
        'curve': {'x': xs, 'y': ys},
        'handles': [{'x': load, 'y': round(loss.efficiency(load), Y_DIGITS)} for load in loads],
        'dots': [{'x': x, 'y': y} for x, y in dots] if dots is not None else None,
        'ignored': ignored,
        'deviation_pp': deviation, 'worst_x': worst,
        'facts': facts(loss, battery, last),
        'description': _description(loss),
    }


def curve_views(device_type: str, document: Mapping[str, Any], row: Mapping[str, Any], values: Mapping[str, float] | None = None,
                cleared: Collection[str] = (), peers: Sequence[Mapping[str, Any]] = ()) -> dict[str, dict[str, Any]]:
    """The views of every direction of the device, with the known efficiencies in ``values`` applied."""
    known = values if values is not None else known_values(device_type, row)
    return {key: curve_view(device_type, key, document, row, known.get(key), cleared, peers=peers) for key in SINGLE_VALUES.get(device_type, ())}


def standard_curves(device_type: str, document: Mapping[str, Any], row: Mapping[str, Any],
                    peers: Sequence[Mapping[str, Any]] = ()) -> dict[str, dict[str, list[float]]]:
    """The curves of a standard profile as the model draws them: no known efficiency and no own curve of the device."""
    plain = {**row, 'overrides': {}}
    views = curve_views(device_type, document, plain, {}, peers=peers)
    return {key: view['curve'] for key, view in views.items() if view['mode'] == 'fitted'}
