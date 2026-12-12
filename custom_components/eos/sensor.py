"""Sensoren: Plan, Prognosen, Kennzahlen und je Geraet Modus, Plan-Ladestand und Vorgabe."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import EosConfigEntry
from .const import CONF_CONTROL_ENTITY, DOMAIN, MODE_GROUP, SUBENTRY_BATTERY
from .coordinator import EosCoordinator, EosData, current_instruction
from .devices import EosDevice

MODE_STATES = sorted({m.lower() for m in MODE_GROUP})


def main_device_info(coordinator: EosCoordinator) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.entry.entry_id)},
        name="EOS Energie-Optimierer",
        manufacturer="Akkudoktor-EOS",
        model="Energie-Optimierer",
        sw_version=(coordinator.data.health or {}).get("version") if coordinator.data else None,
        configuration_url=coordinator.client.base_url.replace(":8503", ":8504"),
        entry_type=DeviceEntryType.SERVICE,
    )


def device_info(coordinator: EosCoordinator, dev: EosDevice) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.entry.entry_id}_{dev.subentry_id}")},
        name=dev.name,
        manufacturer="Akkudoktor-EOS",
        model="Hausakku" if dev.kind == SUBENTRY_BATTERY else "E-Auto",
    )


class EosEntity(CoordinatorEntity[EosCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: EosCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_device_info = main_device_info(coordinator)


class EosDeviceEntity(CoordinatorEntity[EosCoordinator]):
    """Entity, die zu einem Geraet (Unter-Eintrag) gehoert."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EosCoordinator, dev: EosDevice, key: str) -> None:
        super().__init__(coordinator)
        self.dev = dev
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{dev.subentry_id}_{key}"
        self._attr_device_info = device_info(coordinator, dev)


# --- Kennzahlen am Hauptgeraet ---------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class EosSensorDescription(SensorEntityDescription):
    value_fn: Callable[[EosCoordinator, EosData], Any]
    attrs_fn: Callable[[EosCoordinator, EosData], dict[str, Any]] | None = None


def _round(value: Any, digits: int = 4) -> float | None:
    return round(float(value), digits) if value is not None else None


def _status(c: EosCoordinator, d: EosData) -> str:
    if d.last_optimize_error or d.last_config_error:
        return "fehler"
    if not d.plan:
        return "kein_plan"
    if c.plan_stale():
        return "veraltet"
    return "aktiv"


def _status_attrs(c: EosCoordinator, d: EosData) -> dict[str, Any]:
    em = (d.health or {}).get("energy-management") or {}
    return {
        "eos_version": (d.health or {}).get("version"),
        "plan_id": (d.plan or {}).get("id"),
        "letzter_ems_lauf": em.get("last_run_datetime"),
        "letzte_messwerte": d.last_push.isoformat() if d.last_push else None,
        "uebertragene_werte": d.last_push_values,
        "messwert_fehler": d.last_push_error,
        "optimierungs_fehler": d.last_optimize_error,
        "konfigurations_fehler": d.last_config_error,
    }


def _pv_day(d: EosData, offset: int) -> float | None:
    if not d.pv_forecast_w:
        return None
    start = dt_util.start_of_local_day() + timedelta(days=offset)
    end = start + timedelta(days=1)
    return round(sum(w for t, w in d.pv_forecast_w.items() if start <= t < end) / 1000.0, 2)


def _value_at(series: dict[datetime, float], when: datetime) -> float | None:
    current = None
    for t, v in series.items():
        if t <= when:
            current = v
        else:
            break
    return current


SENSORS: tuple[EosSensorDescription, ...] = (
    EosSensorDescription(
        key="sources",
        translation_key="sources",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.ENUM,
        options=["ok", "liefert_nicht", "fehlt"],
        value_fn=lambda c, d: _group_state(_main_sources(c, d)),
        attrs_fn=lambda c, d: {"eintraege": _main_sources(c, d)[0]["eintraege"]},
    ),
    EosSensorDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=["aktiv", "veraltet", "kein_plan", "fehler"],
        value_fn=_status,
        attrs_fn=_status_attrs,
    ),
    EosSensorDescription(
        key="plan",
        translation_key="plan",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c, d: len(d.timeline),
        attrs_fn=lambda c, d: c.plan_attributes(),
    ),
    EosSensorDescription(
        key="last_optimization",
        translation_key="last_optimization",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c, d: dt_util.parse_datetime((d.solution or {}).get("generated_at") or ""),
    ),
    EosSensorDescription(
        key="plan_costs",
        translation_key="plan_costs",
        native_unit_of_measurement="EUR",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda c, d: _round((d.solution or {}).get("total_costs_amt")),
    ),
    EosSensorDescription(
        key="plan_revenue",
        translation_key="plan_revenue",
        native_unit_of_measurement="EUR",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda c, d: _round((d.solution or {}).get("total_revenues_amt")),
    ),
    EosSensorDescription(
        key="pv_forecast_today",
        translation_key="pv_forecast_today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
        value_fn=lambda c, d: _pv_day(d, 0),
    ),
    EosSensorDescription(
        key="pv_forecast_tomorrow",
        translation_key="pv_forecast_tomorrow",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
        value_fn=lambda c, d: _pv_day(d, 1),
    ),
    EosSensorDescription(
        key="import_price",
        translation_key="import_price",
        native_unit_of_measurement="EUR/kWh",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda c, d: _round(_value_at(d.price_kwh, dt_util.utcnow())),
    ),
)


def _group_state(groups: list[dict[str, Any]]) -> str:
    states = [g["status"] for g in groups]
    return "fehlt" if "fehlt" in states else "liefert_nicht" if "liefert_nicht" in states else "ok"


def _main_sources(c: EosCoordinator, d: EosData) -> list[dict[str, Any]]:
    return [g for g in c.source_report() if g["typ"] == "anlage"]


class EosSensor(EosEntity, SensorEntity):
    entity_description: EosSensorDescription
    # Grosse Zeitreihen nicht ins Recorder-Archiv schreiben.
    _unrecorded_attributes = frozenset(
        {
            "slots",
            "geraete",
            "zusammenfassung",
            "uebertragene_werte",
            "jetzt",
            "erzeugt_um",
            "quellen",
            "eintraege",
        }
    )

    def __init__(self, coordinator: EosCoordinator, description: EosSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator, self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator, self.coordinator.data)


# --- je Geraet ---------------------------------------------------------------------


class DeviceModeSensor(EosDeviceEntity, SensorEntity):
    """Aktueller Betriebsmodus laut Plan (in Klartext uebersetzt)."""

    _attr_translation_key = "device_mode"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = MODE_STATES
    _unrecorded_attributes = frozenset({"zeitplan"})

    def __init__(self, coordinator: EosCoordinator, dev: EosDevice) -> None:
        super().__init__(coordinator, dev, "mode")

    def _items(self) -> list[dict[str, Any]]:
        return self.coordinator.data.instructions.get(self.dev.device_id, [])

    @property
    def native_value(self) -> str | None:
        instr = current_instruction(self._items(), dt_util.utcnow())
        mode = (instr or {}).get("operation_mode_id")
        return mode.lower() if mode and mode.lower() in MODE_STATES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        now = dt_util.utcnow()
        items = self._items()
        instr = current_instruction(items, now)
        upcoming = [i for i in items if i["start"] and i["start"] > now]
        return {
            "eos_modus": instr.get("operation_mode_id") if instr else None,
            "faktor": instr.get("operation_mode_factor") if instr else None,
            "seit": instr.get("execution_time") if instr else None,
            "naechster_wechsel": upcoming[0].get("execution_time") if upcoming else None,
            "naechster_modus": upcoming[0].get("operation_mode_id") if upcoming else None,
            "zeitplan": [
                {
                    "start": i.get("execution_time"),
                    "modus": i.get("operation_mode_id"),
                    "faktor": i.get("operation_mode_factor"),
                }
                for i in items
            ],
        }


class DeviceSocPlanSensor(EosDeviceEntity, SensorEntity):
    _attr_translation_key = "soc_plan"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: EosCoordinator, dev: EosDevice) -> None:
        super().__init__(coordinator, dev, "soc_plan")

    @property
    def native_value(self) -> float | None:
        key = f"{self.dev.device_id}_soc_factor"
        now = dt_util.utcnow()
        current = None
        for row in self.coordinator.data.timeline:
            if row.get(key) is None or row.get("start") is None:
                continue
            if current is None or row["start"] <= now:
                current = float(row[key]) * 100.0
        return round(current, 1) if current is not None else None


class DeviceActionSensor(EosDeviceEntity, SensorEntity):
    """Was der Regler gerade vorgibt (oder im Probelauf vorgeben wuerde)."""

    _attr_translation_key = "action"

    def __init__(self, coordinator: EosCoordinator, dev: EosDevice) -> None:
        super().__init__(coordinator, dev, "action")

    @property
    def native_value(self) -> str | None:
        st = self.coordinator.controller.state(self.dev)
        if st.action is None:
            return None
        prefix = "" if st.auto and st.action.executable else "Probelauf: "
        return (prefix + st.action.text)[:255]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.controller.state(self.dev)
        return {
            "gruppe": st.group,
            "automatik": st.auto,
            "steuerung": self.dev.control,
            "ziel_entity": self.dev.data.get(CONF_CONTROL_ENTITY),
            "sollwert_w": st.action.setpoint_w if st.action else None,
            "rueckfall": st.fallback,
            "zuletzt_gesendet": st.last_sent.isoformat() if st.last_sent else None,
            "letzter_fehler": st.last_error,
            "status_auto": self.coordinator.data.ev_status.get(self.dev.subentry_id),
        }


class DeviceSourcesSensor(EosDeviceEntity, SensorEntity):
    """Woher die Daten dieses Geraets kommen – mit Ampel."""

    _attr_translation_key = "sources"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["ok", "liefert_nicht", "fehlt"]
    _unrecorded_attributes = frozenset({"eintraege"})

    def __init__(self, coordinator: EosCoordinator, dev: EosDevice) -> None:
        super().__init__(coordinator, dev, "sources")

    def _group(self) -> dict[str, Any]:
        for group in self.coordinator.source_report():
            if group.get("subentry_id") == self.dev.subentry_id:
                return group
        return {"status": "fehlt", "eintraege": []}

    @property
    def native_value(self) -> str:
        return self._group()["status"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"eintraege": self._group()["eintraege"]}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EosConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities([EosSensor(coordinator, d) for d in SENSORS])
    for dev in coordinator.devices:
        async_add_entities(
            [
                DeviceModeSensor(coordinator, dev),
                DeviceSocPlanSensor(coordinator, dev),
                DeviceActionSensor(coordinator, dev),
                DeviceSourcesSensor(coordinator, dev),
            ],
            config_subentry_id=dev.subentry_id,
        )
