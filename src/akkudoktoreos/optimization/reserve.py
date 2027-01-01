"""Battery reserve for unplanned consumption.

The optimizer plans the battery for the forecast load only. A reserve keeps energy in the
battery for consumption the forecast does not contain, during the time windows in which it is
likely and grid energy is expensive:

- By the start of a window the planned state of charge has to reach the reserve, charged from
  PV or the grid in the slots before (the cheapest ones the plan finds).
- Inside a window planned discharge stops at the reserve: the plan buys the reserve on top of
  what the forecast needs there. The reserve is for what the plan does not contain.
- With an executor that applies the import threshold of the instructions
  (``adapter_supports_peak_shaving``), the instructions of the battery inside a window carry
  the grid import the plan expects in that slot as a threshold (``reserve_import_threshold_w``,
  sent as ``peak_shaving_threshold_w``), and where the reserve limits the planned discharge the
  instruction holds the battery: every watt above the planned import is consumption the plan
  does not contain. A slot in which the plan charges the battery from the grid or holds a full
  charge has no threshold of the reserve. The executor
  covers what the house draws beyond the plan from the battery, down to its minimum SoC, and
  leaves the reserve alone otherwise. No price or penalty decides about the use of the reserve.
- Without such an executor a threshold would be ignored and a held battery could not use its
  reserve at all. There a slot the plan only holds at the reserve is sent as "discharge
  allowed": the battery covers unplanned consumption from the reserve, and spends it on the
  planned load as well.
- If a run starts inside a window below the reserve (the reserve was used), the plan holds the
  start SoC (no further planned discharge) and refills the reserve at the cheapest price: a slot
  of that window requires the full reserve again as soon as an earlier slot of the window could
  refill it for less than the slot's own import price, counting the round-trip losses of the
  battery. With time-of-use tariffs this refills in the cheap zone (for example around noon)
  for the expensive evening, but not at the expensive prices themselves. Without prices the
  window keeps the start SoC. The next window again requires the full reserve.

With ``reserve_mode = "load_margin"`` a battery has no such floor. The energy of its reserve is
added to the load forecast of the windows ahead instead (``reserve_load_margin_wh``): the plan
then charges for that consumption before a window as for any other load. Once a window has
begun the plan follows the forecast again, the battery covers whatever comes, and what is not
consumed stays in it. Such a battery has no floor and no threshold of the reserve, also with
``adapter_supports_peak_shaving``.

The functions here are pure. The request applies the result as a discharge floor of the battery
(``StorageParams.discharge_floor_pct``) and as a penalty of the objective
(``ObjectiveSettings.reserve_targets``), or as load (``PlanningProblem.load_margin_wh``). The
settings, names and semantics are those of the reserve of the former GENETIC optimizer
(Akkudoktor-EOS pull request 1552).
"""

import math
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Union

from akkudoktoreos.config.configabc import TimeWindow, TimeWindowSequence
from akkudoktoreos.utils.datetimeutil import DateTime, start_of_day, to_duration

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


def _window_occurrences(
    window: TimeWindow, first: DateTime, last: DateTime
) -> list[tuple[float, float]]:
    """Return the occurrences of a window that overlap a period.

    An occurrence belongs to the calendar day it starts on (date, weekday and month restrictions
    apply to that day) and may have started before the period.

    Args:
        window: Window in local wall-clock time.
        first: Start of the period, in the local time zone the window is read in.
        last: Exclusive end of the period.

    Returns:
        Start and end of each occurrence as elapsed seconds since ``first``, in order of time.
    """
    days_back = max(1, math.ceil(window.duration.total_seconds() / 86400) + 1)
    day = start_of_day(start_of_day(first).subtract(days=days_back))
    period_seconds = (last - first).total_seconds()
    occurrences: list[tuple[float, float]] = []
    while (last - day).total_seconds() > 0:
        start = window.earliest_start_time(to_duration(0), day)
        available = window.available_duration(day)
        if start is not None and available is not None:
            begin = (start - first).total_seconds()
            end = begin + available.total_seconds()
            if end > max(begin, 0.0) and begin < period_seconds:
                occurrences.append((begin, end))
        day = start_of_day(day.add(days=1))
    return occurrences


def _uncovered(
    begin: float, end: float, covered: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Return the parts of ``begin ... end`` that none of the covered periods contains."""
    parts = [(begin, end)]
    for covered_begin, covered_end in covered:
        remaining: list[tuple[float, float]] = []
        for part_begin, part_end in parts:
            if covered_end <= part_begin or covered_begin >= part_end:
                remaining.append((part_begin, part_end))
                continue
            if covered_begin > part_begin:
                remaining.append((part_begin, covered_begin))
            if covered_end < part_end:
                remaining.append((covered_end, part_end))
        parts = remaining
    return parts


def reserve_load_margin_wh(
    windows: TimeWindowSequence,
    reserve_percent: Optional[float],
    min_soc_percent: float,
    max_soc_percent: float,
    capacity_wh: float,
    slot0_datetime: DateTime,
    start_slot: int,
    end_slot: int,
    slot_seconds: float,
    first_slot_fraction: float = 1.0,
) -> list[float]:
    """Return the load per slot that stands for the reserve of a battery [Wh].

    The reserve as a margin on the load forecast (``reserve_mode = "load_margin"``): the energy
    between the minimum SoC and the reserve is consumption the forecast may miss during a
    window. Every occurrence of a window that begins after the time of the run stands for that
    energy once, spread evenly over its duration: a slot carries the share of the time it
    overlaps the occurrence, also where a window does not start or end on a slot boundary.

    An occurrence that has begun carries no margin, and neither does the time of a window listed
    after it that it covers. The reserve is charged before a window; inside it the plan follows
    the forecast and the battery is free to cover whatever comes.

    Where windows overlap, the first window applies for the time they share, as for the reserve
    itself (``reserve_window_percent``); the later window keeps its rate for the rest of its
    time.

    Args:
        windows: Reserve windows in local wall-clock time; windows may carry a ``value`` [%].
        reserve_percent: Reserve of windows without a value [%], None for none.
        min_soc_percent: Minimum SoC of the battery [%].
        max_soc_percent: Maximum SoC of the battery [%]; the reserve is kept within the range.
        capacity_wh: Capacity of the battery [Wh].
        slot0_datetime: Start of slot 0, in the local time zone the windows are read in.
        start_slot: First slot (the current one).
        end_slot: Exclusive end slot.
        slot_seconds: Slot duration [s].
        first_slot_fraction: Part of the first slot still ahead, in (0, 1]; gives the time of
            the run.

    Returns:
        One margin per slot ``start_slot ... end_slot - 1``; 0.0 outside the windows and in an
        occurrence that has begun.
    """
    count = max(end_slot - start_slot, 0)
    margin = [0.0] * count
    if count == 0:
        return margin
    first = slot0_datetime.add(seconds=start_slot * slot_seconds)
    last = slot0_datetime.add(seconds=end_slot * slot_seconds)
    now = (1.0 - first_slot_fraction) * slot_seconds
    covered: list[tuple[float, float]] = []
    for window in windows.windows:
        own = getattr(window, "value", None)
        percent = float(own) if own is not None else reserve_percent
        reserve_wh = 0.0
        if percent is not None:
            percent = min(max(percent, min_soc_percent), max_soc_percent)
            reserve_wh = (percent - min_soc_percent) / 100.0 * capacity_wh
        occurrences = _window_occurrences(window, first, last)
        for begin, end in occurrences:
            if begin <= now + 1e-6:
                # Begun: nothing can be charged ahead of it any more.
                continue
            rate_wh_per_second = reserve_wh / (end - begin)
            for part_begin, part_end in _uncovered(begin, end, covered):
                lowest = max(int(part_begin // slot_seconds), 0)
                highest = min(math.ceil(part_end / slot_seconds), count)
                for index in range(lowest, highest):
                    overlap = min(part_end, (index + 1) * slot_seconds) - max(
                        part_begin, index * slot_seconds
                    )
                    if overlap > 0.0:
                        margin[index] += rate_wh_per_second * overlap
        covered.extend(occurrences)
    return margin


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
    passive_loss_percent: Optional[Sequence[float]] = None,
) -> ReserveTargets:
    """Return the discharge floor and the required SoC of one run.

    Args:
        reserve_percent: Reserve [%], one value for all slots or one per slot (see
            ``reserve_window_percent``; only window slots are read).
        in_window: Window flag per slot from the current slot on, see ``reserve_window_mask``.
        start_soc_percent: State of charge at the start of the current slot [%].
        import_price_per_wh: Import price per slot from the current slot on [EUR/Wh]. Used only
            when the run starts inside a window, to refill the reserve at the cheapest price;
            None (or too short) keeps the start SoC for that window.
        round_trip_efficiency: Charging times discharging efficiency of the battery, (0, 1].
        passive_loss_percent: Standby and self-discharge of each slot in percent points of the
            capacity, None for none. In the window the run starts in, the start SoC may fall by
            them until a cheaper slot refills the reserve or the window ends.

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

    window_end = 0  # end of the window the run starts in
    while window_end < slots and in_window[window_end]:
        window_end += 1
    # Refill at the cheapest price: a later slot of this window needs the reserve again if an
    # earlier slot of the window was cheaper by more than the round-trip losses.
    refill = [False] * slots
    prices = list(import_price_per_wh) if import_price_per_wh is not None else []
    efficiency = round_trip_efficiency if 0.0 < round_trip_efficiency <= 1.0 else 1.0
    if len(prices) >= window_end:
        cheapest = float("inf")
        for slot in range(window_end):
            price = float(prices[slot])
            if not math.isfinite(price):
                continue
            refill[slot] = slot > 0 and cheapest / efficiency < price
            cheapest = min(cheapest, price)

    # Started inside a window below the reserve: hold the start SoC, refill where it pays.
    relaxed = 0
    held = max(start_soc_percent, 0.0)
    if window_end and start_soc_percent < percent[0]:
        relaxed = window_end
        for slot in range(relaxed):
            if not refill[slot]:
                floor[slot] = min(held, percent[slot])

    # A boundary is required when a window slot starts or ends there: the reserve has to be
    # there when the window opens and still when it closes.
    needed = list(floor)  # at the end of each slot
    needed_at_start = list(floor)
    # Passive losses take the start SoC below the reserve; that is no reason to buy energy at
    # the price of the running window. The loss is made up in a cheaper slot of the window or
    # after it. A window without either keeps its SoC, or the reserve would drain day by day.
    if passive_loss_percent is not None and (window_end < slots or any(refill)):
        lost = 0.0
        for slot in range(window_end):
            holds = not refill[slot] and floor[slot] <= held
            if holds:
                needed_at_start[slot] = min(floor[slot], max(held - lost, 0.0))
            lost += passive_loss_percent[slot]
            if holds:
                needed[slot] = min(floor[slot], max(held - lost, 0.0))
    required = [0.0] * (slots + 1)
    for boundary in range(1, slots + 1):
        value = needed[boundary - 1] if in_window[boundary - 1] else 0.0
        if boundary < slots and in_window[boundary]:
            value = max(value, needed_at_start[boundary])
        required[boundary] = value

    return ReserveTargets(
        floor_percent=tuple(floor), required_percent=tuple(required), relaxed_slots=relaxed
    )


def reserve_import_threshold_w(planned_import_w: float) -> float:
    """Return the grid import above which a battery covers the house inside a reserve window.

    The planned import of the slot, rounded up to a whole watt: every watt above it, the
    ordinary deviation of the load from its forecast included, is consumption the plan does not
    contain and comes from the reserve. Where the instruction lets the battery discharge for the
    house, the threshold changes nothing.

    Args:
        planned_import_w: Grid import power the plan expects in the slot [W].
    """
    return float(math.ceil(max(planned_import_w, 0.0) - 1e-9))
