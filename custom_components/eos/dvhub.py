"""Anlagendaten aus einer DVhub-Installation uebernehmen (nur lesend, GET /api/config)."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

from .const import (
    CONF_CAPACITY_KWH,
    CONF_EVCC_LOADPOINT,
    CONF_EVCC_URL,
    CONF_FEEDIN_FIXED_CT,
    CONF_FEEDIN_MODE,
    CONF_IMPORT_FIXED_CT,
    CONF_IMPORT_MODE,
    CONF_INVERTER_KW,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_MAX_CHARGE_KW,
    CONF_MAX_DISCHARGE_KW,
    CONF_MIN_SOC,
    CONF_PV_PLANES,
)

_LOGGER = logging.getLogger(__name__)


class DvhubError(Exception):
    """DVhub nicht erreichbar oder unerwartete Antwort."""


async def async_fetch_config(session: aiohttp.ClientSession, url: str) -> dict[str, Any]:
    try:
        async with session.get(
            f"{url.rstrip('/')}/api/config", timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status != 200:
                raise DvhubError(f"HTTP {resp.status}")
            data = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise DvhubError(str(err)) from err
    config = data.get("config", data) if isinstance(data, dict) else None
    if not isinstance(config, dict) or "optimizer" not in config:
        raise DvhubError("Keine DVhub-Konfiguration")
    return config


def _num(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def map_site(config: dict[str, Any]) -> dict[str, Any]:
    """Standort, PV-Flaechen, Wechselrichter und Tarife."""
    site: dict[str, Any] = {}
    loc = (config.get("forecast") or {}).get("location") or {}
    if (lat := _num(loc.get("latitude"))) is not None and (
        lon := _num(loc.get("longitude"))
    ) is not None:
        site[CONF_LATITUDE], site[CONF_LONGITUDE] = lat, lon

    planes = []
    for string in ((config.get("forecast") or {}).get("pv") or {}).get("strings") or []:
        kwp = _num(string.get("kwp"))
        if not kwp:
            continue
        # DVhub-Oberflaeche pflegt tiltDeg/azimuthDeg (Kompass, 0 = Nord, 180 = Sued) wie EOS.
        tilt = _num(string.get("tiltDeg"))
        azimuth = _num(string.get("azimuthDeg"))
        planes.append(
            {
                "kwp": kwp,
                "tilt": tilt if tilt is not None else _num(string.get("tilt")) or 30.0,
                "azimuth": azimuth if azimuth is not None else _num(string.get("azimuth")) or 180.0,
            }
        )
    if planes:
        site[CONF_PV_PLANES] = planes

    opt = config.get("optimizer") or {}
    if (inv := _num(opt.get("inverterMaxPowerW"))) is not None:
        site[CONF_INVERTER_KW] = inv / 1000.0

    pricing = config.get("userEnergyPricing") or {}
    if pricing.get("mode") == "fixed" and (ct := _num(pricing.get("fixedGrossImportCtKwh"))):
        site[CONF_IMPORT_MODE] = "fixed"
        site[CONF_IMPORT_FIXED_CT] = ct
    elif pricing.get("mode"):
        site[CONF_IMPORT_MODE] = "dynamic"
    tariff = opt.get("tariff") or {}
    if tariff.get("feedInMode") == "spot":
        site[CONF_FEEDIN_MODE] = "spot"
    elif (ct := _num(tariff.get("feedInFixedCtKwh"))) is not None:
        site[CONF_FEEDIN_MODE] = "fixed"
        site[CONF_FEEDIN_FIXED_CT] = ct
    return site


def map_battery(config: dict[str, Any]) -> dict[str, Any] | None:
    opt = config.get("optimizer") or {}
    cap = _num(opt.get("batteryCapacityWh"))
    if not cap:
        return None
    battery = {CONF_CAPACITY_KWH: cap / 1000.0}
    if (w := _num(opt.get("maxChargeW"))) is not None:
        battery[CONF_MAX_CHARGE_KW] = abs(w) / 1000.0
    if (w := _num(opt.get("maxDischargeW"))) is not None:
        battery[CONF_MAX_DISCHARGE_KW] = abs(w) / 1000.0
    if (soc := _num(opt.get("minSocPct"))) is not None:
        battery[CONF_MIN_SOC] = soc
    return battery


def map_ev(config: dict[str, Any]) -> dict[str, Any] | None:
    opt = config.get("optimizer") or {}
    cap = _num(opt.get("evCapacityWh"))
    if not cap:
        return None
    ev: dict[str, Any] = {CONF_CAPACITY_KWH: cap / 1000.0}
    if (w := _num(opt.get("evMaxChargeW"))) is not None:
        ev[CONF_MAX_CHARGE_KW] = w / 1000.0
    evcc = config.get("evcc") or {}
    if evcc.get("url"):
        ev[CONF_EVCC_URL] = evcc["url"]
        ev[CONF_EVCC_LOADPOINT] = int(
            opt.get("evEvccLoadpoint") or evcc.get("dashboardLoadpoint") or 1
        )
    return ev
