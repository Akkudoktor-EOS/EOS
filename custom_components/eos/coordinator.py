"""Datenabgleich zwischen Home Assistant und EOS."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import EosClient, EosError, EvccClient
from .const import (
    CONF_ALGORITHM,
    CONF_CONFIGURE_EOS,
    CONF_CONTROL_ENTITY,
    CONF_DEFAULT_DEPARTURE,
    CONF_DEFAULT_TARGET_SOC,
    CONF_EV_SOURCE,
    CONF_EVCC_LOADPOINT,
    CONF_EVCC_URL,
    CONF_FEEDIN_FIXED_CT,
    CONF_FEEDIN_MODE,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_POWER,
    CONF_IMPORT_FEE_CT,
    CONF_IMPORT_FIXED_CT,
    CONF_IMPORT_MODE,
    CONF_IMPORT_VAT,
    CONF_INVERTER_KW,
    CONF_LATITUDE,
    CONF_LOAD_ENERGY,
    CONF_LONGITUDE,
    CONF_NOTIFY_BASE_URL,
    CONF_PLUGGED_ENTITY,
    CONF_POWER_ENTITY,
    CONF_PUSH_INTERVAL,
    CONF_PV_AZIMUTH,
    CONF_PV_ENERGY,
    CONF_PV_KWP,
    CONF_PV_PLANES,
    CONF_PV_POWER,
    CONF_PV_TILT,
    CONF_SOC_ENTITY,
    CONF_WEBHOOK_ID,
    DEFAULT_ALGORITHM,
    DEFAULT_FEEDIN_FIXED_CT,
    DEFAULT_IMPORT_FEE_CT,
    DEFAULT_IMPORT_FIXED_CT,
    DEFAULT_IMPORT_VAT,
    DEFAULT_PUSH_INTERVAL,
    DOMAIN,
    EOS_KEY_GRID_EXPORT,
    EOS_KEY_GRID_IMPORT,
    EOS_KEY_LOAD,
    EOS_KEY_PV,
    EVENT_INSTRUCTION,
    GRID_TRACK_SECONDS,
    PLAN_POLL_SECONDS,
    PLAN_STALE_SECONDS,
    SUBENTRY_BATTERY,
    SUBENTRY_EV,
)
from .controller import Controller
from .devices import EosDevice, devices_from_entry
from .energy_prefs import async_export_price

_LOGGER = logging.getLogger(__name__)

_ENERGY_TO_KWH = {"kWh": 1.0, "Wh": 0.001, "MWh": 1000.0}
_POWER_TO_W = {"W": 1.0, "kW": 1000.0, "MW": 1_000_000.0}
# Laengere Luecken werden nicht ueberbrueckt (keine erfundene Energie).
_MAX_INTEGRATION_GAP = timedelta(minutes=10)
_WHOLE_DAY = {"start_time": "00:00", "duration": "24 hours"}


@dataclass
class EosData:
    """Zustand nach dem letzten Abgleich."""

    health: dict[str, Any] = field(default_factory=dict)
    plan: dict[str, Any] | None = None
    solution: dict[str, Any] | None = None
    timeline: list[dict[str, Any]] = field(default_factory=list)
    instructions: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    last_push: datetime | None = None
    last_push_values: dict[str, float] = field(default_factory=dict)
    last_push_error: str | None = None
    last_optimize_error: str | None = None
    last_config_error: str | None = None
    pv_forecast_w: dict[datetime, float] = field(default_factory=dict)
    price_kwh: dict[datetime, float] = field(default_factory=dict)
    ev_status: dict[str, dict[str, Any]] = field(default_factory=dict)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return dt_util.parse_datetime(value)


def _series(raw: dict[str, float]) -> dict[datetime, float]:
    out: dict[datetime, float] = {}
    for key, value in raw.items():
        if (when := _parse_dt(key)) is not None and value is not None:
            out[when] = float(value)
    return dict(sorted(out.items()))


def build_timeline(solution: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Fuehrt Loesungs- und Prognosezeitreihe je Slot zusammen (sortiert)."""
    if not solution:
        return []
    rows: dict[str, dict[str, Any]] = {}
    for part in ("prediction", "solution"):
        data = (solution.get(part) or {}).get("data") or {}
        for key, values in data.items():
            if isinstance(values, dict):
                rows.setdefault(key, {}).update(values)
    timeline = []
    for key in sorted(rows, key=lambda k: _parse_dt(k) or dt_util.utcnow()):
        row = dict(rows[key])
        row["start"] = _parse_dt(row.get("date_time") or key)
        timeline.append(row)
    return timeline


def group_instructions(plan: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """Ordnet die Plan-Anweisungen je Ressource chronologisch."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    if not plan:
        return grouped
    for instr in plan.get("instructions") or []:
        resource = instr.get("resource_id") or instr.get("actuator_id")
        if not resource:
            continue
        item = dict(instr)
        item["start"] = _parse_dt(instr.get("execution_time"))
        grouped.setdefault(resource, []).append(item)
    for items in grouped.values():
        items.sort(key=lambda i: i["start"] or dt_util.utcnow())
    return grouped


def current_instruction(items: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    """Die zuletzt gestartete Anweisung; vor Planbeginn die erste."""
    current = None
    for item in items:
        if item["start"] is not None and item["start"] <= now:
            current = item
    return current or (items[0] if items else None)


class EosCoordinator(DataUpdateCoordinator[EosData]):
    """Holt Plan und Loesung von EOS, schiebt Messwerte aus HA zu EOS, steuert Geraete."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: EosClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=PLAN_POLL_SECONDS),
        )
        self.client = client
        self.entry = entry
        self.devices: list[EosDevice] = devices_from_entry(entry)
        self.controller = Controller(hass)
        self._push_unsub: CALLBACK_TYPE | None = None
        self._track_unsub: CALLBACK_TYPE | None = None
        self._last_modes: dict[str, tuple[str | None, float | None]] = {}
        self._state = EosData()
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self._load_kwh: float = 0.0
        self._load_last: tuple[datetime, float] | None = None
        self._plugged: dict[str, bool | None] = {}
        self._replan = Debouncer(
            hass,
            _LOGGER,
            cooldown=20,
            immediate=False,
            function=self._async_replan,
            background=True,
        )

    # ------------------------------------------------------------------
    @property
    def opts(self) -> dict[str, Any]:
        return {**self.entry.data, **self.entry.options}

    def device(self, subentry_id: str) -> EosDevice | None:
        return next((d for d in self.devices if d.subentry_id == subentry_id), None)

    @property
    def batteries(self) -> list[EosDevice]:
        return [d for d in self.devices if d.kind == SUBENTRY_BATTERY]

    @property
    def evs(self) -> list[EosDevice]:
        return [d for d in self.devices if d.kind == SUBENTRY_EV]

    # --- Lebenszyklus ---------------------------------------------------
    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self._load_kwh = float(stored.get("load_kwh", 0.0))
        ev_store = stored.get("ev", {})
        for dev in self.evs:
            saved = ev_store.get(dev.subentry_id, {})
            dev.target_soc = saved.get("target_soc", dev.data.get(CONF_DEFAULT_TARGET_SOC, 80))
            dep = saved.get("departure", dev.data.get(CONF_DEFAULT_DEPARTURE, "07:00"))
            dev.departure = dt_util.parse_time(dep) if isinstance(dep, str) else None
        if self.opts.get(CONF_CONFIGURE_EOS, True):
            await self.async_configure_eos()
        await self.async_push_measurements()
        interval = int(self.opts.get(CONF_PUSH_INTERVAL, DEFAULT_PUSH_INTERVAL))
        self._push_unsub = async_track_time_interval(
            self.hass, self._async_push_tick, timedelta(seconds=interval)
        )
        if any(d.control == "grid" for d in self.batteries):
            # Netz-Sollwert: Hausverbrauch und PV aendern sich schnell -> oefter nachregeln
            self._track_unsub = async_track_time_interval(
                self.hass, self._async_track_tick, timedelta(seconds=GRID_TRACK_SECONDS)
            )

    async def async_stop(self) -> None:
        if self._push_unsub:
            self._push_unsub()
            self._push_unsub = None
        if self._track_unsub:
            self._track_unsub()
            self._track_unsub = None
        self._replan.async_cancel()
        await self._store.async_save(self._store_data())

    def _store_data(self) -> dict[str, Any]:
        return {
            "load_kwh": self._load_kwh,
            "ev": {
                d.subentry_id: {
                    "target_soc": d.target_soc,
                    "departure": d.departure.strftime("%H:%M") if d.departure else None,
                }
                for d in self.evs
            },
        }

    async def _async_push_tick(self, _now: datetime) -> None:
        await self.async_push_measurements()
        await self._async_apply_controls()

    # --- E-Auto-Einstellungen aus HA-Entities ---------------------------
    async def async_set_ev_target(self, dev: EosDevice, target: float) -> None:
        dev.target_soc = target
        self._store.async_delay_save(self._store_data, 5)
        await self._replan.async_call()

    async def async_set_ev_departure(self, dev: EosDevice, departure: time) -> None:
        dev.departure = departure
        self._store.async_delay_save(self._store_data, 5)
        await self._replan.async_call()

    async def _async_replan(self) -> None:
        await self.async_configure_eos()
        await self.async_optimize_now()

    # --- EOS einrichten -------------------------------------------------
    def _pv_planes(self) -> list[dict[str, float]]:
        o = self.opts
        planes = o.get(CONF_PV_PLANES) or []
        if not planes and o.get(CONF_PV_KWP):
            planes = [
                {
                    "kwp": float(o[CONF_PV_KWP]),
                    "azimuth": float(o.get(CONF_PV_AZIMUTH, 180)),
                    "tilt": float(o.get(CONF_PV_TILT, 30)),
                }
            ]
        return planes

    def eos_config_patch(self) -> dict[str, Any]:
        """Teil-Konfiguration, die EOS zur HA-Anlage passend macht."""
        o = self.opts
        lat = o.get(CONF_LATITUDE, self.hass.config.latitude)
        lon = o.get(CONF_LONGITUDE, self.hass.config.longitude)
        patch: dict[str, Any] = {
            "general": {"latitude": lat, "longitude": lon},
            "optimization": {"algorithm": o.get(CONF_ALGORITHM, DEFAULT_ALGORITHM)},
            "ems": {"mode": "OPTIMIZATION"},
            "measurement": {},
        }
        meas = patch["measurement"]
        if o.get(CONF_GRID_IMPORT):
            meas["grid_import_emr_keys"] = [EOS_KEY_GRID_IMPORT]
        if o.get(CONF_GRID_EXPORT):
            meas["grid_export_emr_keys"] = [EOS_KEY_GRID_EXPORT]
        if o.get(CONF_PV_ENERGY):
            meas["pv_production_emr_keys"] = [EOS_KEY_PV]
        if o.get(CONF_LOAD_ENERGY) or o.get(CONF_GRID_POWER) or o.get(CONF_GRID_IMPORT):
            meas["load_emr_keys"] = [EOS_KEY_LOAD]

        planes = self._pv_planes()
        total_kwp = sum(p["kwp"] for p in planes)
        batteries = {d.device_id: d.eos_settings() for d in self.batteries}
        evs = {
            d.device_id: d.eos_settings(plugged=self._plugged.get(d.subentry_id)) for d in self.evs
        }
        inverter_w = float(o.get(CONF_INVERTER_KW) or 0) * 1000.0 or max(
            [d.max_discharge_w for d in self.batteries] + [total_kwp * 1000.0, 1000.0]
        )
        patch["devices"] = {
            "max_batteries": len(batteries),
            "batteries": batteries or None,
            "max_electric_vehicles": len(evs),
            "electric_vehicles": evs or None,
            "max_inverters": 1,
            "inverters": {
                "inverter1": {
                    "device_id": "inverter1",
                    "battery_id": self.batteries[0].device_id if self.batteries else None,
                    "profile_adjustment": {
                        "nominal_power_w": inverter_w,
                        "max_power_w": inverter_w,
                    },
                }
            },
        }
        if planes:
            patch["pvforecast"] = {
                "planes": [
                    {
                        "peakpower": p["kwp"],
                        "surface_azimuth": p["azimuth"],
                        "surface_tilt": p["tilt"],
                    }
                    for p in planes
                ]
            }

        zero = {"windows": [{**_WHOLE_DAY, "value": 0.0}]}
        if o.get(CONF_IMPORT_MODE) == "fixed":
            price = float(o.get(CONF_IMPORT_FIXED_CT, DEFAULT_IMPORT_FIXED_CT)) / 100.0
            patch["elecprice"] = {
                "provider": "ElecPriceFixed",
                "elecpricefixed": {
                    "elecprice_marketprice_amt_kwh": {"windows": [{**_WHOLE_DAY, "value": price}]}
                },
            }
            fee, vat = 0.0, 0.0
        else:
            patch["elecprice"] = {"provider": "ElecPriceEnergyCharts"}
            fee = float(o.get(CONF_IMPORT_FEE_CT, DEFAULT_IMPORT_FEE_CT)) / 100.0
            vat = float(o.get(CONF_IMPORT_VAT, DEFAULT_IMPORT_VAT))
        patch["elecfee"] = {
            "provider": "ElecFeeFixed",
            "elecfeefixed": {
                "consumption_amt_kwh": {"windows": [{**_WHOLE_DAY, "value": fee}]},
                "consumption_percent_amt": {"windows": [{**_WHOLE_DAY, "value": vat}]},
                "feedin_amt_kwh": zero,
                "feedin_percent_amt": zero,
            },
        }

        webhook_id = self.entry.data.get(CONF_WEBHOOK_ID)
        base = (o.get(CONF_NOTIFY_BASE_URL) or "").rstrip("/")
        if webhook_id and base:
            patch["ems"]["notify_url"] = f"{base}/api/webhook/{webhook_id}"
        return patch

    async def async_configure_eos(self) -> None:
        if not self.opts.get(CONF_CONFIGURE_EOS, True):
            return
        patch = self.eos_config_patch()
        o = self.opts
        try:
            current = await self.client.get_config()
            mode = o.get(CONF_FEEDIN_MODE, "dashboard")
            feedin_ct: float | None = None
            if mode == "spot":
                patch["feedintariff"] = {"provider": "FeedInTariffEnergyCharts"}
            elif mode == "fixed":
                feedin_ct = float(o.get(CONF_FEEDIN_FIXED_CT, DEFAULT_FEEDIN_FIXED_CT))
            else:
                price = await async_export_price(self.hass)
                feedin_ct = price * 100.0 if price is not None else DEFAULT_FEEDIN_FIXED_CT
            if feedin_ct is not None:
                patch["feedintariff"] = {
                    "provider": "FeedInTariffFixed",
                    "feedintarifffixed": {
                        "feed_in_tariff_amt_kwh": {
                            "windows": [{**_WHOLE_DAY, "value": feedin_ct / 100.0}]
                        }
                    },
                }
            # Prognose-Anbieter nur setzen, wenn EOS noch keinen hat (Nutzerwahl respektieren).
            for section, provider in {
                "load": "LoadAkkudoktorAdjusted",
                "weather": "BrightSky",
                "pvforecast": "PVForecastForecastSolar",
            }.items():
                if not (current.get(section) or {}).get("provider"):
                    patch.setdefault(section, {})["provider"] = provider
            if (
                not (current.get("load") or {})
                .get("loadakkudoktor", {})
                .get("loadakkudoktor_year_energy_kwh")
            ):
                patch.setdefault("load", {}).setdefault(
                    "loadakkudoktor", {"loadakkudoktor_year_energy_kwh": 4000}
                )
            await self.client.put_config(patch)
            self._state.last_config_error = None
            _LOGGER.info("EOS-Konfiguration aus Home Assistant uebernommen")
        except EosError as err:
            self._state.last_config_error = str(err)
            _LOGGER.error("EOS konnte nicht konfiguriert werden: %s", err)

    # --- Messwerte HA -> EOS --------------------------------------------
    def _float_state(self, entity_id: str | None) -> tuple[float | None, str | None]:
        if not entity_id:
            return None, None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            return None, None
        try:
            return float(state.state), state.attributes.get("unit_of_measurement")
        except ValueError:
            return None, None

    def _energy_kwh(self, entity_id: str | None) -> float | None:
        value, unit = self._float_state(entity_id)
        return None if value is None else value * _ENERGY_TO_KWH.get(unit or "kWh", 1.0)

    def _power_w(self, entity_id: str | None) -> float | None:
        value, unit = self._float_state(entity_id)
        return None if value is None else value * _POWER_TO_W.get(unit or "W", 1.0)

    def _soc_factor(self, entity_id: str | None) -> float | None:
        value, _ = self._float_state(entity_id)
        if value is None:
            return None
        return max(0.0, min(1.0, value / 100.0 if value > 1.0 else value))

    def _load_from_power(self, now: datetime) -> float | None:
        """Hauslast = Netz (+Bezug) + PV + Batterien (+Entladen), HA-Konvention; integriert."""
        grid = self._power_w(self.opts.get(CONF_GRID_POWER))
        if grid is None:
            return None
        power = grid + (self._power_w(self.opts.get(CONF_PV_POWER)) or 0.0)
        for dev in self.batteries:
            power += self._power_w(dev.data.get(CONF_POWER_ENTITY)) or 0.0
        power = max(0.0, power)
        if self._load_last is not None:
            last_time, last_power = self._load_last
            if timedelta(0) < now - last_time <= _MAX_INTEGRATION_GAP:
                hours = (now - last_time).total_seconds() / 3600.0
                self._load_kwh += (last_power + power) / 2.0 * hours / 1000.0
        self._load_last = (now, power)
        self._store.async_delay_save(self._store_data, 30)
        return self._load_kwh

    async def _ev_reading(self, dev: EosDevice) -> dict[str, Any]:
        """SoC, angesteckt, Ladeleistung – aus HA-Entities oder evcc."""
        if dev.data.get(CONF_EV_SOURCE) == "evcc" and dev.data.get(CONF_EVCC_URL):
            client = EvccClient(async_get_clientsession(self.hass), dev.data[CONF_EVCC_URL])
            try:
                lp = await client.loadpoint(int(dev.data.get(CONF_EVCC_LOADPOINT) or 1))
            except EosError as err:
                return {"error": str(err)}
            soc = lp.get("vehicleSoc")
            return {
                "soc": float(soc) / 100.0 if soc is not None else None,
                "plugged": bool(lp.get("connected")),
                "power_w": lp.get("chargePower"),
                "name": lp.get("vehicleTitle") or lp.get("vehicleName"),
            }
        plugged_state = self.hass.states.get(dev.data.get(CONF_PLUGGED_ENTITY) or "")
        return {
            "soc": self._soc_factor(dev.data.get(CONF_SOC_ENTITY)),
            "plugged": (plugged_state.state == STATE_ON) if plugged_state else None,
            "power_w": self._power_w(dev.data.get(CONF_POWER_ENTITY)),
        }

    async def async_push_measurements(self) -> None:
        o = self.opts
        now = dt_util.utcnow().replace(microsecond=0)
        values: dict[str, float] = {}
        imp = self._energy_kwh(o.get(CONF_GRID_IMPORT))
        exp = self._energy_kwh(o.get(CONF_GRID_EXPORT))
        pv = self._energy_kwh(o.get(CONF_PV_ENERGY))
        for key, value in (
            (EOS_KEY_GRID_IMPORT, imp),
            (EOS_KEY_GRID_EXPORT, exp),
            (EOS_KEY_PV, pv),
        ):
            if value is not None:
                values[key] = value
        load = self._energy_kwh(o.get(CONF_LOAD_ENERGY))
        if load is None:
            load = self._load_from_power(now)
        if load is not None:
            values[EOS_KEY_LOAD] = load

        for dev in self.batteries:
            if (soc := self._soc_factor(dev.data.get(CONF_SOC_ENTITY))) is not None:
                values[f"{dev.device_id}-soc-factor"] = soc

        replan = False
        for dev in self.evs:
            reading = await self._ev_reading(dev)
            self._state.ev_status[dev.subentry_id] = reading
            if reading.get("soc") is not None:
                values[f"{dev.device_id}-soc-factor"] = reading["soc"]
            plugged = reading.get("plugged")
            if dev.subentry_id in self._plugged and self._plugged[dev.subentry_id] != plugged:
                replan = True  # Auto an-/abgesteckt -> Ziel neu an EOS geben
            self._plugged[dev.subentry_id] = plugged

        errors = []
        for key, value in values.items():
            try:
                await self.client.put_measurement_value(now, key, round(value, 6))
            except EosError as err:
                errors.append(f"{key}: {err}")
        self._state.last_push = now
        self._state.last_push_values = values
        self._state.last_push_error = "; ".join(errors) or None
        if errors:
            _LOGGER.warning("Messwerte nicht uebertragen: %s", self._state.last_push_error)
        if replan:
            await self._replan.async_call()
        if self.data is not None:
            self.async_update_listeners()

    # --- Optimierung ----------------------------------------------------
    async def async_optimize_now(self) -> None:
        await self.async_push_measurements()
        try:
            await self.client.optimize_now()
            self._state.last_optimize_error = None
        except EosError as err:
            self._state.last_optimize_error = str(err)
            _LOGGER.error("Optimierung fehlgeschlagen: %s", err)
        await self.async_request_refresh()

    # --- Plan EOS -> HA ---------------------------------------------------
    async def _async_update_data(self) -> EosData:
        try:
            health = await self.client.health()
        except EosError as err:
            raise UpdateFailed(f"EOS nicht erreichbar: {err}") from err
        plan = await self.client.plan()
        solution = await self.client.solution()
        st = self._state
        st.health = health or {}
        st.plan = plan
        st.solution = solution
        st.timeline = build_timeline(solution)
        st.instructions = group_instructions(plan)
        start = dt_util.start_of_local_day()
        end = start + timedelta(days=2)
        st.pv_forecast_w = _series(
            await self.client.prediction_series("pvforecast_ac_power", start, end, "1 hour")
        )
        st.price_kwh = _series(
            await self.client.prediction_series("elecprice_marketprice_kwh", start, end, "1 hour")
        )
        self._fire_mode_events()
        self.hass.async_create_task(self._async_apply_controls())
        return st

    def plan_stale(self) -> bool:
        generated = _parse_dt((self._state.plan or {}).get("generated_at"))
        if generated is None:
            return True
        return dt_util.utcnow() - generated > timedelta(seconds=PLAN_STALE_SECONDS)

    def current_for(self, dev: EosDevice) -> dict[str, Any] | None:
        return current_instruction(
            self._state.instructions.get(dev.device_id, []), dt_util.utcnow()
        )

    def _control_info(self, dev: EosDevice) -> dict[str, Any]:
        """Wohin EOS die Vorgaben dieses Geraets schreibt (fuer Karte und Sensoren)."""
        st = self.controller.state(dev)
        entity = dev.data.get(CONF_CONTROL_ENTITY)
        state = self.hass.states.get(entity) if entity else None
        target = entity
        if dev.control == "evcc":
            target = dev.data.get(CONF_EVCC_URL)
        return {
            "art": dev.control,
            "ziel": target,
            "ziel_name": state.name if state else None,
            "automatik": st.auto,
            "vorgabe": st.action.text if st.action else None,
            "fehler": st.last_error,
            "subentry_id": dev.subentry_id,
        }

    def live_for(self, dev: EosDevice) -> dict[str, float | None]:
        """Netzleistung (+ = Bezug) und Akkuleistung (+ = Entladen) jetzt, HA-Konvention."""
        return {
            "grid_w": self._power_w(self.opts.get(CONF_GRID_POWER)),
            "battery_w": self._power_w(dev.data.get(CONF_POWER_ENTITY)),
        }

    async def _async_apply_controls(self) -> None:
        stale = self.plan_stale()
        for dev in self.devices:
            await self.controller.async_apply(dev, self.current_for(dev), stale, self.live_for(dev))
        if self.data is not None:
            self.async_update_listeners()

    async def _async_track_tick(self, _now: datetime) -> None:
        """Nur Netz-Sollwerte mit eingeschalteter Automatik nachfuehren (ohne Sensor-Update)."""
        stale = self.plan_stale()
        for dev in self.batteries:
            if dev.control == "grid" and self.controller.state(dev).auto:
                await self.controller.async_apply(
                    dev, self.current_for(dev), stale, self.live_for(dev)
                )

    @callback
    def _fire_mode_events(self) -> None:
        now = dt_util.utcnow()
        for resource, items in self._state.instructions.items():
            instr = current_instruction(items, now)
            if instr is None:
                continue
            mode = (instr.get("operation_mode_id"), instr.get("operation_mode_factor"))
            if self._last_modes.get(resource) != mode:
                self._last_modes[resource] = mode
                self.hass.bus.async_fire(
                    EVENT_INSTRUCTION,
                    {
                        "entry_id": self.entry.entry_id,
                        "resource_id": resource,
                        "operation_mode": mode[0],
                        "operation_mode_factor": mode[1],
                        "execution_time": instr.get("execution_time"),
                        "plan_id": (self._state.plan or {}).get("id"),
                    },
                )

    @callback
    def async_webhook_notified(self) -> None:
        self.hass.async_create_task(self.async_request_refresh())

    # --- Datenquellen (fuer Menschen lesbar) ----------------------------
    def _source_entry(
        self, role: str, entity_id: str | None, required: bool = False
    ) -> dict[str, Any]:
        """Eine Zuordnung mit aktuellem Wert und Ampel (ok / liefert_nicht / fehlt)."""
        item: dict[str, Any] = {"rolle": role, "entity_id": entity_id, "pflicht": required}
        if not entity_id:
            item["status"] = "fehlt" if required else "nicht_genutzt"
            return item
        state = self.hass.states.get(entity_id)
        if state is None:
            item["status"] = "liefert_nicht"
            item["hinweis"] = "Entity gibt es nicht (mehr)"
            return item
        item["name"] = state.attributes.get("friendly_name") or entity_id
        unit = state.attributes.get("unit_of_measurement") or ""
        item["wert"] = f"{state.state} {unit}".strip()
        item["aktualisiert"] = state.last_updated.isoformat()
        if state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            item["status"] = "liefert_nicht"
            item["hinweis"] = "Sensor liefert gerade keinen Wert"
        else:
            item["status"] = "ok"
        return item

    def source_report(self) -> list[dict[str, Any]]:
        """Alle Zuordnungen, gruppiert nach Anlage und Geraeten."""
        o = self.opts
        groups: list[dict[str, Any]] = [
            {
                "bereich": "Anlage",
                "typ": "anlage",
                "eintraege": [
                    self._source_entry("Zähler Strombezug", o.get(CONF_GRID_IMPORT)),
                    self._source_entry("Zähler Einspeisung", o.get(CONF_GRID_EXPORT)),
                    self._source_entry("Netzleistung jetzt", o.get(CONF_GRID_POWER)),
                    self._source_entry("Zähler Solarertrag", o.get(CONF_PV_ENERGY)),
                    self._source_entry("Solarleistung jetzt", o.get(CONF_PV_POWER)),
                    self._source_entry("Zähler Hausverbrauch", o.get(CONF_LOAD_ENERGY)),
                ],
            }
        ]
        for dev in self.devices:
            entries = []
            if dev.kind == SUBENTRY_BATTERY:
                entries.append(self._source_entry("Ladestand", dev.data.get(CONF_SOC_ENTITY), True))
                entries.append(self._source_entry("Akku-Leistung", dev.data.get(CONF_POWER_ENTITY)))
            elif dev.data.get(CONF_EV_SOURCE) == "evcc":
                ev = self._state.ev_status.get(dev.subentry_id) or {}
                entries.append(
                    {
                        "rolle": "evcc",
                        "entity_id": None,
                        "name": f"{dev.data.get(CONF_EVCC_URL)} · Ladepunkt {dev.data.get(CONF_EVCC_LOADPOINT, 1)}",
                        "wert": f"{round(ev['soc'] * 100)} %"
                        if ev.get("soc") is not None
                        else None,
                        "status": "liefert_nicht" if ev.get("error") else "ok",
                        "hinweis": ev.get("error"),
                        "pflicht": True,
                    }
                )
            else:
                entries.append(
                    self._source_entry("Ladestand des Autos", dev.data.get(CONF_SOC_ENTITY), True)
                )
                entries.append(
                    self._source_entry("Auto angesteckt", dev.data.get(CONF_PLUGGED_ENTITY))
                )
                entries.append(self._source_entry("Ladeleistung", dev.data.get(CONF_POWER_ENTITY)))
            if dev.control not in ("none", "evcc"):
                entries.append(
                    self._source_entry(
                        "Wird gesteuert über", dev.data.get(CONF_CONTROL_ENTITY), True
                    )
                )
            elif dev.control == "evcc":
                entries.append(
                    {
                        "rolle": "Wird gesteuert über",
                        "name": "evcc-Lademodus",
                        "status": "ok",
                        "pflicht": False,
                    }
                )
            else:
                entries.append(
                    {
                        "rolle": "Steuerung",
                        "name": "Nur anzeigen",
                        "status": "nicht_genutzt",
                        "pflicht": False,
                    }
                )
            groups.append(
                {
                    "bereich": dev.name,
                    "typ": "batterie" if dev.kind == SUBENTRY_BATTERY else "eauto",
                    "subentry_id": dev.subentry_id,
                    "eintraege": entries,
                }
            )
        for group in groups:
            states = [e["status"] for e in group["eintraege"]]
            group["status"] = (
                "fehlt"
                if "fehlt" in states
                else "liefert_nicht"
                if "liefert_nicht" in states
                else "ok"
            )
        return groups

    # --- Daten fuer die Plan-Karte --------------------------------------
    def plan_attributes(self) -> dict[str, Any]:
        st = self._state
        devices = []
        for dev in self.devices:
            item: dict[str, Any] = {
                "id": dev.device_id,
                "name": dev.name,
                "typ": "batterie" if dev.kind == SUBENTRY_BATTERY else "eauto",
                "kapazitaet_kwh": dev.capacity_wh / 1000.0,
                "max_laden_kw": dev.max_charge_w / 1000.0,
                "steuerung": self._control_info(dev),
            }
            if dev.kind == SUBENTRY_EV:
                item["ziel_soc_pct"] = dev.target_soc
                dep = dev.next_departure()
                item["abfahrt"] = dt_util.as_local(dep).isoformat() if dep else None
                item["angesteckt"] = self._plugged.get(dev.subentry_id)
            devices.append(item)

        slots = []
        for idx, row in enumerate(st.timeline):
            start = row.get("start")
            if start is None:
                continue
            nxt = st.timeline[idx + 1].get("start") if idx + 1 < len(st.timeline) else None
            end = nxt or start + timedelta(hours=1)
            slot: dict[str, Any] = {
                "start": dt_util.as_local(start).isoformat(),
                "ende": dt_util.as_local(end).isoformat(),
                "pv_wh": round(float(row.get("pvforecast_ac_energy_wh") or 0.0), 1),
                "last_wh": round(float(row.get("loadforecast_energy_wh") or 0.0), 1),
                "preis_eur_kwh": round(float(row.get("elec_price_amt_kwh") or 0.0), 4),
                "einspeis_eur_kwh": round(float(row.get("feed_in_tariff_amt_kwh") or 0.0), 4),
                "netzbezug_wh": round(float(row.get("grid_consumption_energy_wh") or 0.0), 1),
                "einspeisung_wh": round(float(row.get("grid_feedin_energy_wh") or 0.0), 1),
                "kosten_eur": round(float(row.get("costs_amt") or 0.0), 4),
                "erloes_eur": round(float(row.get("revenue_amt") or 0.0), 4),
                "geraete": {},
            }
            for dev in self.devices:
                instr = current_instruction(st.instructions.get(dev.device_id, []), start)
                soc = row.get(f"{dev.device_id}_soc_factor")
                slot["geraete"][dev.device_id] = {
                    "soc_pct": round(float(soc) * 100.0, 1) if soc is not None else None,
                    "modus": instr.get("operation_mode_id") if instr else None,
                    "faktor": instr.get("operation_mode_factor") if instr else None,
                }
            slots.append(slot)

        today = dt_util.start_of_local_day()

        def pv_day(offset: int) -> float | None:
            if not st.pv_forecast_w:
                return None
            a = today + timedelta(days=offset)
            b = a + timedelta(days=1)
            return round(sum(w for t, w in st.pv_forecast_w.items() if a <= t < b) / 1000.0, 1)

        solution = st.solution or {}
        return {
            "erzeugt_um": solution.get("generated_at"),
            "algorithmus": ((st.plan or {}).get("id") or "")
            .split("@")[0]
            .replace("plan-", "")
            .upper()
            or None,
            "jetzt": dt_util.now().isoformat(),
            "veraltet": self.plan_stale(),
            "geraete": devices,
            "slots": slots,
            "quellen": self.source_report(),
            "einstellungen_url": f"/config/integrations/integration/{DOMAIN}",
            "zusammenfassung": {
                "pv_heute_kwh": pv_day(0),
                "pv_morgen_kwh": pv_day(1),
                "kosten_plan_eur": round(float(solution.get("total_costs_amt") or 0.0), 2),
                "erloes_plan_eur": round(float(solution.get("total_revenues_amt") or 0.0), 2),
            },
        }
