"""Load of the local transformer as a range, assumed from user values or learned.

Load is positive when the transformer feeds the houses and negative when they feed back. All
values are parts of the rated power of the transformer (1.0 is fully loaded).

Two ways lead to a range:

- ``assumed_range`` needs no measurement at the transformer. It states what the houses and the
  PV systems behind it can do at most. It is wide and raises no alarm.
- ``LearnedModel`` learns from a measurement at the transformer how its load depends on the time
  of day, the sun and the voltage of one or more houses. Its range is checked on days that were
  not used for learning.
"""

from dataclasses import dataclass
from typing import Optional

import numpy as np

# Largest feedback per kWp of PV at an irradiance of 1000 W/m2 (systems in cold, clear weather
# exceed their rating, and the irradiance is a forecast), plus a part of the rated power for
# batteries and smaller generators.
PV_PEAK_FACTOR = 1.25
FEEDBACK_MARGIN = 0.05
# Diversity of household peaks: the part of its own peak each house contributes at the same time
# falls with the number of houses n as 0.07 + 0.93 * n ** -0.75.
DIVERSITY_FLOOR = 0.07
DIVERSITY_EXPONENT = -0.75
# Lowest and highest reactive power per active power of the houses (tan phi).
TAN_PHI_MIN = -0.3
# The neighbours change the voltage on the cable too, and the phases differ. So a voltage that
# looks like feedback still leaves this load possible, and the other way round.
SIGN_MARGIN = 0.3
# Learning: days needed, share of the time the range has to contain the truth, and the share
# from which on a model counts as reliable.
MIN_LEARNING_DAYS = 14
TARGET_COVERAGE = 0.9
MIN_COVERAGE = 0.8
FOLDS = 5
RIDGE = 1e-5
# A model is used for inputs up to this part of the learned span beyond the learned values, and for
# hours of the day with at least this many learned quarter hours.
SPAN_MARGIN = 0.2
MIN_HOUR_ROWS = 14
# Position of the irradiance in a row of ``features``; its square follows.
SUN_INPUT = 25
# A measured load that varies less than this on a day, or is higher than this, has a wrong unit or a
# failed meter [part of the rated power]. Read as W, even a load of 100 % in kW varies less.
MIN_LOAD_SPREAD = 0.003
MAX_LOAD = 3.0
# Quarter hours with a measurement a day needs for this check.
MIN_CHECK_ROWS = 48
# Distance in days of the year to the nearest learned day beyond which a model is not used: the
# load of heat pumps and the sun differ too much.
MAX_SEASON_GAP_DAYS = 30
DAYS_OF_YEAR = 365


@dataclass(frozen=True)
class TransformerData:
    """What the user knows about the local grid.

    Attributes:
        rated_power_kva: Rated power of the transformer [kVA].
        households: Number of households it feeds.
        pv_kwp: Installed PV power behind it [kWp].
        household_peak_kw: Peak load of one household alone [kW].
        other_load_kw: Peak load of everything else behind it [kW].
        impedance_voltage_pct: Short-circuit voltage [%].
        copper_loss_pct: Resistive part of the short-circuit voltage [%].
        supply_voltage_pct: Mean voltage in front of the transformer, referred to the low voltage
            side without load [% of 230 V]; None if unknown.
        supply_tolerance_pct: How far it deviates from the mean at most [%].
    """

    rated_power_kva: float
    households: int
    pv_kwp: float
    household_peak_kw: float
    other_load_kw: float
    impedance_voltage_pct: float
    copper_loss_pct: float
    supply_voltage_pct: Optional[float]
    supply_tolerance_pct: float


@dataclass(frozen=True)
class LoadRange:
    """Range of the transformer load per sample, as parts of the rated power."""

    low: np.ndarray
    high: np.ndarray
    expected: Optional[np.ndarray] = None


def household_load_kw(households: int, household_peak_kw: float) -> float:
    """Return the highest load several households reach together [kW]."""
    if households <= 0:
        return 0.0
    share = DIVERSITY_FLOOR + (1.0 - DIVERSITY_FLOOR) * households**DIVERSITY_EXPONENT
    return households * household_peak_kw * share


def assumed_range(
    data: TransformerData, sun: np.ndarray, voltage_pct: Optional[np.ndarray] = None
) -> LoadRange:
    """Return the range the transformer load can have from user values alone.

    Args:
        data: Values of the local grid.
        sun: Irradiance on the horizontal as part of 1000 W/m2; NaN counts as full sun.
        voltage_pct: Voltage of a house without its own share [% of 230 V]. It narrows the range
            only if ``data.supply_voltage_pct`` is known.
    """
    rated = data.rated_power_kva
    sun = np.where(np.isfinite(sun), np.clip(sun, 0.0, None), 1.0)
    low = -(PV_PEAK_FACTOR * data.pv_kwp * sun) / rated - FEEDBACK_MARGIN
    peak = household_load_kw(data.households, data.household_peak_kw) + data.other_load_kw
    high = np.full(len(sun), peak / rated)
    if voltage_pct is not None and data.supply_voltage_pct is not None:
        reactance = np.sqrt(max(data.impedance_voltage_pct**2 - data.copper_loss_pct**2, 0.0))
        # Smallest fall of the voltage at full load: it gives the widest range.
        fall = max(data.copper_loss_pct + reactance * TAN_PHI_MIN, 0.3)
        below_highest = data.supply_voltage_pct + data.supply_tolerance_pct - voltage_pct
        below_lowest = data.supply_voltage_pct - data.supply_tolerance_pct - voltage_pct
        from_high = np.maximum(below_highest / fall, SIGN_MARGIN)
        from_low = np.minimum(below_lowest / fall, -SIGN_MARGIN)
        measured = np.isfinite(voltage_pct)
        high = np.where(measured, np.minimum(high, from_high), high)
        low = np.where(measured, np.maximum(low, from_low), low)
    return LoadRange(low, high)


def features(
    hour: np.ndarray, weekend: np.ndarray, sun: np.ndarray, houses: Optional[np.ndarray] = None
) -> np.ndarray:
    """Return the input of the learned model, one row per sample.

    The houses give their measured voltage and their own power. The regression finds the own
    share of the voltage by itself, so the impedance of the connections is not needed.

    Args:
        hour: Local hour of the day, 0 to 23.
        weekend: Whether the day is a Saturday or Sunday.
        sun: Irradiance as part of 1000 W/m2.
        houses: Voltage and own power of each house, one column each.
    """
    hours = (np.asarray(hour, dtype=int)[:, None] == np.arange(24)).astype(float)
    columns = [hours, np.asarray(weekend, dtype=float)[:, None], sun[:, None], sun[:, None] ** 2]
    if houses is not None:
        columns.append(houses)
    return np.concatenate(columns, axis=1)


@dataclass(frozen=True)
class _Line:
    """A ridge regression."""

    mean: np.ndarray
    weights: np.ndarray
    offset: float

    @classmethod
    def fit(cls, inputs: np.ndarray, target: np.ndarray) -> "_Line":
        mean = inputs.mean(axis=0)
        centred = inputs - mean
        offset = float(target.mean())
        spread = np.maximum(centred.var(axis=0), 1e-9)
        matrix = centred.T @ centred + np.diag(RIDGE * spread * len(target) + 1e-9)
        return cls(mean, np.linalg.solve(matrix, centred.T @ (target - offset)), offset)

    def predict(self, inputs: np.ndarray) -> np.ndarray:
        return (inputs - self.mean) @ self.weights + self.offset


@dataclass(frozen=True)
class LearnedModel:
    """Transformer load learned from a measurement at the transformer.

    Attributes:
        line: Regression over all days.
        below: Distance of the lower end of the range from the expected load.
        above: Distance of the upper end.
        days: Number of days it was learned from.
        coverage: Share of the time the range contained the measured load, on days that were
            used neither for the regression nor for the width of the range.
        season: Days of the year it was learned from.
        lowest: Lowest value of each input the model is used for.
        highest: Highest one.
    """

    line: _Line
    below: float
    above: float
    days: int
    coverage: float
    season: np.ndarray
    lowest: np.ndarray
    highest: np.ndarray

    @property
    def width(self) -> float:
        """Width of the range as part of the rated power."""
        return self.above - self.below

    @property
    def reliable(self) -> bool:
        """Whether the range contained the measured load often enough."""
        return self.coverage >= MIN_COVERAGE

    def season_gap_days(self, day_of_year: int) -> int:
        """Return the distance of a day to the nearest learned day of the year."""
        distance = np.abs(self.season - day_of_year)
        return int(np.minimum(distance, DAYS_OF_YEAR - distance).min())

    def covers(self, inputs: np.ndarray) -> np.ndarray:
        """Return for each row of ``features`` whether it is like the learned ones.

        Beyond them the regression only continues its lines, and the range says nothing. More sun
        than learned is allowed, see ``predict`` and ``sunnier``.
        """
        with np.errstate(invalid="ignore"):
            within = (inputs >= self.lowest) & (inputs <= self.highest)
        within[:, SUN_INPUT : SUN_INPUT + 2] = np.isfinite(inputs[:, SUN_INPUT : SUN_INPUT + 2])
        return within.all(axis=1)

    def predict(self, inputs: np.ndarray) -> LoadRange:
        """Return expected load and range for rows of ``features``.

        With more sun than learned the values are those of the sunniest learned day. The houses
        then feed back at least as much, so the lower end of the range needs another source.
        """
        known = inputs.copy()
        known[:, SUN_INPUT] = np.minimum(inputs[:, SUN_INPUT], self.highest[SUN_INPUT])
        known[:, SUN_INPUT + 1] = known[:, SUN_INPUT] ** 2
        expected = self.line.predict(known)
        return LoadRange(expected + self.below, expected + self.above, expected)

    def sunnier(self, inputs: np.ndarray) -> np.ndarray:
        """Return for each row of ``features`` whether it has more sun than all learned ones."""
        with np.errstate(invalid="ignore"):
            return inputs[:, SUN_INPUT] > self.highest[SUN_INPUT]


def _input_limits(inputs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return the lowest and highest value of each input for which a model is used."""
    lowest, highest = inputs.min(axis=0), inputs.max(axis=0)
    span = highest - lowest
    limits = lowest - SPAN_MARGIN * span, highest + SPAN_MARGIN * span
    lowest, highest = limits
    highest[:24] = inputs[:, :24].sum(axis=0) >= MIN_HOUR_ROWS
    highest[SUN_INPUT] = inputs[:, SUN_INPUT].max()
    return lowest, highest


def failed_days(load: np.ndarray, day: np.ndarray) -> np.ndarray:
    """Return for each row whether the measured load of its day can not be that of a transformer.

    A meter in kW that is read as W, or one that always shows the same, would teach a narrow range
    that raises no alarm, whatever the load is.

    Args:
        load: Measured load as part of the rated power, NaN where there is none.
        day: Number of the day of each row.
    """
    failed = np.zeros(len(load), dtype=bool)
    known = np.flatnonzero(np.isfinite(load))
    days, number = np.unique(day[known], return_inverse=True)
    for index in range(len(days)):
        rows = known[number == index]
        values = load[rows]
        constant = len(rows) >= MIN_CHECK_ROWS and np.ptp(values) < MIN_LOAD_SPREAD
        failed[rows] = constant or float(np.abs(values).max()) > MAX_LOAD
    return failed


def learn(
    inputs: np.ndarray, load: np.ndarray, day: np.ndarray, day_of_year: np.ndarray
) -> Optional[LearnedModel]:
    """Return a model of the transformer load, None with too few days.

    The days are dealt into groups. Each group is predicted by a regression over the others, so
    the errors are those on unknown days. The width of the range for a group comes from the
    errors of the other groups, and the coverage is counted with it.

    Args:
        inputs: Rows of ``features``.
        load: Measured load as part of the rated power.
        day: Number of the day of each row.
        day_of_year: Day of the year of each row.
    """
    valid = np.isfinite(load) & np.isfinite(inputs).all(axis=1)
    inputs, load, day, day_of_year = inputs[valid], load[valid], day[valid], day_of_year[valid]
    days, number = np.unique(day, return_inverse=True)
    if len(days) < MIN_LEARNING_DAYS:
        return None
    group = number % FOLDS
    error = np.empty(len(load))
    for fold in range(FOLDS):
        held_out = group == fold
        line = _Line.fit(inputs[~held_out], load[~held_out])
        error[held_out] = load[held_out] - line.predict(inputs[held_out])
    tails = ((1.0 - TARGET_COVERAGE) / 2.0, (1.0 + TARGET_COVERAGE) / 2.0)
    inside = np.empty(len(load), dtype=bool)
    for fold in range(FOLDS):
        held_out = group == fold
        low, high = np.quantile(error[~held_out], tails)
        inside[held_out] = (error[held_out] >= low) & (error[held_out] <= high)
    below, above = np.quantile(error, tails)
    lowest, highest = _input_limits(inputs)
    return LearnedModel(
        line=_Line.fit(inputs, load),
        below=float(below),
        above=float(above),
        days=len(days),
        coverage=float(inside.mean()),
        season=np.unique(day_of_year),
        lowest=lowest,
        highest=highest,
    )
