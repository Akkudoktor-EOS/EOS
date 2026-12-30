"""Which orders a run may have served, without evaluating every minute (candidate CS).

Gives exactly the masks of the direct evaluation. The openings of a window depend on the local
day only. Between two thresholds (a window opens or closes, or does so one run earlier, or a
local day begins) the answer does not change, so one sample per stretch is enough.
"""

import bisect
import math
from collections.abc import Sequence
from typing import Optional

from akkudoktoreos.config.configabc import TimeWindow
from akkudoktoreos.utils.datetimeutil import DateTime, start_of_day, to_duration

SECOND = 1_000_000
MINUTE = 60 * SECOND


def _us(moment: DateTime) -> int:
    """Return the moment in whole microseconds, exact for the resolution of date times."""
    return round(moment.timestamp() * SECOND)


def _allows(intervals: Sequence[tuple[int, int]], start: int, run: int, merge: bool) -> bool:
    """Return whether openings cover the run, with the rules of ``_windows_allow_run``."""
    end = start + run
    if any(opening <= start and end <= closing for opening, closing in intervals):
        return True
    if not merge:
        return False
    covered = start
    for opening, closing in sorted(i for i in intervals if i[0] < end and i[1] > start):
        if opening > covered:
            return False
        covered = max(covered, closing)
        if covered >= end:
            return True
    return False


class OrderMasks:
    """Masks of the orders (bit per cycle) that runs of one appliance may have served."""

    def __init__(
        self,
        shared: Optional[Sequence[TimeWindow]],
        cycles: Sequence[Sequence[TimeWindow]],
        run_seconds: float,
    ) -> None:
        """Prepare the masks.

        Args:
            shared: Windows of all cycles, None without a restriction.
            cycles: Windows of each cycle, empty without a restriction.
            run_seconds: Duration of a run.
        """
        self.shared = shared
        self.cycles = cycles
        self.run = round(run_seconds * SECOND)
        self.duration = to_duration(f"{run_seconds} seconds")
        self.samples = math.ceil(run_seconds / 60)
        self._days: dict[int, tuple[Optional[list[tuple[int, int]]], list[list[tuple[int, int]]]]]
        self._days = {}

    @staticmethod
    def _openings(windows: Sequence[TimeWindow], day: DateTime) -> list[tuple[int, int]]:
        """Return the openings of the windows that count for a run starting on the local day."""
        result = []
        for window in windows:
            days_back = math.ceil(window.duration.total_seconds() / 86400) + 1
            for offset in range(days_back + 1):
                anchor = day.subtract(days=offset)
                if window.date is not None and anchor.date() != window.date:
                    continue
                if window.day_of_week is not None and anchor.day_of_week != window.day_of_week:
                    continue
                if window.month is not None and anchor.month != window.month:
                    continue
                opening, closing = window._window_start_end(anchor)
                result.append((_us(opening), _us(closing)))
        return result

    def _day(self, midnight: int, day: DateTime) -> tuple:
        if midnight not in self._days:
            self._days[midnight] = (
                None if self.shared is None else self._openings(self.shared, day),
                [self._openings(windows, day) for windows in self.cycles],
            )
        return self._days[midnight]

    def _mask(self, openings: tuple, start: int, run: int) -> int:
        shared, cycles = openings
        if shared is not None and not _allows(shared, start, run, False):
            return 0
        mask = 0
        for cycle, intervals in enumerate(cycles):
            if not self.cycles[cycle] or _allows(intervals, start, run, True):
                mask |= 1 << cycle
        return mask

    def _stretches(
        self, first: DateTime, step: int, count: int, run: int
    ) -> tuple[list[int], list[int]]:
        """Return the first index and the mask of each stretch of samples with one mask.

        Args:
            first: First sample, local and timezone aware.
            step: Distance of two samples [microseconds].
            count: Number of samples.
            run: Duration the mask is evaluated for [microseconds].
        """
        origin = _us(first)
        last = origin + (count - 1) * step
        day = start_of_day(first)
        midnights: list[int] = []
        days: list[tuple] = []
        while not midnights or _us(day) <= last:
            midnights.append(_us(day))
            days.append(self._day(midnights[-1], day))
            day = start_of_day(day.add(days=1))
        thresholds = set(midnights[1:])
        for shared, cycles in days:
            for intervals in ([] if shared is None else [shared]) + cycles:
                for moments in intervals:
                    for moment in moments:
                        thresholds.update((moment, moment - run))
        indexes = {0}
        for threshold in thresholds:
            index = (threshold - origin) // step
            indexes.update(i for i in (index, index + 1) if 0 <= i < count)
        starts = sorted(indexes)
        masks = []
        for index in starts:
            moment = origin + index * step
            masks.append(self._mask(days[bisect.bisect_right(midnights, moment) - 1], moment, run))
        return starts, masks

    def of_run(self, start: DateTime) -> set[int]:
        """Return the masks of a run by its whole run, its start, or any part of it."""
        touched = 0
        masks = self._stretches(start, MINUTE, self.samples, SECOND)[1]
        for mask in masks:
            touched |= mask
        return {self._whole(start), masks[0], touched}

    def _whole(self, start: DateTime) -> int:
        """Return the mask of the whole run, which ends as in ``_windows_allow_run``."""
        seconds = ((start + self.duration) - start).total_seconds()
        day = start_of_day(start)
        return self._mask(self._day(_us(day), day), _us(start), round(seconds * SECOND))

    def of_samples(self, midnight: DateTime, now: DateTime, step: int) -> set[int]:
        """Return the masks of the runs that started at midnight and every step up to ``now``.

        Each run counts as in ``of_run``. Its samples are part of one series of minutes, so each
        stretch of this series is evaluated only once.

        Args:
            midnight: First start, local and timezone aware.
            now: No run started later.
            step: Distance of two starts [minutes].
        """
        count = (_us(now) - _us(midnight)) // (step * MINUTE) + 1
        if count <= 0:
            return set()
        total = (count - 1) * step + self.samples
        starts, points = self._stretches(midnight, MINUTE, total, SECOND)
        masks: set[int] = set()
        for minute in range(0, count * step, step):
            first = bisect.bisect_right(starts, minute) - 1
            last = bisect.bisect_left(starts, minute + self.samples)
            touched = 0
            for mask in points[first:last]:
                touched |= mask
            masks.update((self._whole(midnight.add(minutes=minute)), points[first], touched))
        return masks

    def of_past(self, midnight: DateTime, now: DateTime) -> set[int]:
        """Return the masks of every run that started since a moment and before ``now``.

        Every start counts, not samples: by its whole run and by its start. A run that only
        touches a window is not counted for it: such a run started off by some seconds, has
        ended before ``now``, and so the masks of the starts since the opening include it.
        """
        count = _us(now) - _us(midnight)
        if count <= 0:
            return set()
        masks = set(self._stretches(midnight, 1, count, self.run)[1])
        masks.update(self._stretches(midnight, 1, count, SECOND)[1])
        return masks
