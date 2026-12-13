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
The plan refills the reserve only where that is cheaper than the price (cheap slots, PV surplus)
and keeps discharging where the import price is higher.
"""

import math
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Union

from akkudoktoreos.config.configabc import TimeWindow, TimeWindowSequence
from akkudoktoreos.utils.datetimeutil import DateTime, start_of_day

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


@dataclass(frozen=True)
class PlanningFloor:
    """Soft reserve of one run: the lowest planned SoC of each period should reach the floor.

    A period is one occurrence of a reserve window (for example 06:00-22:00 of one day). The
    objective charges ``value`` once per period for the largest shortfall of the planned state of
    charge below the floor at the slot boundaries of that period, not per slot. Planned
    discharge is not limited: where the import price is higher than the value, the plan keeps
    discharging below the floor.

    Attributes:
        floor_percent: Floor per slot boundary [%], index 0 is the start of the current slot and
            the last one the end of the run; 0.0 where no period applies.
        period: Period of each slot boundary, -1 where none applies. Boundary ``b`` belongs to
            the period of slot ``b`` if that slot starts inside a window occurrence, else to the
            period of slot ``b - 1`` (the end of a window occurrence still counts).
    """

    floor_percent: tuple[float, ...]
    period: tuple[int, ...]

    @property
    def periods(self) -> int:
        """Return the number of periods."""
        return max(self.period, default=-1) + 1


def window_occurrence_start(windows: TimeWindowSequence, moment: DateTime) -> Optional[DateTime]:
    """Return the start of the window occurrence that contains a moment, None outside.

    The first window of the sequence that contains the moment applies, as in
    ``reserve_window_percent``. Two slots belong to the same occurrence if this start is the
    same for both.
    """
    for window in windows.windows:
        if not window.contains(moment):
            continue
        current_day = start_of_day(moment)
        days_back = max(1, math.ceil(window.duration.total_seconds() / 86400) + 1)
        for offset in range(days_back + 1):
            start_day = current_day.subtract(days=offset)
            if not window._matches_start_date(start_day):
                continue
            start, end = window._window_start_end(start_day)
            if (moment - start).total_seconds() >= 0 and (end - moment).total_seconds() > 0:
                return start
        return None  # pragma: no cover - contains() found it above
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
        The floor and the period of every slot boundary.
    """
    per_slot = reserve_window_percent(
        windows, reserve_percent, slot0_datetime, 0, slots, slot_seconds
    )
    if all(value is None for value in per_slot):
        return None
    keys: list[Optional[DateTime]] = [
        window_occurrence_start(windows, slot0_datetime.add(seconds=slot * slot_seconds))
        if value is not None
        else None
        for slot, value in enumerate(per_slot)
    ]
    slot_period = [-1] * slots
    count = 0
    previous: Optional[DateTime] = None
    for slot in range(slots):
        key = keys[slot]
        if key is None:
            previous = None
            continue
        if previous is None or key != previous:
            count += 1
        slot_period[slot] = count - 1
        previous = key
    floor = [0.0] * (slots + 1)
    period = [-1] * (slots + 1)
    for boundary in range(slots + 1):
        slot = boundary if boundary < slots and slot_period[boundary] >= 0 else boundary - 1
        if slot < 0 or slot_period[slot] < 0:
            continue
        value = per_slot[slot]
        if value is None:  # pragma: no cover - a period has a value
            continue
        floor[boundary] = min(max(float(value), low_percent), high_percent)
        period[boundary] = slot_period[slot]
    return PlanningFloor(floor_percent=tuple(floor), period=tuple(period))


def planning_floor_shortfall(floor: PlanningFloor, soc_percent: Sequence[float]) -> list[float]:
    """Return the largest shortfall below the floor of each period [percent points].

    Args:
        floor: The soft reserve.
        soc_percent: State of charge at every slot boundary [%] (``slots + 1`` values).
    """
    shortfall = [0.0] * floor.periods
    for boundary, period in enumerate(floor.period):
        if period < 0 or boundary >= len(soc_percent):
            continue
        missing = floor.floor_percent[boundary] - float(soc_percent[boundary])
        if missing > shortfall[period]:
            shortfall[period] = missing
    return shortfall


def relax_running_occurrence(
    floor: PlanningFloor, free_soc_percent: Sequence[float]
) -> PlanningFloor:
    """Lower the floor of the window occurrence that is running at the start of the run.

    A floor that consumption the plan did not contain has used up is accepted for the rest of
    that occurrence: its floor becomes ``min(floor, M)``, where ``M`` is the lowest state of
    charge the battery reaches in the rest of the occurrence if it keeps covering the forecast
    load with PV charging and without grid charging (``free_soc_percent``). Without that, going
    below the floor would cost the value plus the refill in the next cheap slot, so the plan would
    hold the battery and import at a higher price (issue 1683). If the plan as made is kept,
    ``M`` is the floor and nothing changes; later occurrences keep the full floor.

    Args:
        floor: The soft reserve of the run.
        free_soc_percent: State of charge at every slot boundary [%] (``slots + 1`` values) of
            the battery covering the load without grid charging.

    Returns:
        The floor with the running occurrence relaxed; ``floor`` itself if none is running.
    """
    running = floor.period[0] if floor.period else -1
    if running < 0:
        return floor
    members = [
        boundary
        for boundary, period in enumerate(floor.period)
        if period == running and boundary < len(free_soc_percent)
    ]
    if not members:
        return floor
    lowest = min(float(free_soc_percent[boundary]) for boundary in members)
    values = list(floor.floor_percent)
    for boundary in members:
        values[boundary] = min(values[boundary], lowest)
    return PlanningFloor(floor_percent=tuple(values), period=floor.period)
