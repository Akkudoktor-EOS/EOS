"""Geraete (Batterien, E-Autos) aus den Unter-Eintraegen der Integration."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CAPACITY_KWH,
    CONF_CONTROL,
    CONF_DEVICE_ID,
    CONF_MAX_CHARGE_KW,
    CONF_MAX_DISCHARGE_KW,
    CONF_MIN_SOC,
    CONF_NAME,
    SUBENTRY_BATTERY,
    SUBENTRY_EV,
)

# Ladestufen eines E-Autos relativ zur Hoechstleistung (6..16 A dreiphasig ~ 0,375..1)
EV_CHARGE_RATES = [0.0, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0]


def slugify_device_id(name: str, existing: set[str], prefix: str) -> str:
    """Kurze, eindeutige EOS-Geraete-ID (nur a-z, 0-9, _)."""
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or prefix
    base = base[:20]
    candidate, n = base, 2
    while candidate in existing:
        candidate, n = f"{base}_{n}", n + 1
    return candidate


@dataclass
class EosDevice:
    """Ein Geraet, das EOS einplant."""

    subentry_id: str
    kind: str  # battery | ev
    name: str
    device_id: str
    data: dict[str, Any]
    # Laufzeitwerte (nur E-Auto): Ziel-Ladestand und Abfahrt
    target_soc: float | None = None
    departure: time | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def capacity_wh(self) -> float:
        return float(self.data.get(CONF_CAPACITY_KWH) or 10.0) * 1000.0

    @property
    def max_charge_w(self) -> float:
        return float(self.data.get(CONF_MAX_CHARGE_KW) or 5.0) * 1000.0

    @property
    def max_discharge_w(self) -> float:
        value = self.data.get(CONF_MAX_DISCHARGE_KW)
        return float(value) * 1000.0 if value is not None else self.max_charge_w

    @property
    def control(self) -> str:
        return self.data.get(CONF_CONTROL) or "none"

    def next_departure(self, now: datetime | None = None) -> datetime | None:
        """Naechster Abfahrtszeitpunkt (heute oder morgen) in UTC."""
        if self.departure is None:
            return None
        now = now or dt_util.now()
        local = dt_util.as_local(now)
        candidate = local.replace(
            hour=self.departure.hour, minute=self.departure.minute, second=0, microsecond=0
        )
        if candidate <= local + timedelta(minutes=30):
            candidate += timedelta(days=1)
        return dt_util.as_utc(candidate)

    def eos_settings(self, plugged: bool | None = True) -> dict[str, Any]:
        """Teil der EOS-Geraetekonfiguration fuer dieses Geraet."""
        settings: dict[str, Any] = {
            "device_id": self.device_id,
            "profile_adjustment": {
                "nominal_capacity_wh": self.capacity_wh,
                "max_charge_power_w": self.max_charge_w,
            },
        }
        if self.kind == SUBENTRY_BATTERY:
            settings["profile_adjustment"]["max_discharge_power_w"] = self.max_discharge_w
            settings["min_soc_percentage"] = int(self.data.get(CONF_MIN_SOC) or 0)
        else:
            settings["charge_rates"] = EV_CHARGE_RATES
            # Ohne angestecktes Auto gibt es kein Ladeziel -> EOS plant kein Laden.
            target = int(self.target_soc or 0) if plugged is not False else 0
            settings["min_soc_percentage"] = target
            deadline = self.next_departure() if target else None
            settings["min_soc_deadline_datetime"] = (
                deadline.strftime("%Y-%m-%dT%H:%M:%SZ") if deadline else None
            )
        return settings


def devices_from_entry(entry: ConfigEntry) -> list[EosDevice]:
    """Alle Geraete der Integration in stabiler Reihenfolge (Batterien zuerst)."""
    result: list[EosDevice] = []
    for subentry in entry.subentries.values():
        if subentry.subentry_type not in (SUBENTRY_BATTERY, SUBENTRY_EV):
            continue
        data = dict(subentry.data)
        result.append(
            EosDevice(
                subentry_id=subentry.subentry_id,
                kind=subentry.subentry_type,
                name=data.get(CONF_NAME) or subentry.title,
                device_id=data[CONF_DEVICE_ID],
                data=data,
            )
        )
    result.sort(key=lambda d: (d.kind != SUBENTRY_BATTERY, d.name.lower()))
    return result
