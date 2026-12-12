# EOS in Home Assistant – lokaler POC

Akkudoktor-EOS (upstream `Akkudoktor-EOS/EOS`, `main`) als Energie-Optimierer in Home Assistant 2026.11.1.
Stand: 16.11.2026, Verfahren **GENETIC**. FLEET folgt, sobald upstream PR #1494 gemergt ist.

## Aufbau

```
HA .21 (DVhub, Kinetos) ──mirror (nur GET)──▶ HA POC :18123 ──Integration "eos"──▶ EOS :18503
DVhub .66 /api/config ──(nur GET, beim Einrichten)──┘          ▲                       │
                                                              └── Webhook „neu geplant“ ┘
```

| Teil | Wo | Aufgabe |
|---|---|---|
| `custom_components/eos` | HA-Integration | geführte Einrichtung, Geräte, Messwerte → EOS, Plan → HA, Regler, Plan-Karte |
| `eos` (Compose) | dieses Repo (Branch-Root) | EOS-Server, REST 18503, EOSdash 18504 |
| `homeassistant` (Compose) | `dev/ha-config` | HA 2026.11.1, Login in `dev/state/ha-admin.txt` |
| `mirror` (Compose) | `ha-poc/tools/mirror.py` | spiegelt DVhub- und Kinetos-Werte aus HA .21 (nur lesend) |

## Für Nutzer: geführte Einrichtung

1. **EOS verbinden**: Die Adresse wird automatisch gesucht (`eos:8503`, `localhost:8503`, …).
2. **Woher kennen wir deine Anlage?**
   - aus dem Energie-Dashboard (empfohlen)
   - aus DVhub übernehmen (`GET /api/config`, nur lesend)
   - selbst eintragen
3. **Deine Anlage**: Zähler und Leistungen werden aus dem Energie-Dashboard vorgeschlagen. Die PV-Flächen kommen aus DVhub oder werden von Hand eingetragen.
4. **Dein Stromtarif**: Festpreis oder Börsenpreis (mit Abgaben und MwSt.). Einspeisung wie im Energie-Dashboard, fest oder zum Börsenpreis.
5. **Gefundene Geräte**: Hausakku (Energie-Dashboard/DVhub) und E-Auto (Wallbox in HA oder evcc) werden vorgeschlagen und per Haken übernommen.
6. **Wohin schreibt EOS seine Vorgaben?** Je Gerät eine vorhandene HA-Entität als Regler (Endpunkt) zuordnen:
   - Hausakku: Netz-Sollwert, Leistungs-Regler oder Modus-Auswahl
   - E-Auto: Ladestrom, Schalter oder evcc

   Passende Entitäten werden am Namen erkannt und vorgeschlagen (`const.py` `*_WORDS`), die Modi einer Auswahlliste werden per Stichwort zugeordnet. Es wird erst geschrieben, wenn „Automatisch steuern“ an ist.

Danach gibt es auf der Integrationsseite die Knöpfe **„Hausakku hinzufügen“** und **„E-Auto hinzufügen“**. Bestehende Geräte lassen sich über das Zahnrad ändern. Jedes Gerät hat drei Schritte:

| Schritt | Hausakku | E-Auto |
|---|---|---|
| Eckdaten | Größe, Lade-/Entladeleistung, Mindest-Ladestand | Akkugröße, Wallbox-Leistung, übliches Ladeziel, übliche Abfahrt |
| Messwerte | Ladestand, Leistung | Wallbox in HA (Ladestand, angesteckt, Leistung) oder evcc (URL, Ladepunkt) |
| Steuerung | nur anzeigen · **Netz-Sollwert** (z. B. Victron ESS) · Leistungs-Regler (Zahl) · Modus-Auswahl (mit Zuordnung „was heißt was“) | nur anzeigen · evcc-Modus · Ladestrom-Regler · Schalter |

### Netz-Sollwert (`controller.py` `grid_target_w`)

EOS gibt vor, wie viel Strom vom Netz kommen soll; der Wechselrichter regelt den Akku passend. Mit Netz- und Akkuleistung (HA-Konvention: Netz + = Bezug, Akku + = Entladen) regelt EOS alle 10 s nach (`GRID_TRACK_SECONDS`) und schreibt erst ab 150 W Abweichung neu (`GRID_DEADBAND_W`):

| Plan | Netz-Sollwert |
|---|---|
| Normalbetrieb | fester Wert, meist 0 W (Eigenverbrauch) |
| Laden mit P | Netz jetzt + Akku jetzt + P |
| Entladen mit P | Netz jetzt + Akku jetzt − P |
| Akku sparen | max(0, Netz jetzt + Akku jetzt): nicht entladen, PV-Überschuss weiter einlagern |

Dazu kommen optionale Grenzen für Bezug und Einspeisung und das Vorzeichen (+ = Bezug oder + = Einspeisung). Wird „Automatisch steuern“ ausgeschaltet, stellt EOS den Sollwert auf den Normalwert zurück; das gilt auch für den Leistungs-Regler. Ohne Live-Werte setzt EOS den Wert nur grob, und „Akku sparen“ wird zu Normalbetrieb.

Die Plan-Karte zeigt je Gerät unter **„Wohin EOS den Plan schreibt“**, welcher Regler zugeordnet ist und ob die Automatik an ist. Ohne Regler erscheint dort der Knopf „Regler zuordnen“.

## Was in HA entsteht (die „Regler“)

Je Gerät gibt es ein eigenes HA-Gerät:
- **Modus**: in Klartext, z. B. „Günstig laden“, „Akku sparen“, „Normalbetrieb“.
- **Ladestand laut Plan.**
- **Vorgabe**: was der Regler tut oder im Probelauf tun würde, z. B. „Probelauf: Normalbetrieb: … auf ‚Eigenverbrauch‘“.
- **Schalter „Automatisch steuern“**: aus = Probelauf. Er ist standardmäßig aus und übersteht Neustarts.
- Beim E-Auto zusätzlich **Ladeziel** (Schieberegler) und **Abfahrt** (Uhrzeit). Eine Änderung löst nach etwa 20 s eine neue Planung aus.

Die EOS-Modi werden auf vier Gruppen abgebildet (`const.py` `MODE_GROUP`): Normalbetrieb, Laden, Akku sparen, Entladen. Ist der Plan älter als 3 h, fällt der Akku-Regler auf **Normalbetrieb** zurück; das Auto bleibt dann unverändert. Eine Vorgabe wird höchstens alle 15 min wiederholt. Alle Entities lassen sich auch in eigenen Automationen nutzen, ebenso das Event `eos_instruction`.

**Deine eigene Anlage steuert weiter DVhub.** Im POC zeigen die Regler nur auf Demo-Helfer (`ha-poc/dev/ha-config/packages/demo_regler.yaml`).

## Plan-Karte (`custom:eos-plan-card`)

Die Karte wird von der Integration automatisch geladen; eine Ressource muss niemand eintragen. Sie braucht keine Konfiguration und findet den Energieplan-Sensor selbst. Sprache: Deutsch, sonst Englisch (nach HA-Sprache). Inhalt:

- **Oben:** ein Satz in Klartext („Die Sonne deckt heute noch rund 49 % des Verbrauchs. Hausakku arbeitet ganz normal. Auto lädt ab 16 Uhr auf 100 % und ist bis morgen 7 Uhr fertig.“) und Kacheln (Akku, Sonne heute/morgen, Strompreis jetzt, Auto mit Ziel).
- **Grafik:** mehrere schmale Felder mit gemeinsamer Zeitachse statt zweier y-Achsen in einem Feld:
  - Sonne (Fläche) und Verbrauch (gestrichelt) in kWh pro Stunde
  - Ladestand von Akku und Auto in Prozent
  - Strompreis als Säulen mit günstig/mittel/teuer – nur bei dynamischem Tarif; beim Festpreis steht der Preis in der Kachel
  - „Was passiert wann?“: ein Band je Gerät, Zustände beschriftet, „Akku sparen“ schraffiert
  - Markierungen für „Jetzt“ und den Tageswechsel; Antippen, Überfahren oder Pfeiltasten zeigen eine Infobox zur Stunde
- **Unten:** „Gute Zeiten für große Verbraucher“, Datenquellen-Ampel (aufklappbar), Knopf „Zuordnungen ansehen und ändern“ (führt zur Integrationsseite).
- Farben für Hell und Dunkel über HA-Variablen und `hass.themes.darkMode`; Farbe ist nie die einzige Information. Geprüft bei 320 und 400 px.
- Vorschau ohne HA-Daten (auch dynamische Preise, Störungen, Nacht): `ha-poc/preview/index.html`, Hinweise im Dateikopf.

## Energie-Dashboard von Home Assistant

- **Im eingebauten Energie-Dashboard (`/energy`)** erscheint EOS als PV-Prognose-Linie im Solar-Diagramm (`energy.py`, Hook `async_get_solar_forecast`). Mehr Erweiterungspunkte hat HA 2026.11.1 dort nicht: `/energy` ist fest verdrahtet, Integrationen können keine Karten oder Ansichten ergänzen, und es gibt keinen Hook für Akku-, Preis- oder Geräteplan. Belege stehen in Merkel („HA 2026.11.1 Energie-Dashboard: Erweiterungspunkte für Integrationen“).
- **Dashboard „Energieplan“** (`ha-poc/tools/bootstrap_ha.py` `build_dashboard()`): Ansicht „Plan“ mit der Karte und Kacheln je Gerät, dazu die eingebauten Energie-Ansichten „Übersicht“, „Strom“ und „Jetzt“ über die View-Strategien von HA (`energy-overview`, `energy`, `power`). So liegen Plan und Rückblick in einem Dashboard.

## Starten

```bash
cd ha-poc   # Ordner auf dem Branch; docker-compose.yaml liegt hier
# einmalig: Token für das echte HA (nur lesend) nach ha-poc/source-ha.env
docker compose up -d --build
uv run --with websockets python tools/bootstrap_ha.py --neu   # Onboarding + kompletter Einrichtungsdialog + Dashboard
open http://localhost:18123/eos-plan/plan
```

## Geprüft am 16.11.2026

- Der Einrichtungsdialog läuft komplett über die REST-API. Aus DVhub kommen:
  - 4 PV-Flächen mit 29,7 kWp
  - Festpreis 26,9 ct, Einspeisung zum Börsenpreis
  - Hausakku 77 kWh, 27 kW, Mindest-Ladestand 10 %
  - E-Auto 75 kWh, 11 kW

  Die Kinetos-Wallbox wurde selbst erkannt (Ladestand, angesteckt, Leistung).
- „Ändern“-Dialoge für beide Geräte, inklusive „was heißt was“ beim Modus.
- Mit eingeschalteter Automatik setzt der Regler den Demo-Wechselrichter von „Zwangsladen“ zurück auf „Eigenverbrauch“, passend zum Plan.
- Netz-Sollwert (16.11.2026): Die Ersteinrichtung schlägt `input_number.demo_netz_sollwert` und `input_number.demo_wallbox_ladestrom` selbst vor. Automatik an → Sollwert von 5000 auf 0 W (Normalbetrieb). Automatik aus → von 7000 zurück auf 0 W. Die Regel-Rechnung ist mit Beispielwerten im Container geprüft. Nachregeln im Lade- oder Spar-Modus ist live nicht beobachtet, weil der Plan gerade nur Normalbetrieb hatte.
- Ladeziel 100 % → neue Planung. EOS übernimmt Ziel 100 % und Frist 07:00 (06:00 UTC); das Auto lädt zusätzlich ab 16 Uhr.
- Die Karte ist in der echten HA-Oberfläche geprüft (hell, dunkel, 400 und 320 px, Infobox), ohne Konsolenfehler. ruff ist sauber, `node --check` ebenfalls. Screenshots: `ha-poc/screenshots/`.

## Nicht geprüft / Grenzen

- **evcc** (`192.168.20.61:7070`) war vom Mac aus nicht erreichbar. evcc-Quelle und evcc-Steuerung sind deshalb nur gegen die evcc-Doku gebaut.
- GENETIC plant mit einem Wechselrichter, gekoppelt an die erste Batterie. Ob GENETIC mehrere Batterien sauber kann, ist nicht geprüft; das ist FLEET-Thema.
- Ohne angestecktes Auto bekommt EOS kein Ladeziel (0 %). Es plant dann kein Laden, kennt aber auch keine Abwesenheitsfenster.
- Ein Leistungs-Regler kann „Akku sparen“ nur als 0 W ausdrücken. Damit lädt der Akku in dieser Zeit auch nicht aus PV.
- Wärmepumpe und Haushaltsgeräte fehlen noch (geplant mit FLEET).

## Upstream-Befunde (EOS `main` cc875f79)

- `GET /v1/prediction/series` ignoriert `interval`, solange `processing=raw` gilt (Standard).
- `PVForecastAkkudoktor`: api.akkudoktor.net antwortete am 16.11.2026 mit HTTP 400. Deshalb nutzt der POC `PVForecastForecastSolar`.
- GENETIC braucht einen konfigurierten Wechselrichter.
- E-Auto-Laden erscheint im Plan als `GRID_SUPPORT_IMPORT` mit Faktor = Ladestufe.

## Nächste Schritte

1. FLEET (PR #1494): mehrere Akkus und Autos, Leistung in W statt Wh, Status `optimal`/`feasible`.
2. Wärmepumpe und flexible Verbraucher als neue Gerätetypen (Upstream-Arbeit in FLEET).
3. Tests mit `pytest-homeassistant-custom-component`; Verteilung über den Marketplace; `discovery:` in der EOS-App.
