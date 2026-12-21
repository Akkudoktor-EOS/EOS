"""Start slots of household appliances: what the planning may choose between.

A household appliance runs complete cycles of a fixed load profile. The plan chooses the start
slot of every cycle; this module computes which start slots are allowed from the configuration
(time windows, earliest start, deadline, cycles per day, minimum gap) and the state of the
appliance (cycles already completed today, a run in progress).

``plan_appliance`` is the entry point of the request layer: it returns the run profile, the
fixed load of a run in progress and, per cycle that still has to run, the allowed start slots.
``estimate_daily_load`` gives the expected load of the daily appliances beyond the horizon,
which the value of stored energy needs.

The rules follow the former optimizer's appliance device and are tested against it.
"""

import itertools
import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np
from loguru import logger

from akkudoktoreos.config.configabc import TimeWindow, ValueTimeWindow
from akkudoktoreos.core.emplan import PlanningRejection
from akkudoktoreos.devices.appliancehistory import (
    OpenOrders,
    exact_rule_applies,
    safe_choices,
    touched_orders,
)
from akkudoktoreos.devices.appliancemasks import OrderMasks
from akkudoktoreos.devices.devicesabc import (
    ConsumerDeadlinePolicy,
    ConsumerScheduleMode,
)
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    Duration,
    compare_datetimes,
    start_of_day,
    to_duration,
)

# A run in progress whose start is more than this many run durations ago is taken as a stale
# report (the executor stopped updating it).
STALE_RUN_FACTOR = 2.0

# A run that starts at most this many seconds after its slot began counts as started at the
# slot start: windows, earliest start and deadline are checked from the slot start. A planning
# begins a little after its slot, and the plan is dispatched at its end.
START_GRACE_SECONDS = 120.0


def resample_power_to_slot_energy(
    power_w: Sequence[float],
    input_interval_seconds: float,
    slot_interval_seconds: float,
) -> np.ndarray:
    """Resample a piecewise-constant power profile to per-slot energy.

    Each input value ``power_w[i]`` is a constant power [W] over the interval
    ``[i * input_interval_seconds, (i + 1) * input_interval_seconds)``. The energy of every
    output slot is the time weighted integral of the input power over that slot, so the energy
    is conserved for any ratio of the two intervals (10 -> 15 or 20 -> 15 minutes included).

    Args:
        power_w: Power values [W] of a single run.
        input_interval_seconds: Duration of one input step [s] (> 0).
        slot_interval_seconds: Duration of one output slot [s] (> 0).

    Returns:
        Energy per slot [Wh]; the length is the number of slots the run occupies.
    """
    if not math.isfinite(input_interval_seconds) or input_interval_seconds <= 0:
        raise ValueError("Input interval must be finite and positive.")
    if not math.isfinite(slot_interval_seconds) or slot_interval_seconds <= 0:
        raise ValueError("Slot interval must be finite and positive.")
    if not len(power_w) or any(not math.isfinite(p) or p < 0 for p in power_w):
        raise ValueError("Power profile must contain finite non-negative values.")
    total_seconds = len(power_w) * input_interval_seconds
    n_slots = int(np.ceil(total_seconds / slot_interval_seconds - 1e-9))
    out = np.zeros(max(n_slots, 0), dtype=float)
    for i, power in enumerate(power_w):
        if power == 0.0:
            continue
        seg_start = i * input_interval_seconds
        seg_end = seg_start + input_interval_seconds
        first = int(seg_start // slot_interval_seconds)
        last = int((seg_end - 1e-9) // slot_interval_seconds)
        for j in range(first, last + 1):
            slot_start = j * slot_interval_seconds
            slot_end = slot_start + slot_interval_seconds
            overlap = min(seg_end, slot_end) - max(seg_start, slot_start)
            if overlap > 0:
                out[j] += power * overlap / 3600.0
    return out


@dataclass(frozen=True)
class RunSeparation:
    """Slots between the starts of two consecutive runs: the run plus the minimum gap.

    Attributes:
        slots: Distance after a run that starts with its slot.
        after_now: Distance after a run in slot 0. It starts at the planning time and not at the
            start of the slot, so it can end one slot later.
    """

    slots: int
    after_now: int

    def next_start(self, start: int) -> int:
        """Return the first slot at which another run may start after the one at ``start``."""
        return start + (self.after_now if start == 0 else self.slots)


class ApplianceDoesNotFitError(ValueError):
    """The runs of an appliance do not fit its windows, deadline and the horizon."""


class ApplianceTimes:
    """Run profile, run in progress and allowed start slots of one household appliance."""

    def __init__(
        self,
        settings: HomeApplianceCommonSettings,
        slot_duration_h: float,
        total_slots: int,
        *,
        completed_cycles: int = 0,
        run_started: Optional[DateTime] = None,
        ignore_deadline: bool = False,
        ignore_gap: bool = False,
    ) -> None:
        """Prepare one appliance.

        Args:
            settings: Configuration of the appliance.
            slot_duration_h: Duration of a slot [h].
            total_slots: Length of the horizon in slots; a run must end within it.
            completed_cycles: Cycles already completed on the first planning day.
            run_started: Start of the run in progress, None when the appliance is not running.
            ignore_deadline: Plan without the configured deadline.
            ignore_gap: Plan without the configured minimum gap between cycles.
        """
        if not math.isfinite(slot_duration_h) or slot_duration_h <= 0:
            raise ValueError("Slot duration must be finite and positive.")
        self.settings = settings
        self.device_id = settings.device_id
        self.slot_duration_h = slot_duration_h
        self.slot_seconds = slot_duration_h * 3600
        self.total_slots = total_slots
        self.schedule_mode = settings.schedule_mode
        self.earliest_start_datetime = settings.earliest_start_datetime
        self.deadline_datetime = None if ignore_deadline else settings.deadline_datetime
        self.deadline_policy = settings.deadline_policy
        self.deadline_relaxed = False
        self.num_cycles = settings.effective_num_cycles
        self.min_cycle_gap_h = 0 if ignore_gap else settings.min_cycle_gap_h
        self.completed_cycles = completed_cycles
        if completed_cycles > self.num_cycles:
            raise PlanningRejection("completed_cycles must not exceed num_cycles.")
        self.run_started = run_started
        self._build_run_profile()
        self.pinned_load = np.zeros(total_slots)
        self.pinned_end_slot = 0
        self.pinned_start_datetime: Optional[DateTime] = None
        self.pinned_end_datetime: Optional[DateTime] = None
        self.pinned_run_date: Any = None
        # All run starts reported for the planning day, the run in progress included.
        self.reported_starts: list[DateTime] = []
        # The end of these runs, if it is known: the time stamp by the one of their start.
        self.reported_ends: dict[float, float] = {}
        # Until when the count of completed cycles was reported as 0 on this day, a time stamp.
        self.none_completed_until: Optional[float] = None
        self.planning_time: Optional[DateTime] = None

    def _cycle_windows(self, cycle: int) -> list[ValueTimeWindow]:
        """Return the windows of a cycle by its position, empty if it has none."""
        windows = self.settings.cycle_time_windows
        return windows.cycle_windows(cycle) if windows else []

    def order_mask(self, start: DateTime, *, whole_run: bool) -> int:
        """Return the cycles whose windows contain the run, or only its start, as a bit set."""
        seconds = self.run_duration_seconds if whole_run else 1
        duration = to_duration(f"{seconds} seconds")
        shared = self.settings.time_windows
        if shared is not None and not self._windows_allow_run(shared.windows, start, duration):
            return 0
        mask = 0
        for cycle in range(self.num_cycles):
            windows = self._cycle_windows(cycle)
            if not windows or self._windows_allow_run(windows, start, duration, merge=True):
                mask |= 1 << cycle
        return mask

    def order_masks(self, start: DateTime) -> set[int]:
        """Return the orders a run may have served: by its whole run, its start, or any part.

        Reports can be some seconds off, so a run for a window may start just before it opens
        or end just after it closes. A larger mask is not more careful: it makes it easier to
        match the run to another order. Each reading is therefore checked on its own.
        """
        touched = 0
        offset = 0.0
        duration = self.run_duration_seconds
        while offset < duration:
            touched |= self.order_mask(start.add(seconds=offset), whole_run=False)
            offset += 60
        return {
            self.order_mask(start, whole_run=True),
            self.order_mask(start, whole_run=False),
            touched,
        }

    def open_orders(self, now: DateTime) -> tuple[list[set[int]], int, set[int], int]:
        """Return what is known of the runs of the planning day.

        A run of a ONCE appliance counts for the day if it ended at midnight or later. A run of a
        DAILY appliance counts for the day of its start. Runs of an appliance do not overlap, so
        at most one run without a reported start may have begun on the day before.

        Returns:
            The masks of each run with a reported start, and of the run that may have begun on
            the day before; the number of further runs, the masks these may have, and how many
            runs are left.
        """
        day = now.date()
        midnight = start_of_day(now)
        once = self.schedule_mode == ConsumerScheduleMode.ONCE
        starts = {
            start.timestamp(): start
            for start in self.reported_starts
            if start.date() == day or (once and self._reached(start, midnight))
        }
        running = self.run_in_progress and (once or self.pinned_run_date == day)
        if running and self.pinned_start_datetime is not None:
            starts[self.pinned_start_datetime.timestamp()] = self.pinned_start_datetime
        unknown = max(0, self.completed_cycles + int(running) - len(starts))
        run_seconds = self.run_duration_seconds
        step = min(self.slot_seconds, 900)
        possible = {0}
        # The samples of a run are minutes apart, and other steps do not meet them.
        if 0 < run_seconds < 86400 or (run_seconds > 0 and step % 60 == 0):
            masks = OrderMasks(
                None if self.settings.time_windows is None else self.settings.time_windows.windows,
                [self._cycle_windows(cycle) for cycle in range(self.num_cycles)],
                run_seconds,
            )
            fast: Optional[OrderMasks] = masks
            known = [masks.of_run(start) for start in starts.values()]
        else:
            fast = None
            known = [self.order_masks(start) for start in starts.values()]
        left = self.num_cycles - len(starts) - unknown
        # Without a run left, no order is planned today, whatever these runs have served. The
        # search is only worth it then if it is short.
        if unknown and (left > 0 or (fast is not None and run_seconds < 86400)):
            possible |= self._masks_of_starts(fast, midnight, now, step)
            if once and not self._none_before(midnight):
                # In steps back from midnight, so the first start is the earliest to reach it.
                back = run_seconds
                if run_seconds >= 86400:
                    back = back // step * step
                before = self._masks_of_starts(
                    fast, midnight.subtract(seconds=back), midnight, step
                )
                if not before <= possible:
                    known.append(possible | before)
                    unknown -= 1
        return known, unknown, possible, left

    def _masks_of_starts(
        self, fast: Optional[OrderMasks], first: DateTime, last: DateTime, step: float
    ) -> set[int]:
        """Return the masks of the runs that may have started from the first to the last moment.

        Args:
            fast: The search, None to evaluate each start on its own.
            first: First start, local and timezone aware.
            last: No run started later.
            step: Distance of two starts [s] if not every start is evaluated.
        """
        if fast is not None and self.run_duration_seconds < 86400:
            return fast.of_past(first, last)
        if fast is not None:
            return fast.of_samples(first, last, round(step / 60))
        masks: set[int] = set()
        moment = first
        while moment.timestamp() <= last.timestamp():
            masks |= self.order_masks(moment)
            moment = moment.add(seconds=step)
        return masks

    def _none_before(self, midnight: DateTime) -> bool:
        """Return whether no run of the day can have begun before midnight.

        A run ends at the latest after ``STALE_RUN_FACTOR`` run durations. If no cycle was
        completed by then, all completed cycles of the day are later runs.
        """
        latest_end = midnight.timestamp() + STALE_RUN_FACTOR * self.run_duration_seconds
        return self.none_completed_until is not None and self.none_completed_until >= latest_end

    def _reached(self, start: DateTime, moment: DateTime) -> bool:
        """Return whether a reported run ended at the moment or later, see ``reported_ends``."""
        end = self.reported_ends.get(start.timestamp())
        if end is None:
            end = start.timestamp() + self.run_duration_seconds
        return end >= moment.timestamp()

    def _build_run_profile(self) -> None:
        """Build the per-slot energy [Wh] of a single complete run."""
        settings = self.settings
        if settings.load_profile_power_w is not None:
            power = [float(value) for value in settings.load_profile_power_w]
            input_interval = settings.load_profile_interval_seconds or self.slot_seconds
        else:
            duration_h = settings.duration_h
            consumption_wh = settings.consumption_wh
            if duration_h is None or consumption_wh is None:
                raise ValueError("Flat appliance load requires duration and consumption.")
            power = [consumption_wh / duration_h]
            input_interval = duration_h * 3600
        self.run_energy_wh = resample_power_to_slot_energy(
            power, float(input_interval), float(self.slot_seconds)
        )
        self.run_slots = int(len(self.run_energy_wh))
        self.run_power_w = power
        self.run_power_interval_seconds = float(input_interval)
        self.run_duration_seconds = len(power) * float(input_interval)

    @property
    def run_in_progress(self) -> bool:
        """Whether a run in progress is pinned."""
        return self.pinned_start_datetime is not None

    def separation(self, slot0: DateTime) -> RunSeparation:
        """Return the distance between the starts of two consecutive cycles.

        Args:
            slot0: Local, timezone aware start of slot 0.
        """
        slots = self.run_slots + math.ceil(self.min_cycle_gap_h / self.slot_duration_h)
        after_now = slots
        if self._starts_within_slot(slot0) and not self._within_start_grace(slot0):
            end = self.run_end_datetime(0, slot0).timestamp() - slot0.timestamp()
            free = end + self.min_cycle_gap_h * 3600
            after_now = max(slots, math.ceil(free / self.slot_seconds - 1e-9))
        return RunSeparation(slots, after_now)

    def _starts_within_slot(self, slot0: DateTime) -> bool:
        """Return whether the planning time, a possible start, lies within slot 0."""
        now = self.planning_time
        return (
            now is not None
            and slot0.timestamp() < now.timestamp() < slot0.timestamp() + self.slot_seconds
        )

    def pin_run_in_progress(self, slot0: DateTime, observation: DateTime) -> None:
        """Fix the remainder of the run in progress as load from now on.

        A run in progress is kept until the device reports it as finished. Its remaining energy
        is placed from the observation time on, independent of windows and deadline. A run past
        its configured duration still runs: slot 0 stays occupied without extra energy. A start
        older than ``STALE_RUN_FACTOR`` run durations is taken as a stale report and ignored.

        Args:
            slot0: Local, timezone aware start of slot 0.
            observation: Moment of the planning (within slot 0).
        """
        self.planning_time = observation
        self.pinned_load = np.zeros(self.total_slots)
        self.pinned_end_slot = 0
        self.pinned_start_datetime = None
        self.pinned_end_datetime = None
        self.pinned_run_date = None
        started = self.run_started
        if started is None or self.total_slots <= 0:
            return
        timezone = slot0.timezone
        if timezone is None:
            raise ValueError("The slot origin must have a timezone.")
        started = started.in_timezone(timezone)
        now = observation.in_timezone(timezone)
        elapsed = (now - started).total_seconds()
        if elapsed < 0 or elapsed > STALE_RUN_FACTOR * self.run_duration_seconds:
            logger.error(
                "Home appliance '{}': run start {} is not plausible at {} "
                "(run duration {} s); planned as not running.",
                self.device_id,
                started,
                now,
                self.run_duration_seconds,
            )
            return
        slot_seconds = self.slot_seconds
        now_offset = (now - slot0).total_seconds()
        start_offset = (started - slot0).total_seconds()
        end_offset = start_offset + self.run_duration_seconds
        for index, power in enumerate(self.run_power_w):
            segment_start = max(start_offset + index * self.run_power_interval_seconds, now_offset)
            segment_end = start_offset + (index + 1) * self.run_power_interval_seconds
            while power > 0 and segment_start < segment_end:
                slot = int(segment_start // slot_seconds)
                if slot >= self.total_slots:
                    break
                part_end = min(segment_end, (slot + 1) * slot_seconds)
                self.pinned_load[slot] += power * (part_end - segment_start) / 3600.0
                segment_start = part_end
        self.pinned_end_slot = min(
            self.total_slots, max(1, math.ceil(end_offset / slot_seconds - 1e-9))
        )
        self.pinned_start_datetime = started
        self.pinned_end_datetime = max(started.add(seconds=self.run_duration_seconds), now)
        self.pinned_run_date = started.in_timezone(timezone).date()
        if elapsed >= self.run_duration_seconds:
            logger.info(
                "Home appliance '{}': run started {} is past its duration of {} s "
                "and still running; kept until the device reports it finished.",
                self.device_id,
                started,
                self.run_duration_seconds,
            )

    def next_cycle_earliest_slot(self) -> int:
        """Earliest slot for the next cycle: after a pinned run and its gap."""
        if not self.run_in_progress:
            return 0
        return self.pinned_end_slot + math.ceil(self.min_cycle_gap_h / self.slot_duration_h)

    def completed_cycles_on(self, first_date: Any) -> int:
        """Cycles counted as done on the first planning day, including a run in progress."""
        pinned = 0
        if self.run_in_progress and (
            self.schedule_mode == ConsumerScheduleMode.ONCE or self.pinned_run_date == first_date
        ):
            pinned = 1
        return min(self.num_cycles, self.completed_cycles + pinned)

    def _slot_offset(self, moment: DateTime, slot0: DateTime, *, round_up: bool) -> int:
        """Convert an absolute moment into a slot index relative to slot 0."""
        timezone = slot0.timezone
        if timezone is None:
            raise ValueError("The slot origin must have a timezone.")
        seconds = (moment.in_timezone(timezone) - slot0).total_seconds()
        exact = seconds / self.slot_seconds
        # The tolerance keeps a moment exactly on a slot boundary from moving to a neighbour.
        return math.ceil(exact - 1e-9) if round_up else math.floor(exact + 1e-9)

    def allowed_start_slots(
        self,
        *,
        slot0: DateTime,
        earliest_slot: int,
        horizon_end_slot: int,
        cycle_index: Optional[int] = None,
    ) -> list[int]:
        """Return the sorted start slots at which a full run is allowed.

        A start slot ``s`` is allowed when the complete run fits the horizon, the earliest start
        and the deadline (the run must have ended by then), and lies in one allowed time window
        (respecting weekday, date and month). When a deadline leaves no start at all and the
        policy is BEST_EFFORT, the deadline is dropped and only the earliest still possible
        start is offered (a warning is logged and ``deadline_relaxed`` is set); with several
        cycles all choices stay so that the earliest joint schedule can be found.

        Args:
            slot0: Local, timezone aware start of slot 0.
            earliest_slot: First slot the plan may use ("now").
            horizon_end_slot: Exclusive upper bound; a run must end at or before.
            cycle_index: Configured cycle index, independent of completed cycles.

        Returns:
            The allowed start slots (may be empty).
        """
        self.deadline_relaxed = False
        allowed = self._allowed_start_slots(
            slot0=slot0,
            earliest_slot=earliest_slot,
            horizon_end_slot=horizon_end_slot,
            apply_deadline=True,
            cycle_index=cycle_index,
        )
        if (
            allowed
            or self.deadline_datetime is None
            or self.deadline_policy == ConsumerDeadlinePolicy.STRICT
        ):
            return allowed
        relaxed = self._allowed_start_slots(
            slot0=slot0,
            earliest_slot=earliest_slot,
            horizon_end_slot=horizon_end_slot,
            apply_deadline=False,
            cycle_index=cycle_index,
        )
        if not relaxed:
            return relaxed
        self.deadline_relaxed = True
        earliest = relaxed[:1] if self.num_cycles == 1 else relaxed
        logger.warning(
            "Home appliance '{}': deadline {} can not be met - running as early as "
            "possible instead (BEST_EFFORT). Run ends {}.",
            self.device_id,
            self.deadline_datetime,
            self.run_end_datetime(earliest[0], slot0),
        )
        return earliest

    def open_start_slots(
        self,
        *,
        slot0: DateTime,
        earliest_slot: int,
        horizon_end_slot: int,
        cycle_index: int,
    ) -> list[int]:
        """Return the start slots at which a run of one slot would be allowed.

        Ignores the deadline; only starts that leave room for the full run before the horizon
        end count. Tells a horizon in which no window is open (nothing to plan) from one in
        which the open windows or the deadline leave no room for the full run.

        Args:
            slot0: Local, timezone aware start of slot 0.
            earliest_slot: First slot the plan may use ("now").
            horizon_end_slot: Exclusive upper bound; a run must end at or before.
            cycle_index: Configured cycle index, independent of completed cycles.

        Returns:
            The start slots (may be empty).
        """
        return self._allowed_start_slots(
            slot0=slot0,
            earliest_slot=earliest_slot,
            horizon_end_slot=min(horizon_end_slot, self.total_slots) - self.run_slots + 1,
            cycle_index=cycle_index,
            apply_deadline=False,
            run_slots=1,
        )

    def _allowed_start_slots(
        self,
        *,
        slot0: DateTime,
        earliest_slot: int,
        horizon_end_slot: int,
        cycle_index: Optional[int] = None,
        apply_deadline: bool,
        run_slots: Optional[int] = None,
    ) -> list[int]:
        """Compute the allowed start slots for one set of constraints.

        ``run_slots`` replaces the length of the run, see ``open_start_slots``.
        """
        duration_seconds = self.run_duration_seconds
        if run_slots is None:
            run_slots = self.run_slots
        else:
            # The open-window probe asks about at most one slot of the actual run.
            duration_seconds = min(duration_seconds, run_slots * self.slot_seconds)
        if run_slots <= 0:
            return []
        first_start = max(earliest_slot, 0)
        now = self.planning_time
        if now is not None and not self._within_start_grace(slot0):
            first_start = max(first_start, self._slot_offset(now, slot0, round_up=True))
        if self.earliest_start_datetime is not None:
            first_start = max(
                first_start,
                self._slot_offset(self.earliest_start_datetime, slot0, round_up=True),
            )
        last_start = min(horizon_end_slot, self.total_slots) - run_slots
        if apply_deadline and self.deadline_datetime is not None:
            latest = self.deadline_datetime.timestamp() - duration_seconds - slot0.timestamp()
            last_start = min(last_start, math.floor(latest / self.slot_seconds + 1e-9))
        # A run may start right away when the planning lies within slot 0: the windows, the
        # earliest start and the deadline are checked from the planning time on. The adapters
        # dispatch the plan once, at the end of the energy management run, so a start in a
        # later slot is only dispatched by a later run, which again plans within its slot 0.
        # Without this start such a run is moved by every run and never dispatched. Its energy
        # is placed from slot 0 on; the grid cannot shift the profile by the elapsed part of
        # slot 0. Once the start is reported, the run in progress is placed exactly.
        immediate = (
            now is not None
            and self._starts_within_slot(slot0)
            and earliest_slot <= 0
            and now.timestamp() - slot0.timestamp() + duration_seconds
            <= min(horizon_end_slot, self.total_slots) * self.slot_seconds + 1e-6
            and (
                self.earliest_start_datetime is None
                or self.earliest_start_datetime.timestamp() <= now.timestamp()
            )
            and (
                not apply_deadline
                or self.deadline_datetime is None
                or now.timestamp() + self.run_duration_seconds <= self.deadline_datetime.timestamp()
            )
        )
        if last_start < first_start and not immediate:
            return []
        if cycle_index is not None and not 0 <= cycle_index < self.num_cycles:
            raise ValueError("Cycle index is outside the configured cycle range.")
        cycle_windows = [] if cycle_index is None else self._cycle_windows(cycle_index)
        shared = self.settings.time_windows

        def windows_allow(start: DateTime, duration: Duration) -> bool:
            return (
                shared is None or self._windows_allow_run(shared.windows, start, duration)
            ) and (
                not cycle_windows
                or self._windows_allow_run(cycle_windows, start, duration, merge=True)
            )

        allowed: list[int] = []
        if immediate and now is not None and windows_allow(now, to_duration(duration_seconds)):
            allowed.append(0)
        run_duration = to_duration(f"{duration_seconds} seconds")
        for slot in range(first_start, last_start + 1):
            if slot == 0 and allowed:
                continue  # Already allowed from the planning time on.
            if windows_allow(slot0.add(seconds=slot * self.slot_seconds), run_duration):
                allowed.append(slot)
        return allowed

    def _within_start_grace(self, slot0: DateTime) -> bool:
        """Return whether the planning lies in the first ``START_GRACE_SECONDS`` of slot 0."""
        now = self.planning_time
        return now is not None and 0.0 <= now.timestamp() - slot0.timestamp() <= min(
            START_GRACE_SECONDS, self.slot_seconds
        )

    @staticmethod
    def _windows_allow_run(
        windows: Sequence[TimeWindow], start: DateTime, duration: Duration, *, merge: bool = False
    ) -> bool:
        """Check full coverage including windows anchored on previous local dates.

        Date, weekday and month restrictions belong to the window's opening day. Per-cycle
        windows keep their union semantics; shared windows require one complete containing
        occurrence. Offsets from the run start are compared, so the repeated hour of a DST
        transition cannot be mixed up.
        """
        intervals: list[tuple[float, float]] = []
        run_end = start + duration
        run_seconds = (run_end - start).total_seconds()
        # Noon is never skipped, so each day back has the right date.
        noon = start.replace(hour=12, minute=0, second=0, microsecond=0)
        for window in windows:
            days_back = math.ceil(window.duration.total_seconds() / 86400) + 1
            for offset in range(days_back + 1):
                anchor = noon.subtract(days=offset)
                if window.date is not None and anchor.date() != window.date:
                    continue
                if window.day_of_week is not None and anchor.day_of_week != window.day_of_week:
                    continue
                if window.month is not None and anchor.month != window.month:
                    continue
                opening, closing = window._window_start_end(anchor)
                opening_offset = (opening - start).total_seconds()
                closing_offset = (closing - start).total_seconds()
                if opening_offset <= 0 and run_seconds <= closing_offset:
                    return True
                if merge and opening_offset < run_seconds and closing_offset > 0:
                    intervals.append((opening_offset, closing_offset))
        covered_until = 0.0
        for opening_offset, closing_offset in sorted(intervals):
            if opening_offset > covered_until:
                break
            covered_until = max(covered_until, closing_offset)
            if covered_until >= run_seconds:
                return True
        return False

    def run_end_datetime(self, start_slot: int, slot0: DateTime) -> DateTime:
        """Return the moment at which a run started at ``start_slot`` finishes.

        A run in slot 0 starts at the planning time if that lies within the slot.
        """
        if start_slot == 0 and self.planning_time is not None and self._starts_within_slot(slot0):
            return self.planning_time.add(seconds=self.run_duration_seconds)
        return slot0.add(seconds=start_slot * self.slot_seconds + self.run_duration_seconds)

    def deadline_missed(self, starts: Sequence[int], slot0: DateTime) -> bool:
        """Whether the scheduled runs violate the configured deadline.

        A consumer that was not scheduled at all, or whose run ends after the deadline (a
        relaxed BEST_EFFORT deadline), counts as missed; a run in progress counts with its
        expected end.
        """
        if self.deadline_datetime is None:
            return False
        timezone = slot0.timezone
        if timezone is None:
            raise ValueError("The slot origin must have a timezone.")
        # A start within the grace of slot 0 counts as a start at the slot start.
        ends = [
            slot0.add(seconds=self.run_duration_seconds)
            if start == 0 and self._within_start_grace(slot0)
            else self.run_end_datetime(start, slot0)
            for start in starts
        ]
        if self.pinned_end_datetime is not None:
            ends.append(self.pinned_end_datetime)
        if not ends:
            return True
        deadline = self.deadline_datetime.in_timezone(timezone)
        # Compare instants: in the hour the clocks go back, the same wall time occurs twice.
        return any(compare_datetimes(end, deadline).gt for end in ends)


@dataclass(frozen=True)
class ApplianceRun:
    """One run an appliance still has to make within the horizon.

    Attributes:
        cycle: Configured cycle index.
        date: Local date of the run (daily appliances), None for a once appliance.
        allowed_starts: Allowed start slots, ascending, never empty.
        deadline_relaxed: The deadline could not be met; the run goes as early as possible.
    """

    cycle: int
    date: Any
    allowed_starts: tuple[int, ...]
    deadline_relaxed: bool = False


@dataclass(frozen=True)
class AppliancePlanInput:
    """What the planning needs to know about one appliance.

    Attributes:
        model: The appliance (run profile, run in progress).
        runs: The runs to plan, in chronological order of their allowed slots.
        separation: Minimum distance between the starts of consecutive runs.
        missing_runs: Number of due runs that do not fit and are not in ``runs``.
        strict_rule: The strict rule was used, so runs may be left out that would be safe.
        open_orders: The cycles that may still run on the first day, planned or not; None if the
            completed cycles are counted from the first one.
    """

    model: ApplianceTimes
    runs: tuple[ApplianceRun, ...]
    separation: RunSeparation
    missing_runs: int = 0
    strict_rule: bool = False
    open_orders: Optional[OpenOrders] = None


def plan_appliance(
    model: ApplianceTimes,
    slot0: DateTime,
    start_slot: int = 0,
    *,
    allow_missing: bool = False,
    strict: bool = False,
) -> AppliancePlanInput:
    """Compute the runs an appliance still has to make and the start slots of each.

    Daily appliances get one run per configured cycle and local day with a feasible full run;
    once appliances one run per cycle that is not completed. A run in progress counts as done
    for its day and delays the next cycle until after its end and the minimum gap.

    Args:
        model: The appliance, with its run in progress already pinned.
        slot0: Local, timezone aware start of slot 0.
        start_slot: First slot the plan may use.
        allow_missing: Leave out runs that do not fit and count them in ``missing_runs``
            instead of raising an error. Only the number of completed cycles is known, not
            which ones. A cycle is therefore never planned without the earlier ones that are
            still due that day: the next planning would take them as completed and plan this
            cycle again.

    Raises:
        ApplianceDoesNotFitError: If a run has no valid start within its windows, deadline and
            horizon, unless ``allow_missing`` is set.
    """
    first_date = slot0.date()
    cycles = range(model.num_cycles)
    completed = model.completed_cycles_on(first_date)
    earliest_slot = max(start_slot, model.next_cycle_earliest_slot())
    allowed_by_cycle: dict[int, list[int]] = {}
    relaxed_by_cycle: dict[int, bool] = {}
    for cycle in cycles:
        allowed_by_cycle[cycle] = model.allowed_start_slots(
            slot0=slot0,
            earliest_slot=earliest_slot,
            horizon_end_slot=model.total_slots,
            cycle_index=cycle,
        )
        relaxed_by_cycle[cycle] = model.deadline_relaxed
    if allow_missing:
        return _plan_open_orders(
            model, slot0, earliest_slot, allowed_by_cycle, relaxed_by_cycle, strict
        )
    groups: list[tuple[Any, int, list[int]]]
    if model.schedule_mode == ConsumerScheduleMode.ONCE:
        groups = [(None, c, allowed_by_cycle[c]) for c in cycles if c >= completed]
    else:
        by_date: dict[Any, dict[int, list[int]]] = {}
        for cycle, allowed in allowed_by_cycle.items():
            for slot in allowed:
                date = slot0.add(seconds=slot * model.slot_seconds).date()
                if date == first_date and cycle < completed:
                    continue
                by_date.setdefault(date, {}).setdefault(cycle, []).append(slot)
        groups = [
            (date, cycle, allowed)
            for date, cycle_slots in sorted(by_date.items())
            for cycle, allowed in sorted(cycle_slots.items())
        ]
        # A partially elapsed first day may have no feasible remaining run; later complete
        # days must keep all configured cycles.
        for date, cycle_slots in by_date.items():
            expected = {c for c in cycles if date != first_date or c >= completed}
            if set(cycle_slots) != expected:
                raise ApplianceDoesNotFitError(
                    f"Home appliance '{model.device_id}' has no complete cycle schedule on {date}."
                )
    runs: list[ApplianceRun] = []
    for date, cycle, allowed in groups:
        if not allowed:
            raise ApplianceDoesNotFitError(
                f"Home appliance '{model.device_id}' cycle {cycle} has no valid start within its "
                "windows, deadline and control horizon."
            )
        runs.append(ApplianceRun(cycle, date, tuple(allowed), relaxed_by_cycle[cycle]))
    # The plan places the runs in this order; cycle numbers identify windows, they do not
    # impose a temporal order.
    separation = model.separation(slot0)
    runs = _fitting_order(runs, separation) or sorted(runs, key=_start_order)
    planned = _pin_relaxed_runs(runs, separation)
    return AppliancePlanInput(model=model, runs=tuple(planned), separation=separation)


def _plan_open_orders(
    model: ApplianceTimes,
    slot0: DateTime,
    earliest_slot: int,
    allowed_by_cycle: dict[int, list[int]],
    relaxed_by_cycle: dict[int, bool],
    strict: bool,
) -> AppliancePlanInput:
    """Plan the orders that are open in every possible history, as many as fit.

    Cycle numbers only name the orders, they do not impose an order.
    """
    separation = model.separation(slot0)
    first_date = slot0.date()
    once = model.schedule_mode == ConsumerScheduleMode.ONCE
    by_date: dict[Any, list[ApplianceRun]] = {first_date: []}
    for cycle, allowed in allowed_by_cycle.items():
        slots: dict[Any, list[int]] = {}
        for slot in allowed:
            date = first_date if once else slot0.add(seconds=slot * model.slot_seconds).date()
            slots.setdefault(date, []).append(slot)
        for date, starts in slots.items():
            by_date.setdefault(date, []).append(
                ApplianceRun(cycle, None if once else date, tuple(starts), relaxed_by_cycle[cycle])
            )
    now = model.planning_time or slot0
    known, unknown, possible, left = model.open_orders(now)
    today = by_date.pop(first_date)
    strict = strict or not exact_rule_applies(model.num_cycles)
    if strict:
        orders = OpenOrders(
            model.num_cycles, left, touched=touched_orders(known, unknown, possible)
        )
    else:
        orders = OpenOrders(
            model.num_cycles,
            left,
            safe=safe_choices(model.num_cycles, known, unknown, possible),
        )
    chosen = _choose_orders(today, orders, separation)
    # An order that is only left out to be careful is not missing: it may have been served.
    missing = orders.most() - len(chosen) if once or today else 0
    runs = chosen
    for _, later in sorted(by_date.items()):
        missing += model.num_cycles - len(later)
        for run in sorted(later, key=_start_order):
            option = _fitting_order([*runs, run], separation)
            if option:
                runs = option
            else:
                missing += 1
    planned = _pin_relaxed_runs(runs, separation)
    return AppliancePlanInput(
        model=model,
        runs=tuple(planned),
        separation=separation,
        missing_runs=missing,
        strict_rule=strict,
        open_orders=orders,
    )


def _choose_orders(
    runs: Sequence[ApplianceRun],
    orders: OpenOrders,
    separation: RunSeparation,
    *,
    planned: int = 0,
    earliest: int = 0,
) -> list[ApplianceRun]:
    """Return the runs of the first day to place: as many as are allowed and fit together.

    The plan and the load estimate use this choice.

    Args:
        runs: The run of each order that has a start.
        orders: The orders that may still be run.
        separation: Distance between the starts of two runs.
        planned: Orders (bit set) that are already planned and are no longer chosen.
        earliest: First slot a run may start at.
    """
    if orders.safe is None:
        chosen: list[ApplianceRun] = []
        for run in sorted(runs, key=_start_order):
            option = [*chosen, run]
            choice = planned | sum(1 << r.cycle for r in option)
            if orders.allows(choice):
                chosen = _fitting_order(option, separation, earliest) or chosen
        return chosen
    for size in range(min(len(runs), max(orders.left, 0)), 0, -1):
        options = [
            ordered
            for option in itertools.combinations(runs, size)
            if orders.allows(planned | sum(1 << run.cycle for run in option))
            if (ordered := _fitting_order(option, separation, earliest))
        ]
        if options:
            return min(options, key=lambda option: sorted(r.allowed_starts[-1] for r in option))
    return []


def _may_run_today(planned: AppliancePlanInput, cycle: int, first_date: Any) -> bool:
    """Return whether a cycle may run on the first day, if no other one does."""
    if planned.open_orders is not None:
        return planned.open_orders.allows(1 << cycle)
    return cycle >= planned.model.completed_cycles_on(first_date)


def _start_order(run: ApplianceRun) -> tuple[int, int, int]:
    """Return the sort key of a run: by its earliest and latest start, then by cycle."""
    return run.allowed_starts[0], run.allowed_starts[-1], run.cycle


def _fitting_order(
    runs: Sequence[ApplianceRun], separation: RunSeparation, earliest: int = 0
) -> list[ApplianceRun]:
    """Try the earliest windows first, then the reverse pair or the earliest closing windows."""
    ordered = sorted(runs, key=_start_order)
    if _fit_in_order(ordered, separation, earliest):
        return ordered
    alternative = (
        ordered[::-1] if len(ordered) == 2 else sorted(ordered, key=lambda r: r.allowed_starts[-1])
    )
    if alternative != ordered and _fit_in_order(alternative, separation, earliest):
        return alternative
    return []


def _fit_in_order(
    runs: Sequence[ApplianceRun], separation: RunSeparation, earliest: int = 0
) -> bool:
    """Return whether all runs fit one after the other, each at its earliest start."""
    for run in runs:
        index = bisect_left(run.allowed_starts, earliest)
        if index == len(run.allowed_starts):
            return False
        earliest = separation.next_start(run.allowed_starts[index])
    return True


def daily_run_has_no_room(planned: AppliancePlanInput, slot0: DateTime) -> bool:
    """Return whether a daily appliance has no run although its windows are open.

    They or the deadline are too short for the full run of a cycle that is still due. A horizon
    in which no window is open has nothing to plan. The first day counts on its own: a cycle
    that is still due today and has an open window today is not served by tomorrow's run.

    Args:
        planned: The planning input of the appliance.
        slot0: Local, timezone aware start of slot 0.
    """
    model = planned.model
    if model.schedule_mode != ConsumerScheduleMode.DAILY:
        return False
    first_date = slot0.date()
    # A run planned today means the open orders were chosen; those left out are counted as
    # missing runs.
    planned_today = any(run.date == first_date for run in planned.runs)
    for cycle in range(model.num_cycles):
        for slot in model.open_start_slots(
            slot0=slot0,
            earliest_slot=model.next_cycle_earliest_slot(),
            horizon_end_slot=model.total_slots,
            cycle_index=cycle,
        ):
            date = slot0.add(seconds=slot * model.slot_seconds).date()
            if date == first_date:
                if not planned_today and _may_run_today(planned, cycle, first_date):
                    return True
            elif not planned.runs:
                return True
    return False


def _pin_relaxed_runs(runs: list[ApplianceRun], separation: RunSeparation) -> list[ApplianceRun]:
    """Reduce the runs of a missed deadline to the earliest joint placement.

    The deadline is already missed, so these runs go as soon as possible rather than as cheap
    as possible: each takes the earliest allowed slot that keeps the gap to the run before.
    """
    result: list[ApplianceRun] = []
    previous: Optional[int] = None
    for run in runs:
        starts = run.allowed_starts
        usable = [s for s in starts if previous is None or s >= separation.next_start(previous)]
        if run.deadline_relaxed and usable:
            starts = (usable[0],)
        result.append(ApplianceRun(run.cycle, run.date, starts, run.deadline_relaxed))
        previous = usable[0] if usable else starts[0]
    return result


def estimate_daily_load(
    inputs: Sequence[AppliancePlanInput],
    slot0: DateTime,
    start_slot: int,
    end_slot: int,
    *,
    skip_planned_days: bool = False,
) -> np.ndarray:
    """Return the expected load of the daily appliances over a slot range [Wh per slot].

    Daily appliances repeat once per local day, so their load is part of the demand beyond the
    horizon even though the plan never schedules it there. Each (day, cycle) run is placed at
    its earliest allowed start inside its time window; cycles of one appliance on one day keep
    the minimum gap. A deadline only limits the run it was set for and does not cap the
    following days. Once appliances have no recurring schedule and are left out.

    Args:
        inputs: The appliances as planned.
        slot0: Local, timezone aware start of slot 0.
        start_slot: First slot of the range.
        end_slot: Exclusive end slot of the range.
        skip_planned_days: Leave out the cycles that are already planned on a local day
            within the horizon, so a day that straddles the horizon end is not counted twice.

    Returns:
        Load per slot over ``[start_slot, end_slot)``.
    """
    estimate = np.zeros(max(end_slot - start_slot, 0), dtype=float)
    if start_slot >= end_slot:
        return estimate
    first_date = slot0.date()
    for item in inputs:
        appliance = item.model
        if appliance.schedule_mode != ConsumerScheduleMode.DAILY:
            continue
        # The configured appliance only spans the horizon, so its window logic cannot see the
        # tail: a probe sized to the estimated range shares the parameters (windows, earliest
        # start) but has no deadline.
        probe = ApplianceTimes(
            appliance.settings,
            appliance.slot_duration_h,
            end_slot,
            completed_cycles=appliance.completed_cycles,
            ignore_deadline=True,
        )
        by_date: dict[Any, dict[int, list[int]]] = {}
        for cycle in range(appliance.num_cycles):
            allowed = probe.allowed_start_slots(
                slot0=slot0, earliest_slot=start_slot, horizon_end_slot=end_slot, cycle_index=cycle
            )
            for slot in allowed:
                date = slot0.add(seconds=slot * appliance.slot_seconds).date()
                if date == first_date and not _may_run_today(item, cycle, first_date):
                    continue
                by_date.setdefault(date, {}).setdefault(cycle, []).append(slot)
        after_planned: dict[Any, int] = {}
        if skip_planned_days:
            done = {(run.date, run.cycle) for run in item.runs}
            by_date = {
                date: {cycle: s for cycle, s in cycles.items() if (date, cycle) not in done}
                for date, cycles in by_date.items()
            }
            # The planned runs end and keep their gap before any other run of their day, each
            # at its earliest start after the run before, as in the plan.
            earliest = 0
            for run in item.runs:
                start = next((slot for slot in run.allowed_starts if slot >= earliest), None)
                earliest = item.separation.next_start(
                    run.allowed_starts[0] if start is None else start
                )
                after_planned[run.date] = max(after_planned.get(run.date, 0), earliest)
        separation = item.separation
        first_start = max(start_slot, appliance.next_cycle_earliest_slot())
        for date, cycle_slots in by_date.items():
            earliest = max(first_start, after_planned.get(date, 0))
            order = sorted(cycle_slots, key=lambda c: cycle_slots[c][0])
            if date == first_date and item.open_orders is not None:
                possible = [
                    ApplianceRun(cycle, date, free)
                    for cycle, slots in cycle_slots.items()
                    if (free := tuple(slot for slot in slots if slot >= earliest))
                ]
                planned = sum(1 << run.cycle for run in item.runs if run.date == date)
                chosen = _choose_orders(
                    possible,
                    item.open_orders,
                    separation,
                    planned=planned if skip_planned_days else 0,
                    earliest=earliest,
                )
                order = [run.cycle for run in chosen]
            elif len(cycle_slots) > 1:
                candidates = [ApplianceRun(c, date, tuple(cycle_slots[c])) for c in order]
                fitting = _fitting_order(candidates, separation, earliest)
                if fitting:
                    order = [run.cycle for run in fitting]
            for cycle in order:
                starts = [slot for slot in cycle_slots[cycle] if slot >= earliest]
                if not starts:
                    continue
                start = starts[0]
                run_end = min(start + appliance.run_slots, end_slot)
                estimate[start - start_slot : run_end - start_slot] += appliance.run_energy_wh[
                    : run_end - start
                ]
                earliest = separation.next_start(start)
    return estimate
