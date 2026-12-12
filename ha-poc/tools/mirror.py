"""Spiegelt ausgewaehlte Entities einer Quell-HA (nur lesend) in die lokale POC-HA.

Quelle: GET  {SOURCE_HA_URL}/api/states/<id>   (Token SOURCE_HA_TOKEN, nur Lesen)
Ziel:   POST {TARGET_HA_URL}/api/states/<id>   (Token TARGET_HA_TOKEN)
Nur Standardbibliothek, damit der Container nichts nachinstallieren muss.
"""

import json
import os
import sys
import time
import urllib.request

SOURCE = os.environ["SOURCE_HA_URL"].rstrip("/")
TARGET = os.environ["TARGET_HA_URL"].rstrip("/")
S_TOK = os.environ["SOURCE_HA_TOKEN"]
T_TOK_FILE = os.environ.get("TARGET_HA_TOKEN_FILE", "/state/target_token")
INTERVAL = float(os.environ.get("MIRROR_INTERVAL", "10"))

# Quell-Entity -> (lokale Entity-ID, Attribut-Ergaenzungen)
ENTITIES = {
    "sensor.netz_total": "sensor.dvhub_netz_bezug_kwh",
    "sensor.netz_total_neg": "sensor.dvhub_netz_einspeisung_kwh",
    "sensor.victron_battery_history_chargedenergy": "sensor.dvhub_batterie_geladen_kwh",
    "sensor.victron_battery_history_dischargedenergy": "sensor.dvhub_batterie_entladen_kwh",
    "sensor.dvhub_dvhub_batterie_soc": "sensor.dvhub_batterie_soc",
    "sensor.dvhub_dvhub_batterieleistung": "sensor.dvhub_batterie_leistung",
    "sensor.dvhub_dvhub_netzleistung": "sensor.dvhub_netz_leistung",
    "sensor.dvhub_dvhub_pv_gesamt": "sensor.dvhub_pv_leistung",
    "sensor.solarnet_bezugstarif": "sensor.dvhub_bezugstarif",
    "sensor.solarnet_einspeisetarif": "sensor.dvhub_einspeisetarif",
    # Kinetos-Wallbox (OpenEVSE) – nur lesend
    "sensor.kinetos_c0d0_fahrzeug_soc": "sensor.kinetos_fahrzeug_soc",
    "binary_sensor.kinetos_c0d0_fahrzeug_verbunden": "binary_sensor.kinetos_fahrzeug_verbunden",
    "sensor.kinetos_c0d0_ladeleistung": "sensor.kinetos_ladeleistung",
}
KEEP_ATTRS = ("unit_of_measurement", "device_class", "state_class", "friendly_name")


def req(url, token, data=None):
    body = json.dumps(data).encode() if data is not None else None
    r = urllib.request.Request(url, data=body, method="POST" if body else "GET")  # noqa: S310
    r.add_header("Authorization", f"Bearer {token}")
    r.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(r, timeout=15) as resp:  # noqa: S310
        return json.loads(resp.read() or b"null")


def target_token():
    while not os.path.exists(T_TOK_FILE):
        print("warte auf Ziel-Token", T_TOK_FILE, flush=True)
        time.sleep(10)
    return open(T_TOK_FILE).read().strip()


def main():
    tok = target_token()
    last = {}
    while True:
        ok = 0
        for src, dst in ENTITIES.items():
            try:
                s = req(f"{SOURCE}/api/states/{src}", S_TOK)
            except Exception as err:  # noqa: BLE001
                print("quelle", src, err, flush=True)
                continue
            attrs = {k: s["attributes"][k] for k in KEEP_ATTRS if k in s["attributes"]}
            attrs["friendly_name"] = "DVhub " + attrs.get("friendly_name", src)
            attrs["mirrored_from"] = src
            # Jede Runde schreiben: HA vergisst per API gesetzte Zustaende beim Neustart.
            key = (s["state"], json.dumps(attrs, sort_keys=True))
            try:
                req(f"{TARGET}/api/states/{dst}", tok, {"state": s["state"], "attributes": attrs})
                last[dst] = key
                ok += 1
            except Exception as err:  # noqa: BLE001
                print("ziel", dst, err, flush=True)
        print(time.strftime("%H:%M:%S"), f"{ok}/{len(ENTITIES)} gespiegelt", flush=True)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())
