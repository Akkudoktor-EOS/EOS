"""Gefuehrte Einrichtung: EOS finden, Anlage uebernehmen, Geraete anlegen und zuordnen."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import webhook
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryData,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import EosClient, EosError, EvccClient
from .const import (
    ALGORITHMS,
    BATTERY_MODE_WORDS,
    BATTERY_SETPOINT_WORDS,
    CONF_ALGORITHM,
    CONF_CAPACITY_KWH,
    CONF_CONFIGURE_EOS,
    CONF_CONTROL,
    CONF_CONTROL_ENTITY,
    CONF_DATA_SOURCE,
    CONF_DEFAULT_DEPARTURE,
    CONF_DEFAULT_TARGET_SOC,
    CONF_DEVICE_ID,
    CONF_DVHUB_URL,
    CONF_EV_SOURCE,
    CONF_EVCC_IDLE_MODE,
    CONF_EVCC_LOADPOINT,
    CONF_EVCC_URL,
    CONF_FEEDIN_FIXED_CT,
    CONF_FEEDIN_MODE,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_MAX_EXPORT_KW,
    CONF_GRID_MAX_IMPORT_KW,
    CONF_GRID_NORMAL,
    CONF_GRID_POWER,
    CONF_GRID_SIGN,
    CONF_IMPORT_FEE_CT,
    CONF_IMPORT_FIXED_CT,
    CONF_IMPORT_MODE,
    CONF_IMPORT_VAT,
    CONF_LOAD_ENERGY,
    CONF_MAX_CHARGE_KW,
    CONF_MAX_CURRENT,
    CONF_MAX_DISCHARGE_KW,
    CONF_MIN_CURRENT,
    CONF_MIN_SOC,
    CONF_NAME,
    CONF_NOTIFY_BASE_URL,
    CONF_PHASES,
    CONF_PLUGGED_ENTITY,
    CONF_POWER_ENTITY,
    CONF_PUSH_INTERVAL,
    CONF_PV_AZIMUTH,
    CONF_PV_ENERGY,
    CONF_PV_KWP,
    CONF_PV_PLANES,
    CONF_PV_POWER,
    CONF_PV_TILT,
    CONF_SELECT_MAP,
    CONF_SETPOINT_NORMAL,
    CONF_SETPOINT_SIGN,
    CONF_SOC_ENTITY,
    CONF_URL,
    CONF_WEBHOOK_ID,
    DEFAULT_ALGORITHM,
    DEFAULT_FEEDIN_FIXED_CT,
    DEFAULT_IMPORT_FEE_CT,
    DEFAULT_IMPORT_FIXED_CT,
    DEFAULT_IMPORT_VAT,
    DEFAULT_PUSH_INTERVAL,
    DEFAULT_URL,
    DOMAIN,
    EV_CURRENT_WORDS,
    EV_SWITCH_WORDS,
    GRID_SETPOINT_WORDS,
    GROUPS,
    SUBENTRY_BATTERY,
    SUBENTRY_EV,
    URL_CANDIDATES,
)
from .controller import suggest_select_map
from .devices import slugify_device_id
from .dvhub import DvhubError, async_fetch_config, map_battery, map_ev, map_site
from .energy_prefs import (
    KEY_BATTERY_CAPACITY,
    KEY_BATTERY_POWER,
    KEY_BATTERY_SOC,
    async_suggest_mapping,
)

_LOGGER = logging.getLogger(__name__)

EV_SOC_WORDS = (
    "fahrzeug_soc",
    "ladezustand_des_fahrzeugs",
    "vehicle_soc",
    "car_soc",
    "vehicle_battery",
)
EV_PLUGGED_WORDS = ("fahrzeug_verbunden", "vehicle_connected", "plugged", "car_connected")
EV_POWER_WORDS = ("ladeleistung", "charge_power", "charging_power")


# --- Bausteine fuer Formulare ---------------------------------------------------


def _entity(domain: str | list[str], device_class: str | None = None) -> selector.EntitySelector:
    cfg: dict[str, Any] = {"domain": domain}
    if device_class:
        cfg["device_class"] = device_class
    return selector.EntitySelector(selector.EntitySelectorConfig(**cfg))


def _num(
    minimum: float, maximum: float, step: float, unit: str | None = None
) -> selector.NumberSelector:
    cfg: dict[str, Any] = {
        "min": minimum,
        "max": maximum,
        "step": step,
        "mode": selector.NumberSelectorMode.BOX,
    }
    if unit:
        cfg["unit_of_measurement"] = unit
    return selector.NumberSelector(selector.NumberSelectorConfig(**cfg))


def _choice(options: list[str], key: str) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options, translation_key=key, mode=selector.SelectSelectorMode.LIST
        )
    )


def _opt(key: str, values: dict[str, Any]) -> vol.Optional:
    if values.get(key) not in (None, ""):
        return vol.Optional(key, description={"suggested_value": values[key]})
    return vol.Optional(key)


def _req(key: str, values: dict[str, Any], default: Any) -> vol.Required:
    value = values.get(key)
    return vol.Required(key, default=default if value in (None, "") else value)


# Welche Entity-Arten zu welcher Steuerart passen
ENDPOINT_DOMAINS: dict[str, tuple[str, ...]] = {
    "grid": ("number", "input_number"),
    "setpoint": ("number", "input_number"),
    "select": ("select", "input_select"),
    "current": ("number", "input_number"),
    "switch": ("switch", "input_boolean"),
}


def _normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    return url if url.startswith(("http://", "https://")) else f"http://{url}"


async def _probe_eos(hass: HomeAssistant, url: str) -> str | None:
    try:
        health = await EosClient(async_get_clientsession(hass), url).health()
    except EosError:
        return None
    return (health or {}).get("version") or "?"


def _find_entity(
    hass: HomeAssistant,
    domain: str | list[str],
    words: tuple[str, ...],
    device_class: str | None = None,
) -> str | None:
    """Erste Entity, deren ID eines der Woerter enthaelt (fuer Vorschlaege)."""
    for state in sorted(hass.states.async_all(domain), key=lambda s: s.entity_id):
        if device_class and state.attributes.get("device_class") != device_class:
            continue
        if any(w in state.entity_id for w in words):
            return state.entity_id
    return None


def site_schema(values: dict[str, Any], show_pv: bool) -> vol.Schema:
    fields: dict[Any, Any] = {
        _opt(CONF_GRID_IMPORT, values): _entity("sensor", "energy"),
        _opt(CONF_GRID_EXPORT, values): _entity("sensor", "energy"),
        _opt(CONF_GRID_POWER, values): _entity("sensor", "power"),
        _opt(CONF_PV_ENERGY, values): _entity("sensor", "energy"),
        _opt(CONF_PV_POWER, values): _entity("sensor", "power"),
        _opt(CONF_LOAD_ENERGY, values): _entity("sensor", "energy"),
    }
    if show_pv:
        fields[_req(CONF_PV_KWP, values, 10.0)] = _num(0, 1000, 0.1, "kWp")
        fields[_req(CONF_PV_AZIMUTH, values, 180)] = _num(0, 360, 1, "°")
        fields[_req(CONF_PV_TILT, values, 30)] = _num(0, 90, 1, "°")
    return vol.Schema(fields)


def tariff_schema(values: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            _req(CONF_IMPORT_MODE, values, "dynamic"): _choice(["fixed", "dynamic"], "import_mode"),
            _req(CONF_IMPORT_FIXED_CT, values, DEFAULT_IMPORT_FIXED_CT): _num(
                0, 200, 0.1, "ct/kWh"
            ),
            _req(CONF_IMPORT_FEE_CT, values, DEFAULT_IMPORT_FEE_CT): _num(0, 100, 0.1, "ct/kWh"),
            _req(CONF_IMPORT_VAT, values, DEFAULT_IMPORT_VAT): _num(0, 50, 0.1, "%"),
            _req(CONF_FEEDIN_MODE, values, "dashboard"): _choice(
                ["dashboard", "fixed", "spot"], "feedin_mode"
            ),
            _req(CONF_FEEDIN_FIXED_CT, values, DEFAULT_FEEDIN_FIXED_CT): _num(
                0, 100, 0.01, "ct/kWh"
            ),
        }
    )


def advanced_schema(values: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            _req(CONF_ALGORITHM, values, DEFAULT_ALGORITHM): selector.SelectSelector(
                selector.SelectSelectorConfig(options=ALGORITHMS)
            ),
            _req(CONF_PUSH_INTERVAL, values, DEFAULT_PUSH_INTERVAL): _num(15, 900, 1, "s"),
            _req(CONF_CONFIGURE_EOS, values, True): bool,
            _opt(CONF_NOTIFY_BASE_URL, values): str,
        }
    )


def _plane_text(planes: list[dict[str, float]]) -> str:
    if not planes:
        return "keine – bitte unten eintragen"
    parts = [
        f"{p['kwp']:g} kWp (Richtung {p['azimuth']:g}°, Neigung {p['tilt']:g}°)" for p in planes
    ]
    total = sum(p["kwp"] for p in planes)
    return f"{len(planes)} Fläche(n) mit zusammen {total:g} kWp: " + "; ".join(parts)


# --- Haupteinrichtung ------------------------------------------------------------


class EosConfigFlow(ConfigFlow, domain=DOMAIN):
    """Einrichtungsdialog."""

    VERSION = 1

    def __init__(self) -> None:
        self._url: str | None = None
        self._version: str | None = None
        self._site: dict[str, Any] = {}
        self._dvhub: dict[str, Any] | None = None
        self._found: dict[str, dict[str, Any]] = {}
        self._chosen: list[dict[str, Any]] = []

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_BATTERY: BatterySubentryFlow, SUBENTRY_EV: EvSubentryFlow}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return EosOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_URL])
            version = await _probe_eos(self.hass, url)
            if version is None:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                self._url, self._version = url, version
                return await self.async_step_source()
        found = None
        for candidate in URL_CANDIDATES:
            if await _probe_eos(self.hass, candidate):
                found = candidate
                break
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_URL, default=found or DEFAULT_URL): str}),
            description_placeholders={"found": found or "noch nicht gefunden"},
            errors=errors,
        )

    async def async_step_source(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="source", menu_options=["energy", "dvhub", "manual"])

    async def async_step_energy(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._site = {
            CONF_DATA_SOURCE: "energy",
            **_site_keys(await async_suggest_mapping(self.hass)),
        }
        return await self.async_step_site()

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._site = {CONF_DATA_SOURCE: "manual"}
        return await self.async_step_site()

    async def async_step_dvhub(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_DVHUB_URL])
            try:
                self._dvhub = await async_fetch_config(async_get_clientsession(self.hass), url)
            except DvhubError:
                errors["base"] = "dvhub_failed"
            else:
                # Zaehler und Leistungen weiterhin aus dem Energie-Dashboard vorschlagen
                self._site = {
                    **_site_keys(await async_suggest_mapping(self.hass)),
                    **map_site(self._dvhub),
                    CONF_DATA_SOURCE: "dvhub",
                    CONF_DVHUB_URL: url,
                }
                return await self.async_step_site()
        return self.async_show_form(
            step_id="dvhub",
            data_schema=vol.Schema(
                {vol.Required(CONF_DVHUB_URL, default="http://dvhub.local"): str}
            ),
            errors=errors,
        )

    async def async_step_site(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        planes = self._site.get(CONF_PV_PLANES) or []
        if user_input is not None:
            self._site.update(user_input)
            return await self.async_step_tariff()
        return self.async_show_form(
            step_id="site",
            data_schema=site_schema(self._site, show_pv=not planes),
            description_placeholders={
                "version": self._version or "?",
                "planes": _plane_text(planes),
            },
        )

    async def async_step_tariff(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._site.update(user_input)
            return await self.async_step_devices()
        return self.async_show_form(step_id="tariff", data_schema=tariff_schema(self._site))

    async def async_step_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            chosen = set(user_input.get("devices", []))
            self._chosen = [v for k, v in self._found.items() if k in chosen]
            if not self._chosen:
                return self._create([])
            return await self.async_step_endpoints()
        self._found = await self._detect_devices()
        if not self._found:
            return self._create([])
        options = [
            selector.SelectOptionDict(value=key, label=item["label"])
            for key, item in self._found.items()
        ]
        return self.async_show_form(
            step_id="devices",
            data_schema=vol.Schema(
                {
                    vol.Optional("devices", default=list(self._found)): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, multiple=True, mode=selector.SelectSelectorMode.LIST
                        )
                    )
                }
            ),
        )

    async def async_step_endpoints(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Wohin schreibt EOS? Je Geraet eine vorhandene HA-Entity als Regler zuordnen."""
        battery = next((d["data"] for d in self._chosen if d["type"] == SUBENTRY_BATTERY), None)
        ev = next((d["data"] for d in self._chosen if d["type"] == SUBENTRY_EV), None)
        errors: dict[str, str] = {}
        if user_input is not None:
            for prefix, data in (("battery", battery), ("ev", ev)):
                if data is None:
                    continue
                mode = user_input.get(f"{prefix}_control", "none")
                entity = user_input.get(f"{prefix}_entity")
                if mode in ("none", "evcc"):
                    continue
                if not entity or entity.split(".", 1)[0] not in ENDPOINT_DOMAINS[mode]:
                    errors[f"{prefix}_entity"] = f"wrong_entity_{mode}"
            if not errors:
                if battery is not None:
                    self._apply_endpoint(
                        battery,
                        user_input.get("battery_control", "none"),
                        user_input.get("battery_entity"),
                    )
                if ev is not None:
                    self._apply_endpoint(
                        ev, user_input.get("ev_control", "none"), user_input.get("ev_entity")
                    )
                return self._create(self._chosen)
        fields: dict[Any, Any] = {}
        values = user_input or {}
        if battery is not None:
            mode, entity = values.get("battery_control"), values.get("battery_entity")
            if user_input is None:
                mode, entity = "none", None
                for candidate, domains, words in (
                    ("grid", ["number", "input_number"], GRID_SETPOINT_WORDS),
                    ("select", ["select", "input_select"], BATTERY_MODE_WORDS),
                    ("setpoint", ["number", "input_number"], BATTERY_SETPOINT_WORDS),
                ):
                    if found := _find_entity(self.hass, domains, words):
                        mode, entity = candidate, found
                        break
            fields[vol.Required("battery_control", default=mode or "none")] = _choice(
                ["none", "grid", "setpoint", "select"], "battery_control"
            )
            fields[_opt("battery_entity", {"battery_entity": entity})] = _entity(
                ["number", "input_number", "select", "input_select"]
            )
        if ev is not None:
            modes = ["none", "current", "switch"]
            if ev.get(CONF_EV_SOURCE) == "evcc":
                modes.insert(1, "evcc")
            mode, entity = values.get("ev_control"), values.get("ev_entity")
            if user_input is None:
                mode, entity = "none", None
                if found := _find_entity(self.hass, ["number", "input_number"], EV_CURRENT_WORDS):
                    mode, entity = "current", found
                elif ev.get(CONF_EV_SOURCE) == "evcc":
                    mode = "evcc"
            fields[vol.Required("ev_control", default=mode or "none")] = _choice(
                modes, "ev_control"
            )
            fields[_opt("ev_entity", {"ev_entity": entity})] = _entity(
                ["number", "input_number", "switch", "input_boolean"]
            )
        return self.async_show_form(
            step_id="endpoints", data_schema=vol.Schema(fields), errors=errors
        )

    def _apply_endpoint(self, data: dict[str, Any], mode: str, entity: str | None) -> None:
        """Steuerart mit sicheren Voreinstellungen setzen; Feinheiten spaeter ueber „Aendern“."""
        data[CONF_CONTROL] = mode
        if mode in ("none", "evcc"):
            data.pop(CONF_CONTROL_ENTITY, None)
            if mode == "evcc":
                data.setdefault(CONF_EVCC_IDLE_MODE, "pv")
            return
        data[CONF_CONTROL_ENTITY] = entity
        if mode == "grid":
            data.setdefault(CONF_GRID_SIGN, "import_positive")
            data.setdefault(CONF_GRID_NORMAL, 0)
        elif mode == "setpoint":
            data.setdefault(CONF_SETPOINT_SIGN, "charge_positive")
        elif mode == "select":
            state = self.hass.states.get(entity or "")
            options = [str(o) for o in (state.attributes.get("options", []) if state else [])]
            data[CONF_SELECT_MAP] = suggest_select_map(options)
        elif mode == "current":
            data.setdefault(CONF_MIN_CURRENT, 6)
            data.setdefault(CONF_MAX_CURRENT, 16)
            data.setdefault(CONF_PHASES, 3)

    async def _detect_devices(self) -> dict[str, dict[str, Any]]:
        """Batterie und E-Auto aus Energie-Dashboard, DVhub und HA-Entities vorschlagen."""
        found: dict[str, dict[str, Any]] = {}
        suggestion = await async_suggest_mapping(self.hass)
        battery: dict[str, Any] = {}
        if suggestion.get(KEY_BATTERY_SOC):
            battery[CONF_SOC_ENTITY] = suggestion[KEY_BATTERY_SOC]
            battery[CONF_POWER_ENTITY] = suggestion.get(KEY_BATTERY_POWER)
            if suggestion.get(KEY_BATTERY_CAPACITY):
                battery[CONF_CAPACITY_KWH] = suggestion[KEY_BATTERY_CAPACITY]
        if self._dvhub and (dv := map_battery(self._dvhub)):
            battery.update(dv)
        if battery.get(CONF_SOC_ENTITY):
            battery.setdefault(CONF_CAPACITY_KWH, 10.0)
            battery.setdefault(CONF_MAX_CHARGE_KW, 5.0)
            battery.setdefault(CONF_MAX_DISCHARGE_KW, battery[CONF_MAX_CHARGE_KW])
            battery.setdefault(CONF_MIN_SOC, 10)
            battery.update(
                {CONF_NAME: "Hausakku", CONF_DEVICE_ID: "battery1", CONF_CONTROL: "none"}
            )
            found["battery"] = {
                "type": SUBENTRY_BATTERY,
                "label": f"Hausakku · {battery[CONF_CAPACITY_KWH]:g} kWh · Ladestand aus {battery[CONF_SOC_ENTITY]}",
                "data": battery,
            }

        ev: dict[str, Any] = {}
        if self._dvhub and (dv := map_ev(self._dvhub)):
            ev.update(dv)
        if soc := _find_entity(self.hass, "sensor", EV_SOC_WORDS):
            ev[CONF_EV_SOURCE] = "ha"
            ev[CONF_SOC_ENTITY] = soc
            ev[CONF_PLUGGED_ENTITY] = _find_entity(self.hass, "binary_sensor", EV_PLUGGED_WORDS)
            ev[CONF_POWER_ENTITY] = _find_entity(self.hass, "sensor", EV_POWER_WORDS, "power")
        elif ev.get(CONF_EVCC_URL):
            ev[CONF_EV_SOURCE] = "evcc"
        if ev.get(CONF_EV_SOURCE):
            ev.setdefault(CONF_CAPACITY_KWH, 60.0)
            ev.setdefault(CONF_MAX_CHARGE_KW, 11.0)
            ev.update(
                {
                    CONF_NAME: "Auto",
                    CONF_DEVICE_ID: "ev1",
                    CONF_CONTROL: "none",
                    CONF_DEFAULT_TARGET_SOC: 80,
                    CONF_DEFAULT_DEPARTURE: "07:00:00",
                }
            )
            source = ev.get(CONF_SOC_ENTITY) or ev.get(CONF_EVCC_URL)
            found["ev"] = {
                "type": SUBENTRY_EV,
                "label": f"E-Auto · {ev[CONF_CAPACITY_KWH]:g} kWh · Ladestand aus {source}",
                "data": ev,
            }
        return found

    def _create(self, devices: list[dict[str, Any]]) -> ConfigFlowResult:
        options = dict(self._site)
        options.setdefault(CONF_ALGORITHM, DEFAULT_ALGORITHM)
        options.setdefault(CONF_PUSH_INTERVAL, DEFAULT_PUSH_INTERVAL)
        options.setdefault(CONF_CONFIGURE_EOS, True)
        # Aus Sicht von EOS (App oder Container) heisst Home Assistant "homeassistant".
        options.setdefault(CONF_NOTIFY_BASE_URL, "http://homeassistant:8123")
        subentries = [
            ConfigSubentryData(
                subentry_type=d["type"],
                title=d["data"][CONF_NAME],
                data={k: v for k, v in d["data"].items() if v is not None},
                unique_id=d["data"][CONF_DEVICE_ID],
            )
            for d in devices
        ]
        return self.async_create_entry(
            title="EOS Energie-Optimierer",
            data={CONF_URL: self._url, CONF_WEBHOOK_ID: webhook.async_generate_id()},
            options=options,
            subentries=subentries,
        )


def _site_keys(suggestion: dict[str, Any]) -> dict[str, Any]:
    """Nur die Anlagen-Schluessel (ohne Batterie) aus dem Dashboard-Vorschlag."""
    keys = (
        CONF_GRID_IMPORT,
        CONF_GRID_EXPORT,
        CONF_GRID_POWER,
        CONF_PV_ENERGY,
        CONF_PV_POWER,
        CONF_LOAD_ENERGY,
    )
    return {k: suggestion[k] for k in keys if suggestion.get(k)}


class EosOptionsFlow(OptionsFlow):
    """Anlage, Tarife und Erweitertes nachtraeglich aendern."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["site", "tariff", "advanced"])

    def _values(self) -> dict[str, Any]:
        return dict(self.config_entry.options)

    async def async_step_site(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        values = self._values()
        planes = values.get(CONF_PV_PLANES) or []
        if user_input is not None:
            # Geleerte Felder wirklich entfernen
            for key in (
                CONF_GRID_IMPORT,
                CONF_GRID_EXPORT,
                CONF_GRID_POWER,
                CONF_PV_ENERGY,
                CONF_PV_POWER,
                CONF_LOAD_ENERGY,
            ):
                values.pop(key, None)
            return self.async_create_entry(data={**values, **user_input})
        return self.async_show_form(
            step_id="site",
            data_schema=site_schema(values, show_pv=not planes),
            description_placeholders={"version": "", "planes": _plane_text(planes)},
        )

    async def async_step_tariff(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        values = self._values()
        if user_input is not None:
            return self.async_create_entry(data={**values, **user_input})
        return self.async_show_form(step_id="tariff", data_schema=tariff_schema(values))

    async def async_step_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        values = self._values()
        if user_input is not None:
            return self.async_create_entry(data={**values, **user_input})
        return self.async_show_form(step_id="advanced", data_schema=advanced_schema(values))


# --- Geraete ---------------------------------------------------------------------


class _DeviceFlow(ConfigSubentryFlow):
    """Gemeinsames fuer Batterie- und E-Auto-Dialoge."""

    prefix: str = "geraet"

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._reconfigure = False

    def _existing_ids(self) -> set[str]:
        entry = self._get_entry()
        ids = {s.data.get(CONF_DEVICE_ID) for s in entry.subentries.values()}
        ids.discard(self._data.get(CONF_DEVICE_ID))
        return ids

    _single = False  # beim Aendern: nur den gewaehlten Teil bearbeiten

    def _finish(self) -> SubentryFlowResult:
        data = {k: v for k, v in self._data.items() if v not in (None, "")}
        if not data.get(CONF_DEVICE_ID):
            data[CONF_DEVICE_ID] = slugify_device_id(
                data[CONF_NAME], self._existing_ids(), self.prefix
            )
        if self._reconfigure:
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=data[CONF_NAME],
                data=data,
            )
        return self.async_create_entry(
            title=data[CONF_NAME], data=data, unique_id=data[CONF_DEVICE_ID]
        )

    reconfigure_options: list[str] = ["basics", "control"]

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Beim Aendern zuerst fragen, WAS geaendert werden soll."""
        self._reconfigure = True
        self._single = True
        self._data = dict(self._get_reconfigure_subentry().data)
        return self.async_show_menu(step_id="reconfigure", menu_options=self.reconfigure_options)

    async def async_step_basics(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        return await self.async_step_user(user_input)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        raise NotImplementedError

    def _suggest(self, mode: str, domains: list[str], words: tuple[str, ...]) -> None:
        """Beim Wechsel der Steuerart einen passenden Regler vorschlagen, sonst den bisherigen lassen."""
        if self._data.get(CONF_CONTROL) != mode or not self._data.get(CONF_CONTROL_ENTITY):
            self._data[CONF_CONTROL_ENTITY] = _find_entity(self.hass, domains, words)

    async def async_step_control_none(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        self._data[CONF_CONTROL] = "none"
        self._data.pop(CONF_CONTROL_ENTITY, None)
        return self._finish()


class BatterySubentryFlow(_DeviceFlow):
    """Batterie anlegen: Eckdaten -> Messwerte -> Steuerung."""

    prefix = "akku"
    reconfigure_options = ["basics", "measure", "control"]

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._data.update(user_input)
            if self._single:
                return self._finish()
            return await self.async_step_measure()
        if not self._reconfigure:
            prefs = await async_suggest_mapping(self.hass)
            if prefs.get(KEY_BATTERY_CAPACITY):
                self._data.setdefault(CONF_CAPACITY_KWH, prefs[KEY_BATTERY_CAPACITY])
        d = self._data
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    _req(CONF_NAME, d, "Hausakku"): str,
                    _req(CONF_CAPACITY_KWH, d, 10.0): _num(0.5, 1000, 0.1, "kWh"),
                    _req(CONF_MAX_CHARGE_KW, d, 5.0): _num(0.1, 200, 0.1, "kW"),
                    _req(CONF_MAX_DISCHARGE_KW, d, d.get(CONF_MAX_CHARGE_KW, 5.0)): _num(
                        0.1, 200, 0.1, "kW"
                    ),
                    _req(CONF_MIN_SOC, d, 10): _num(0, 100, 1, "%"),
                }
            ),
        )

    async def async_step_measure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_SOC_ENTITY):
                errors[CONF_SOC_ENTITY] = "required"
            else:
                self._data.update(user_input)
                if not user_input.get(CONF_POWER_ENTITY):
                    self._data.pop(CONF_POWER_ENTITY, None)
                if self._single:
                    return self._finish()
                return await self.async_step_control()
        if not self._reconfigure:
            prefs = await async_suggest_mapping(self.hass)
            self._data.setdefault(CONF_SOC_ENTITY, prefs.get(KEY_BATTERY_SOC))
            self._data.setdefault(CONF_POWER_ENTITY, prefs.get(KEY_BATTERY_POWER))
        d = self._data
        return self.async_show_form(
            step_id="measure",
            data_schema=vol.Schema(
                {
                    _opt(CONF_SOC_ENTITY, d): _entity("sensor"),
                    _opt(CONF_POWER_ENTITY, d): _entity("sensor", "power"),
                }
            ),
            errors=errors,
        )

    async def async_step_control(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        return self.async_show_menu(
            step_id="control",
            menu_options=["control_none", "control_grid", "control_setpoint", "control_select"],
        )

    async def async_step_control_grid(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_CONTROL_ENTITY):
                errors[CONF_CONTROL_ENTITY] = "required"
            else:
                for key in (CONF_GRID_NORMAL, CONF_GRID_MAX_IMPORT_KW, CONF_GRID_MAX_EXPORT_KW):
                    self._data.pop(key, None)
                self._data.update(user_input)
                self._data[CONF_CONTROL] = "grid"
                return self._finish()
        self._suggest("grid", ["number", "input_number"], GRID_SETPOINT_WORDS)
        d = self._data
        site = {**self._get_entry().data, **self._get_entry().options}
        has_grid = bool(site.get(CONF_GRID_POWER))
        has_battery = bool(d.get(CONF_POWER_ENTITY))
        return self.async_show_form(
            step_id="control_grid",
            data_schema=vol.Schema(
                {
                    _opt(CONF_CONTROL_ENTITY, d): _entity(["number", "input_number"]),
                    _req(CONF_GRID_SIGN, d, "import_positive"): _choice(
                        ["import_positive", "export_positive"], "grid_sign"
                    ),
                    _req(CONF_GRID_NORMAL, d, 0): _num(-100000, 100000, 1, "W"),
                    _opt(CONF_GRID_MAX_IMPORT_KW, d): _num(0, 1000, 0.1, "kW"),
                    _opt(CONF_GRID_MAX_EXPORT_KW, d): _num(0, 1000, 0.1, "kW"),
                }
            ),
            description_placeholders={
                "live": "✅" if has_grid and has_battery else "⚠️",
                "grid": "✅" if has_grid else "❌",
                "battery": "✅" if has_battery else "❌",
            },
            errors=errors,
        )

    async def async_step_control_setpoint(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_CONTROL_ENTITY):
                errors[CONF_CONTROL_ENTITY] = "required"
            else:
                self._data.update(user_input)
                self._data[CONF_CONTROL] = "setpoint"
                return self._finish()
        self._suggest("setpoint", ["number", "input_number"], BATTERY_SETPOINT_WORDS)
        d = self._data
        return self.async_show_form(
            step_id="control_setpoint",
            data_schema=vol.Schema(
                {
                    _opt(CONF_CONTROL_ENTITY, d): _entity(["number", "input_number"]),
                    _req(CONF_SETPOINT_SIGN, d, "charge_positive"): _choice(
                        ["charge_positive", "discharge_positive"], "setpoint_sign"
                    ),
                    _opt(CONF_SETPOINT_NORMAL, d): _num(-100000, 100000, 1),
                }
            ),
            errors=errors,
        )

    async def async_step_control_select(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            state = self.hass.states.get(user_input.get(CONF_CONTROL_ENTITY) or "")
            if state is None or not state.attributes.get("options"):
                errors[CONF_CONTROL_ENTITY] = "no_options"
            else:
                self._data.update(user_input)
                return await self.async_step_select_map()
        self._suggest("select", ["select", "input_select"], BATTERY_MODE_WORDS)
        return self.async_show_form(
            step_id="control_select",
            data_schema=vol.Schema(
                {_opt(CONF_CONTROL_ENTITY, self._data): _entity(["select", "input_select"])}
            ),
            errors=errors,
        )

    async def async_step_select_map(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        if user_input is not None:
            self._data[CONF_SELECT_MAP] = {g: user_input[g] for g in GROUPS if user_input.get(g)}
            self._data[CONF_CONTROL] = "select"
            return self._finish()
        state = self.hass.states.get(self._data[CONF_CONTROL_ENTITY])
        options = [str(o) for o in (state.attributes.get("options", []) if state else [])]
        current = self._data.get(CONF_SELECT_MAP) or {}
        if not set(current.values()) <= set(options) or not current:
            current = suggest_select_map(options)
        choice = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=options, mode=selector.SelectSelectorMode.DROPDOWN
            )
        )
        return self.async_show_form(
            step_id="select_map",
            data_schema=vol.Schema({_opt(g, current): choice for g in GROUPS}),
            description_placeholders={"entity": self._data[CONF_CONTROL_ENTITY]},
        )


class EvSubentryFlow(_DeviceFlow):
    """E-Auto anlegen: Eckdaten -> Datenquelle -> Steuerung."""

    prefix = "auto"
    reconfigure_options = ["basics", "source", "control"]

    async def async_step_source(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        if self._data.get(CONF_EV_SOURCE) == "evcc":
            return await self.async_step_source_evcc()
        return await self.async_step_source_ha()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            old_source = self._data.get(CONF_EV_SOURCE)
            self._data.update(user_input)
            # Nur Eckdaten geaendert und Quelle gleich geblieben -> fertig
            if self._single and user_input[CONF_EV_SOURCE] == old_source:
                return self._finish()
            if user_input[CONF_EV_SOURCE] == "evcc":
                return await self.async_step_source_evcc()
            return await self.async_step_source_ha()
        d = self._data
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    _req(CONF_NAME, d, "Auto"): str,
                    _req(CONF_CAPACITY_KWH, d, 60.0): _num(5, 250, 0.5, "kWh"),
                    _req(CONF_MAX_CHARGE_KW, d, 11.0): _num(1, 350, 0.1, "kW"),
                    _req(CONF_DEFAULT_TARGET_SOC, d, 80): _num(10, 100, 5, "%"),
                    _req(CONF_DEFAULT_DEPARTURE, d, "07:00:00"): selector.TimeSelector(),
                    _req(CONF_EV_SOURCE, d, "ha"): _choice(["ha", "evcc"], "ev_source"),
                }
            ),
        )

    async def async_step_source_ha(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_SOC_ENTITY):
                errors[CONF_SOC_ENTITY] = "required"
            else:
                self._data.update(user_input)
                for key in (CONF_PLUGGED_ENTITY, CONF_POWER_ENTITY):
                    if not user_input.get(key):
                        self._data.pop(key, None)
                if self._single:
                    return self._finish()
                return await self.async_step_control()
        d = self._data
        if not self._reconfigure:
            d.setdefault(CONF_SOC_ENTITY, _find_entity(self.hass, "sensor", EV_SOC_WORDS))
            d.setdefault(
                CONF_PLUGGED_ENTITY, _find_entity(self.hass, "binary_sensor", EV_PLUGGED_WORDS)
            )
            d.setdefault(
                CONF_POWER_ENTITY, _find_entity(self.hass, "sensor", EV_POWER_WORDS, "power")
            )
        return self.async_show_form(
            step_id="source_ha",
            data_schema=vol.Schema(
                {
                    _opt(CONF_SOC_ENTITY, d): _entity("sensor"),
                    _opt(CONF_PLUGGED_ENTITY, d): _entity("binary_sensor"),
                    _opt(CONF_POWER_ENTITY, d): _entity("sensor", "power"),
                }
            ),
            errors=errors,
        )

    async def async_step_source_evcc(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = _normalize_url(user_input[CONF_EVCC_URL])
            loadpoint = int(user_input[CONF_EVCC_LOADPOINT])
            try:
                await EvccClient(async_get_clientsession(self.hass), url).loadpoint(loadpoint)
            except EosError:
                errors["base"] = "evcc_failed"
            else:
                self._data.update({CONF_EVCC_URL: url, CONF_EVCC_LOADPOINT: loadpoint})
                if self._single:
                    return self._finish()
                return await self.async_step_control()
        d = self._data
        return self.async_show_form(
            step_id="source_evcc",
            data_schema=vol.Schema(
                {
                    _req(CONF_EVCC_URL, d, "http://evcc.local:7070"): str,
                    _req(CONF_EVCC_LOADPOINT, d, 1): _num(1, 10, 1),
                }
            ),
            errors=errors,
        )

    async def async_step_control(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        options = ["control_none", "control_current", "control_switch"]
        if self._data.get(CONF_EV_SOURCE) == "evcc":
            options.insert(1, "control_evcc")
        return self.async_show_menu(step_id="control", menu_options=options)

    async def async_step_control_evcc(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        if user_input is not None:
            self._data.update(user_input)
            self._data[CONF_CONTROL] = "evcc"
            return self._finish()
        return self.async_show_form(
            step_id="control_evcc",
            data_schema=vol.Schema(
                {
                    _req(CONF_EVCC_IDLE_MODE, self._data, "pv"): _choice(
                        ["pv", "off"], "evcc_idle_mode"
                    )
                }
            ),
        )

    async def async_step_control_current(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_CONTROL_ENTITY):
                errors[CONF_CONTROL_ENTITY] = "required"
            else:
                self._data.update(user_input)
                self._data[CONF_CONTROL] = "current"
                return self._finish()
        self._suggest("current", ["number", "input_number"], EV_CURRENT_WORDS)
        d = self._data
        return self.async_show_form(
            step_id="control_current",
            data_schema=vol.Schema(
                {
                    _opt(CONF_CONTROL_ENTITY, d): _entity(["number", "input_number"]),
                    _req(CONF_MIN_CURRENT, d, 6): _num(0, 32, 1, "A"),
                    _req(CONF_MAX_CURRENT, d, 16): _num(1, 63, 1, "A"),
                    _req(CONF_PHASES, d, 3): _num(1, 3, 1),
                }
            ),
            errors=errors,
        )

    async def async_step_control_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_CONTROL_ENTITY):
                errors[CONF_CONTROL_ENTITY] = "required"
            else:
                self._data.update(user_input)
                self._data[CONF_CONTROL] = "switch"
                return self._finish()
        self._suggest("switch", ["switch", "input_boolean"], EV_SWITCH_WORDS)
        return self.async_show_form(
            step_id="control_switch",
            data_schema=vol.Schema(
                {_opt(CONF_CONTROL_ENTITY, self._data): _entity(["switch", "input_boolean"])}
            ),
            errors=errors,
        )
