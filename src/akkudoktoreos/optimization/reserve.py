"""Battery reserve for unplanned consumption.

The optimizer plans the battery for the forecast load only. A reserve keeps energy in the
battery for consumption the forecast does not contain, during the time windows in which it is
likely and grid energy is expensive:

- By the start of a window the planned state of charge has to reach the reserve, charged from
  PV or the grid in the slots before (the cheapest ones the plan finds).
- Inside a window planned discharge stops at the reserve. The battery itself may still go down
  to its minimum SoC for unplanned consumption: a slot the plan only holds at the reserve is
  sent as "discharge allowed".
- If a run starts inside a window below the reserve (the reserve was used), the plan holds the
  start SoC (no further planned discharge) and refills the reserve at the cheapest price: a slot
  of that window requires the full reserve again as soon as an earlier slot of the window could
  refill it for less than the slot's own import price, counting the round-trip losses of the
  battery. With time-of-use tariffs this refills in the cheap zone (for example around noon)
  for the expensive evening, but not at the expensive prices themselves. Without prices the
  window keeps the start SoC. The next window again requires the full reserve.

The functions here are pure. The request applies the result as a discharge floor of the battery
(``StorageParams.discharge_floor_pct``) and as a penalty of the objective
(``ObjectiveSettings.reserve_targets``). The settings, names and semantics are those of the
reserve of the former GENETIC optimizer (Akkudoktor-EOS pull request 1552).

The second mode, ``reserve_mode = "planning_floor"`` (issue 1683), is a soft reserve instead: no
discharge floor and no target at the window start, but a price for the lowest planned SoC of each
window occurrence below the reserve (``PlanningFloor``, ``ObjectiveSettings.planning_floors``).
The plan refills the reserve only where that is cheaper than the price (cheap slots, PV surplus).
A reserve that consumption the previous plan did not expect has used is not held
(``ReserveMemory``, ``carry_floor``): the floor of the running occurrence is lowered by it, but
only until the end of the next refill period that can refill what is missing (``refill_end``).
Consumption that is covered by charge the previous plan kept above the floor has not used the
reserve and leaves the floor where it is.
From there on the configured floor applies again, so a cheap band inside a long window refills
the reserve as it does between two windows. The end of a lowering is kept from run to run
(``lowered_until``); it can move earlier, never later, and without a refill period the floor
stays lowered to the end of the occurrence (``carry_running_floor``).
"""

import math
from dataclasses import dataclass, field, replace
from typing import Iterable, Mapping, Optional, Sequence, Union

from akkudoktoreos.config.configabc import TimeWindow, TimeWindowSequence
from akkudoktoreos.utils.datetimeutil import DateTime

# Default reserve window when only the reserve is configured: before the first demand in the
# morning until the end of the evening peak.
DEFAULT_RESERVE_WINDOW_START = "06:00"
DEFAULT_RESERVE_WINDOW_DURATION = "16 hours"


def default_reserve_time_windows() -> TimeWindowSequence:
    """Return the default reserve window, 06:00-22:00 every day in local time."""
    window = TimeWindow.model_validate(
        {"start_time": DEFAULT_RESERVE_WINDOW_START, "duration": DEFAULT_RESERVE_WINDOW_DURATION}
    )
    return TimeWindowSequence(windows=[window])


def reserve_window_mask(
    windows: TimeWindowSequence,
    slot0_datetime: DateTime,
    start_slot: int,
    end_slot: int,
    slot_seconds: float,
) -> list[bool]:
    """Return whether each slot starts inside a reserve window.

    Args:
        windows: Reserve windows in local wall-clock time.
        slot0_datetime: Start of slot 0, in the local time zone the windows are read in.
        start_slot: First slot (the current one).
        end_slot: Exclusive end slot.
        slot_seconds: Slot duration [s].

    Returns:
        One flag per slot ``start_slot ... end_slot - 1``.
    """
    return [
        windows.contains(slot0_datetime.add(seconds=slot * slot_seconds))
        for slot in range(start_slot, end_slot)
    ]


def reserve_window_percent(
    windows: TimeWindowSequence,
    reserve_percent: Optional[float],
    slot0_datetime: DateTime,
    start_slot: int,
    end_slot: int,
    slot_seconds: float,
) -> list[Optional[float]]:
    """Return the reserve of each slot.

    A slot that starts inside a window takes the ``value`` of the first window that contains it
    (value time windows), otherwise ``reserve_percent``. Outside the windows, or inside a window
    without a value when ``reserve_percent`` is None, the slot has no reserve.

    Args:
        windows: Reserve windows in local wall-clock time; windows may carry a ``value`` [%].
        reserve_percent: Reserve of windows without a value [%], None for none.
        slot0_datetime: Start of slot 0, in the local time zone the windows are read in.
        start_slot: First slot (the current one).
        end_slot: Exclusive end slot.
        slot_seconds: Slot duration [s].

    Returns:
        One reserve per slot ``start_slot ... end_slot - 1``; None where there is none.
    """
    percent: list[Optional[float]] = []
    for slot in range(start_slot, end_slot):
        moment = slot0_datetime.add(seconds=slot * slot_seconds)
        value: Optional[float] = None
        for window in windows.windows:
            if window.contains(moment):
                own = getattr(window, "value", None)
                value = float(own) if own is not None else reserve_percent
                break
        percent.append(value)
    return percent


@dataclass(frozen=True)
class ReserveTargets:
    """Reserve of one run, indexed from the current slot.

    Attributes:
        floor_percent: SoC planned discharge must not go below, per slot [%]. 0.0 outside the
            windows (the battery minimum applies).
        required_percent: SoC required at each slot boundary [%]: index 0 is the start of the
            current slot, index ``i`` the start of slot ``i`` and the last one the end of the
            run. 0.0 means no requirement.
        relaxed_slots: Number of leading window slots of a run that started inside a window
            below the reserve; they keep the start SoC unless a cheaper earlier slot of the
            window can refill the reserve for them.
    """

    floor_percent: tuple[float, ...]
    required_percent: tuple[float, ...]
    relaxed_slots: int


def reserve_targets(
    reserve_percent: Union[float, Sequence[float]],
    in_window: Sequence[bool],
    start_soc_percent: float,
    import_price_per_wh: Optional[Iterable[float]] = None,
    round_trip_efficiency: float = 1.0,
) -> ReserveTargets:
    """Return the discharge floor and the required SoC of one run.

    Args:
        reserve_percent: Reserve [%], one value for all slots or one per slot (see
            ``reserve_window_percent``; only window slots are read).
        in_window: Window flag per slot from the current slot on, see ``reserve_window_mask``.
        start_soc_percent: State of charge at the start of the current slot [%].
        import_price_per_wh: Import price per slot from the current slot on [EUR/Wh]. Used only
            when the run starts inside a window below the reserve, to refill it at the cheapest
            price; None (or too short) keeps the start SoC for that window.
        round_trip_efficiency: Charging times discharging efficiency of the battery, (0, 1].

    Returns:
        The targets. The SoC at the start of the current slot is measured, so it is never
        required.
    """
    slots = len(in_window)
    if isinstance(reserve_percent, (int, float)):
        percent = [float(reserve_percent)] * slots
    else:
        percent = [float(value) for value in reserve_percent]
        if len(percent) < slots:
            raise ValueError("reserve_percent needs one value per slot")
    floor = [percent[slot] if inside else 0.0 for slot, inside in enumerate(in_window)]

    # Started inside a window below the reserve: hold the start SoC, refill where it pays.
    relaxed = 0
    if slots and in_window[0] and start_soc_percent < percent[0]:
        while relaxed < slots and in_window[relaxed]:
            relaxed += 1
        held = max(start_soc_percent, 0.0)
        floor[:relaxed] = [min(held, percent[slot]) for slot in range(relaxed)]
        # Refill at the cheapest price: a later slot of this window needs the reserve again if an
        # earlier slot of the window was cheaper by more than the round-trip losses.
        prices = list(import_price_per_wh) if import_price_per_wh is not None else []
        efficiency = round_trip_efficiency if 0.0 < round_trip_efficiency <= 1.0 else 1.0
        if len(prices) >= relaxed:
            cheapest = float("inf")
            for slot in range(relaxed):
                price = float(prices[slot])
                if not math.isfinite(price):
                    continue
                if slot > 0 and cheapest / efficiency < price:
                    floor[slot] = percent[slot]
                cheapest = min(cheapest, price)

    # A boundary is required when a window slot starts or ends there: the reserve has to be
    # there when the window opens and still when it closes.
    required = [0.0] * (slots + 1)
    for boundary in range(1, slots + 1):
        value = floor[boundary - 1] if in_window[boundary - 1] else 0.0
        if boundary < slots and in_window[boundary]:
            value = max(value, floor[boundary])
        required[boundary] = value

    return ReserveTargets(
        floor_percent=tuple(floor), required_percent=tuple(required), relaxed_slots=relaxed
    )


# ---------------------------------------------------------------------------------------
# Planning floor (soft reserve, ``reserve_mode = "planning_floor"``)

# A window occurrence: index of the window in its sequence and the start of the occurrence.
OccurrenceKey = tuple[int, DateTime]


@dataclass(frozen=True)
class PlanningFloor:
    """Soft reserve of one run: the lowest planned SoC of each period should reach the floor.

    A period is one occurrence of a reserve window (for example 06:00-22:00 of one day). The
    objective charges the value once per refill group (``refill_groups``, one period without
    groups) for the largest shortfall of the planned state of charge below the floor at the slot
    boundaries of its periods, not per slot.

    The floor is a list of entries ``(boundary, period, percent)``, sorted by boundary: every slot
    that starts inside an occurrence gives the boundary at its start, and the last slot of an
    occurrence also the boundary at its end. A boundary can therefore belong to two periods, the
    one that ends and the one that starts there (adjacent windows). Boundary 0 is the start of the
    current slot, boundary ``slots`` the end of the run.

    Attributes:
        boundaries: Slot boundary of each entry.
        periods: Period of each entry.
        percents: Floor of each entry [%].
        keys: Window occurrence of each period, see ``window_occurrence``.
        value_eur_per_kwh: Price of one kWh of the largest shortfall of a period; None for the
            value of the objective settings.
        interrupted: Remaining floors of lower-priority occurrences active at the
            observation, even if they resume beyond the control horizon.
        groups: Refill group of each period (``refill_groups``); empty for one group per period.
            The largest shortfall of a group counts once.
        pending_percent: Sum of the deviations of the running occurrence from the expected
            state of charge so far [percent points] (``carry_floor``).
        unclipped_percent: Floor of the running occurrence before it is limited to the minimum
            SoC and the full floor [%] (``carry_floor``), None for its floor.
        caps: Highest state of charge the battery can reach at each entry's boundary without
            grid energy bought outside the refill slots [%] (see ``effective_percents``); empty
            for no cap.
        refill_points: Per slot, the charge the battery can take for the reserve [percent
            points of its capacity] (see ``refill_groups``); empty if unknown.
        lowered_until: End of the lowering of each occurrence with a lowered floor that ends
            before the occurrence does [s since the epoch] (``carry_running_floor``).
    """

    boundaries: tuple[int, ...]
    periods: tuple[int, ...]
    percents: tuple[float, ...]
    keys: tuple[OccurrenceKey, ...] = field(default=(), compare=False)
    value_eur_per_kwh: Optional[float] = None
    interrupted: Mapping[OccurrenceKey, float] = field(default_factory=dict, compare=False)
    groups: tuple[int, ...] = field(default=(), compare=False)
    pending_percent: float = field(default=0.0, compare=False)
    unclipped_percent: Optional[float] = field(default=None, compare=False)
    caps: tuple[float, ...] = field(default=(), compare=False)
    refill_points: tuple[float, ...] = field(default=(), compare=False)
    lowered_until: Mapping[OccurrenceKey, float] = field(default_factory=dict, compare=False)

    @property
    def effective_percents(self) -> tuple[float, ...]:
        """Return the floor of every entry that the objective charges [%].

        A grid refill outside the refill slots (``refill_groups``) costs about the price the
        energy saves when it is used after the window, so its only cost is the battery losses,
        while it would earn the full value of the reserve: the plan would buy expensive energy
        just to hold it through the window. The floor is therefore capped at the state of
        charge the battery reaches by holding, PV surplus and grid charging in refill slots
        (``caps``). The plan itself is not restricted: arbitrage stays as it was.
        """
        if not self.caps:
            return self.percents
        return tuple(min(percent, cap) for percent, cap in zip(self.percents, self.caps))

    @property
    def count(self) -> int:
        """Return the number of periods."""
        return max(self.periods, default=-1) + 1

    @property
    def running_period(self) -> int:
        """Return the period that contains the start of the run, -1 if none does."""
        for boundary, period in zip(self.boundaries, self.periods):
            if boundary == 0:
                return period
        return -1

    @property
    def entry_groups(self) -> tuple[int, ...]:
        """Return the refill group of every entry (its period without groups)."""
        if not self.groups:
            return self.periods
        return tuple(self.groups[period] for period in self.periods)

    def floor_at(self, boundary: int) -> float:
        """Return the highest floor of a boundary [%], 0.0 where no period applies."""
        return max(
            (pct for b, pct in zip(self.boundaries, self.percents) if b == boundary), default=0.0
        )

    def boundaries_of(self, period: int) -> list[int]:
        """Return the boundaries of a period, ascending."""
        return [b for b, p in zip(self.boundaries, self.periods) if p == period]

    def with_period_floor(
        self, period: int, percent: float, end: Optional[int] = None
    ) -> "PlanningFloor":
        """Return the floor with the entries of one period capped at ``percent``.

        Args:
            period: The period.
            percent: Highest floor of its entries [%].
            end: Only the entries before this slot boundary are capped; None for all of them.
        """
        percents = tuple(
            min(pct, percent) if p == period and (end is None or boundary < end) else pct
            for boundary, p, pct in zip(self.boundaries, self.periods, self.percents)
        )
        return replace(self, percents=percents)

    def period_floor(self, period: int) -> float:
        """Return the lowest floor of a period's entries [%] (its floor as one number)."""
        return min((pct for p, pct in zip(self.periods, self.percents) if p == period), default=0.0)


def window_occurrence(windows: TimeWindowSequence, moment: DateTime) -> Optional[OccurrenceKey]:
    """Return the window occurrence that contains a moment, None outside of all windows.

    The first window of the sequence that contains the moment applies, as in
    ``reserve_window_percent``. Two slots belong to the same occurrence if the key is equal, also
    when other windows lie in between (overlapping windows).
    """
    for index, window in enumerate(windows.windows):
        start = window.occurrence_start(moment)
        if start is not None:
            return index, start
    return None


def planning_floor(
    windows: TimeWindowSequence,
    reserve_percent: Optional[float],
    slot0_datetime: DateTime,
    slots: int,
    slot_seconds: float,
    low_percent: float = 0.0,
    high_percent: float = 100.0,
) -> Optional[PlanningFloor]:
    """Return the soft reserve of one run, None if no window occurrence lies in the run.

    Args:
        windows: Reserve windows in local wall-clock time; windows may carry a ``value`` [%].
        reserve_percent: Floor of windows without a value [%], None for none.
        slot0_datetime: Start of the current slot, in the local time zone of the windows.
        slots: Number of slots of the run.
        slot_seconds: Slot duration [s].
        low_percent: Lowest floor (the minimum SoC of the battery) [%].
        high_percent: Highest floor (the maximum SoC of the battery) [%].

    Returns:
        The floor entries and the occurrence of every period.
    """
    per_slot = reserve_window_percent(
        windows, reserve_percent, slot0_datetime, 0, slots, slot_seconds
    )
    keys: list[Optional[OccurrenceKey]] = [
        window_occurrence(windows, slot0_datetime.add(seconds=slot * slot_seconds))
        if slot == 0 or value is not None
        else None
        for slot, value in enumerate(per_slot)
    ]
    interrupted: dict[OccurrenceKey, float] = {}
    if keys and keys[0] is not None:
        for index, window in enumerate(windows.windows):
            if index <= keys[0][0]:
                continue
            start = window.occurrence_start(slot0_datetime)
            own = getattr(window, "value", None)
            target = reserve_percent if own is None else float(own)
            if start is not None and target is not None:
                interrupted[index, start] = min(high_percent, max(low_percent, target))
    if not interrupted and all(value is None for value in per_slot):
        return None
    ids: dict[OccurrenceKey, int] = {}
    entries: list[tuple[int, int, float]] = []
    for slot in range(slots):
        key = keys[slot]
        value = per_slot[slot]
        if key is None or value is None:
            continue
        period = ids.setdefault(key, len(ids))
        percent = min(max(float(value), low_percent), high_percent)
        entries.append((slot, period, percent))
        # The end of the occurrence counts for it as well, also where another one starts.
        if slot + 1 == slots or keys[slot + 1] != key:
            entries.append((slot + 1, period, percent))
    entries.sort(key=lambda entry: (entry[0], entry[1]))
    return PlanningFloor(
        boundaries=tuple(entry[0] for entry in entries),
        periods=tuple(entry[1] for entry in entries),
        percents=tuple(entry[2] for entry in entries),
        keys=tuple(sorted(ids, key=lambda key: ids[key])),
        interrupted=interrupted,
    )


def refill_groups(floor: PlanningFloor, refill_points: Sequence[float]) -> tuple[int, ...]:
    """Return the refill group of every period of a soft reserve.

    One stored kWh keeps the state of charge up in every window occurrence it is held through.
    Where the battery cannot be refilled between two occurrences, the reserve of the later one is
    the same energy as the one of the earlier one, and the full value for both shortfalls would
    pay for it twice: two short windows before the cheap night would then buy expensive grid
    energy that neither of them is worth alone. The objective therefore counts the largest
    shortfall of a group once. Occurrences belong to one group unless the battery can take more
    than ``SOC_TOLERANCE_POINTS`` between them where that pays for the reserve (a few watts of PV
    surplus do not split a group). Overlapping and adjacent occurrences share their group.

    Args:
        floor: The soft reserve.
        refill_points: Per slot, the charge the battery can take there for the reserve [percent
            points of its capacity]: PV surplus, and grid charging where the import price,
            counting the round-trip losses, lies below the value.

    Returns:
        The group of every period, numbered in the order of the periods' first boundaries.
    """
    count = floor.count
    if count == 0:
        return ()
    first = [math.inf] * count
    last = [-1] * count
    for boundary, period in zip(floor.boundaries, floor.periods):
        first[period] = min(first[period], boundary)
        last[period] = max(last[period], boundary)
    groups = [0] * count
    group = -1
    end = -1
    for period in sorted(range(count), key=lambda item: (first[item], item)):
        start = int(first[period])
        refilled = (
            start > end
            and sum(
                float(refill_points[slot]) for slot in range(end, min(start, len(refill_points)))
            )
            > SOC_TOLERANCE_POINTS
        )
        if group < 0 or refilled:
            group += 1
        groups[period] = group
        end = max(end, last[period])
    return tuple(groups)


def planning_floor_shortfall(floor: PlanningFloor, soc_percent: Sequence[float]) -> list[float]:
    """Return the largest shortfall below the floor of each period [percent points].

    Args:
        floor: The soft reserve.
        soc_percent: State of charge at every slot boundary [%] (``slots + 1`` values).
    """
    shortfall = [0.0] * floor.count
    for boundary, period, percent in zip(floor.boundaries, floor.periods, floor.percents):
        if boundary >= len(soc_percent):
            continue
        missing = percent - float(soc_percent[boundary])
        if missing > shortfall[period]:
            shortfall[period] = missing
    return shortfall


# ---------------------------------------------------------------------------------------
# Used floor: carried from run to run


# Deviations up to this size are not counted yet; they add up from run to run instead. The
# reading error of a whole-percent SoC sensor cancels out in that sum, consumption does not.
SOC_TOLERANCE_POINTS = 1.0


@dataclass(frozen=True)
class ReserveMemory:
    """What the last run planned for the soft reserve of one battery.

    Attributes:
        times: Moment of each slot boundary of the last run [s since the epoch]: the observation
            the run started from, then the end of every slot.
        soc_percent: Planned state of charge at these moments [%].
        floors: Floor the last run used per window occurrence [%] (lowered where a used floor was
            carried over).
        allowed_soc_percent: SoC when the executor uses all permitted discharges
            to cover forecast load, empty if no hold was released.
        interrupted: Occurrences temporarily superseded by a higher-priority window.
        pending_percent: Sum of the deviations of the running occurrence so far [percent
            points], positive for consumption the plan did not expect (``carry_floor``).
        unclipped_percent: Floor of the running occurrence before it was limited to the
            minimum SoC and the full floor [%], None for the floor in ``floors``.
        lowered_until: End of the lowering of the occurrences in ``floors`` [s since the
            epoch]; an occurrence without an entry is lowered to its end.
    """

    times: tuple[float, ...]
    soc_percent: tuple[float, ...]
    floors: Mapping[OccurrenceKey, float]
    allowed_soc_percent: tuple[float, ...] = ()
    interrupted: frozenset[OccurrenceKey] = frozenset()
    pending_percent: float = 0.0
    unclipped_percent: Optional[float] = None
    lowered_until: Mapping[OccurrenceKey, float] = field(default_factory=dict)

    def lowering_over(self, key: OccurrenceKey, moment: float) -> bool:
        """Return whether the lowering of an occurrence has ended by a moment."""
        until = self.lowered_until.get(key)
        return until is not None and moment >= until - 0.5

    def expected_percent(self, moment: float, *, use_permission: bool = False) -> Optional[float]:
        """Return the planned state of charge at a moment [%], None outside the last run."""
        values = (
            self.allowed_soc_percent
            if use_permission and self.allowed_soc_percent
            else self.soc_percent
        )
        times = self.times
        if len(times) < 2 or moment < times[0] or moment > times[-1]:
            return None
        for index in range(1, len(times)):
            if moment <= times[index]:
                left, right = times[index - 1], times[index]
                share = 0.0 if right <= left else (moment - left) / (right - left)
                low, high = values[index - 1], values[index]
                return float(low + (high - low) * share)
        return None  # pragma: no cover - the range check above covers it


def carried_floor(
    memory: Optional[ReserveMemory],
    key: OccurrenceKey,
    moment: float,
    measured_percent: float,
    full_percent: float,
    low_percent: float,
) -> float:
    """Return the floor of the running occurrence (see ``carry_floor``)."""
    return carry_floor(memory, key, moment, measured_percent, full_percent, low_percent)[0]


def carry_floor(
    memory: Optional[ReserveMemory],
    key: OccurrenceKey,
    moment: float,
    measured_percent: float,
    full_percent: float,
    low_percent: float,
    moments: Optional[Sequence[float]] = None,
) -> tuple[float, float, float]:
    """Return the floor of the running occurrence, lowered by the consumption the plan did not expect.

    A controller can follow the mode or use the discharge permission, so the last run expects a
    range of states of charge for now. Only a reading outside that range is a deviation: below
    it by the distance to the lower end (consumption the plan did not expect), above it by the
    distance to the upper end (negative, more energy than planned). The deviations of the
    occurrence add up from run to run and are never reset, so the reading error of each run
    cancels out with the next one (each run plans from its reading) and consumption of a
    fraction of a point per run is not lost. Once the sum lies more than
    ``SOC_TOLERANCE_POINTS`` away from zero it counts in full: the floor drops by it, or rises by
    it where more energy than planned arrived. The floor is limited to the minimum SoC and the
    full floor, but the unlimited value is carried, so energy above the plan is a credit against
    later consumption rather than being cut off. A new occurrence starts independently. After a
    restart only the measured charge is available as a buffer in an already running window.
    Once a lowering has ended (``ReserveMemory.lowered_until``) the occurrence starts again from
    the full floor and an empty sum.

    Only consumption that reaches the reserve uses it. The last plan may have kept charge above
    its floor: its spare is the smallest distance between its expected state of charge and its
    floor, from now for as long as the floor would be lowered (``moments``). Consumption the plan
    did not expect takes that charge first, and only the rest lowers the floor: the plan can go
    on as it was, without a floor below it that it never needed. The spare counts in both
    directions, so more energy than planned on top of such charge is room above the floor for
    the next plan, not a higher floor. A reading error is therefore taken back by the next run
    as it came, with or without spare, and the errors still cancel out.

    Args:
        memory: The last run, None for none.
        key: The running window occurrence.
        moment: Now (the observation of the run) [s since the epoch].
        measured_percent: State of charge measured now [%].
        full_percent: Floor of the occurrence from the configuration [%].
        low_percent: Lowest floor (the minimum SoC of the battery) [%].
        moments: Moments from now on at which the floor would be lowered [s since the epoch]:
            the slot boundaries of the occurrence up to the end of the lowering. None for all
            boundaries of the last run from now on.

    Returns:
        The floor [%], the sum of the deviations [percent points] and the unlimited floor [%].
    """
    if memory is not None and key not in memory.floors:
        return (full_percent, 0.0, full_percent)
    if memory is None or (expected := memory.expected_percent(moment)) is None:
        start = min(full_percent, max(low_percent, measured_percent))
        return (start, 0.0, start)

    over = memory.lowering_over(key, moment)
    previous = full_percent if over else max(low_percent, min(memory.floors[key], full_percent))
    if key in memory.interrupted:
        return (previous, 0.0, previous)
    unclipped = previous
    if not over and memory.unclipped_percent is not None:
        unclipped = memory.unclipped_percent
    allowed = memory.expected_percent(moment, use_permission=True)
    lower, upper = sorted((expected, allowed if allowed is not None else expected))
    deviation = max(0.0, lower - measured_percent) - max(0.0, measured_percent - upper)
    before = 0.0 if over else memory.pending_percent
    total = before + deviation
    change = _counted(total) - _counted(before)
    if change != 0.0:
        # Consumption is measured from the lower end of the expected range (a controller may use
        # the discharge permission), so the spare is the room below that course as well.
        spare = _plan_spare(
            memory,
            key,
            moment,
            lower if change > 0.0 else upper,
            max(previous, unclipped),
            full_percent,
            moments,
            use_permission=change > 0.0,
        )
        unclipped -= math.copysign(max(0.0, abs(change) - spare), change)
    if change > 0.0 and expected < min(previous, memory.soc_percent[0]) - 1e-9:
        # A previous plan with a short horizon may already have a shortfall, and a hold starting
        # below the floor can follow a permitted discharge: that deficit must not count again as
        # unexpected consumption, so the floor is capped at the measured charge instead.
        unclipped = min(unclipped, measured_percent)
    floor = max(low_percent, min(full_percent, unclipped))
    return (floor, total, unclipped)


def _counted(total: float) -> float:
    """Return the part of a sum of deviations that counts against the floor [percent points]."""
    return total if abs(total) > SOC_TOLERANCE_POINTS else 0.0


def _plan_spare(
    memory: ReserveMemory,
    key: OccurrenceKey,
    moment: float,
    expected_percent: float,
    floor_percent: float,
    full_percent: float,
    moments: Optional[Sequence[float]],
    *,
    use_permission: bool = False,
) -> float:
    """Return how far the last plan stayed above its floor [percent points], 0.0 if it did not.

    Args:
        memory: The last run.
        key: The running window occurrence.
        moment: Now [s since the epoch].
        expected_percent: State of charge the last run expected for now [%]: the end of its
            expected range the deviation is measured from.
        floor_percent: Floor the last run used for the occurrence [%]: the unlimited one where
            it carried energy above its plan. After the end of its lowering it used the full
            floor.
        full_percent: Floor of the occurrence from the configuration [%].
        moments: Moments from now on that count (see ``carry_floor``), None for all boundaries
            of the last run.
        use_permission: Measure from the course with all permitted discharges where it lies
            below the planned one (consumption), False for the planned course (energy above it).
    """
    until = memory.lowered_until.get(key)
    spare = expected_percent - floor_percent
    for instant in memory.times if moments is None else moments:
        if instant <= moment:
            continue
        planned = memory.expected_percent(instant)
        if planned is None:
            continue
        if use_permission:
            permitted = memory.expected_percent(instant, use_permission=True)
            planned = planned if permitted is None else min(planned, permitted)
        lowered = until is None or instant < until - 0.5
        spare = min(spare, planned - (floor_percent if lowered else full_percent))
    return max(0.0, spare)


def refill_end(refill_points: Sequence[float], missing_points: float, last: int) -> Optional[int]:
    """Return the slot boundary at which the reserve of the running occurrence can be full again.

    That is the end of the first refill period before the end of the occurrence that can refill
    what is missing: a run of consecutive slots in which the battery can take charge for the
    reserve, with at least the missing charge in total. A period that is too short does not
    count, the next one is tried.

    Args:
        refill_points: Per slot from the current one on, the charge the battery can take for
            the reserve [percent points of its capacity] (``PlanningFloor.refill_points``).
        missing_points: Charge that is missing to the configured floor [percent points].
        last: Last slot boundary of the occurrence in this run.

    Returns:
        The boundary, None if no such period ends by ``last``.
    """
    taken = 0.0
    slots = min(last, len(refill_points))
    for slot in range(slots + 1):
        points = float(refill_points[slot]) if slot < slots else 0.0
        if points > 0.0:
            taken += points
            continue
        if taken > 0.0 and taken >= missing_points - 1e-9:
            return slot
        taken = 0.0
    return None


def boundary_at(times: Sequence[float], moment: float) -> Optional[int]:
    """Return the first slot boundary after the current one that is not before a moment.

    Args:
        times: Moment of every slot boundary of the run [s since the epoch].
        moment: The moment [s since the epoch].

    Returns:
        The boundary, None if the moment lies after the run.
    """
    for boundary in range(1, len(times)):
        if times[boundary] >= moment - 0.5:
            return boundary
    return None


def carry_running_floor(
    floor: PlanningFloor,
    memory: Optional[ReserveMemory],
    times: Sequence[float],
    measured_percent: float,
    low_percent: float,
) -> PlanningFloor:
    """Return the soft reserve with the floor of the running occurrence carried from the last run.

    The floor is lowered by the reserve that was used (``carry_floor``), from now until the end
    of the next refill period that can refill what is missing (``refill_end``); the boundaries
    from there on keep the configured floor. Without such a period all boundaries of the
    occurrence are lowered.

    The end is kept for the following runs (``lowered_until``), which only move it earlier:
    inside the refill period the rest of it soon is too short to refill what is missing, and a
    new end would then move away with every run. A period that reaches the end of the run may
    go on behind it, so that end is used for this run but not kept.

    Args:
        floor: The soft reserve of this run with the configured floors.
        memory: The last run, None for none.
        times: Moment of every slot boundary of this run [s since the epoch]; the first one is
            the observation.
        measured_percent: State of charge measured now [%].
        low_percent: Lowest floor (the minimum SoC of the battery) [%].

    Returns:
        The soft reserve, unchanged (the same object) where nothing is carried.
    """
    running = floor.running_period
    if running < 0:
        return floor
    key = floor.keys[running]
    full = floor.period_floor(running)
    boundaries = floor.boundaries_of(running)
    moment = times[0]
    kept: Optional[float] = None
    if memory is not None and memory.expected_percent(moment) is not None:
        kept = memory.lowered_until.get(key)
        if kept is not None and kept <= moment + 0.5:
            kept = None

    def lowering_end(lowered: float) -> tuple[Optional[int], Optional[float]]:
        """Return the boundary a lowering to ``lowered`` ends at and the end to keep."""
        missing = full - min(lowered, measured_percent)
        end = refill_end(floor.refill_points, missing, boundaries[-1])
        until = times[end] if end is not None and end < len(times) - 1 else None
        if kept is not None and (until is None or kept < until):
            return boundary_at(times, kept), kept
        return end, until

    def carried_until(end: Optional[int]) -> tuple[float, float, float]:
        """Return the floor that is lowered at the boundaries before ``end`` (see ``carry_floor``)."""
        moments = [times[boundary] for boundary in boundaries if end is None or boundary < end]
        return carry_floor(memory, key, moment, measured_percent, full, low_percent, moments)

    # The spare of the last plan depends on how long the floor is lowered, and that on how far:
    # first the whole occurrence (the smallest spare), then the time the lowering would last.
    carried, pending, unclipped = carried_until(None)
    end: Optional[int] = None
    until: Optional[float] = None
    if carried < full - 1e-9:
        end, until = lowering_end(carried)
        if end is not None:
            carried, pending, unclipped = carried_until(end)
            end, until = lowering_end(carried)
    lowered_until = {name: value for name, value in floor.lowered_until.items() if name != key}
    result = floor
    if carried < full - 1e-9:
        if until is not None:
            lowered_until[key] = until
        result = result.with_period_floor(running, carried, end)
    if pending != 0.0 or unclipped != carried or lowered_until != dict(floor.lowered_until):
        result = replace(
            result,
            pending_percent=pending,
            unclipped_percent=unclipped,
            lowered_until=lowered_until,
        )
    return result


def auto_reserve_value(
    import_price_per_wh: Iterable[float],
    feed_in_tariff_per_wh: Iterable[float],
    round_trip_efficiency: float,
    charging_efficiency: float,
    grid_charging_efficiency: Optional[float] = None,
) -> float:
    """Return the value of one kWh of soft reserve from the prices of the run [EUR/kWh].

    Grid energy for the reserve has to cost less than the reserve is worth, energy used from it
    saves the import price. With a spread that covers the losses the value lies halfway
    between the cheapest refill (cheapest import price divided by the round-trip efficiency) and
    the most expensive import price. A negative midpoint gives a zero penalty.
    Without such a spread a grid refill costs more than the consumption it covers would cost from
    the grid later, so the value lies halfway between storing PV surplus (the feed-in tariff
    divided by charging efficiency) and storing grid energy at the cheapest import price. If
    even that does not pay, the value is 0 and the reserve has no effect.
    The value is paid once per refill group (``refill_groups``), not per window occurrence.

    Args:
        import_price_per_wh: Import price per slot [EUR/Wh].
        feed_in_tariff_per_wh: Feed-in tariff per slot [EUR/Wh].
        round_trip_efficiency: Share of grid energy that reaches the load through the battery:
            the AC to DC conversion of the inverter, charging, discharging and the DC to AC
            conversion, (0, 1].
        charging_efficiency: Charging efficiency of the battery, (0, 1]. PV surplus is stored
            with it alone.
        grid_charging_efficiency: Share of grid energy that is stored: the AC to DC conversion
            of the inverter and the charging efficiency, (0, 1]. None for the charging
            efficiency (no inverter losses).
    """
    prices = [float(p) for p in import_price_per_wh if math.isfinite(float(p))]
    if not prices:
        return 0.0
    round_trip = round_trip_efficiency if 0.0 < round_trip_efficiency <= 1.0 else 1.0
    charging = charging_efficiency if 0.0 < charging_efficiency <= 1.0 else 1.0
    grid_charging = (
        grid_charging_efficiency
        if grid_charging_efficiency is not None and 0.0 < grid_charging_efficiency <= 1.0
        else charging
    )
    refill = min(prices) / round_trip
    expensive = max(prices)
    if expensive > refill:
        return max(0.0, (refill + expensive) / 2.0 * 1000.0)
    tariffs = [float(t) for t in feed_in_tariff_per_wh if math.isfinite(float(t))]
    store = max(max(tariffs, default=0.0), 0.0) / charging
    # The objective values stored kWh. A grid refill incurs the conversion and charging losses
    # now, while discharge losses only matter when comparing import prices.
    grid_storage = min(prices) / grid_charging
    if store < grid_storage:
        return (store + grid_storage) / 2.0 * 1000.0
    return 0.0
