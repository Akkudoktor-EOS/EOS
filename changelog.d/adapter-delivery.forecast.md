**Meter readings of the Home Assistant adapter are stored with their reading time.** Before, all
readings of an optimization slot were stored at the start of the slot, so the energy appeared up
to one slot too early and `LoadAkkudoktorAdjusted` learned the consumption for the wrong hour.
Stored readings are not changed; the load adjustment uses the last seven days.
