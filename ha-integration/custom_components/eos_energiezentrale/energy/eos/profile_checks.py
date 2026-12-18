"""Physical boundary conditions of the maps that are not a model: the limit maps of a battery and the COP of a heat pump.

The checks only find and name what contradicts physics; they never change a document on their own. A person gets the
warning and one button that makes a limit map consistent (``fix_limit_maps``), and a COP above the Carnot limit is
clamped while it is typed (``check_cop``). Pure functions without network access.

Limit maps (C-rate over temperature rows and state of charge columns):

* every value is zero or positive,
* the value is zero below the lowest and above the highest temperature the profile allows (``hard_cutoffs``),
* over the temperature the limit rises, then falls (one maximum),
* the charge limit does not rise towards a full battery (state of charge from 50 %), the discharge limit does not fall
  towards an empty one (state of charge up to 50 %).

Heat pump COP (outdoor temperature rows, delivery temperature columns): ``1 < COP <= COP_Carnot`` with
``COP_Carnot = T_delivery / (T_delivery - T_outdoor)`` in kelvin, rising with the outdoor temperature and falling with
the delivery temperature.
"""
from collections.abc import Mapping, Sequence
from copy import deepcopy
from math import floor
from typing import Any

LIMIT_MAPS = ('charge_limit_crate', 'discharge_limit_crate')
# The state of charge that divides the lower from the upper part of a limit map.
SOC_SPLIT = 50.0
EPSILON = 1e-9
KELVIN = 273.15
MAX_ISSUES = 20


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float('inf')


def _limit_grid(document: Mapping[str, Any], name: str) -> tuple[list[float], list[float], list[list[float]]] | None:
    """``(temperatures, state of charge, values)`` of a limit map, or None where the document is not shaped like one."""
    axes, limit = document.get('axes'), document.get(name)
    if not isinstance(axes, dict) or not isinstance(limit, dict):
        return None
    rows, cols, values = axes.get('temperature_degC'), axes.get('soc_percent'), limit.get('values')
    if not (isinstance(rows, list) and isinstance(cols, list) and isinstance(values, list)) or not rows or not cols:
        return None
    if not all(_number(item) for item in rows + cols) or len(values) != len(rows):
        return None
    if not all(isinstance(line, list) and len(line) == len(cols) and all(_number(item) for item in line) for line in values):
        return None
    return list(rows), list(cols), [list(line) for line in values]


def _cutoffs(document: Mapping[str, Any], name: str) -> tuple[float | None, float | None]:
    """The temperatures below and above which the profile forbids charging (or discharging); None where it names none."""
    cutoffs = document.get('hard_cutoffs')
    prefix = 'charge' if name.startswith('charge') else 'discharge'
    if not isinstance(cutoffs, dict):
        return None, None
    low, high = cutoffs.get(f'{prefix}_allowed_below_degC'), cutoffs.get(f'{prefix}_allowed_above_degC')
    return (float(low) if _number(low) else None), (float(high) if _number(high) else None)


def _rises_then_falls(line: Sequence[float]) -> bool:
    peak = max(range(len(line)), key=lambda index: line[index])
    return (all(right >= left - EPSILON for left, right in zip(line[:peak], line[1:peak + 1]))
            and all(right <= left + EPSILON for left, right in zip(line[peak:], line[peak + 1:])))


def limit_map_issues(document: Mapping[str, Any]) -> list[dict[str, str]]:
    """What contradicts physics in the limit maps of a battery document: ``[{'map': ..., 'code': ...}]``.

    The codes are ``negative``, ``outside_not_zero``, ``not_unimodal``, ``charge_rises_when_full`` and
    ``discharge_falls_when_empty``; each is named once per map.
    """
    issues: list[dict[str, str]] = []
    for name in LIMIT_MAPS:
        grid = _limit_grid(document, name)
        if grid is None:
            continue
        rows, cols, values = grid
        found: list[str] = []
        if any(item < 0 for line in values for item in line):
            found.append('negative')
        low, high = _cutoffs(document, name)
        if any(item > EPSILON for temperature, line in zip(rows, values) for item in line
               if (low is not None and temperature < low) or (high is not None and temperature > high)):
            found.append('outside_not_zero')
        if not all(_rises_then_falls([values[row][col] for row in range(len(rows))]) for col in range(len(cols))):
            found.append('not_unimodal')
        if name == 'charge_limit_crate':
            upper = [col for col, soc in enumerate(cols) if soc >= SOC_SPLIT]
            if any(right > left + EPSILON for line in values for left, right in zip([line[col] for col in upper], [line[col] for col in upper[1:]])):
                found.append('charge_rises_when_full')
        else:
            lower = [col for col, soc in enumerate(cols) if soc <= SOC_SPLIT]
            if any(right < left - EPSILON for line in values for left, right in zip([line[col] for col in lower], [line[col] for col in lower[1:]])):
                found.append('discharge_falls_when_empty')
        issues += [{'map': name, 'code': code} for code in found]
    return issues[:MAX_ISSUES]


def _minimum_sums(values: Sequence[float]) -> list[float]:
    """For each position the sum of the running minima that end there: ``sum(min(values[i:p + 1]) for i in range(p + 1))``.

    One pass with a stack of the rising minima, so the cost is linear in the number of values.
    """
    totals: list[float] = []
    stack: list[tuple[float, int]] = []
    running = 0.0
    for value in values:
        count = 1
        while stack and stack[-1][0] >= value:
            lower, number = stack.pop()
            running -= lower * number
            count += number
        stack.append((value, count))
        running += value * count
        totals.append(running)
    return totals


def _unimodal_below(values: Sequence[float]) -> list[float]:
    """The largest sequence that rises, then falls and nowhere exceeds ``values`` (the peak that keeps the most).

    For a peak at ``p`` the sequence is the running minimum towards the peak from both sides, so it never exceeds ``values``;
    the first peak with the largest total wins. All totals come from two linear passes, the answer is built for one peak only.
    """
    if not values:
        return []
    before = _minimum_sums(values)
    after = _minimum_sums(values[::-1])[::-1]
    best: tuple[float, int] | None = None
    for peak, value in enumerate(values):
        total = before[peak] - value + after[peak]
        if best is None or total > best[0] + EPSILON:
            best = (total, peak)
    peak = best[1] if best else 0
    result = list(values)
    low = values[peak]
    for index in range(peak, -1, -1):
        low = min(low, values[index])
        result[index] = low
    low = values[peak]
    for index in range(peak, len(values)):
        low = min(low, values[index])
        result[index] = low
    return result


def fix_limit_maps(document: Mapping[str, Any]) -> dict[str, Any] | None:
    """The document with its limit maps made consistent, or None if a map is not shaped like one.

    A fix never raises a limit above what was entered: negative values become zero, values outside the allowed
    temperatures become zero, every temperature column keeps the largest sequence below it that rises, then falls, and
    a limit that goes the wrong way over the state of charge is lowered to its neighbour (taking the minimum of two such
    sequences keeps them rising and falling once). Only the values of the two maps change, and only those that had to: every
    value that stays is written back exactly as it was entered. The editor applies the result on one click and never by itself.
    """
    result = deepcopy(dict(document))
    for name in LIMIT_MAPS:
        grid = _limit_grid(document, name)
        if grid is None:
            continue
        rows, cols, entered = grid
        low, high = _cutoffs(document, name)
        outside = [(low is not None and temperature < low) or (high is not None and temperature > high) for temperature in rows]
        values = [[0.0 if outside[row] else max(0.0, item) for item in line] for row, line in enumerate(entered)]
        for col in range(len(cols)):
            column = _unimodal_below([values[row][col] for row in range(len(rows))])
            for row in range(len(rows)):
                values[row][col] = column[row]
        if name == 'charge_limit_crate':
            upper = [col for col, soc in enumerate(cols) if soc >= SOC_SPLIT]
            for line in values:
                for before, col in zip(upper, upper[1:]):
                    line[col] = min(line[col], line[before])
        else:
            lower = [col for col, soc in enumerate(cols) if soc <= SOC_SPLIT]
            for line in values:
                for after, col in zip(reversed(lower), reversed(lower[:-1])):
                    line[col] = min(line[col], line[after])
        # Every new value is 0 or one of the entered ones: nothing is rounded, and an untouched value keeps its exact number.
        result[name] = {**result[name], 'values': [[new if new != old else old for new, old in zip(line, before)] for line, before in zip(values, entered)]}
    return result


def carnot_cop(outdoor_c: float, delivery_c: float) -> float | None:
    """The Carnot limit ``T_delivery / (T_delivery - T_outdoor)`` of the COP, None where the delivery is not warmer than the outdoor air."""
    if delivery_c <= outdoor_c:
        return None
    return (delivery_c + KELVIN) / (delivery_c - outdoor_c)


def check_cop(rows: Sequence[float], cols: Sequence[float], values: Sequence[Sequence[float | None]]) -> dict[str, Any]:
    """The physical check of a COP table (outdoor temperatures down, delivery temperatures across, COP or None in the cells).

    Returns:
        ``issues``: ``[{'code': ..., 'row': i, 'col': j}]`` with the codes ``not_above_one``, ``above_carnot``,
        ``not_rising_with_outdoor`` and ``not_falling_with_delivery`` (the cell is the first one that breaks the rule);
        ``clamped``: the table with every cell above the Carnot limit set to it (rounded down to two decimals);
        ``clamped_cells``: how many cells that were.
    """
    issues: list[dict[str, Any]] = []
    clamped = [list(line) for line in values]
    count = 0
    for row, outdoor in enumerate(rows):
        for col, delivery in enumerate(cols):
            cop = values[row][col]
            if cop is None:
                continue
            if cop <= 1.0 and not any(item['code'] == 'not_above_one' for item in issues):
                issues.append({'code': 'not_above_one', 'row': row, 'col': col})
            limit = carnot_cop(outdoor, delivery)
            if limit is not None and cop > limit + EPSILON:
                clamped[row][col] = floor(limit * 100.0) / 100.0
                count += 1
                if not any(item['code'] == 'above_carnot' for item in issues):
                    issues.append({'code': 'above_carnot', 'row': row, 'col': col})
    for col in range(len(cols)):
        cells = [(row, values[row][col]) for row in range(len(rows)) if values[row][col] is not None]
        wrong = next((right[0] for left, right in zip(cells, cells[1:]) if right[1] < left[1] - EPSILON), None)
        if wrong is not None:
            issues.append({'code': 'not_rising_with_outdoor', 'row': wrong, 'col': col})
            break
    for row in range(len(rows)):
        cells = [(col, values[row][col]) for col in range(len(cols)) if values[row][col] is not None]
        wrong = next((right[0] for left, right in zip(cells, cells[1:]) if right[1] > left[1] + EPSILON), None)
        if wrong is not None:
            issues.append({'code': 'not_falling_with_delivery', 'row': row, 'col': wrong})
            break
    return {'issues': issues[:MAX_ISSUES], 'clamped': clamped, 'clamped_cells': count}
