"""Energy storage model: house battery and electric vehicle.

A vehicle is a storage with an availability window (it can only charge while
plugged in) and without discharging. The physics is the one of the former
``Battery`` device: constant or power dependent efficiencies, charge and
discharge power limits that depend on the state of charge, a minimum and maximum
state of charge, and the fallback of a requested charge level to the next lower
level when the battery cannot take it.

All state lives in flat numpy arrays so the step functions compile with numba:

- ``fields``: ``(n_storages, N_FIELDS)`` scalar parameters, columns ``F_*``
- ``tables``: power and SoC curves with at least 101 columns, plus the original
  power breakpoints for temperature-dependent efficiency maps
- ``rates``: ``(n_storages, n_rates)`` charge levels, descending, padded with -1
"""

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from akkudoktoreos.devices.models.jit import njit

# Resolution of the dense tables: one value per percent, index 0 ... 100.
TABLE_POINTS = 101

# Charge levels of a storage that has none configured.
DEFAULT_CHARGE_RATES: tuple[float, ...] = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)

# Columns of the ``fields`` array.
F_CAPACITY_WH = 0
F_CHARGING_EFFICIENCY = 1
F_DISCHARGING_EFFICIENCY = 2
F_MAX_CHARGE_W = 3
F_MAX_DISCHARGE_W = 4
F_INITIAL_SOC_PCT = 5
F_MIN_SOC_PCT = 6
F_MAX_SOC_PCT = 7
F_LCOS_PER_KWH = 8
F_IS_VEHICLE = 9
F_HAS_CHARGE_LIMIT = 10
F_HAS_DISCHARGE_LIMIT = 11
F_HAS_CHARGE_EFFICIENCY = 12
F_HAS_DISCHARGE_EFFICIENCY = 13
F_SOC_INDEX_PER_WH = 14
F_CHARGE_INDEX_PER_WH = 15
F_DISCHARGE_INDEX_PER_WH = 16
F_RATED_CHARGE_WH = 17
F_RATED_DISCHARGE_WH = 18
F_PEAK_SHAVING = 19
F_STANDBY_WH = 20
F_SELF_DISCHARGE_LOG_RETENTION = 21
N_FIELDS = 22

# F_HAS_*_EFFICIENCY also identifies the lookup method.
EFFICIENCY_CURVE = 1.0
EFFICIENCY_MAP = 2.0

# Slices of the ``tables`` array.
T_CHARGE_LIMIT_WH = 0  # raw charge energy of one slot per SoC percent, capped at rated power
T_DISCHARGE_LIMIT_WH = 1  # raw discharge energy of one slot per SoC percent
T_CHARGE_EFFICIENCY = 2  # per percent of rated charge power
T_DISCHARGE_EFFICIENCY = 3  # per percent of rated discharge power
N_TABLES = 4
T_CHARGE_AXIS = 4
T_DISCHARGE_AXIS = 5
N_TABLES_WITH_MAPS = 6


def _dense_curve(curve: tuple[tuple[float, float], ...]) -> np.ndarray:
    """Interpolate an efficiency curve at every power percent 0 ... 100."""
    fractions, efficiencies = zip(*curve)
    grid = np.linspace(0.0, 1.0, TABLE_POINTS)
    return np.asarray(np.interp(grid, fractions, efficiencies), dtype=float)


@dataclass(frozen=True)
class StorageParams:
    """Parameters of a house battery or an electric vehicle.

    Attributes:
        capacity_wh: Capacity [Wh]; 0 is a battery that stores nothing.
        initial_soc_pct: State of charge at the start of the horizon [%].
        min_soc_pct: Discharging stops at this state of charge [%]. Vehicles use 0.
        max_soc_pct: Charging stops at this state of charge [%].
        charging_efficiency: Constant charging efficiency, used without curve.
        discharging_efficiency: Constant discharging efficiency, used without curve.
        max_charge_power_w: Rated charge power [W].
        max_discharge_power_w: Rated discharge power [W], 0 for a vehicle.
        lcos_per_kwh: Levelized cost of storage per kWh the battery delivers [EUR/kWh].
        charge_rates: Charge levels as factor of rated power. A level the storage cannot
            take falls back to the next lower one.
        peak_shaving: Battery only: while it is held, it covers the import above the grid import
            limit, and its grid charging is cut to what is left of the limit.
        charge_power_step_w: Finest step of the charge power [W], None for only the charge
            levels. It is used to fill the grid import limit.
        charge_power_limit_w_by_soc: 101 charge power limits [W], index = SoC percent.
        discharge_power_limit_w_by_soc: 101 discharge power limits [W], index = SoC percent.
        charging_efficiency_curve: ``(power_fraction, efficiency)`` points of the charge
            efficiency, replacing the constant.
        discharging_efficiency_curve: Same for discharging.
        is_vehicle: Electric vehicle: no discharging, charges up to full within a slot.
        available: Vehicle only: per slot whether it is plugged in (None: always).
        discharge_floor_pct: Battery only: per slot the state of charge planned discharge stops
            at [%], e.g. a reserve for unplanned consumption (``optimization.reserve``). It only
            raises ``min_soc_pct``; slots it does not cover, and None, keep ``min_soc_pct``.
        full_charge_hold_slots: Battery only: a full charge is being held until its completion
            is reported. In this many slots from slot 0 the battery keeps charging (grid
            charging at its highest level where the inverter can, PV charging) and neither
            discharges nor exports.
        standby_power_w: Battery only: continuous power drawn from stored energy [W],
            independent of scheduled charge or discharge. It can drain the discharge reserve.
        self_discharge_per_day: Battery only: fraction of stored energy lost after 24 hours,
            prorated exponentially and applied to stored energy at the start of each slot.
        interpolate_charge_efficiency: Interpolate mapped charge efficiency between power steps.
        interpolate_discharge_efficiency: Interpolate mapped discharge efficiency between steps.
    """

    capacity_wh: float
    initial_soc_pct: float = 0.0
    min_soc_pct: float = 0.0
    max_soc_pct: float = 100.0
    charging_efficiency: float = 0.88
    discharging_efficiency: float = 0.88
    max_charge_power_w: float = 5000.0
    max_discharge_power_w: float = 5000.0
    lcos_per_kwh: float = 0.0
    charge_rates: tuple[float, ...] = DEFAULT_CHARGE_RATES
    peak_shaving: bool = False
    charge_power_step_w: Optional[float] = None
    charge_power_limit_w_by_soc: Optional[tuple[float, ...]] = None
    discharge_power_limit_w_by_soc: Optional[tuple[float, ...]] = None
    charging_efficiency_curve: Optional[tuple[tuple[float, float], ...]] = None
    discharging_efficiency_curve: Optional[tuple[tuple[float, float], ...]] = None
    is_vehicle: bool = False
    available: Optional[tuple[bool, ...]] = field(default=None, compare=False)
    discharge_floor_pct: Optional[tuple[float, ...]] = field(default=None, compare=False)
    full_charge_hold_slots: int = 0
    standby_power_w: float = 0.0
    self_discharge_per_day: float = 0.0
    interpolate_charge_efficiency: bool = False
    interpolate_discharge_efficiency: bool = False


def levels_with_steps(storage: StorageParams) -> tuple[float, ...]:
    """Return the charge levels and the multiples of ``charge_power_step_w``, ascending.

    The multiples lie between the smallest and the largest positive charge level.
    """
    levels = sorted({float(rate) for rate in storage.charge_rates})
    positive = [level for level in levels if level > 0.0]
    step_w = storage.charge_power_step_w
    if step_w is None or not positive or storage.max_charge_power_w <= 0.0:
        return tuple(levels)
    first = math.ceil(positive[0] * storage.max_charge_power_w / step_w)
    last = math.floor(positive[-1] * storage.max_charge_power_w / step_w)
    steps = np.arange(first, last + 1) * step_w / storage.max_charge_power_w
    listed = np.min(np.abs(steps[:, None] - np.asarray(positive)), axis=1, initial=1.0) <= 1e-9
    return tuple(sorted((*levels, *steps[~listed].tolist())))


def pack_storages(
    storages: tuple[StorageParams, ...], slot_duration_h: float, slots: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Flatten storage parameters into the arrays the step functions use.

    Args:
        storages: Storages in plan order (batteries first, then vehicles).
        slot_duration_h: Slot duration [h].
        slots: Number of slots of the horizon.

    Returns:
        ``(fields, tables, rates, available)``; ``available`` is ``(n, slots)`` with 1.0
        where the storage may charge.
    """
    count = len(storages)
    fields = np.zeros((count, N_FIELDS))
    map_width = max(
        (
            len(curve)
            for storage in storages
            for curve, mapped in (
                (storage.charging_efficiency_curve, storage.interpolate_charge_efficiency),
                (storage.discharging_efficiency_curve, storage.interpolate_discharge_efficiency),
            )
            if mapped and curve
        ),
        default=0,
    )
    table_count = N_TABLES_WITH_MAPS if map_width else N_TABLES
    tables = np.zeros((count, table_count, max(TABLE_POINTS, map_width)))
    width = max((len(s.charge_rates) for s in storages), default=1)
    rates = np.full((count, max(width, 1)), -1.0)
    available = np.ones((count, slots))
    for index, storage in enumerate(storages):
        row = fields[index]
        row[F_CAPACITY_WH] = storage.capacity_wh
        row[F_CHARGING_EFFICIENCY] = storage.charging_efficiency
        row[F_DISCHARGING_EFFICIENCY] = storage.discharging_efficiency
        row[F_MAX_CHARGE_W] = storage.max_charge_power_w
        row[F_MAX_DISCHARGE_W] = storage.max_discharge_power_w
        row[F_INITIAL_SOC_PCT] = storage.initial_soc_pct
        row[F_MIN_SOC_PCT] = storage.min_soc_pct
        row[F_MAX_SOC_PCT] = storage.max_soc_pct
        row[F_LCOS_PER_KWH] = storage.lcos_per_kwh
        row[F_IS_VEHICLE] = 1.0 if storage.is_vehicle else 0.0
        row[F_PEAK_SHAVING] = 1.0 if storage.peak_shaving and not storage.is_vehicle else 0.0
        if not math.isfinite(storage.standby_power_w) or storage.standby_power_w < 0.0:
            raise ValueError("Storage standby power must be finite and non-negative.")
        if not 0.0 <= storage.self_discharge_per_day < 1.0:
            raise ValueError("Storage self-discharge per day must be in [0, 1).")
        if not storage.is_vehicle:
            row[F_STANDBY_WH] = storage.standby_power_w * slot_duration_h
            row[F_SELF_DISCHARGE_LOG_RETENTION] = (
                math.log1p(-storage.self_discharge_per_day) * slot_duration_h / 24.0
            )
        rated_charge_wh = storage.max_charge_power_w * slot_duration_h
        rated_discharge_wh = storage.max_discharge_power_w * slot_duration_h
        row[F_RATED_CHARGE_WH] = rated_charge_wh
        row[F_RATED_DISCHARGE_WH] = rated_discharge_wh
        # A rated power or capacity of 0 maps every energy to the 0 % entry.
        row[F_SOC_INDEX_PER_WH] = 100.0 / storage.capacity_wh if storage.capacity_wh > 0 else 0.0
        row[F_CHARGE_INDEX_PER_WH] = 100.0 / rated_charge_wh if rated_charge_wh > 0 else 0.0
        row[F_DISCHARGE_INDEX_PER_WH] = (
            100.0 / rated_discharge_wh if rated_discharge_wh > 0 else 0.0
        )
        if storage.charge_power_limit_w_by_soc is not None:
            row[F_HAS_CHARGE_LIMIT] = 1.0
            tables[index, T_CHARGE_LIMIT_WH, :TABLE_POINTS] = [
                min(limit_w * slot_duration_h, rated_charge_wh)
                for limit_w in storage.charge_power_limit_w_by_soc
            ]
        if storage.discharge_power_limit_w_by_soc is not None:
            row[F_HAS_DISCHARGE_LIMIT] = 1.0
            tables[index, T_DISCHARGE_LIMIT_WH, :TABLE_POINTS] = [
                min(limit_w * slot_duration_h, rated_discharge_wh)
                for limit_w in storage.discharge_power_limit_w_by_soc
            ]
        for curve, mapped, field_index, table, axis in (
            (
                storage.charging_efficiency_curve,
                storage.interpolate_charge_efficiency,
                F_HAS_CHARGE_EFFICIENCY,
                T_CHARGE_EFFICIENCY,
                T_CHARGE_AXIS,
            ),
            (
                storage.discharging_efficiency_curve,
                storage.interpolate_discharge_efficiency,
                F_HAS_DISCHARGE_EFFICIENCY,
                T_DISCHARGE_EFFICIENCY,
                T_DISCHARGE_AXIS,
            ),
        ):
            if curve is None:
                continue
            if mapped:
                if not curve:
                    raise ValueError("A mapped efficiency curve must have at least one point.")
                row[field_index] = EFFICIENCY_MAP
                # Extend both vectors with their last point so the lookup clamps
                # at the right edge, even for storages with different grid sizes.
                data = np.asarray(curve)
                tables[index, axis, : len(curve)] = 100.0 * data[:, 0]
                tables[index, axis, len(curve) :] = 100.0 * data[-1, 0]
                tables[index, table, : len(curve)] = data[:, 1]
                tables[index, table, len(curve) :] = data[-1, 1]
            else:
                row[field_index] = EFFICIENCY_CURVE
                tables[index, table, :TABLE_POINTS] = _dense_curve(curve)
        levels = sorted((float(rate) for rate in set(storage.charge_rates)), reverse=True)
        rates[index, : len(levels)] = levels
        if storage.available is not None:
            window = np.asarray(storage.available, dtype=float)
            available[index, :] = 0.0
            available[index, : min(slots, len(window))] = window[:slots]
    return fields, tables, rates, available


def pack_discharge_floors(storages: tuple[StorageParams, ...], slots: int) -> np.ndarray:
    """Return the discharge floor of every storage and slot [Wh], 0 where none is set.

    See ``StorageParams.discharge_floor_pct``; a floor below the minimum state of charge has no
    effect (the step functions take the higher of both).
    """
    floors = np.zeros((len(storages), slots))
    for index, storage in enumerate(storages):
        if storage.discharge_floor_pct is None or storage.is_vehicle:
            continue
        values = np.asarray(storage.discharge_floor_pct, dtype=float)[:slots]
        floors[index, : len(values)] = values / 100.0 * storage.capacity_wh
    return floors


@njit
def table_entry(tables: np.ndarray, storage: int, table: int, index: int) -> float:
    """Return a table entry with the index clamped to ``0 ... 100``."""
    if index <= 0:
        return float(tables[storage, table, 0])
    if index >= TABLE_POINTS:
        return float(tables[storage, table, TABLE_POINTS - 1])
    return float(tables[storage, table, index])


@njit
def efficiency_entry(
    tables: np.ndarray, storage: int, table: int, position: float, method: float
) -> float:
    """Interpolate mapped losses even below 1 % power. Preserve existing curve rounding."""
    if method != EFFICIENCY_MAP:
        return table_entry(tables, storage, table, int(position + 0.5))
    axis = T_CHARGE_AXIS if table == T_CHARGE_EFFICIENCY else T_DISCHARGE_AXIS
    low, high = 0, tables.shape[2] - 1
    if position <= tables[storage, axis, low]:
        return float(tables[storage, table, low])
    if position >= tables[storage, axis, high]:
        return float(tables[storage, table, high])
    while high - low > 1:
        mid = (low + high) // 2
        if tables[storage, axis, mid] <= position:
            low = mid
        else:
            high = mid
    start = tables[storage, axis, low]
    fraction = (position - start) / (tables[storage, axis, high] - start)
    first = tables[storage, table, low]
    return float(first + fraction * (tables[storage, table, high] - first))


@njit
def _mapped_input_wh(
    tables: np.ndarray,
    storage: int,
    table: int,
    index_per_wh: float,
    already_wh: float,
    limit_wh: float,
    target_wh: float,
) -> float:
    """Find the smallest input that supplies the target, capped by the available input.

    On each map segment output is x * (intercept + slope * x), with x the additional
    input in Wh. The energy already moved shifts the efficiency axis only. Scan from
    low to high power so even a falling segment with two solutions uses the first.
    """
    if limit_wh <= 0.0 or target_wh <= 0.0:
        return 0.0
    if target_wh >= limit_wh or index_per_wh <= 0.0:
        return limit_wh
    axis = T_CHARGE_AXIS if table == T_CHARGE_EFFICIENCY else T_DISCHARGE_AXIS
    left = tables[storage, axis, 0] / index_per_wh - already_wh
    eta = tables[storage, table, 0]
    if left * eta >= target_wh:
        return float(min(limit_wh, target_wh / eta))
    for i in range(1, tables.shape[2]):
        right = tables[storage, axis, i] / index_per_wh - already_wh
        if right <= left:
            break  # Padding repeats the last point.
        next_eta = tables[storage, table, i]
        if right >= target_wh:
            slope = (next_eta - eta) / (right - left)
            intercept = eta - slope * left
            end = min(limit_wh, right)
            if slope < 0.0:
                end = min(end, -intercept / (2.0 * slope))
            if end >= max(left, 0.0) and end * (intercept + slope * end) >= target_wh:
                root = math.sqrt(max(0.0, intercept**2 + 4.0 * slope * target_wh))
                if intercept < 0.0:
                    return float(min(end, (root - intercept) / (2.0 * slope)))
                return float(min(end, 2.0 * target_wh / (intercept + root)))
            if right >= limit_wh:
                return limit_wh
        left, eta = right, next_eta
    return float(min(limit_wh, target_wh / eta))


@njit
def discharge_slot_cap_wh(
    fields: np.ndarray,
    tables: np.ndarray,
    soc_wh: float,
    storage: int,
    slot_duration_h: float,
    scale: float,
) -> float:
    """Return the raw discharge energy of a slot [Wh] at the current state of charge."""
    if fields[storage, F_HAS_DISCHARGE_LIMIT] == 0.0:
        return fields[storage, F_MAX_DISCHARGE_W] * slot_duration_h * scale
    index = int(soc_wh * fields[storage, F_SOC_INDEX_PER_WH] + 0.5)
    return table_entry(tables, storage, T_DISCHARGE_LIMIT_WH, index) * scale


@njit
def discharging_efficiency_at(
    fields: np.ndarray, tables: np.ndarray, storage: int, slot_raw_wh: float, scale: float
) -> float:
    """Return the discharging efficiency at the slot power of ``slot_raw_wh``."""
    if fields[storage, F_HAS_DISCHARGE_EFFICIENCY] == 0.0:
        return fields[storage, F_DISCHARGING_EFFICIENCY]
    position = slot_raw_wh / scale * fields[storage, F_DISCHARGE_INDEX_PER_WH]
    return efficiency_entry(
        tables,
        storage,
        T_DISCHARGE_EFFICIENCY,
        position,
        fields[storage, F_HAS_DISCHARGE_EFFICIENCY],
    )


@njit
def rated_discharge_energy_dc_wh(
    fields: np.ndarray, tables: np.ndarray, storage: int, scale: float, factor: float = 1.0
) -> float:
    """Return the DC energy a discharge at ``factor`` of the rated power delivers in one slot.

    A mapped efficiency is read at the selected power, a curve at the rated power.
    """
    rated_slot_wh = fields[storage, F_RATED_DISCHARGE_WH] * scale
    if fields[storage, F_HAS_DISCHARGE_EFFICIENCY] == EFFICIENCY_MAP:
        raw_wh = rated_slot_wh * factor
        return raw_wh * discharging_efficiency_at(fields, tables, storage, raw_wh, scale)
    efficiency = discharging_efficiency_at(fields, tables, storage, rated_slot_wh, scale)
    return rated_slot_wh * efficiency * factor


@njit
def remaining_discharge_energy_dc_wh(
    fields: np.ndarray,
    tables: np.ndarray,
    soc_wh: float,
    discharged_raw_wh: float,
    storage: int,
    slot_duration_h: float,
    scale: float,
    floor_wh: float = 0.0,
) -> float:
    """Return the DC energy still deliverable within the slot [Wh].

    ``floor_wh`` raises the minimum state of charge for this slot (see ``discharge``).
    """
    cap_wh = discharge_slot_cap_wh(fields, tables, soc_wh, storage, slot_duration_h, scale)
    power_remaining = max(cap_wh - discharged_raw_wh, 0.0)
    min_soc_wh = fields[storage, F_MIN_SOC_PCT] / 100.0 * fields[storage, F_CAPACITY_WH]
    if floor_wh > min_soc_wh:
        min_soc_wh = floor_wh
    soc_available = max(soc_wh - min_soc_wh, 0.0)
    raw_remaining = min(power_remaining, soc_available)
    return raw_remaining * discharging_efficiency_at(
        fields, tables, storage, discharged_raw_wh + raw_remaining, scale
    )


@njit
def discharge(
    fields: np.ndarray,
    tables: np.ndarray,
    soc: np.ndarray,
    discharged_raw: np.ndarray,
    discharged_dc: np.ndarray,
    storage: int,
    request_dc_wh: float,
    slot_duration_h: float,
    scale: float,
    limit_factor: float,
    floor_wh: float = 0.0,
) -> tuple[float, float]:
    """Discharge a storage to deliver ``request_dc_wh`` (DC side).

    The delivery is limited by the request, by the energy above the minimum SoC (or above
    ``floor_wh`` where that is higher), and by
    the discharge power of the slot: the rated power or the SoC dependent limit, and at
    most ``limit_factor`` times the rated power (the plan's discharge ceiling). Power
    already used in this slot counts. The state of charge and the slot counters are updated.

    Args:
        fields: Scalar parameters per storage.
        tables: Dense curves per storage.
        soc: State of charge per storage [Wh], updated.
        discharged_raw: Energy taken from the storage in this slot per storage [Wh], updated.
        discharged_dc: Energy delivered in this slot per storage [Wh], updated.
        storage: Index of the storage.
        request_dc_wh: Requested DC energy [Wh].
        slot_duration_h: Slot duration [h].
        scale: Simulated part of the slot (``first_slot_fraction`` in slot 0, else 1).
        limit_factor: Ceiling on the discharge power as factor of the rated power.
        floor_wh: Stored energy planned discharge stops at in this slot [Wh], e.g. a reserve;
            it only raises the minimum SoC.

    Returns:
        ``(delivered_dc_wh, losses_wh)``.
    """
    min_soc_wh = fields[storage, F_MIN_SOC_PCT] / 100.0 * fields[storage, F_CAPACITY_WH]
    if floor_wh > min_soc_wh:
        min_soc_wh = floor_wh
    raw_available_wh = max(soc[storage] - min_soc_wh, 0.0)
    if raw_available_wh == 0.0:
        # A measured SoC below the reserve must not be raised by discharging.
        return 0.0, 0.0
    already_wh = discharged_raw[storage]
    efficiency = fields[storage, F_DISCHARGING_EFFICIENCY]
    slot_cap_wh = discharge_slot_cap_wh(
        fields, tables, soc[storage], storage, slot_duration_h, scale
    )
    ceiling_wh = limit_factor * fields[storage, F_RATED_DISCHARGE_WH] * scale
    if ceiling_wh < slot_cap_wh:
        slot_cap_wh = ceiling_wh
    raw_withdrawal_wh = slot_cap_wh - already_wh
    if raw_withdrawal_wh < 0.0:
        raw_withdrawal_wh = 0.0
    if raw_available_wh < raw_withdrawal_wh:
        raw_withdrawal_wh = raw_available_wh
    method = fields[storage, F_HAS_DISCHARGE_EFFICIENCY]
    if method == EFFICIENCY_MAP:
        raw_withdrawal_wh = _mapped_input_wh(
            tables,
            storage,
            T_DISCHARGE_EFFICIENCY,
            fields[storage, F_DISCHARGE_INDEX_PER_WH] / scale,
            already_wh,
            raw_withdrawal_wh,
            request_dc_wh,
        )
        efficiency = discharging_efficiency_at(
            fields, tables, storage, already_wh + raw_withdrawal_wh, scale
        )
    elif method != 0.0:
        # Efficiency at the slot power: what was discharged already plus this request
        # (estimated with the constant efficiency), within the possible withdrawal.
        raw_estimate_wh = request_dc_wh / efficiency
        if raw_estimate_wh > raw_withdrawal_wh:
            raw_estimate_wh = raw_withdrawal_wh
        efficiency = discharging_efficiency_at(
            fields, tables, storage, already_wh + raw_estimate_wh, scale
        )
    max_deliverable_wh = raw_withdrawal_wh * efficiency
    delivered_wh = min(request_dc_wh, max_deliverable_wh)
    raw_used_wh = delivered_wh / efficiency
    new_soc = soc[storage] - raw_used_wh
    soc[storage] = max(new_soc, min_soc_wh)
    discharged_raw[storage] = already_wh + raw_used_wh
    discharged_dc[storage] += delivered_wh
    return delivered_wh, raw_used_wh - delivered_wh


@njit
def charge(
    fields: np.ndarray,
    tables: np.ndarray,
    rates: np.ndarray,
    soc: np.ndarray,
    charged_raw: np.ndarray,
    charged_stored: np.ndarray,
    charge_cap_raw: np.ndarray,
    storage: int,
    request_wh: float,
    factor: float,
    by_factor: bool,
    slot_duration_h: float,
    scale: float,
) -> tuple[float, float]:
    """Charge a storage, either with a raw energy or at a charge level.

    ``by_factor=False``: ``request_wh`` is the raw energy offered (PV surplus); the storage
    takes what fits. ``by_factor=True``: the request is ``factor`` of the rated charge power.
    A battery that cannot take it falls back to the next lower charge level of its list and,
    if none fits, takes nothing; a vehicle takes the energy up to full.

    The caps of the slot are the rated power (or the SoC dependent limit), the slot cap
    ``charge_cap_raw`` and what was charged in this slot already.

    Returns:
        ``(stored_wh, losses_wh)``; stored energy and the losses of the efficiency.
    """
    soc_wh = soc[storage]
    already_wh = charged_raw[storage]
    max_per_slot_wh = max(
        min(fields[storage, F_MAX_CHARGE_W] * slot_duration_h * scale, charge_cap_raw[storage])
        - already_wh,
        0.0,
    )
    efficiency = fields[storage, F_CHARGING_EFFICIENCY]
    has_soc_limit = fields[storage, F_HAS_CHARGE_LIMIT] != 0.0
    soc_limit_raw_wh = 0.0
    if has_soc_limit:
        index = int(soc_wh * fields[storage, F_SOC_INDEX_PER_WH] + 0.5)
        soc_limit_raw_wh = (
            table_entry(tables, storage, T_CHARGE_LIMIT_WH, index) * scale - already_wh
        )
        if soc_limit_raw_wh < 0.0:
            soc_limit_raw_wh = 0.0
    method = fields[storage, F_HAS_CHARGE_EFFICIENCY]
    if method != 0.0:
        # Efficiency at the slot power: what was charged already plus the intended request.
        intended_wh = max_per_slot_wh * factor if by_factor else request_wh
        if intended_wh > max_per_slot_wh:
            intended_wh = max_per_slot_wh
        if has_soc_limit and soc_limit_raw_wh < intended_wh:
            intended_wh = soc_limit_raw_wh
        if intended_wh < 0.0:
            intended_wh = 0.0
        position = (already_wh + intended_wh) / scale * fields[storage, F_CHARGE_INDEX_PER_WH]
        efficiency = efficiency_entry(tables, storage, T_CHARGE_EFFICIENCY, position, method)

    max_soc_wh = fields[storage, F_MAX_SOC_PCT] / 100.0 * fields[storage, F_CAPACITY_WH]
    raw_charge_wh = max(max_soc_wh - soc_wh, 0.0) / efficiency
    if not by_factor:
        raw_request_wh = request_wh
    else:
        raw_request_wh = max_per_slot_wh * factor
        if fields[storage, F_IS_VEHICLE] != 0.0:
            # The vehicle ends charging when full, even within a slot.
            if raw_charge_wh <= 0.0:
                return 0.0, 0.0
        elif raw_request_wh > raw_charge_wh:
            # Fall back to the levels below the requested one, highest first.
            requested = factor
            for position in range(rates.shape[1]):
                level = rates[storage, position]
                if level < 0.0:
                    break
                if level >= requested:
                    continue
                raw_request_wh = max_per_slot_wh * level
                if method == EFFICIENCY_MAP:
                    candidate_wh = (
                        min(raw_request_wh, soc_limit_raw_wh) if has_soc_limit else raw_request_wh
                    )
                    at = (
                        (already_wh + candidate_wh) / scale * fields[storage, F_CHARGE_INDEX_PER_WH]
                    )
                    efficiency = efficiency_entry(tables, storage, T_CHARGE_EFFICIENCY, at, method)
                    raw_charge_wh = max(max_soc_wh - soc_wh, 0.0) / efficiency
                if raw_request_wh <= raw_charge_wh:
                    break
            if raw_request_wh > raw_charge_wh:
                return 0.0, 0.0

    max_raw_wh = min(raw_charge_wh, max_per_slot_wh)
    if has_soc_limit and soc_limit_raw_wh < max_raw_wh:
        max_raw_wh = soc_limit_raw_wh
    raw_input_wh = raw_request_wh if raw_request_wh < max_raw_wh else max_raw_wh
    continuous = not by_factor or fields[storage, F_IS_VEHICLE] != 0.0
    if method == EFFICIENCY_MAP and raw_input_wh < intended_wh and continuous:
        # PV charging and a vehicle fill the remaining capacity partway through a map segment.
        index_per_wh = fields[storage, F_CHARGE_INDEX_PER_WH] / scale
        raw_input_wh = _mapped_input_wh(
            tables,
            storage,
            T_CHARGE_EFFICIENCY,
            index_per_wh,
            already_wh,
            intended_wh,
            max(max_soc_wh - soc_wh, 0.0),
        )
        position = (already_wh + raw_input_wh) * index_per_wh
        efficiency = efficiency_entry(tables, storage, T_CHARGE_EFFICIENCY, position, method)
        raw_input_wh = min(raw_input_wh, max(max_soc_wh - soc_wh, 0.0) / efficiency)
    stored_wh = raw_input_wh * efficiency
    soc[storage] = soc_wh + stored_wh
    charged_raw[storage] = already_wh + raw_input_wh
    charged_stored[storage] += stored_wh
    return stored_wh, raw_input_wh - stored_wh
