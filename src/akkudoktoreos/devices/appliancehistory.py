"""Which orders of a day an appliance may still run, given what is reported (candidate CS).

A run serves one order: one configured cycle of one local day. The reports only say how many runs
there were and when some of them started. A history is one possible set of past runs. An order may
be planned only if, in every possible history, all past runs can be matched to the other orders.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional

# Above any of these the strict rule applies, with a warning: cycles of an appliance per day,
# sets of orders the exact rule looks at per appliance, and appliances. Never a time limit.
MAX_EXACT_CYCLES = 8
MAX_ORDER_SETS = 256
MAX_EXACT_APPLIANCES = 10


@dataclass(frozen=True)
class OpenOrders:
    """The orders of the planning day that may still be run. Every check uses this rule.

    Attributes:
        num_orders: Number of orders of the day.
        left: How many runs are left for the day.
        touched: Orders a past run may have served; only for the strict rule.
        safe: The result of ``safe_choices``, None for the strict rule.
    """

    num_orders: int
    left: int
    touched: int = 0
    safe: Optional[Sequence[bool]] = None

    def allows(self, choice: int) -> bool:
        """Return whether all orders of the choice (bit set) may be run."""
        if choice.bit_count() > self.left:
            return False
        return not choice & self.touched if self.safe is None else self.safe[choice]

    def most(self) -> int:
        """Return how many orders may be run at most."""
        if self.safe is None:
            return max(0, min(self.left, self.num_orders - self.touched.bit_count()))
        return max((c.bit_count() for c in range(len(self.safe)) if self.allows(c)), default=0)


def exact_rule_applies(num_orders: int) -> bool:
    """Return whether the exact rule is evaluated for an appliance with this many orders."""
    return num_orders <= MAX_EXACT_CYCLES and 1 << num_orders <= MAX_ORDER_SETS


def safe_choices(
    num_orders: int, known: Sequence[set[int]], unknown: int, possible: set[int]
) -> list[bool]:
    """Return for each choice of orders (bit set) whether it is open in every history.

    A choice Q is open in every history exactly if, for every set S of orders that contains Q,
    at most ``len(S) - len(Q)`` past runs can serve different orders of S at once. Only readings
    that lie entirely in S count. This replaces the enumeration of all histories.

    Args:
        num_orders: Number of orders of the day.
        known: For each run with a reported start, the masks it may have.
        unknown: Number of further runs, whose start is not known.
        possible: The masks such a run may have.
    """
    size = 1 << num_orders
    unknown = min(unknown, num_orders)
    spare = [0] * size
    for orders in range(size):
        options = [_union_within(masks, orders) for masks in known]
        options += [_union_within(possible, orders)] * unknown
        spare[orders] = orders.bit_count() - _matching(options, num_orders)
    for order in range(num_orders):
        for orders in range(size):
            if not orders >> order & 1:
                spare[orders] = min(spare[orders], spare[orders | 1 << order])
    return [choice.bit_count() <= spare[choice] for choice in range(size)]


def touched_orders(known: Sequence[set[int]], unknown: int, possible: set[int]) -> int:
    """Return all orders that a past run may have served; the strict rule leaves them out."""
    touched = 0
    for masks in [*known, possible] if unknown else known:
        for mask in masks:
            touched |= mask
    return touched


def _union_within(masks: set[int], orders: int) -> int:
    """Return the union of the masks that lie entirely in ``orders``."""
    union = 0
    for mask in masks:
        if not mask & ~orders:
            union |= mask
    return union


def _matching(options: Sequence[int], num_orders: int) -> int:
    """Return how many runs can serve different orders at once."""
    taken = [-1] * num_orders

    def place(run: int, seen: int) -> tuple[bool, int]:
        free = options[run] & ~seen
        while free:
            order = (free & -free).bit_length() - 1
            seen |= 1 << order
            placed = taken[order] < 0
            if not placed:
                placed, seen = place(taken[order], seen)
            if placed:
                taken[order] = run
                return True, seen
            free = options[run] & ~seen
        return False, seen

    return sum(place(run, 0)[0] for run in range(len(options)) if options[run])


def run_ends(
    reports: Mapping[float, float], finished: Sequence[float], duration: float
) -> dict[float, float]:
    """Return when reported runs ended, if their reports or the next start tell it.

    A run ends with the first report as finished after the last report of its start, or when the
    next run starts. Runs that overlap, by their duration or by a report as finished that came
    before the next start was reported, are ambiguous if no report as finished is between them:
    the next one may belong to any of them. Each then counts as running as long as any of them
    may have run, so none is missed. The order in which the starts were reported does not matter.

    Args:
        reports: The time stamp of each start and of its last report.
        finished: The time stamps of the reports as finished.
        duration: Duration of a run [s].
    """
    stops: dict[float, float] = {}
    for start, report in reports.items():
        later = [moment for moment in finished if moment > report and moment >= start]
        if later:
            stops[start] = min(later)

    def overlap(before: float, start: float) -> bool:
        stop = stops.get(before, math.inf)
        # A stop reported before the start became known belongs to the run before it.
        return stop > start and (before + duration > start or reports[start] >= stop)

    groups: list[list[float]] = []
    for start in sorted(reports):
        if groups and any(overlap(before, start) for before in groups[-1]):
            groups[-1].append(start)
        else:
            groups.append([start])
    ends: dict[float, float] = {}
    for index, group in enumerate(groups):
        following = groups[index + 1][0] if index + 1 < len(groups) else math.inf
        if len(group) == 1:
            end = stops.get(group[0], math.inf)
        else:
            # Without a report as finished a run may have lasted until the next one.
            unknown = following if following < math.inf else 0.0
            end = max(max(start + duration, stops.get(start, unknown)) for start in group)
        end = min(end, following)
        if end < math.inf:
            ends.update(dict.fromkeys(group, end))
    return ends


def count_of_day(values: Sequence[Any], num_cycles: int) -> tuple[Optional[int], Optional[str]]:
    """Return the completed cycles of the day and why a reported value was not used.

    A missing count is 0, as in 0.4.0rc3. A count above the configured cycles means that all are
    done. Any other invalid count is replaced by the last valid one of the same day, None if
    there is none: the appliance must not be planned then.

    Args:
        values: The reported values of the planning day, oldest first, without empty records.
        num_cycles: The configured cycles of the appliance.
    """
    reason = None
    for value in reversed(values):
        try:
            count = math.nan if isinstance(value, bool) else float(value)
        except (TypeError, ValueError):
            count = math.nan
        if math.isfinite(count) and count >= 0 and int(count) == count:
            if count > num_cycles:
                return num_cycles, reason or "above the configured cycles"
            return int(count), reason
        reason = "invalid"
    return (None, reason) if values else (0, None)
