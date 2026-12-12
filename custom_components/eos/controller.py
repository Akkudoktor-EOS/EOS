"""Uebersetzt den EOS-Plan je Geraet in Home-Assistant-Aktionen (mit Probelauf)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .api import EosError, EvccClient
from .const import (
    CONF_CONTROL_ENTITY,
    CONF_EVCC_IDLE_MODE,
    CONF_EVCC_LOADPOINT,
    CONF_EVCC_URL,
    CONF_GRID_MAX_EXPORT_KW,
    CONF_GRID_MAX_IMPORT_KW,
    CONF_GRID_NORMAL,
    CONF_GRID_SIGN,
    CONF_MAX_CURRENT,
    CONF_MIN_CURRENT,
    CONF_PHASES,
    CONF_SELECT_MAP,
    CONF_SETPOINT_NORMAL,
    CONF_SETPOINT_SIGN,
    CONTROL_REASSERT_SECONDS,
    GRID_DEADBAND_W,
    GROUP_CHARGE,
    GROUP_DISCHARGE,
    GROUP_HOLD,
    GROUP_NORMAL,
    MODE_GROUP,
    SUBENTRY_BATTERY,
)
from .devices import EosDevice

_LOGGER = logging.getLogger(__name__)

GROUP_TEXT = {
    GROUP_NORMAL: "Normalbetrieb",
    GROUP_CHARGE: "Laden",
    GROUP_HOLD: "Akku sparen",
    GROUP_DISCHARGE: "Entladen",
}


@dataclass
class Action:
    """Eine konkrete Vorgabe an ein Geraet."""

    text: str
    domain: str | None = None
    service: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    evcc_mode: str | None = None
    setpoint_w: float | None = None
    # Netz-Sollwert wird laufend nachgefuehrt: nur bei spuerbarer Abweichung neu schreiben
    tracking: bool = False
    group: str | None = None

    @property
    def key(self) -> tuple:
        if self.tracking:
            return (self.domain, self.service, self.data.get("entity_id"), self.group, "tracking")
        return (self.domain, self.service, tuple(sorted(self.data.items())), self.evcc_mode)

    @property
    def executable(self) -> bool:
        return bool(self.service or self.evcc_mode)


@dataclass
class ControlState:
    """Zustand des Reglers je Geraet (fuer Sensoren und Wiederholungen)."""

    auto: bool = False
    group: str | None = None
    action: Action | None = None
    last_key: tuple | None = None
    last_sent: datetime | None = None
    last_setpoint_w: float | None = None
    last_error: str | None = None
    fallback: bool = False


def mode_group(mode: str | None, factor: float | None) -> str:
    group = MODE_GROUP.get(mode or "", GROUP_NORMAL)
    return group


def _entity_number_bounds(
    hass: HomeAssistant, entity_id: str
) -> tuple[float | None, float | None, str]:
    state = hass.states.get(entity_id)
    if state is None:
        return None, None, "W"
    attrs = state.attributes
    return attrs.get("min"), attrs.get("max"), attrs.get("unit_of_measurement") or "W"


def _clamp(value: float, low: float | None, high: float | None) -> float:
    if low is not None:
        value = max(float(low), value)
    if high is not None:
        value = min(float(high), value)
    return value


def _fmt_kw(watts: float) -> str:
    return f"{abs(watts) / 1000.0:.1f}".replace(".", ",") + " kW"


def _number_action(
    hass: HomeAssistant, entity: str, watts: float, text: str
) -> tuple[float, str, Action]:
    """Wert in der Einheit der Ziel-Entity (W oder kW), auf deren min/max begrenzt."""
    low, high, unit = _entity_number_bounds(hass, entity)
    value = watts / 1000.0 if unit == "kW" else watts
    value = round(_clamp(value, low, high), 3 if unit == "kW" else 0)
    action = Action(
        text=text,
        domain=entity.split(".", 1)[0],
        service="set_value",
        data={"entity_id": entity, "value": value},
    )
    return value, unit, action


def grid_target_w(
    group: str, factor: float, dev: EosDevice, live: dict[str, float | None] | None
) -> tuple[float | None, bool]:
    """Gewuenschter Netzbezug in W (+ = Bezug) fuer eine Verhaltensgruppe.

    Mit Live-Werten wird so nachgeregelt, dass der Akku genau die geplante Leistung hat:
    Netz = Haus - PV - Akku(+Entladen)  ->  Netz_soll = Netz_jetzt + Akku_jetzt - Akku_soll.
    Rueckgabe: (Sollwert oder None = Normalwert verwenden, wird nachgefuehrt?)
    """
    if group == GROUP_CHARGE:
        battery_target = -factor * dev.max_charge_w
    elif group == GROUP_DISCHARGE:
        battery_target = factor * dev.max_discharge_w
    elif group == GROUP_HOLD:
        battery_target = 0.0
    else:
        return None, False
    grid = (live or {}).get("grid_w")
    battery = (live or {}).get("battery_w")
    if grid is not None and battery is not None:
        if group == GROUP_HOLD:
            # Akku sparen: nicht entladen, Sonnen-Ueberschuss aber weiter einlagern
            return max(0.0, grid + battery), True
        return grid + battery - battery_target, True
    if group == GROUP_HOLD:
        return None, False  # ohne Live-Werte nicht sicher machbar -> Normalbetrieb
    # grob: Akku-Leistung direkt als Netzbezug (Hausverbrauch und PV unberuecksichtigt)
    return -battery_target, False


def battery_action(
    hass: HomeAssistant,
    dev: EosDevice,
    group: str,
    factor: float,
    live: dict[str, float | None] | None = None,
) -> Action:
    control = dev.control
    data = dev.data
    label = GROUP_TEXT.get(group, group)
    if control == "grid" and (entity := data.get(CONF_CONTROL_ENTITY)):
        target, tracking = grid_target_w(group, factor, dev, live)
        if target is None:
            normal = data.get(CONF_GRID_NORMAL, 0)
            if normal in (None, ""):
                return Action(text=f"{label}: Netz-Sollwert bleibt unverändert", group=group)
            target = float(normal)
            if group == GROUP_HOLD:
                label = "Akku sparen nicht möglich (Netz- oder Akkuleistung fehlt) – Normalbetrieb"
        else:
            if group == GROUP_CHARGE:
                label = f"Laden mit {_fmt_kw(factor * dev.max_charge_w)}"
            elif group == GROUP_DISCHARGE:
                label = f"Entladen mit {_fmt_kw(factor * dev.max_discharge_w)}"
            high = data.get(CONF_GRID_MAX_IMPORT_KW)
            low = data.get(CONF_GRID_MAX_EXPORT_KW)
            target = _clamp(
                target,
                -float(low) * 1000.0 if low not in (None, "") else None,
                float(high) * 1000.0 if high not in (None, "") else None,
            )
        watts = -target if data.get(CONF_GRID_SIGN) == "export_positive" else target
        how = "laufend nachgeführt" if tracking else ""
        value, unit, action = _number_action(hass, entity, watts, "")
        action.text = f"{label}: Netz-Sollwert {entity} auf {value:g} {unit}" + (
            f" ({how})" if how else ""
        )
        action.setpoint_w = target
        action.tracking = tracking
        action.group = group
        return action
    if control == "setpoint" and (entity := data.get(CONF_CONTROL_ENTITY)):
        if group == GROUP_CHARGE:
            watts = factor * dev.max_charge_w
        elif group == GROUP_DISCHARGE:
            watts = -factor * dev.max_discharge_w
        elif group == GROUP_HOLD:
            watts = 0.0
        else:
            normal = data.get(CONF_SETPOINT_NORMAL)
            if normal in (None, ""):
                return Action(text=f"{label}: Regler bleibt unverändert")
            watts = float(normal)
        if data.get(CONF_SETPOINT_SIGN) == "discharge_positive" and group != GROUP_NORMAL:
            watts = -watts
        value, unit, action = _number_action(hass, entity, watts, "")
        action.text = f"{label}: {entity} auf {value:g} {unit}"
        action.setpoint_w = watts
        return action
    if control == "select" and (entity := data.get(CONF_CONTROL_ENTITY)):
        option = (data.get(CONF_SELECT_MAP) or {}).get(group)
        if not option:
            return Action(text=f"{label}: keine Auswahl hinterlegt")
        domain = entity.split(".", 1)[0]
        return Action(
            text=f"{label}: {entity} auf „{option}“",
            domain=domain,
            service="select_option",
            data={"entity_id": entity, "option": option},
        )
    return Action(text=f"{label} (nur Anzeige – kein Regler zugeordnet)")


def suggest_select_map(options: list[str]) -> dict[str, str]:
    """Eintraege einer Modus-Liste den vier Gruppen zuordnen (Vorschlag nach Stichworten)."""
    words = {
        GROUP_DISCHARGE: ("zwangsentlad", "entlad", "discharg", "export", "einspeis"),
        GROUP_CHARGE: ("zwangslad", "laden", "lade", "charg", "import"),
        GROUP_HOLD: ("halten", "hold", "sperr", "standby", "idle", "pause", "backup", "reserve"),
        GROUP_NORMAL: (
            "eigenverbrauch",
            "self",
            "auto",
            "normal",
            "standard",
            "maximal",
            "max_self",
        ),
    }
    result: dict[str, str] = {}
    for group in (GROUP_DISCHARGE, GROUP_CHARGE, GROUP_HOLD, GROUP_NORMAL):
        for option in options:
            low = option.lower().replace(" ", "_").replace("-", "_")
            if option in result.values():
                continue
            if any(w in low for w in words[group]):
                result[group] = option
                break
    return result


def ev_action(hass: HomeAssistant, dev: EosDevice, group: str, factor: float) -> Action:
    charging = group == GROUP_CHARGE or (group == GROUP_NORMAL and factor > 0)
    control = dev.control
    data = dev.data
    kw = factor * dev.max_charge_w / 1000.0
    label = f"Laden mit ca. {kw:.1f} kW" if charging else "Nicht laden"
    if control == "evcc" and data.get(CONF_EVCC_URL):
        mode = "now" if charging else (data.get(CONF_EVCC_IDLE_MODE) or "pv")
        return Action(text=f"{label}: evcc-Modus „{mode}“", evcc_mode=mode)
    if control == "current" and (entity := data.get(CONF_CONTROL_ENTITY)):
        phases = int(data.get(CONF_PHASES) or 3)
        low = float(data.get(CONF_MIN_CURRENT) or 6)
        high = float(data.get(CONF_MAX_CURRENT) or 16)
        if charging:
            amps = round(_clamp(factor * dev.max_charge_w / (230.0 * phases), low, high))
        else:
            ent_min, _, _ = _entity_number_bounds(hass, entity)
            if ent_min is not None and float(ent_min) > 0:
                return Action(text=f"{label}: Ladestopp über Stromregler nicht möglich")
            amps = 0
        domain = entity.split(".", 1)[0]
        return Action(
            text=f"{label}: {entity} auf {amps} A",
            domain=domain,
            service="set_value",
            data={"entity_id": entity, "value": amps},
        )
    if control == "switch" and (entity := data.get(CONF_CONTROL_ENTITY)):
        return Action(
            text=f"{label}: {entity} {'ein' if charging else 'aus'}",
            domain="switch",
            service="turn_on" if charging else "turn_off",
            data={"entity_id": entity},
        )
    return Action(text=f"{label} (nur Anzeige – kein Regler zugeordnet)")


class Controller:
    """Fuehrt Vorgaben aus, wenn die Automatik eines Geraets eingeschaltet ist."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.states: dict[str, ControlState] = {}

    def state(self, dev: EosDevice) -> ControlState:
        return self.states.setdefault(dev.subentry_id, ControlState())

    async def async_apply(
        self,
        dev: EosDevice,
        instruction: dict[str, Any] | None,
        stale: bool,
        live: dict[str, float | None] | None = None,
    ) -> None:
        st = self.state(dev)
        st.fallback = stale or instruction is None
        if st.fallback:
            group, factor = GROUP_NORMAL, 0.0
            if dev.kind != SUBENTRY_BATTERY:
                st.group, st.action = (
                    None,
                    Action(text="Kein gültiger Plan – Auto bleibt wie es ist"),
                )
                return
        else:
            factor = float(instruction.get("operation_mode_factor") or 0.0)
            group = mode_group(instruction.get("operation_mode_id"), factor)
        st.group = group
        st.action = (
            battery_action(self.hass, dev, group, factor, live)
            if dev.kind == SUBENTRY_BATTERY
            else ev_action(self.hass, dev, group, factor)
        )
        if not st.auto or not st.action.executable:
            return
        now = dt_util.utcnow()
        if (
            st.last_key == st.action.key
            and st.last_sent
            and now - st.last_sent < timedelta(seconds=CONTROL_REASSERT_SECONDS)
            and (
                not st.action.tracking
                or st.last_setpoint_w is None
                or abs((st.action.setpoint_w or 0.0) - st.last_setpoint_w) < GRID_DEADBAND_W
            )
        ):
            return
        await self._async_send(dev, st, now)

    async def async_release(self, dev: EosDevice) -> None:
        """Automatik aus: einen Leistungs- oder Netz-Sollwert zurueck auf Normalbetrieb stellen."""
        st = self.state(dev)
        if dev.kind != SUBENTRY_BATTERY or dev.control not in ("grid", "setpoint"):
            return
        st.action = battery_action(self.hass, dev, GROUP_NORMAL, 0.0)
        st.group = GROUP_NORMAL
        if st.action.executable:
            await self._async_send(dev, st, dt_util.utcnow())

    async def _async_send(self, dev: EosDevice, st: ControlState, now: datetime) -> None:
        assert st.action is not None  # noqa: S101
        try:
            if st.action.evcc_mode:
                client = EvccClient(async_get_clientsession(self.hass), dev.data[CONF_EVCC_URL])
                await client.set_mode(
                    int(dev.data.get(CONF_EVCC_LOADPOINT) or 1), st.action.evcc_mode
                )
            else:
                await self.hass.services.async_call(
                    st.action.domain, st.action.service, st.action.data, blocking=True
                )
            st.last_key, st.last_sent, st.last_error = st.action.key, now, None
            st.last_setpoint_w = st.action.setpoint_w
            _LOGGER.info("%s: %s", dev.name, st.action.text)
        except (HomeAssistantError, EosError, ValueError) as err:
            st.last_error = str(err)
            _LOGGER.warning("%s: Vorgabe fehlgeschlagen: %s", dev.name, err)
