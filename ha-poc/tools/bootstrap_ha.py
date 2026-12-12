"""Richtet die lokale POC-HA ein: Onboarding, Tokens, Energie-Dashboard, EOS-Integration.

Aufruf (vom Projektordner):  uv run --with websockets python dev/tools/bootstrap_ha.py
Schreibt Zugangsdaten nach dev/state/ (gitignored).
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import websockets

HA = "http://localhost:18123"
CLIENT_ID = f"{HA}/"
STATE = Path(__file__).resolve().parents[1] / "state"
STATE.mkdir(exist_ok=True)

# Anlagendaten (POC-Annahmen, siehe README)
PLANT = {
    "battery_capacity_kwh": 77.0,  # laut DVhub optimizer.batteryCapacityWh
    "battery_max_power_kw": 28.0,
    "pv_kwp": 29.7,
    "pv_azimuth": 180,
    "pv_tilt": 30,
}


def http(method: str, path: str, data=None, token: str | None = None, form: bool = False):
    url = f"{HA}{path}"
    headers = {}
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        raise SystemExit(f"{method} {path} -> {err.code}: {err.read()[:800]!r}") from err


async def ws_call(token: str, msgs: list[dict]) -> list:
    async with websockets.connect(HA.replace("http", "ws") + "/api/websocket") as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        assert json.loads(await ws.recv())["type"] == "auth_ok"  # noqa: S101
        out = []
        for i, m in enumerate(msgs, start=1):
            await ws.send(json.dumps({"id": i, **m}))
            while True:
                r = json.loads(await ws.recv())
                if r.get("id") == i and r.get("type") == "result":
                    if not r.get("success"):
                        raise SystemExit(f"WS {m['type']}: {r.get('error')}")
                    out.append(r.get("result"))
                    break
        return out


def _defaults(form: dict) -> dict:
    """Antworten wie ein Nutzer, der alle Vorschlaege uebernimmt."""
    answer = {}
    for field in form.get("data_schema", []):
        sv = (field.get("description") or {}).get("suggested_value")
        if sv is not None:
            answer[field["name"]] = sv
        elif "default" in field:
            answer[field["name"]] = field["default"]
    return answer


def _step(path: str, flow_id: str, payload: dict, token: str) -> dict:
    res = http("POST", f"{path}/{flow_id}", payload, token=token)
    if res.get("errors"):
        raise SystemExit(f"Fehler in Schritt {res.get('step_id')}: {res['errors']}")
    return res


async def setup_integration(access: str, fresh: bool) -> str:
    """Geht den gefuehrten Dialog durch: EOS -> DVhub -> Anlage -> Tarif -> Geraete."""
    entries = http("GET", "/api/config/config_entries/entry?domain=eos", token=access)
    if entries and not fresh:
        print("EOS-Integration existiert bereits:", entries[0]["entry_id"])
        await configure_controls(access, entries[0]["entry_id"])
        return entries[0]["entry_id"]
    for e in entries:
        http("DELETE", f"/api/config/config_entries/entry/{e['entry_id']}", token=access)
    path = "/api/config/config_entries/flow"
    flow = http("POST", path, {"handler": "eos", "show_advanced_options": False}, token=access)
    fid = flow["flow_id"]
    print("1 EOS gefunden:", flow.get("description_placeholders"))
    flow = _step(path, fid, {"url": "http://eos:8503"}, access)
    assert flow["type"] == "menu", flow  # noqa: S101
    flow = _step(path, fid, {"next_step_id": "dvhub"}, access)
    flow = _step(
        path, fid, {"dvhub_url": os.environ.get("DVHUB_URL", "http://dvhub.local")}, access
    )
    print("2 Anlage:", flow.get("description_placeholders", {}).get("planes"))
    flow = _step(path, fid, _defaults(flow), access)
    tariff = _defaults(flow)
    print("3 Tarif:", json.dumps(tariff, ensure_ascii=False))
    flow = _step(path, fid, tariff, access)
    if flow.get("step_id") == "devices":
        labels = [
            o["label"]
            for f in flow["data_schema"]
            for o in f.get("selector", {}).get("select", {}).get("options", [])
        ]
        print("4 Gefundene Geraete:", labels)
        flow = _step(path, fid, _defaults(flow), access)
    if flow.get("step_id") == "endpoints":
        answer = _defaults(flow)
        print("5 Regler (Vorschlag übernommen):", json.dumps(answer, ensure_ascii=False))
        flow = _step(path, fid, answer, access)
    if flow.get("type") != "create_entry":
        raise SystemExit(f"Einrichtung fehlgeschlagen: {flow}")
    entry_id = flow["result"]["entry_id"]
    print("EOS-Integration eingerichtet:", entry_id)
    return entry_id


async def configure_controls(access: str, entry_id: str) -> None:
    # Steuerung der Geraete auf die Demo-Regler legen (geführter "Aendern"-Dialog)
    subs = await ws_call(access, [{"type": "config_entries/subentries/list", "entry_id": entry_id}])
    spath = "/api/config/config_entries/subentries/flow"
    for sub in subs[0]:
        f = http(
            "POST",
            spath,
            {"handler": [entry_id, sub["subentry_type"]], "subentry_id": sub["subentry_id"]},
            token=access,
        )
        sid = f["flow_id"]
        if f.get("type") == "menu" and f["step_id"] == "reconfigure":
            f = _step(spath, sid, {"next_step_id": "control"}, access)
        if sub["subentry_type"] == "battery":
            f = _step(spath, sid, {"next_step_id": "control_grid"}, access)
            f = _step(
                spath,
                sid,
                {
                    "control_entity": "input_number.demo_netz_sollwert",
                    "grid_sign": "import_positive",
                    "grid_normal_w": 0,
                },
                access,
            )
        else:
            f = _step(spath, sid, {"next_step_id": "control_current"}, access)
            f = _step(
                spath,
                sid,
                {
                    "control_entity": "input_number.demo_wallbox_ladestrom",
                    "min_current": 6,
                    "max_current": 16,
                    "phases": 3,
                },
                access,
            )
        print("6 Steuerung", sub["title"], "->", f.get("type"), f.get("reason"))


def onboarding() -> str:
    """Gibt ein Access-Token zurueck (legt bei Bedarf den Admin an)."""
    token_file = STATE / "admin_token"
    if token_file.exists():
        return token_file.read_text().strip()
    steps = {s["step"]: s["done"] for s in http("GET", "/api/onboarding")}
    if steps.get("user"):
        raise SystemExit("Onboarding schon erledigt, aber kein Token in dev/state/admin_token.")
    password = secrets.token_urlsafe(18)
    (STATE / "ha-admin.txt").write_text(f"Benutzer: poc\nPasswort: {password}\n")
    res = http(
        "POST",
        "/api/onboarding/users",
        {
            "client_id": CLIENT_ID,
            "name": "POC Admin",
            "username": "poc",
            "password": password,
            "language": "de",
        },
    )
    tok = http(
        "POST",
        "/auth/token",
        {"grant_type": "authorization_code", "code": res["auth_code"], "client_id": CLIENT_ID},
        form=True,
    )
    access = tok["access_token"]
    http("POST", "/api/onboarding/core_config", {}, token=access)
    http("POST", "/api/onboarding/analytics", {}, token=access)
    http(
        "POST",
        "/api/onboarding/integration",
        {"client_id": CLIENT_ID, "redirect_uri": f"{HA}/?auth_callback=1"},
        token=access,
    )
    return access


async def main() -> None:
    access = onboarding()
    # Langlebiges Token fuer Werkzeuge (Spiegel, Skripte)
    if not (STATE / "admin_token").exists():
        (llt,) = await ws_call(
            access,
            [
                {
                    "type": "auth/long_lived_access_token",
                    "client_name": "poc-tools",
                    "lifespan": 3650,
                }
            ],
        )
        (STATE / "admin_token").write_text(llt)
        access = llt
    (STATE / "target_token").write_text(access)
    print("Token bereit")

    prefs = {
        "energy_sources": [
            {
                "type": "grid",
                "stat_energy_from": "sensor.dvhub_netz_bezug_kwh",
                "stat_energy_to": "sensor.dvhub_netz_einspeisung_kwh",
                "stat_cost": None,
                "entity_energy_price": "sensor.dvhub_bezugstarif",
                "number_energy_price": None,
                "stat_compensation": None,
                "entity_energy_price_export": "sensor.dvhub_einspeisetarif",
                "number_energy_price_export": None,
                "cost_adjustment_day": 0.0,
                # DVhub: negativ = Bezug -> fuer HA invertieren
                "power_config": {"stat_rate_inverted": "sensor.dvhub_netz_leistung"},
            },
            {
                "type": "solar",
                "stat_energy_from": "sensor.dvhub_pv_energie_gesamt",
                "stat_rate": "sensor.dvhub_pv_leistung",
                "config_entry_solar_forecast": None,
            },
            {
                "type": "battery",
                "stat_energy_from": "sensor.dvhub_batterie_entladen_kwh",
                "stat_energy_to": "sensor.dvhub_batterie_geladen_kwh",
                "stat_soc": "sensor.dvhub_batterie_soc",
                "capacity": PLANT["battery_capacity_kwh"],
                # DVhub: positiv = Laden -> fuer HA (positiv = Entladen) invertieren
                "power_config": {"stat_rate_inverted": "sensor.dvhub_batterie_leistung"},
            },
        ],
        "device_consumption": [],
    }
    await ws_call(access, [{"type": "energy/save_prefs", **prefs}])
    print("Energie-Dashboard gesetzt")

    await ws_call(access, [{"type": "config/core/update", "language": "de"}])
    entry_id = await setup_integration(access, fresh="--neu" in sys.argv)

    # EOS als PV-Prognosequelle im Energie-Dashboard eintragen
    prefs["energy_sources"][1]["config_entry_solar_forecast"] = [entry_id]
    await ws_call(access, [{"type": "energy/save_prefs", **prefs}])
    print("EOS-PV-Prognose im Energie-Dashboard eingetragen")

    await build_dashboard(access, entry_id)


async def build_dashboard(access: str, entry_id: str) -> None:
    """EOS-Dashboard aus den tatsaechlichen Entities der Integration bauen."""
    (reg,) = await ws_call(access, [{"type": "config/entity_registry/list"}])
    mine = [e for e in reg if e.get("config_entry_id") == entry_id]
    subs = (
        await ws_call(access, [{"type": "config_entries/subentries/list", "entry_id": entry_id}])
    )[0]

    def find(suffix: str, sub: str | None = None) -> str | None:
        for e in mine:
            uid = e.get("unique_id", "")
            if uid.endswith("_" + suffix) and (sub is None or f"_{sub}_" in uid):
                return e["entity_id"]
        return None

    def tile(entity: str | None, **extra) -> dict | None:
        return {"type": "tile", "entity": entity, **extra} if entity else None

    def half(entity: str | None, name: str, **extra) -> dict | None:
        """Halbe Breite: zwei Kacheln nebeneinander."""
        return tile(entity, name=name, grid_options={"columns": 6}, **extra)

    def full(entity: str | None, name: str, **extra) -> dict | None:
        return tile(entity, name=name, grid_options={"columns": 12}, **extra)

    def section(*cards: dict | None, **extra) -> dict:
        return {"type": "grid", "cards": [c for c in cards if c], **extra}

    def heading(text: str, icon: str, style: str = "title") -> dict:
        return {"type": "heading", "heading": text, "heading_style": style, "icon": icon}

    def action_text(entity: str | None) -> dict | None:
        # Die Vorgabe ist ein ganzer Satz - als Text zeigen, damit nichts abgeschnitten wird.
        if not entity:
            return None
        return {
            "type": "markdown",
            "text_only": True,
            "content": f"**Was EOS gerade vorgibt**\n\n{{{{ states('{entity}') }}}}",
        }

    # --- Ansicht 1: Plan (Karte oben, darunter je Geraet ein Block) ---
    sections: list[dict] = [section({"type": "custom:eos-plan-card"}, column_span=3)]
    for sub in subs:
        sid = sub["subentry_id"]
        ev = sub["subentry_type"] == "ev"
        cards = [
            heading(sub["title"], "mdi:car-electric" if ev else "mdi:home-battery"),
            half(find("mode", sid), "Macht gerade"),
            half(find("soc_plan", sid), "Plan-Ladestand"),
        ]
        if ev:
            cards += [
                full(
                    find("target_soc", sid),
                    "Ladeziel",
                    features=[{"type": "numeric-input", "style": "slider"}],
                ),
                full(find("departure", sid), "Abfahrt"),
            ]
        cards += [
            action_text(find("action", sid)),
            full(
                find("auto_control", sid),
                "Automatisch steuern",
                state_content="state",
                tap_action={"action": "more-info"},
                icon_tap_action={"action": "more-info"},
                features=[{"type": "toggle"}],
            ),
        ]
        sections.append(section(*cards))
    optimize = find("optimize")
    sections.append(
        section(
            heading("EOS", "mdi:chart-timeline-variant-shimmer"),
            half(find("status"), "Status"),
            half(find("import_price"), "Strompreis jetzt"),
            half(find("pv_forecast_today"), "Sonne heute"),
            half(find("pv_forecast_tomorrow"), "Sonne morgen"),
            half(find("plan_costs"), "Plan-Kosten"),
            half(find("last_optimization"), "Berechnet"),
            full(
                optimize,
                "Jetzt neu planen",
                hide_state=True,
                tap_action={
                    "action": "perform-action",
                    "perform_action": "button.press",
                    "target": {"entity_id": optimize},
                },
            )
            if optimize
            else None,
        )
    )
    # Demo-Regler: nur im POC, bewusst unauffaellig ganz am Ende
    sections.append(
        section(
            heading("Nur Demo: Platzhalter für echte Geräte", "mdi:flask-outline", "subtitle"),
            {
                "type": "markdown",
                "text_only": True,
                "content": "Hier würde EOS deinen Wechselrichter und deine Wallbox einstellen. "
                "In dieser Testumgebung sind es nur Platzhalter – an der echten Anlage ändert sich nichts.",
            },
            {
                "type": "entities",
                "state_color": False,
                "entities": [
                    {
                        "entity": "input_select.demo_wechselrichter_modus",
                        "name": "Wechselrichter-Modus (Demo)",
                    },
                    {"entity": "input_number.demo_akku_sollwert", "name": "Akku-Sollwert (Demo)"},
                    {
                        "entity": "input_number.demo_wallbox_ladestrom",
                        "name": "Wallbox-Ladestrom (Demo)",
                    },
                    {
                        "entity": "input_boolean.demo_wallbox_freigabe",
                        "name": "Wallbox-Freigabe (Demo)",
                    },
                ],
            },
        )
    )
    plan_view = {
        "title": "Plan",
        "path": "plan",
        "type": "sections",
        "max_columns": 3,
        "sections": sections,
    }

    # --- Ansichten 2-4: die eingebauten Energie-Ansichten von Home Assistant (dieselben wie unter /energy) ---
    # Sie kommen aus den View-Strategien des HA-Frontends (get-strategy.ts: energy-overview, energy, power) und
    # zeigen damit automatisch auch die EOS-PV-Prognose. So liegen Plan und Rueckblick in einem Dashboard.
    energy_views = [
        {
            "title": "Übersicht",
            "path": "uebersicht",
            "strategy": {"type": "energy-overview", "collection_key": "energy_eos"},
        },
        {
            "title": "Strom",
            "path": "strom",
            "strategy": {"type": "energy", "collection_key": "energy_eos"},
        },
        {
            "title": "Jetzt",
            "path": "jetzt",
            "strategy": {"type": "power", "collection_key": "energy_eos_now"},
        },
    ]
    config = {"title": "Energieplan", "views": [plan_view, *energy_views]}
    # In der Seitenleiste heisst das Dashboard "Energieplan" - "Energie" ist schon das eingebaute Energie-Dashboard.
    dashboards = (await ws_call(access, [{"type": "lovelace/dashboards/list"}]))[0]
    existing = next((d for d in dashboards if d.get("url_path") == "eos-plan"), None)
    side = {"title": "Energieplan", "icon": "mdi:chart-timeline-variant-shimmer"}
    if existing is None:
        await ws_call(
            access,
            [
                {
                    "type": "lovelace/dashboards/create",
                    "url_path": "eos-plan",
                    "mode": "storage",
                    "require_admin": False,
                    "show_in_sidebar": True,
                    **side,
                }
            ],
        )
    elif any(existing.get(k) != v for k, v in side.items()):
        await ws_call(
            access, [{"type": "lovelace/dashboards/update", "dashboard_id": existing["id"], **side}]
        )
    await ws_call(
        access, [{"type": "lovelace/config/save", "url_path": "eos-plan", "config": config}]
    )
    (STATE.parent / "dashboard.json").write_text(json.dumps(config, ensure_ascii=False, indent=1))
    print("Dashboard: http://localhost:18123/eos-plan/plan")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
