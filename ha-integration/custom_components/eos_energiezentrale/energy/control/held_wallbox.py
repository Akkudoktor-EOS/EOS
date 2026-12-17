"""Stops of a released wallbox whose reading is bridged because it does not answer.

Without a wallbox reading no new current is set. Fresh values of other devices may still
require a stop: these pure decisions say when, so that each can be tested on its own.
"""


def support_floor_reached(battery_soc, floor):
    """PV support must end: the storage reached its lowest SoC, or its SoC is unknown."""
    return battery_soc is None or battery_soc <= floor


def stop_reason(*, grid, grid_limit_w, pending, vehicle_soc, wanted):
    """Cause of the stop of a held, released wallbox, or None to keep charging.

    ``pending`` is the cause of a stop that is not confirmed yet: it stays due even when
    its trigger has gone, so a failed stop is repeated. A reached charge target counts
    only with a known vehicle SoC.
    """
    if grid is not None and grid > grid_limit_w:
        return 'grid_limit_during_wallbox_hold'
    if pending is not None:
        return pending
    if vehicle_soc is not None and not wanted:
        return 'no_charge_demand'
    return None
