"""Household appliance model.

An appliance runs complete cycles. A cycle has a load profile (energy per slot, resampled to
the slot grid) that starts at a start slot chosen by the plan. A run that is already in
progress is a fixed load from now on. Overlapping cycles add up.
"""

from dataclasses import dataclass
from typing import Optional

import numpy as np

from akkudoktoreos.devices.models.jit import njit


@dataclass(frozen=True)
class ApplianceParams:
    """Parameters of a household appliance.

    Attributes:
        run_energy_wh: Energy per slot of one complete cycle [Wh], from its start slot on.
        pinned_load_wh: Fixed load per slot of the horizon [Wh], e.g. the remainder of a run
            in progress; None for none.
        run_energy_by_start_wh: Energy of a cycle whose load depends on when it starts [Wh]: one
            row per start slot of the horizon, used instead of ``run_energy_wh``. Every row has
            the length of ``run_energy_wh``; pad a shorter cycle with 0. None if every start has
            the same load.
    """

    run_energy_wh: tuple[float, ...]
    pinned_load_wh: Optional[tuple[float, ...]] = None
    run_energy_by_start_wh: Optional[tuple[tuple[float, ...], ...]] = None

    def __post_init__(self) -> None:
        """Check the length of the rows per start slot."""
        length = len(self.run_energy_wh)
        if any(len(row) != length for row in self.run_energy_by_start_wh or ()):
            raise ValueError(f"Each row of run_energy_by_start_wh must have {length} values.")

    def run_energy_from(self, start: int) -> tuple[float, ...]:
        """Return the energy per slot of a cycle that starts at slot ``start`` [Wh]."""
        if self.run_energy_by_start_wh is None:
            return self.run_energy_wh
        return self.run_energy_by_start_wh[start]


def pack_appliances(
    appliances: tuple[ApplianceParams, ...], slots: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Flatten appliance parameters into ``(run_energy, run_slots, pinned)``.

    ``run_energy`` is ``(n, slots, longest run)`` with one row per start slot, padded with
    0, ``run_slots`` the number of slots of each run, ``pinned`` is ``(n, slots)``.
    """
    count = len(appliances)
    width = max((len(a.run_energy_wh) for a in appliances), default=1)
    run_energy = np.zeros((count, slots, max(width, 1)))
    run_slots = np.zeros(count, dtype=np.int64)
    pinned = np.zeros((count, slots))
    for index, appliance in enumerate(appliances):
        energy = appliance.run_energy_by_start_wh or appliance.run_energy_wh
        run_energy[index, :, : len(appliance.run_energy_wh)] = energy
        run_slots[index] = len(appliance.run_energy_wh)
        if appliance.pinned_load_wh is not None:
            length = min(slots, len(appliance.pinned_load_wh))
            pinned[index, :length] = appliance.pinned_load_wh[:length]
    return run_energy, run_slots, pinned


@njit
def appliance_load_wh(
    run_energy: np.ndarray,
    run_slots: np.ndarray,
    pinned: np.ndarray,
    starts: np.ndarray,
    appliance: int,
    slots: int,
    out: np.ndarray,
) -> None:
    """Write the load curve of one appliance [Wh per slot] into ``out``.

    Args:
        run_energy: Energy per slot of one cycle, per appliance and start slot.
        run_slots: Number of slots of one cycle, per appliance.
        pinned: Fixed load per slot, per appliance.
        starts: Start slots of the appliance's cycles; negative means the cycle is not run.
        appliance: Index of the appliance.
        slots: Number of slots of the horizon.
        out: Result array of length ``slots``.
    """
    for slot in range(slots):
        out[slot] = pinned[appliance, slot]
    for position in range(starts.shape[0]):
        start = starts[position]
        if start < 0:
            continue
        length = min(run_slots[appliance], slots - start)
        for offset in range(length):
            out[start + offset] += run_energy[appliance, start, offset]
