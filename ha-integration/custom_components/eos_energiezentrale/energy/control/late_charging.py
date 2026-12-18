"""Charge a vehicle as late as possible ("Spät laden"), as EVCC offers it.

With a flat price every hour costs the same, so the EOS plan has no reason to charge late and a
car may sit fully charged for hours. A goal marked ``late`` holds grid charging back until the
latest start that still reaches the goal with a reserve. Before that start only PV surplus may
charge, which is free and also shortens the remaining charge. From that start the vehicle charges
with full power until the goal is reached, even without a ready EOS plan.
"""
from datetime import timedelta, timezone

# Time before the departure the goal should be reached anyway.
BUFFER_S = 1800
# Extra charging time for losses and the tapering of the last percent.
MARGIN = 1.15


def charge_power(profile_w, max_current_a, phases):
    """Charging power used for the latest start: the confirmed vehicle profile, otherwise the
    maximum current on the phases the vehicle charges with (one phase when unknown)."""
    if profile_w:
        return float(profile_w)
    if not max_current_a:
        return None
    return float(max_current_a) * 230 * (phases if phases in (1, 3) else 1)


def latest_start(soc, target, capacity_wh, efficiency, power_w, departure):
    """Latest start that reaches ``target`` with the reserve before ``departure``; None when the
    goal is reached or the inputs are incomplete."""
    if None in (soc, target, capacity_wh, power_w, departure) or soc >= target or power_w <= 0:
        return None
    efficiency = efficiency if efficiency and 0 < efficiency <= 1 else 1.
    energy_wh = (target - soc) / 100 * capacity_wh / efficiency
    # In UTC: local times skip or repeat an hour when the clocks change.
    start = departure.astimezone(timezone.utc) - timedelta(seconds=energy_wh / power_w * 3600 * MARGIN + BUFFER_S)
    return start.astimezone(departure.tzinfo)


class LateCharging:
    """Decision for one vehicle: 'off', 'hold' (only PV surplus) or 'charge' (full power).

    Once charging started for a goal it stays on until the goal is reached or another goal applies:
    a charging car would otherwise move its own latest start later and stop again.
    """

    def __init__(self):
        self.latched = None
        self.start = None

    def decide(self, late, target, departure, soc, start, now):
        self.start = start
        if not late or departure is None or soc is None or target is None or soc >= target:
            self.latched = None
            return 'off'
        goal = (target, departure)
        if self.latched == goal or (start is not None and now >= start):
            self.latched = goal
            return 'charge'
        self.latched = None
        # Without a computable start (unknown power or capacity) nothing is held back.
        return 'hold' if start is not None else 'off'
