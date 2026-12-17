"""Charge a vehicle towards its goal while EOS delivers no plan ("Ersatzladen").

EOS stops planning when one of its prediction providers fails, for example a weather service
answering 502 for hours. Without a plan the vehicle would not charge at all and miss its goal.
After FALLBACK_AFTER_S without a usable vehicle plan, a goal with a departure is charged in the
cheapest known price slots before the departure. Without prices, or when the known slots are too
few, it charges right away: reaching the goal is more important than its price.
"""
from datetime import timedelta

from .late_charging import BUFFER_S, MARGIN

# A plan outage shorter than this is covered by the cached plan and EOS replanning.
FALLBACK_AFTER_S = 900
# Prices are fetched again at most this often while the fallback applies.
PRICE_REFRESH_S = 900


def charge_seconds(soc, target, capacity_wh, efficiency, power_w):
    """Charging time to the target including the reserve of the latest start; None if unknown."""
    if None in (soc, target, capacity_wh, power_w) or power_w <= 0:
        return None
    if soc >= target:
        return 0.
    efficiency = efficiency if efficiency and 0 < efficiency <= 1 else 1.
    return (target - soc) / 100 * capacity_wh / efficiency / power_w * 3600 * MARGIN


def cheapest_now(slots, now, departure, needed_s):
    """Whether the slot at ``now`` belongs to the cheapest slots that cover ``needed_s`` before
    the departure. Slots are (start, end, price); equal prices prefer the earlier slot.

    Returns None when the known slots cannot cover the charging time: the caller then charges.
    """
    deadline = departure - timedelta(seconds=BUFFER_S)
    usable = []
    for start, end, price in slots:
        begin, finish = max(start, now), min(end, deadline)
        if finish > begin:
            usable.append((price, begin, (finish - begin).total_seconds()))
    covered, chosen = 0., []
    for price, begin, length in sorted(usable, key=lambda row: (row[0], row[1])):
        if covered >= needed_s:
            break
        chosen.append(begin)
        covered += length
    if covered < needed_s:
        return None
    return now in chosen


class PlanFallback:
    """Decision for one vehicle: 'off', 'wait' (a cheaper slot follows) or 'charge'."""

    def __init__(self):
        self.prices = None
        self.fetched = None
        self.state = 'off'

    def reset(self):
        self.prices = self.fetched = None
        self.state = 'off'

    def needs_prices(self, clock):
        return self.fetched is None or clock - self.fetched >= PRICE_REFRESH_S

    def store_prices(self, rows, clock):
        """Price slots as (start, end, price); None when EOS has no prices."""
        self.prices, self.fetched = rows, clock

    def decide(self, active, soc, target, departure, needed_s, now):
        if not active or departure is None or soc is None or target is None or soc >= target or now >= departure:
            self.reset()
            return self.state
        if needed_s is None or not self.prices:
            self.state = 'charge'
            return self.state
        cheapest = cheapest_now(self.prices, now, departure, needed_s)
        self.state = 'wait' if cheapest is False else 'charge'
        return self.state
