"""Abstract and base classes for devices."""

import math
from enum import StrEnum
from typing import Optional


class BatteryOperationMode(StrEnum):
    """Battery operating modes for home energy management.

    These modes define control objectives rather than energy prices,
    carbon intensity, or specific inverter register settings. Higher-level
    controllers and optimizers select the mode; the device controller
    implements it within the applicable operational and safety limits.

    Grid power uses a positive-for-export, negative-for-import convention.
    Grid-support setpoints refer to net grid power, not battery power.

    The operation modes are accompanied by an operation mode factor (0.0–1.0). It specifies the
    normalized power rate relative to the battery's nominal maximum charge or discharge power.

    Modes
    -----
    IDLE:
        Neither charge nor discharge intentionally.

        operation mode factor: 1.0

    SELF_CONSUMPTION:
        Minimize grid import by charging from local surplus and discharging
        to serve local demand. Do not intentionally charge from the grid or
        discharge to export.

        operation mode factor: Maximum charge or discharge power at the battery.
        Specified as nominal power rate relative to the battery's nominal maximum charge or
        discharge power.

    NON_EXPORT:
        Minimize both grid import and grid export. Behave like
        SELF_CONSUMPTION, and, where controllable, curtail PV production
        when the battery cannot absorb enough surplus to prevent export.

        operation mode factor: Maximum charge or discharge power at the battery.
        Specified as nominal power rate relative to the battery's nominal maximum charge or
        discharge power.

    PEAK_SHAVING:
        Discharge during local demand peaks to reduce grid import. Do not intentionally charge
        from the grid or discharge to export.

        operation mode factor: 1.0

    GRID_SUPPORT_EXPORT:
        Track a requested positive net grid-power setpoint. Charge the battery when export exceeds
        the target and discharge it when export falls below the target, subject to operational
        constraints.

        operation mode factor: Grid export power specified as nominal power rate relative to the
        battery's nominal maximum discharge power. To get the grid-power setpoint the battery
        to ac conversion efficiency has to be applied, if available::

            operation_mode_factor * max_discharge_power / bat_to_ac_eff_factor

    GRID_SUPPORT_IMPORT:
        Track a requested negative net grid-power setpoint. Discharge the battery when import
        exceeds the target and charge it when import falls below the target, subject to operational
        constraints.

        operation mode factor: Grid import power specified as nominal power rate relative to the
        battery's nominal maximum charge power.

    FREQUENCY_REGULATION:
        Perform fast bidirectional power adjustments based on grid frequency deviations.

    RAMP_RATE_CONTROL:
        Smooth changes in local net load or generation.

    RESERVE_BACKUP:
        Maintain a minimum state of charge for emergency use.

    OUTAGE_SUPPLY:
        Discharge to power critical loads during a grid outage.

    FORCED_CHARGE:
        Request battery charging independently of normal energy-management
        objectives, within battery, inverter, and safety constraints.
        Forced charge may import from the grid.

        operation mode factor: Charge power at the battery. Specified as nominal power rate
        relative to the battery's nominal maximum charge power.

    FORCED_DISCHARGE:
        Request battery discharging independently of normal energy-management
        objectives, within battery, inverter, and safety constraints.
        Forced discharge may export to the grid.

        operation mode factor: Discharge power at the battery. Specified as nominal power rate
        relative to the battery's nominal maximum discharge power.

    FAULT:
        Indicate that normal battery dispatch is unavailable or prohibited
        because of a fault or error state. Fault handling takes precedence
        over normal dispatch requests.

    The planner of EOS does not plan PEAK_SHAVING, FREQUENCY_REGULATION, RAMP_RATE_CONTROL,
    RESERVE_BACKUP, OUTAGE_SUPPLY and FORCED_DISCHARGE. Device controllers still handle every mode,
    since an energy management plan can come from elsewhere.
    """

    IDLE = "IDLE"
    SELF_CONSUMPTION = "SELF_CONSUMPTION"
    NON_EXPORT = "NON_EXPORT"
    PEAK_SHAVING = "PEAK_SHAVING"
    GRID_SUPPORT_EXPORT = "GRID_SUPPORT_EXPORT"
    GRID_SUPPORT_IMPORT = "GRID_SUPPORT_IMPORT"
    FREQUENCY_REGULATION = "FREQUENCY_REGULATION"
    RAMP_RATE_CONTROL = "RAMP_RATE_CONTROL"
    RESERVE_BACKUP = "RESERVE_BACKUP"
    OUTAGE_SUPPLY = "OUTAGE_SUPPLY"
    FORCED_CHARGE = "FORCED_CHARGE"
    FORCED_DISCHARGE = "FORCED_DISCHARGE"
    FAULT = "FAULT"


def validate_home_appliance_load_definition(
    *,
    load_profile_power_w: Optional[list[float]],
    load_profile_interval_seconds: Optional[int],
    consumption_wh: Optional[float],
    duration_h: Optional[float],
) -> None:
    """Validate the load definition of a flexible consumer / home appliance.

    A consumer's load must be given **either** as a full explicit power profile
    (``load_profile_power_w``) **or** as the complete flat fallback
    (``consumption_wh`` together with ``duration_h``). Providing both, or only a
    part of the fallback, is rejected. Profile values must be finite and
    non-negative and the profile interval, if given, must be positive.

    Args:
        load_profile_power_w: Explicit per-step power values [W], or None.
        load_profile_interval_seconds: Duration of one profile step [s], or None.
        consumption_wh: Fallback total energy of one run [Wh], or None.
        duration_h: Fallback run duration [h], or None.

    Raises:
        ValueError: If the definition is conflicting, incomplete, or contains
            invalid profile values.
    """
    profile_given = load_profile_power_w is not None
    fallback_fields = (consumption_wh, duration_h)
    fallback_partial = any(field is not None for field in fallback_fields)
    fallback_given = all(field is not None for field in fallback_fields)

    if profile_given and fallback_partial:
        raise ValueError(
            "Conflicting home appliance load definition: provide either "
            "load_profile_power_w or consumption_wh together with duration_h, "
            "not both."
        )

    if load_profile_power_w is None:
        if not fallback_given:
            raise ValueError(
                "Incomplete home appliance load definition: provide a full "
                "load_profile_power_w or both consumption_wh and duration_h."
            )
        # Value ranges of the fallback fields are enforced by their Field
        # constraints (gt=0); nothing more to check here.
        return

    # Explicit profile path.
    if load_profile_interval_seconds is not None and load_profile_interval_seconds <= 0:
        raise ValueError("load_profile_interval_seconds must be greater than zero.")
    if len(load_profile_power_w) == 0:
        raise ValueError("load_profile_power_w must not be empty.")
    for value in load_profile_power_w:
        if value is None or math.isnan(value) or math.isinf(value):
            raise ValueError(
                "load_profile_power_w must contain only finite values (no NaN or infinity)."
            )
        if value < 0:
            raise ValueError("load_profile_power_w must not contain negative values.")


def validate_efficiency_curve(
    curve: Optional[list[tuple[float, float]]],
) -> Optional[list[tuple[float, float]]]:
    """Validate a load-dependent conversion efficiency curve.

    A curve is a list of ``(load_fraction, efficiency)`` points. The load
    fraction is the converted power relative to the rated power of the device
    (0.0 = idle, 1.0 = rated power), the efficiency is the conversion
    efficiency at that load.

    Rules:
        - At least two points.
        - Load fractions are finite, within [0, 1] and strictly increasing
          (sorted, no duplicates).
        - Efficiencies are finite and within (0, 1].

    Args:
        curve: The curve points, or None for no curve.

    Returns:
        The unchanged curve, or None.

    Raises:
        ValueError: If the curve violates one of the rules.
    """
    if curve is None:
        return None
    if len(curve) < 2:
        raise ValueError("An efficiency curve needs at least two points.")
    previous_fraction: Optional[float] = None
    for fraction, efficiency in curve:
        if not math.isfinite(fraction) or not 0.0 <= fraction <= 1.0:
            raise ValueError(f"Efficiency curve load fraction {fraction} is outside of [0, 1].")
        if not math.isfinite(efficiency) or not 0.0 < efficiency <= 1.0:
            raise ValueError(f"Efficiency curve efficiency {efficiency} is outside of (0, 1].")
        if previous_fraction is not None and fraction <= previous_fraction:
            raise ValueError(
                "Efficiency curve load fractions must be strictly increasing "
                f"(sorted, no duplicates); got {fraction} after {previous_fraction}."
            )
        previous_fraction = fraction
    return curve


def validate_soc_value_steps(
    steps: Optional[list[tuple[float, float]]],
) -> Optional[list[tuple[float, float]]]:
    """Validate the value steps of energy stored in an electric vehicle.

    The steps are ``(soc_percentage, amount_per_kwh)`` points: every kWh stored
    between the previous step (at first the vehicle's target SoC) and a step's
    state of charge is worth the step's amount.

    Rules:
        - State of charge values are finite, within ]0, 100] and strictly
          increasing (sorted, no duplicates).
        - Amounts are finite, not negative and do not rise with the state of
          charge, so the value of stored energy is concave.

    Args:
        steps: The steps, or None for no value.

    Returns:
        The steps as floats, or None for None or an empty list.

    Raises:
        ValueError: If the steps violate one of the rules.
    """
    if not steps:
        return None
    validated: list[tuple[float, float]] = []
    for soc_percentage, amount in steps:
        if not math.isfinite(soc_percentage) or not 0.0 < soc_percentage <= 100.0:
            raise ValueError(
                f"SoC value step state of charge {soc_percentage} is outside of ]0, 100]."
            )
        if not math.isfinite(amount) or amount < 0.0:
            raise ValueError(f"SoC value step amount {amount} is negative or not finite.")
        if validated:
            previous_soc, previous_amount = validated[-1]
            if soc_percentage <= previous_soc:
                raise ValueError(
                    "SoC value step states of charge must be strictly increasing "
                    f"(sorted, no duplicates); got {soc_percentage} after {previous_soc}."
                )
            if amount > previous_amount:
                raise ValueError(
                    "SoC value step amounts must not rise with the state of charge; "
                    f"got {amount} after {previous_amount}."
                )
        validated.append((float(soc_percentage), float(amount)))
    return validated


def interpolate_efficiency_curve(curve: list[tuple[float, float]], load_fraction: float) -> float:
    """Return the efficiency of a curve at a load fraction.

    Interpolates linearly between the curve points. Load fractions below the
    first or above the last point are clamped to the efficiency of that point.

    Args:
        curve: Points as validated by ``validate_efficiency_curve``.
        load_fraction: Converted power relative to the rated power.

    Returns:
        The efficiency at ``load_fraction``.
    """
    first_fraction, first_efficiency = curve[0]
    if load_fraction <= first_fraction:
        return first_efficiency
    for fraction, efficiency in curve[1:]:
        if load_fraction <= fraction:
            return first_efficiency + (load_fraction - first_fraction) / (
                fraction - first_fraction
            ) * (efficiency - first_efficiency)
        first_fraction, first_efficiency = fraction, efficiency
    return first_efficiency


def solve_ac_for_dc_energy(
    curve: list[tuple[float, float]],
    dc_wh: float,
    rated_wh: float,
    upper_ac_wh: float,
) -> float:
    """Return the AC energy a DC energy yields through a load-dependent conversion.

    The efficiency of a curve depends on the AC load actually delivered, so for a
    given DC energy the delivered AC energy ``a`` is the solution of
    ``a = dc_wh * efficiency(a / rated_wh)``. The curve is piecewise linear and
    clamped at both ends, so the equation is solved exactly on each piece.

    Args:
        curve: Points as validated by ``validate_efficiency_curve``.
        dc_wh: DC energy available to the conversion in one slot.
        rated_wh: AC energy at rated power in one slot (load fraction 1.0).
        upper_ac_wh: Upper bound of the result, e.g. the requested AC energy.

    Returns:
        The largest consistent AC energy that does not exceed ``upper_ac_wh``.
    """
    if dc_wh <= 0.0 or rated_wh <= 0.0 or upper_ac_wh <= 0.0:
        return 0.0
    tolerance = 1e-9
    best = -1.0

    def consider(ac_wh: float, low: float, high: float) -> None:
        nonlocal best
        fraction = ac_wh / rated_wh
        if (
            low - tolerance <= fraction <= high + tolerance
            and 0.0 < ac_wh <= upper_ac_wh * (1.0 + tolerance)
            and ac_wh > best
        ):
            best = ac_wh

    first_fraction, first_efficiency = curve[0]
    last_fraction, last_efficiency = curve[-1]
    # Clamped ends: constant efficiency below the first and above the last point.
    consider(dc_wh * first_efficiency, float("-inf"), first_fraction)
    consider(dc_wh * last_efficiency, last_fraction, float("inf"))
    for (x0, e0), (x1, e1) in zip(curve, curve[1:]):
        slope = (e1 - e0) / (x1 - x0)
        # a = dc * (e0 + slope * (a / rated - x0))  =>  a * (1 - dc*slope/rated) = dc * (e0 - slope*x0)
        denominator = 1.0 - dc_wh * slope / rated_wh
        if abs(denominator) < 1e-12:
            continue
        consider(dc_wh * (e0 - slope * x0) / denominator, x0, x1)
    if best >= 0.0:
        return min(best, upper_ac_wh)
    # No piece holds a solution within the bound (only possible numerically at a
    # kink): converge on it from the bound.
    ac_wh = min(upper_ac_wh, dc_wh)
    for _ in range(50):
        next_ac_wh = min(dc_wh * interpolate_efficiency_curve(curve, ac_wh / rated_wh), upper_ac_wh)
        if abs(next_ac_wh - ac_wh) <= tolerance:
            break
        ac_wh = next_ac_wh
    return ac_wh


def solve_ac_for_charge_dc_energy(
    curve: list[tuple[float, float]],
    dc_wh: float,
    rated_wh: float,
) -> float:
    """Return the AC energy an AC→DC conversion draws to deliver a DC energy.

    The efficiency of a curve depends on the AC load drawn, so the AC energy
    ``a`` that delivers ``dc_wh`` is the solution of
    ``a * efficiency(a / rated_wh) = dc_wh``. The curve is piecewise linear and
    clamped at both ends; on each piece the equation is quadratic and solved
    exactly.

    Args:
        curve: Points as validated by ``validate_efficiency_curve``.
        dc_wh: DC energy delivered by the conversion in one slot.
        rated_wh: AC energy at rated power in one slot (load fraction 1.0).

    Returns:
        The smallest consistent AC energy, 0.0 for no DC energy.
    """
    if dc_wh <= 0.0:
        return 0.0
    if rated_wh <= 0.0:
        return dc_wh / curve[-1][1]
    tolerance = 1e-9
    best = float("inf")

    def consider(ac_wh: float, low: float, high: float) -> None:
        nonlocal best
        fraction = ac_wh / rated_wh
        if low - tolerance <= fraction <= high + tolerance and 0.0 < ac_wh < best:
            best = ac_wh

    first_fraction, first_efficiency = curve[0]
    last_fraction, last_efficiency = curve[-1]
    # Clamped ends: constant efficiency below the first and above the last point.
    consider(dc_wh / first_efficiency, float("-inf"), first_fraction)
    consider(dc_wh / last_efficiency, last_fraction, float("inf"))
    for (x0, e0), (x1, e1) in zip(curve, curve[1:]):
        slope = (e1 - e0) / (x1 - x0)
        # a * (c + k * a) = dc with c = e0 - slope * x0 and k = slope / rated.
        c = e0 - slope * x0
        k = slope / rated_wh
        if abs(k) < 1e-15:
            if c > 0.0:
                consider(dc_wh / c, x0, x1)
            continue
        discriminant = c * c + 4.0 * k * dc_wh
        if discriminant < 0.0:
            continue
        root = math.sqrt(discriminant)
        consider((-c + root) / (2.0 * k), x0, x1)
        consider((-c - root) / (2.0 * k), x0, x1)
    if best < float("inf"):
        return best
    # Only possible numerically at a kink: converge on it.
    ac_wh = dc_wh / interpolate_efficiency_curve(curve, 1.0)
    for _ in range(50):
        next_ac_wh = dc_wh / interpolate_efficiency_curve(curve, ac_wh / rated_wh)
        if abs(next_ac_wh - ac_wh) <= tolerance:
            break
        ac_wh = next_ac_wh
    return ac_wh


class ConsumerScheduleMode(StrEnum):
    """Schedule mode of a flexible consumer (home appliance).

    Determines how often a consumer's load profile is scheduled within the
    optimization horizon.

    Modes
    -----
    - ONCE:
        The consumer runs exactly once somewhere within the optimization
        horizon ("fire and forget"). The optimizer picks the start.

    - DAILY:
        The consumer runs once per local calendar day, but only on days for
        which at least one complete, allowed run still fits into the remaining
        horizon. The optimizer picks one start per eligible day.
    """

    ONCE = "ONCE"
    DAILY = "DAILY"


class ConsumerDeadlinePolicy(StrEnum):
    """Behaviour when a flexible consumer's deadline cannot be met.

    A deadline (``deadline_datetime``) demands that a complete run has *finished*
    before that moment. Depending on "now", the run duration, the optimization
    horizon and the allowed time windows, no such start may exist.

    Policies
    --------
    - BEST_EFFORT:
        Run as early as the remaining constraints allow, i.e. minimize the
        delay instead of the cost ("it should have been done by 03:00, so
        start now"). A warning is logged. This keeps an optimization request
        answerable instead of failing it - the usual choice for home
        automation.

    - STRICT:
        Keep the deadline. A ONCE consumer without a feasible start is left out
        of the plan with a warning; a DAILY consumer is not scheduled on days
        without a feasible start, with a warning if there is none at all.
    """

    BEST_EFFORT = "BEST_EFFORT"
    STRICT = "STRICT"


class ApplianceOperationMode(StrEnum):
    """Appliance operation modes.

    Modes
    -----
    - OFF:
        Stop or prevent any active operation of the appliance.

    - RUN:
        Start or continue normal operation of the appliance.

    - DEFER:
        Postpone operation to a later time window based on
        scheduling or optimization criteria.

    - PAUSE:
        Temporarily suspend an ongoing operation, keeping the
        option to resume later.

    - RESUME:
        Continue an operation that was previously paused or
        deferred.

    - LIMIT_POWER:
        Run the appliance under reduced power constraints,
        for example in response to load-management or
        demand-response signals.

    - FORCED_RUN:
        Start or maintain operation even if constraints or
        optimization strategies would otherwise delay or limit it.

    - FAULT:
        Appliance is unavailable due to fault or error state.
    """

    OFF = "OFF"
    RUN = "RUN"
    DEFER = "DEFER"
    PAUSE = "PAUSE"
    RESUME = "RESUME"
    LIMIT_POWER = "LIMIT_POWER"
    FORCED_RUN = "FORCED_RUN"
    FAULT = "FAULT"
