"""Energie-Plattform: EOS-PV-Prognose als Prognose-Linie im Energie-Dashboard."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_get_solar_forecast(
    hass: HomeAssistant, config_entry_id: str
) -> dict[str, dict[str, float | int]] | None:
    entry = hass.config_entries.async_get_entry(config_entry_id)
    if entry is None or entry.domain != DOMAIN or not hasattr(entry, "runtime_data"):
        return None
    data = entry.runtime_data.data
    if data is None or not data.pv_forecast_w:
        return None
    # Stundenmittel in W entspricht Wh pro Stunde.
    return {"wh_hours": {t.isoformat(): round(w) for t, w in data.pv_forecast_w.items()}}
