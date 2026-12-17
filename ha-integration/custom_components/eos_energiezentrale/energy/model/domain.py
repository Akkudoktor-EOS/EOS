"""Device-independent decisions. Positive grid power means import."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import floor

from ..sdk.contracts import BatteryCommand
from ..sdk.values import instant, number


def energy_balance(pv, grid, discharge, charge, load):
    """AC balance of one sample in W. Sources: PV, grid import and battery
    discharge; sinks: site consumption, battery charge and export. A residual
    above 10 %/300 W is not attributed to sources (shown as unknown)."""
    if any(value is None for value in (pv, grid, discharge, charge, load)):
        return None
    supplied = pv + max(0, grid) + discharge
    consumed = load + charge + max(0, -grid)
    tolerance = max(300, consumed * .1)
    return {"supplied_w": supplied, "consumed_w": consumed, "residual_w": supplied - consumed,
            "tolerance_w": tolerance, "balanced": abs(supplied - consumed) <= tolerance}


def house_only(total, car, heat):
    if any(value is None or value < 0 for value in (total, car, heat)):
        return None
    return max(0, total - car - heat)


@dataclass(frozen=True)
class Instruction:
    when: datetime
    mode: str
    factor: float
    # Share of the discharge power EOS allows in SELF_CONSUMPTION (OHMRAKEL42 plans only).
    discharge_ceiling: float = 1.0
    # Native plan: factors refer to the power EOS planned with.
    native: bool = False
    # Import above this power is to be covered from storage, whatever the mode (EOS peak shaving).
    peak_shaving_w: float | None = None


# Plan ids of EOS 0.4.0rc4 and newer. Older optimizers used the SELF_CONSUMPTION factor for
# charging from PV; only OHMRAKEL42 means the discharge limit with it.
OHMRAKEL42_PLAN = "plan-ohmrakel42@"


def plan_series(plan, resource):
    if not isinstance(plan, dict) or not isinstance(plan.get("instructions"), list):
        return []
    native = isinstance(plan.get("id"), str) and plan["id"].startswith(OHMRAKEL42_PLAN)
    result = []
    for item in plan["instructions"]:
        if not isinstance(item, dict):
            continue
        identifier = item.get("id")
        fallback = identifier.rsplit("@", 1)[0] if isinstance(identifier, str) else None
        if (item.get("resource_id") or fallback) != resource:
            continue
        when = instant(item.get("execution_time"))
        factor = number(item.get("operation_mode_factor"))
        mode = item.get("operation_mode_id")
        if (when and factor is not None and 0 <= factor <= 1 and isinstance(mode, str)
                and item.get("type") in {"FRBCInstruction", "DDBCInstruction"}):
            mode = mode.strip().upper()
            threshold = number(item.get("peak_shaving_threshold_w")) if native else None
            result.append(Instruction(when, mode, factor, factor if native and mode == "SELF_CONSUMPTION" else 1.0, native,
                                      threshold if threshold is not None and threshold >= 0 else None))
    return sorted(result, key=lambda item: item.when)


def plan_valid(plan, now):
    """Whether a plan was generated within the last hour and covers ``now``."""
    if not isinstance(plan, dict):
        return False
    generated = instant(plan.get("generated_at"))
    if not generated or not timedelta(0) <= now - generated < timedelta(hours=1):
        return False
    for key, is_valid in (("valid_from", lambda t: t <= now), ("valid_until", lambda t: now < t)):
        if plan.get(key) is not None:
            bound = instant(plan[key])
            if bound is None or not is_valid(bound):
                return False
    return True


def current_instruction(plan, resource, now):
    if not plan_valid(plan, now):
        return None
    raw = plan.get("instructions")
    if not isinstance(raw, list):
        return None
    due_times = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        identifier = item.get("id")
        fallback = identifier.rsplit("@", 1)[0] if isinstance(identifier, str) else None
        if (item.get("resource_id") or fallback) == resource:
            when = instant(item.get("execution_time"))
            if when is None:
                return None
            if when <= now:
                due_times.append(when)
    newest = max(due_times, default=None)
    if newest is None or due_times.count(newest) != 1:
        return None
    return next((item for item in plan_series(plan, resource) if item.when == newest), None)


# Grid charging of the storage changes by at least this much below the import limit. Near the
# limit the house load varies from cycle to cycle; every new power is a device command, and
# a stop and restart of grid charging means several of them (e.g. Huawei forced charging).
GRID_CHARGE_STEP_W = 500
# A cut lands just below the limit; if the next drop of the house load allowed a rise at once,
# the next load peak would cut again. A rise, also a start, waits this long after the last change.
GRID_CHARGE_HOLD_S = 300


def within_import_limit(command, limit, grid, discharge, charge, reserved=0, current=0, changed_s=None):
    """Charge from the grid only with what all other loads leave of the import limit.

    ``reserved`` is load already switched on but not measured yet, ``current`` the grid charging
    power commanded so far, ``changed_s`` the seconds since it last changed (None: no change
    known). Without a fresh measurement nothing is charged from the grid.

    EOS does not know the limit and plans with the full power, so the plan is cut here. A cut
    takes effect at once. A rise, also a start, only follows ``GRID_CHARGE_HOLD_S`` after the
    last change and once it is worth a command: by ``GRID_CHARGE_STEP_W``, or with that much
    import left above the new power. Changes of the house load near the limit thus keep the
    power unchanged.
    """
    if command is None or command.mode != "grid_charge":
        return command
    if any(value is None for value in (grid, discharge, charge)):
        return BatteryCommand("limits")
    free = limit - (grid + discharge - charge) - reserved
    target = command.charge_w if command.charge_w <= free else max(0, floor(free / 100) * 100)
    current = min(current or 0, command.charge_w)
    held = changed_s is not None and changed_s < GRID_CHARGE_HOLD_S
    if target > current and (held or target - current < GRID_CHARGE_STEP_W and free - target < GRID_CHARGE_STEP_W):
        # Kept: it still fits, as target only exceeds it.
        target = current
    if target == command.charge_w:
        return command
    return replace(command, charge_w=target) if target > 0 else BatteryCommand("limits")


def battery_command(order, soc, settings, pv_car, grid, discharge, charge):
    """Storage command for an EOS instruction, including peak shaving requested with it.

    ``import_reserve_w`` in ``settings`` is load switched on but not measured yet; it counts
    against the peak shaving threshold.
    """
    command = mode_command(order, soc, settings, pv_car, grid, discharge, charge)
    threshold = order.peak_shaving_w if order is not None else None
    if (command is None or threshold is None
            or any(value is None for value in (grid, discharge, charge))):
        return command
    excess = grid + discharge - charge - threshold
    if excess <= 0:
        # Only cut here: the hysteresis of a rise applies once, with the grid limit (Controller.limit_import).
        return within_import_limit(command, threshold, grid, discharge, charge, settings.get("import_reserve_w", 0),
                                   current=command.charge_w)
    if command.mode == "grid_discharge":
        return replace(command, discharge_w=max(command.discharge_w, min(settings["battery_discharge_w"], excess)))
    if soc <= settings["battery_min_soc"]:
        return BatteryCommand("limits", 0 if command.mode == "grid_charge" else command.charge_w)
    return BatteryCommand("limits", 0 if command.mode == "grid_charge" else command.charge_w,
                          max(command.discharge_w, min(settings["battery_discharge_w"], excess)))


def mode_command(order, soc, settings, pv_car, grid, discharge, charge):
    """Storage command for the mode and factor of an EOS instruction."""
    if order is None or soc is None or not 0 <= soc <= 100:
        return None
    mode = order.mode
    low = soc <= settings["battery_min_soc"]
    high = soc >= settings["battery_max_soc"]
    charging = settings["battery_charge_w"] if not high else 0
    discharging = settings["battery_discharge_w"] if not low else 0
    if mode in {"IDLE", "NON_EXPORT"}:
        pv_limit = charging if mode == "NON_EXPORT" else 0
        if pv_car and not low:
            return BatteryCommand("limits", pv_limit, discharging)
        return BatteryCommand("block_discharge" if mode == "NON_EXPORT" else "limits", pv_limit)
    if mode == "SELF_CONSUMPTION":
        if order.discharge_ceiling < 1:
            # The share refers to the discharge power EOS planned with, not to the local setting.
            planned = settings.get("eos_discharge_w") or settings["battery_discharge_w"]
            discharging = min(discharging, planned * order.discharge_ceiling)
        return BatteryCommand("limits", charging, discharging)
    if mode == "PEAK_SHAVING":
        if any(value is None for value in (grid, discharge, charge)):
            return None
        return BatteryCommand("limits", charging,
                              min(discharging, max(0, grid + discharge - charge - settings["grid_limit_w"])))
    def share(local, rating):
        # A native factor refers to the power EOS planned with; the local setting stays the maximum.
        return min(local, (settings.get(rating) or local) * order.factor) if order.native else local * order.factor
    if mode in {"FORCED_CHARGE", "GRID_SUPPORT_IMPORT"}:
        power = share(charging, "eos_charge_w")
        ceiling = settings.get("eos_grid_charge_w") if order.native else None
        if ceiling is not None:
            # Grid power EOS lets the inverter convert for this storage; 0 means none.
            power = min(power, ceiling)
        return BatteryCommand("grid_charge", power) if power > 0 else BatteryCommand("limits")
    if mode in {"FORCED_DISCHARGE", "GRID_SUPPORT_EXPORT"}:
        if not settings["allow_battery_export"]:
            return BatteryCommand("limits")
        power = share(discharging, "eos_discharge_w")
        return BatteryCommand("grid_discharge", discharge_w=power) if power > 0 else BatteryCommand("limits")
    return None


def current_for_power(power, phases, step, maximum, nearest=False, hard_limit=None, voltage=230):
    if phases not in (1, 3) or not 0 < step <= 1:
        return None
    watts_per_amp = voltage * phases
    planned = (power + (watts_per_amp * step / 2 if nearest else 0)) / watts_per_amp
    limit = maximum if hard_limit is None else min(maximum, hard_limit / watts_per_amp)
    # A factor of EOS may be rounded: 6 A must not become 5.999999 A and stop the charge.
    # The tolerance is for the plan only; device and grid limits are never rounded up.
    steps = min(floor((planned - 6) / step + 1e-5), floor((limit - 6) / step + 1e-9))
    result = round(6 + steps * step, 6)
    return result if result >= 6 else None


def pv_budget(pv, grid, car, discharge, reserve, phases=None, setpoint=None, voltage=230):
    if phases in (1, 3) and setpoint is not None:
        return max(0, voltage * phases * setpoint - grid - discharge - reserve)
    return max(0, min(pv, car - grid - discharge) - reserve)


def estimate_soc(previous, measured, new_report, charging, previous_w, watts, seconds,
                 capacity_wh, efficiency, plugged=True):
    if measured is not None and (new_report or previous is None or not plugged):
        return measured
    if previous is None or not plugged or (measured is None and not charging):
        return None
    if not capacity_wh or capacity_wh <= 0:
        # Without a capacity no progress can be estimated: only a reading counts.
        return measured
    if charging and previous_w > 0 and watts > 0 and 0 < seconds <= 20:
        return min(100, previous + previous_w * seconds * efficiency * 100 / (3600 * capacity_wh))
    return previous
