"""Liest die Energie-Dashboard-Einstellungen und schlaegt eine EOS-Zuordnung vor."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant

from .const import (
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_POWER,
    CONF_LOAD_ENERGY,
    CONF_PV_ENERGY,
    CONF_PV_POWER,
)

# Vorschlags-Schluessel fuer die (erste) Batterie im Energie-Dashboard
KEY_BATTERY_SOC = "battery_soc_entity"
KEY_BATTERY_POWER = "battery_power_entity"
KEY_BATTERY_CAPACITY = "battery_capacity_kwh"
KEY_BATTERY_CHARGE = "battery_charge_entity"
KEY_BATTERY_DISCHARGE = "battery_discharge_entity"

_LOGGER = logging.getLogger(__name__)


def _entity(stat_id: str | None) -> str | None:
    """Statistik-IDs von Sensoren sind Entity-IDs; externe Statistiken (mit ':') nicht."""
    if not stat_id or ":" in stat_id:
        return None
    return stat_id


async def async_energy_preferences(hass: HomeAssistant) -> dict[str, Any] | None:
    """Gibt die gespeicherten Energie-Einstellungen zurueck (oder None)."""
    try:
        from homeassistant.components.energy.data import (  # noqa: PLC0415
            async_get_manager,
        )
    except ImportError:
        return None
    try:
        manager = await async_get_manager(hass)
    except Exception:  # noqa: BLE001 - Energie-Komponente evtl. nicht geladen
        _LOGGER.debug("Energie-Manager nicht verfuegbar", exc_info=True)
        return None
    return manager.data


async def async_suggest_mapping(hass: HomeAssistant) -> dict[str, Any]:
    """Leitet aus dem Energie-Dashboard Vorschlaege fuer die Zuordnung ab."""
    prefs = await async_energy_preferences(hass)
    suggestion: dict[str, Any] = {}
    if not prefs:
        return suggestion

    for source in prefs.get("energy_sources", []):
        kind = source.get("type")
        if kind == "grid":
            # Neues Format (ein Anschluss je Eintrag) ...
            imp = _entity(source.get("stat_energy_from"))
            exp = _entity(source.get("stat_energy_to"))
            # ... oder altes Format mit flow_from/flow_to-Listen.
            if imp is None and source.get("flow_from"):
                imp = _entity(source["flow_from"][0].get("stat_energy_from"))
            if exp is None and source.get("flow_to"):
                exp = _entity(source["flow_to"][0].get("stat_energy_to"))
            if rate := _entity(source.get("stat_rate")):
                suggestion.setdefault(CONF_GRID_POWER, rate)
            if imp:
                suggestion.setdefault(CONF_GRID_IMPORT, imp)
            if exp:
                suggestion.setdefault(CONF_GRID_EXPORT, exp)
        elif kind == "solar":
            if pv := _entity(source.get("stat_energy_from")):
                suggestion.setdefault(CONF_PV_ENERGY, pv)
            if rate := _entity(source.get("stat_rate")):
                suggestion.setdefault(CONF_PV_POWER, rate)
        elif kind == "battery":
            if dis := _entity(source.get("stat_energy_from")):
                suggestion.setdefault(KEY_BATTERY_DISCHARGE, dis)
            if chg := _entity(source.get("stat_energy_to")):
                suggestion.setdefault(KEY_BATTERY_CHARGE, chg)
            if rate := _entity(source.get("stat_rate")):
                suggestion.setdefault(KEY_BATTERY_POWER, rate)
            if soc := _entity(source.get("stat_soc")):
                suggestion.setdefault(KEY_BATTERY_SOC, soc)
            if (cap := source.get("capacity")) is not None:
                suggestion.setdefault(KEY_BATTERY_CAPACITY, float(cap))
        elif kind == "home":
            if load := _entity(source.get("stat_energy_to")):
                suggestion.setdefault(CONF_LOAD_ENERGY, load)
    return suggestion


async def async_export_price(hass: HomeAssistant) -> float | None:
    """Aktuelle Einspeiseverguetung (EUR/kWh) laut Netz-Eintrag im Energie-Dashboard."""
    prefs = await async_energy_preferences(hass)
    if not prefs:
        return None
    for source in prefs.get("energy_sources", []):
        if source.get("type") != "grid":
            continue
        candidates = [
            (source.get("entity_energy_price_export"), source.get("number_energy_price_export"))
        ]
        for flow in source.get("flow_to") or []:  # altes Format
            candidates.append((flow.get("entity_energy_price"), flow.get("number_energy_price")))
        for entity_id, number in candidates:
            if number is not None:
                return float(number)
            if entity_id and (state := hass.states.get(entity_id)) is not None:
                try:
                    return float(state.state)
                except ValueError:
                    continue
    return None
