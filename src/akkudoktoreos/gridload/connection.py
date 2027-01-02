"""Diagnosis of a grid connection from its own voltage and power readings.

The voltage at a house depends on three things: the voltage in front of the local transformer,
the load of the neighbours, and the load of the house itself. Only the last one is known. Each
time the own load changes abruptly the voltage changes with it, and the ratio is the impedance
of the connection (transformer and cable up to the meter). With it the own share is removed
from the voltage.

What remains can not be split any further with the readings of one house: a low voltage is
either load of the neighbours or a lower voltage in front of the transformer.

All functions work on NumPy arrays on an even time grid. Missing values are NaN. Power is
positive for import from the grid.
"""

from dataclasses import dataclass
from typing import Optional

import numpy as np

# A change of the own power [W] is used from this size on. Smaller ones drown in the noise.
MIN_STEP_W = 2000.0
# Longest spread [W] of the own power before and after a step; above it the load is not settled.
MAX_SPREAD_W = 250.0
# Time averaged before and after a step [s].
STEP_WINDOW_S = 15.0
# Fewest samples left out between the two windows: voltage and power are often read at different
# moments, and then one of them changes a sample later than the other.
MIN_PAUSE = 2
# Fewest samples in a window: one alone does not tell a settled load from a short pulse, which the
# voltage reading a moment later misses.
MIN_WINDOW = 2
# Positions around a step whose change is this close to the largest one count as equally good.
SAME_SIZE = 0.97
# Voltages outside of this range [V] are failed readings or an outage.
PLAUSIBLE_V = (184.0, 276.0)
# Steps whose windows touch a full quarter hour [s] are left out: prices and timers switch the
# load of many houses at that moment, and the neighbours would count as own load.
QUARTER_HOUR_S = 900.0
# Fewest steps for an impedance, and for one that counts as reliable.
MIN_STEPS = 20
RELIABLE_STEPS = 100
# A tap change of the upstream transformer: smallest size in percent of the voltage, time
# averaged before and after it [s], and largest change of the own power meanwhile [W].
MIN_TAP_PCT = 0.5
TAP_WINDOW_S = 180.0
TAP_MAX_OWN_STEP_W = 700.0
# Share of the samples before and after the change that need a value.
TAP_MIN_KNOWN = 0.5
# Part of the change that has to happen within two samples: a tap change is abrupt.
TAP_STEEPNESS = 0.75
# A tap change moves all phases alike: largest deviation of a phase from their mean change.
TAP_MAX_PHASE_DEVIATION = 0.3


@dataclass(frozen=True)
class Impedance:
    """Impedance of a grid connection.

    Attributes:
        volt_per_kw: Fall of the mean phase voltage per kW of import over all phases [V/kW].
        error_volt_per_kw: Half the width of its 95 % interval [V/kW].
        steps: Number of load steps it comes from.
    """

    volt_per_kw: float
    error_volt_per_kw: float
    steps: int

    @property
    def reliable(self) -> bool:
        """Whether there are enough steps and the error is at most 15 % of the value."""
        return self.steps >= RELIABLE_STEPS and self.error_volt_per_kw <= 0.15 * self.volt_per_kw

    def ohm_per_phase(self, voltage_v: float) -> float:
        """Return the resistance of one phase [Ohm] for a load spread evenly on three phases."""
        return self.volt_per_kw * 3.0 * voltage_v / 1000.0


@dataclass(frozen=True)
class LoadSteps:
    """Abrupt changes of the own power and of the voltage with them.

    Attributes:
        time_s: Time of each step in seconds since the epoch.
        power_kw: Change of the own power over all phases [kW].
        voltage_v: Change of the mean phase voltage [V].
    """

    time_s: np.ndarray
    power_kw: np.ndarray
    voltage_v: np.ndarray

    @classmethod
    def empty(cls) -> "LoadSteps":
        """Return no steps."""
        return cls(np.zeros(0), np.zeros(0), np.zeros(0))


@dataclass(frozen=True)
class TapChanges:
    """Abrupt changes of the voltage without an own cause.

    Attributes:
        index: Position of the first sample after each change.
        size_v: Size of each change [V], negative for a lower voltage.
    """

    index: np.ndarray
    size_v: np.ndarray


def resample(
    times_s: np.ndarray,
    values: np.ndarray,
    start_s: float,
    step_s: float,
    count: int,
    hold_s: float,
) -> np.ndarray:
    """Return readings on an even grid: the mean of each cell, held for up to ``hold_s``.

    A reading without a value (NaN) says that the measurement failed. It makes its cell unknown and
    ends the time for which the reading before it holds.

    Args:
        times_s: Times of the readings [s], ascending.
        values: Readings.
        start_s: Start of the first cell [s].
        step_s: Width of a cell [s].
        count: Number of cells.
        hold_s: Longest time a reading stays valid without a new one [s].

    Returns:
        One value per cell, NaN where there is none.
    """
    cells = np.floor((np.asarray(times_s, dtype=float) - start_s) / step_s).astype(np.int64)
    values = np.asarray(values, dtype=float)
    inside = (cells >= 0) & (cells < count)
    cells, values = cells[inside], values[inside]
    sums = np.bincount(cells, weights=values, minlength=count)
    counts = np.bincount(cells, minlength=count)
    result = np.full(count, np.nan)
    filled = counts > 0
    result[filled] = sums[filled] / counts[filled]
    last = np.maximum.accumulate(np.where(filled, np.arange(count), -1))
    held = (last >= 0) & ((np.arange(count) - last) * step_s <= hold_s)
    result[held] = result[last[held]]
    return result


def _window_mean(values: np.ndarray, first: int, size: int, known: float = 1.0) -> np.ndarray:
    """Return for each sample the mean of ``size`` samples from offset ``first``.

    It is NaN if less than the share ``known`` of these samples has a value.
    """
    count = len(values)
    sums = np.concatenate(([0.0], np.cumsum(np.nan_to_num(values))))
    valid = np.concatenate(([0], np.cumsum(np.isfinite(values))))
    low = np.arange(count) + first
    inside = (low >= 0) & (low + size <= count)
    low = np.where(inside, low, 0)
    high = np.minimum(low + size, count)
    found = valid[high] - valid[low]
    enough = inside & (found >= max(known * size, 1.0))
    return np.where(enough, (sums[high] - sums[low]) / np.maximum(found, 1), np.nan)


def _window_spread(values: np.ndarray, first: int, size: int) -> np.ndarray:
    """Return for each sample the range of ``size`` samples from offset ``first``."""
    count = len(values)
    spread = np.full(count, np.nan)
    if count < size:
        return spread
    windows = np.lib.stride_tricks.sliding_window_view(values, size)
    ranges = windows.max(axis=1) - windows.min(axis=1)
    low = np.arange(count) + first
    inside = (low >= 0) & (low < len(ranges))
    spread[inside] = ranges[low[inside]]
    return spread


def _largest_of_each_group(candidates: np.ndarray, size: np.ndarray, width: int) -> np.ndarray:
    """Return of candidates that lie closer together than ``width`` the one with the largest size.

    Of several almost equally large ones it is the middle one. At the first and the last of them
    the voltage may not have followed the power yet.
    """
    chosen: list[int] = []
    position = 0
    while position < len(candidates):
        end = int(np.searchsorted(candidates, candidates[position] + width))
        group = candidates[position:end]
        height = np.abs(size[group])
        best = group[height >= SAME_SIZE * height.max()]
        chosen.append(int(best[len(best) // 2]))
        position = end
    return np.array(chosen, dtype=np.int64)


def _slope(power_kw: np.ndarray, voltage: np.ndarray) -> float:
    """Return the slope of a line through the origin; outliers count less (Huber weights)."""
    weights = np.ones(len(power_kw))
    slope = 0.0
    for _ in range(25):
        slope = float((weights * power_kw * voltage).sum() / (weights * power_kw * power_kw).sum())
        residual = np.abs(voltage - slope * power_kw)
        scale = 1.4826 * float(np.median(residual)) + 1e-9
        weights = 1.0 / np.maximum(1.0, residual / (1.5 * scale))
    return slope


def find_load_steps(
    voltage_v: np.ndarray,
    power_w: np.ndarray,
    step_s: float,
    start_s: float = 0.0,
    dark: Optional[np.ndarray] = None,
) -> LoadSteps:
    """Return the abrupt changes of the own power that tell the impedance of the connection.

    A cloud changes the PV power of the whole neighbourhood at once. In daylight the neighbours
    would count as own load, which makes the impedance up to several times too high. Therefore
    only steps in the dark count if ``dark`` is given.

    Args:
        voltage_v: Mean phase voltage against neutral [V].
        power_w: Own power over all phases, import positive [W].
        step_s: Width of a sample [s].
        start_s: Time of the first sample in seconds since the epoch, for the quarter hours.
        dark: Whether the sun is below the horizon, per sample.
    """
    size = max(int(round(STEP_WINDOW_S / step_s)), MIN_WINDOW)
    pause = max(int(round(STEP_WINDOW_S / 2.0 / step_s)), MIN_PAUSE)
    count = len(power_w)
    if count < 2 * size + pause + 1:
        return LoadSteps.empty()
    before, after = -size, pause
    change_w = _window_mean(power_w, after, size) - _window_mean(power_w, before, size)
    change_v = _window_mean(voltage_v, after, size) - _window_mean(voltage_v, before, size)
    with np.errstate(invalid="ignore"):
        usable = (
            (np.abs(change_w) >= MIN_STEP_W)
            & np.isfinite(change_v)
            & (_window_spread(power_w, before, size) <= MAX_SPREAD_W)
            & (_window_spread(power_w, after, size) <= MAX_SPREAD_W)
        )
    times = start_s + np.arange(count) * step_s
    first = np.floor((times + before * step_s) / QUARTER_HOUR_S)
    last = np.floor((times + (after + size) * step_s - 1e-6) / QUARTER_HOUR_S)
    usable &= first == last
    if dark is not None:
        usable &= dark
    index = _largest_of_each_group(np.flatnonzero(usable), change_w, 2 * size + pause)
    return LoadSteps(times[index], change_w[index] / 1000.0, change_v[index])


def _fall(steps: LoadSteps) -> Optional[tuple[float, float]]:
    """Return the fall of the voltage per kW and its error [V/kW], None with too few steps.

    The error comes from drawing the steps again at random (bootstrap).
    """
    count = len(steps.power_kw)
    if count < MIN_STEPS:
        return None
    power_kw, voltage = steps.power_kw, steps.voltage_v
    value = -_slope(power_kw, voltage)
    random = np.random.default_rng(0)
    draws = [
        -_slope(power_kw[chosen], voltage[chosen])
        for chosen in (random.integers(0, count, count) for _ in range(60))
    ]
    return value, 1.96 * float(np.std(draws))


def impedance_of(steps: LoadSteps) -> Optional[Impedance]:
    """Return the impedance the load steps tell, None with too few of them or without a fall."""
    found = _fall(steps)
    if found is None or found[0] <= 0.0:
        return None
    return Impedance(*found, len(steps.power_kw))


def sign_is_wrong(steps: LoadSteps) -> bool:
    """Return whether the voltage clearly rises with the import: more than its error."""
    found = _fall(steps)
    return found is not None and found[0] + found[1] < 0.0


def without_own_share(
    voltage_v: np.ndarray, power_w: np.ndarray, impedance: Impedance
) -> np.ndarray:
    """Return the voltage the connection would have without own import and export [V].

    Args:
        voltage_v: Voltage per sample, or per sample and phase [V].
        power_w: Own power over all phases, import positive [W].
        impedance: Impedance of the connection.
    """
    share = impedance.volt_per_kw * power_w / 1000.0
    return voltage_v + (share if voltage_v.ndim == 1 else share[:, None])


def find_tap_changes(cleaned_v: np.ndarray, power_w: np.ndarray, step_s: float) -> TapChanges:
    """Return abrupt, lasting changes of the voltage that the own load does not explain.

    Args:
        cleaned_v: Voltage without the own share, per sample and phase [V]. With one phase only
            the load of a neighbour on this phase can look the same.
        power_w: Own power over all phases [W].
        step_s: Width of a sample [s].
    """
    size = max(int(round(TAP_WINDOW_S / step_s)), 2)
    if len(cleaned_v) < 2 * size + 2 or not np.isfinite(cleaned_v).any():
        return TapChanges(np.zeros(0, dtype=np.int64), np.zeros(0))

    def change(values: np.ndarray) -> np.ndarray:
        # A single failed reading must not hide a tap change for minutes.
        compared = np.where(complete, values, np.nan)
        after = _window_mean(compared, 1, size, TAP_MIN_KNOWN)
        return after - _window_mean(compared, -size - 1, size, TAP_MIN_KNOWN)

    complete = np.isfinite(cleaned_v).all(axis=1)
    phases = [change(phase) for phase in cleaned_v.T]
    change_v = np.mean(phases, axis=0)
    mean_v = cleaned_v.mean(axis=1)
    steep_v = _window_mean(mean_v, 1, 1) - _window_mean(mean_v, -1, 1)
    own_w = change(power_w)
    with np.errstate(invalid="ignore"):
        found = (
            (np.abs(change_v) >= float(np.nanmedian(mean_v)) * MIN_TAP_PCT / 100.0)
            & (np.abs(own_w) <= TAP_MAX_OWN_STEP_W)
            & (steep_v * np.sign(change_v) >= TAP_STEEPNESS * np.abs(change_v))
            & (
                np.abs(np.array(phases) - change_v).max(axis=0)
                <= TAP_MAX_PHASE_DEVIATION * np.abs(change_v)
            )
        )
    index = _largest_of_each_group(np.flatnonzero(found), change_v, 2 * size)
    return TapChanges(index, change_v[index])
