"""The loss model of an efficiency curve and its fit to points, for the characteristic map editor.

Every efficiency curve of a converter or a battery is the same physical model, in units of the axis value ``x``
(the load fraction of the rated power of an inverter or charger, the absolute C-rate of a battery)::

    L(x) = a + b*x + c*x**2        with a, b, c >= 0
    efficiency(x) = x / (x + L(x))

``a`` is the no-load loss, ``b`` the loss proportional to the current (voltage drops, switching) and ``c`` the ohmic loss
(``I**2 * R``). For any ``a, b, c >= 0`` the efficiency is in (0, 1) for ``x > 0``; with ``a > 0`` it starts at zero, has
one maximum at ``sqrt(a / c)`` and falls above it, with ``a = 0`` it falls monotonically from ``1 / (1 + b)``.

This is the shared specification of the editor and of the EOS core (``kennfeld-verlustmodell-spec``): the fit, the
non-negativity rule, the tie rule and the grid the model is sampled on are written down there and followed to the letter,
so a curve fitted here and one evaluated by EOS agree. Pure and deterministic functions without any dependency.
"""
from dataclasses import dataclass
from math import isfinite, sqrt

# The shares of the highest load at which the editor places its handles; converters use the fixed rated power (1.0).
HANDLE_SHARES = (0.05, 0.1, 0.25, 0.5, 1.0)
# Steps of the dense grid a curve is stored on: 0.01 ... 1.00 for a converter, 1 % ... 100 % of the last C-rate for a battery.
GRID_STEPS = 100
# The fit solves the weighted problem on every non-empty subset of the three terms (the others fixed at 0); fewer terms
# come first, then the order a, b, c. A subset replaces the best one only if its residual is smaller by more than
# ``max(TIE_RELATIVE * best, TIE_ABSOLUTE)``, the tie rule of the EOS core.
SUBSETS = ((0,), (1,), (2,), (0, 1), (0, 2), (1, 2), (0, 1, 2))
TIE_RELATIVE, TIE_ABSOLUTE = 1e-9, 1e-16
# A grid cell is halved while the line between its ends misses the model at its middle by more than this (an efficiency
# fraction, 0.05 percentage points), at most this often; all grid points of the uniform grid stay. The EOS core does the same.
REFINE_TOLERANCE, REFINE_DEPTH = 5e-4, 6
# The refined grid is thinned: a point stays only if the chord of its segment misses the model there by more than
# ``THIN_TOLERANCE``; the line through the kept points must then stay within ``THIN_LIMIT`` of the exact model everywhere
# (checked on a grid ten times finer), otherwise the whole refined grid is stored. Fewer points keep EOS fast.
THIN_TOLERANCE, THIN_LIMIT = 4e-4, 5e-4
# The editor fits three coefficients and so needs three different loads in a stored curve to take it up again.
MIN_POINTS = 3
# A start model is at most this efficient: a curve without any loss does not exist.
MAX_START_EFFICIENCY = 0.999
# A system whose pivot falls below this share of its largest diagonal element is singular.
SINGULAR = 1e-12
# What is stored: x to nine decimals, the efficiency to six, never outside (0, 1].
X_DIGITS, Y_DIGITS, Y_FLOOR = 9, 6, 1e-6


@dataclass(frozen=True)
class Loss:
    """The coefficients of the loss model, in units of the axis value."""

    a: float
    b: float
    c: float

    def efficiency(self, x: float) -> float:
        """The efficiency at ``x > 0``; 1.0 for a lossless model."""
        return x / (x + self.a + self.b * x + self.c * x * x)


@dataclass(frozen=True)
class Fit:
    """A fitted model with its quality: the largest efficiency deviation at the points, in percentage points."""

    loss: Loss
    deviation_pp: float
    worst_x: float
    points: int


def _usable(x: object, y: object) -> bool:
    return (isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool) and not isinstance(y, bool)
            and isfinite(x) and isfinite(y) and x > 0 and 0 < y <= 1)


def usable_points(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The points a fit can use: ``x > 0`` and ``0 < efficiency <= 1``, as floats, in the given order."""
    return [(float(x), float(y)) for x, y in points if _usable(x, y)]


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float] | None:
    """Gaussian elimination with partial pivoting; None where the system is singular."""
    size = len(vector)
    largest = max(abs(matrix[i][i]) for i in range(size))
    rows = [matrix[i][:] + [vector[i]] for i in range(size)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(rows[row][column]))
        if abs(rows[pivot][column]) <= SINGULAR * largest:
            return None
        rows[column], rows[pivot] = rows[pivot], rows[column]
        for row in range(column + 1, size):
            factor = rows[row][column] / rows[column][column]
            for index in range(column, size + 1):
                rows[row][index] -= factor * rows[column][index]
    solution = [0.0] * size
    for row in range(size - 1, -1, -1):
        solution[row] = (rows[row][size] - sum(rows[row][index] * solution[index] for index in range(row + 1, size))) / rows[row][row]
    return solution


def fit_loss(points: list[tuple[float, float]]) -> Fit | None:
    """The loss model that best describes ``points`` (``(x, efficiency)``), or None for fewer than three distinct loads.

    Each point becomes a loss ``L_i = x_i * (1 / efficiency_i - 1)``; the weighted least squares problem
    ``L_i ~ a + b*x_i + c*x_i**2`` with the weight ``1 / x_i`` makes the residual about the efficiency error. It is solved
    on all seven non-empty subsets of the terms; only solutions with every coefficient >= 0 count, the smallest weighted
    residual wins, ties go to fewer terms and then to the order a, b, c. Without a feasible subset the model is lossless.
    """
    data = usable_points(points)
    if len({round(x, 12) for x, _ in data}) < 3:
        return None
    # Per point: the weight, the weighted loss and the three terms of the model.
    rows = [(1.0 / x, (1.0 / y - 1.0), (1.0, x, x * x)) for x, y in data]
    best: tuple[float, tuple[float, float, float]] | None = None
    for subset in SUBSETS:
        design = [[weight * terms[term] for term in subset] for weight, _, terms in rows]
        targets = [target for _, target, _ in rows]
        matrix = [[sum(line[i] * line[j] for line in design) for j in range(len(subset))] for i in range(len(subset))]
        vector = [sum(line[i] * target for line, target in zip(design, targets)) for i in range(len(subset))]
        solution = _solve(matrix, vector)
        if solution is None or any(value < 0.0 for value in solution):
            continue
        coefficients = [0.0, 0.0, 0.0]
        for term, value in zip(subset, solution):
            coefficients[term] = value
        residual = sum((sum(line[i] * solution[i] for i in range(len(subset))) - target) ** 2 for line, target in zip(design, targets))
        if best is None or residual < best[0] - max(TIE_RELATIVE * best[0], TIE_ABSOLUTE):
            best = (residual, (coefficients[0], coefficients[1], coefficients[2]))
    loss = Loss(*best[1]) if best else Loss(0.0, 0.0, 0.0)
    deviation, worst = deviation_at(loss, data)
    return Fit(loss, deviation, worst, len(data))


def is_lossless(loss: Loss) -> bool:
    """A model without any loss: no real converter or battery is one, and EOS would read 100 % at every load."""
    return loss.a <= 0.0 and loss.b <= 0.0 and loss.c <= 0.0


def start_loss(points: list[tuple[float, float]]) -> Loss:
    """The model a direction starts from when its points are too few to fit: the mean stored efficiency as a constant.

    A constant efficiency ``eta`` is the proportional loss ``b = 1 / eta - 1`` and nothing else (``a = c = 0``). Points
    at a load of zero or below count only when no other point is left; the efficiency is held below ``MAX_START_EFFICIENCY``,
    so the start is never lossless. Without any usable efficiency the start is a proportional loss of 5 %.
    """
    data = usable_points(points)
    values = [y for _, y in data] or [float(y) for _, y in points if isinstance(y, (int, float)) and isfinite(y) and 0 < y <= 1]
    if not values:
        return Loss(0.0, 0.05, 0.0)
    efficiency = min(sum(values) / len(values), MAX_START_EFFICIENCY)
    return Loss(0.0, 1.0 / efficiency - 1.0, 0.0)


def deviation_at(loss: Loss, points: list[tuple[float, float]]) -> tuple[float, float]:
    """``(largest absolute efficiency deviation in percentage points, load of that point)`` of ``loss`` at ``points``."""
    data = usable_points(points)
    if not data:
        return 0.0, 0.0
    worst = max(data, key=lambda point: abs(loss.efficiency(point[0]) - point[1]))
    return abs(loss.efficiency(worst[0]) - worst[1]) * 100.0, worst[0]


def grid_loads(battery: bool, last: float, first: float | None = None) -> list[float]:
    """The loads a curve is stored on, as in the EOS core: it ends at ``last``, the last breakpoint of the curve.

    A converter: 0.01 to 1.0 in steps of 0.01, cut off below ``last`` if that is smaller than 1 and extended by ``last`` if it
    is larger. A battery: 1 % to 100 % of ``last`` (the highest C-rate). A converter whose ``last`` is below the first step
    gets the grid of a battery. The grid starts at these values even if the first stored breakpoint ``first`` is higher (the
    model applies below it); a lower ``first`` is added as a point, like in the core.
    """
    loads = [last * step / GRID_STEPS for step in range(1, GRID_STEPS + 1)]
    if not battery:
        steps = [step / GRID_STEPS for step in range(1, GRID_STEPS + 1) if step / GRID_STEPS < last - 1e-12]
        if steps:
            loads = [*steps, last]
    result: list[float] = []
    for load in loads:
        rounded = round(load, X_DIGITS)
        if rounded > 0 and (not result or rounded > result[-1]):
            result.append(rounded)
    if first is not None and result and 0 < round(first, X_DIGITS) < result[0]:
        result.insert(0, round(first, X_DIGITS))
    return result


def _middles(loss: Loss, low: float, high: float, depth: int = 0) -> list[float]:
    """The loads inside the cell ``(low, high)`` that must be added so that a line between its points follows the model."""
    if depth >= REFINE_DEPTH:
        return []
    middle = (low + high) / 2.0
    line = (loss.efficiency(low) + loss.efficiency(high)) / 2.0
    if abs(line - loss.efficiency(middle)) <= REFINE_TOLERANCE:
        return []
    return _middles(loss, low, middle, depth + 1) + [middle] + _middles(loss, middle, high, depth + 1)


def refined_grid(loss: Loss, battery: bool, last: float, first: float | None = None) -> list[float]:
    """The uniform grid plus the middles of the cells where a straight line would miss the model by more than 0.05 points."""
    uniform = grid_loads(battery, last, first)
    loads: list[float] = []
    for index, load in enumerate(uniform):
        if index:
            loads.extend(round(middle, X_DIGITS) for middle in _middles(loss, uniform[index - 1], load))
        loads.append(load)
    return [load for index, load in enumerate(loads) if not index or load > loads[index - 1]]


def _stored(loss: Loss, load: float) -> float:
    """The efficiency as it is stored: rounded and inside (0, 1]."""
    return min(1.0, max(Y_FLOOR, round(loss.efficiency(load), Y_DIGITS)))


def _chord(x: float, left: tuple[float, float], right: tuple[float, float]) -> float:
    return left[1] + (right[1] - left[1]) * (x - left[0]) / (right[0] - left[0])


def thinned_grid(loss: Loss, loads: list[float]) -> list[float]:
    """The loads of ``loads`` that a straight line through them needs (Douglas-Peucker).

    The first and the last load stay. For a segment ``[i, j]`` the load ``k`` whose exact model value is farthest from the
    chord between the ends is kept if that distance is larger than ``THIN_TOLERANCE``, and both halves are examined again.
    The values are the exact ones of the model, like in the EOS core; only the stored values are rounded afterwards.
    """
    points = [(load, loss.efficiency(load)) for load in loads]
    if len(points) < 3:
        return list(loads)
    keep = {0, len(points) - 1}
    segments = [(0, len(points) - 1)]
    while segments:
        low, high = segments.pop()
        worst, worst_distance = None, THIN_TOLERANCE
        for index in range(low + 1, high):
            distance = abs(_chord(points[index][0], points[low], points[high]) - points[index][1])
            if distance > worst_distance:
                worst, worst_distance = index, distance
        if worst is not None:
            keep.add(worst)
            segments.extend([(low, worst), (worst, high)])
    return [points[index][0] for index in sorted(keep)]


def interpolation_error(loss: Loss, dense: list[float], thin: list[float]) -> float:
    """The largest efficiency distance between the exact model and the line through the ``thin`` loads.

    Measured at ten points inside every cell of the ``dense`` grid (ten times finer), as a fraction.
    """
    stored = [(load, _stored(loss, load)) for load in thin]
    worst, at = 0.0, 1
    for left, right in zip(dense, dense[1:]):
        for step in range(11):
            x = left + (right - left) * step / 10.0
            while at < len(stored) - 1 and stored[at][0] < x:
                at += 1
            worst = max(worst, abs(_chord(x, stored[at - 1], stored[at]) - loss.efficiency(x)))
    return worst


def sample_curve(loss: Loss, battery: bool, last: float, first: float | None = None) -> tuple[list[float], list[float]]:
    """The model on the loads a curve is stored on: ``(loads, efficiencies)``, efficiencies rounded and inside (0, 1].

    ``first`` is the first stored breakpoint of the curve: if it lies below the grid, it is a point of the table as well.

    The refined grid is thinned with ``thinned_grid``; the true maximum error of the line through the kept points is checked
    against the exact model on a grid ten times finer, and the refined grid is stored whole if it exceeds ``THIN_LIMIT``.
    """
    dense = refined_grid(loss, battery, last, first)
    loads = thinned_grid(loss, dense)
    if interpolation_error(loss, dense, loads) > THIN_LIMIT:
        loads = dense
    if len(loads) < MIN_POINTS <= len(dense):
        # A constant efficiency thins to its two ends. The editor fits three coefficients and needs three different loads
        # to take the curve up again: the middle of the grid is kept as well (a point on the model, so the line only gets closer).
        loads = sorted({*loads, dense[len(dense) // 2]})
    return loads, [_stored(loss, load) for load in loads]


def full_load(battery: bool, last: float) -> float:
    """The load that counts as full load: the highest C-rate of a battery, the rated power of a converter (or its last load if lower)."""
    return last if battery else min(1.0, last)


def handle_loads(battery: bool, last: float) -> list[float]:
    """The five fixed loads of the handles: 5, 10, 25, 50 and 100 % of the rated power or of the highest C-rate."""
    top = full_load(battery, last)
    return [round(share * top, X_DIGITS) for share in HANDLE_SHARES]


def facts(loss: Loss, battery: bool, last: float) -> dict[str, dict[str, float]]:
    """The facts a person reads off the curve: the best efficiency, the one at full load and the one at 5 % of it.

    Each entry holds the load ``x`` and the efficiency ``y`` (a fraction). The best point is searched between the first
    grid load and full load: at ``sqrt(a / c)`` where the curve has a maximum, else at the end it rises or falls to.
    """
    top = full_load(battery, last)
    low = grid_loads(battery, last)[0]
    if loss.a > 0 and loss.c > 0:
        best = min(max(sqrt(loss.a / loss.c), low), top)
    elif loss.a > 0:
        best = top
    else:
        best = low
    return {
        'best': {'x': best, 'y': loss.efficiency(best)},
        'full': {'x': top, 'y': loss.efficiency(top)},
        'low': {'x': HANDLE_SHARES[0] * top, 'y': loss.efficiency(HANDLE_SHARES[0] * top)},
    }


def values_shown(loss: Loss, battery: bool, last: float, scale_w: float | None) -> dict[str, float | str]:
    """The three coefficients in the units of the device: the no-load loss and the ohmic loss at full load in watt, the
    proportional loss in percent of the throughput. Without a power scale the two losses are percent of the rated power."""
    factor = scale_w if scale_w else 100.0
    top = full_load(battery, last)
    return {'idle': loss.a * factor, 'proportional': loss.b * 100.0, 'full': loss.c * top * top * factor, 'unit': 'w' if scale_w else 'percent'}


def loss_from_shown(idle: float, proportional: float, full: float, battery: bool, last: float, scale_w: float | None) -> Loss:
    """The inverse of ``values_shown``: the model of the three values a person typed."""
    factor = scale_w if scale_w else 100.0
    top = full_load(battery, last)
    return Loss(idle / factor, proportional / 100.0, full / (top * top * factor))
