# Hardware-Plugins

## Teststand der Plugins

Alle Plugins sind mit automatischen Tests gegen lokale Geräteemulatoren oder
simulierte HA-Entitäten geprüft. Die Tabelle zeigt, welche zusätzlich an echter
Hardware laufen. Rückmeldungen aus dem eigenen Betrieb bitte als Issue melden; danach
wird die Tabelle angepasst.

| Plugin | ID | Teststand | Getestete Hardware / Rückmeldung |
|---|---|---|---|
| Fronius GEN24 direct Modbus TCP | `fronius_modbus` | ✅ An echter Hardware bestätigt | Fronius GEN24 mit Speicher, Steuerung im Dauerbetrieb der Entwicklungsanlage; mehrere GEN24 in einer Speichergruppe nur mit Emulator geprüft |
| Victron GX direct Modbus TCP | `victron_modbus` | ✅ An echter Hardware bestätigt | Victron GX mit ESS-Steuerung, stabil im Dauerbetrieb ([#33](https://github.com/szech77/HA_EOS_Akkodoktor_Energiezentrale/issues/33)) |
| NRGkick Gen2 local JSON API | `nrgkick_local` | ✅ An echter Hardware bestätigt | NRGkick Gen2 im Dauerbetrieb der Entwicklungsanlage, zusammen mit Fronius GEN24 |
| Huawei SUN2000 with LUNA2000 / Modbus TCP | `huawei_modbus` | 🧪 Im Praxistest | SUN2000 mit LUNA2000 über SDongle; Steuerung stabil, vereinzelte Timeouts des SDongle ([#98](https://github.com/szech77/HA_EOS_Akkodoktor_Energiezentrale/issues/98)). Zweite Anlage im Aufbau: SUN2000 10 kWp mit 10-kWh-Akku |
| go-e Charger – lokale HTTP-API v2 | `goe_http_v2` | 🧪 Im Praxistest | Lesefehler und Ladeabbrüche aus dem Praxistest in v0.36.0 behoben, Bestätigung ausstehend ([#33](https://github.com/szech77/HA_EOS_Akkodoktor_Energiezentrale/issues/33)). Zweite Anlage im Aufbau mit zwei Wallboxen und zwei Fahrzeugen |
| Deye SUN-12K-SG04LP3-EU / Modbus TCP gateway | `deye_modbus` | Emulator | Hardwaretest steht aus |
| OCPP 1.6J – direct connection | `ocpp` | Emulator | Kein Hardwaretest dokumentiert |
| Victron GX (Home Assistant official) | `victron_gx` | Simulierte Entitäten | Hardwaretest steht aus |
| Victron Venus MQTT / HACS | `victron_ha` | Simulierte Entitäten | Hardwaretest steht aus |
| Fronius GEN24 / BYD | `fronius` | Simulierte Entitäten | Kein Hardwaretest dokumentiert |
| NRGkick | `nrgkick` | Simulierte Entitäten | Kein Hardwaretest dokumentiert |
| Generischer HA-Speicher / -Wechselrichter / -Wallbox | `generic` | Simulierte Entitäten | Verhalten hängt von den zugeordneten HA-Entitäten ab |
| Schaltbare Steckdose (Ein/Aus, fester Ladestrom) | `switched_socket` | Simulierte Entitäten | Vorgesehen für ein mobiles Ladegerät an einer schaltbaren Steckdose, etwa Juice Booster an Sonoff POWR320D; Hardwaretest steht aus |

Die PV-Varianten (nur lesend) von Fronius, Deye und Huawei teilen Verbindung und
Messwerte mit dem jeweiligen Speicher-Plugin und haben denselben Teststand.

Zusätzlich im Aufbau ist eine Anlage mit mehreren Systemen: Huawei SUN2000 (10 kWp,
10-kWh-Akku), ein 8-kWh-DIY-Akku (48 V) an Victron, eine zweite PV-Anlage über MQTT,
die Wallboxen go-e und KEBA sowie zwei Fahrzeuge. Sie prüft vor allem das Zusammenspiel
mehrerer Speicher, Wallboxen und Fahrzeuge.

## Notstrombetrieb erkennen

Die Energiezentrale zeigt bestätigten Notstrombetrieb im Panel an. Im
Energiestrom-Diagramm wird das Netz ausgegraut und seine Flussanimation gestoppt.
Ein rotes Haus-/Blitz-Piktogramm am Netzsymbol kennzeichnet den bestätigten
Notstrombetrieb zusätzlich; bei Netzwiederkehr oder unbestätigtem Status entfällt es.
Die zugrunde liegenden Leistungswerte und historischen Messungen bleiben erhalten.
Bei eingeschalteter Steuerung ist Notstrom ein normaler Pausenzustand. Bestehende
Regelvorgaben werden freigegeben und Wallboxen pausiert; neue Regelbefehle bleiben
gesperrt. Der gespeicherte Steuerungswunsch bleibt eingeschaltet, unabhängig von
der Dauer des Notstrombetriebs. Nach bestätigter Netzwiederkehr und sobald die
erforderlichen Messwerte und ein gültiger Plan vorliegen, läuft die Steuerung
automatisch weiter. Ein manuelles Ausschalten während der Pause bleibt erhalten.
Unbekannter/veralteter Status nach erkanntem Notstrom beendet die Pause nicht.
Meldet ein Gerät den Netzbetriebsstatus, pausiert ein veralteter oder fehlender
Status die Steuerung ebenfalls wie Notstrom, auch im vorherigen Netzbetrieb und
beim Start. Bei einer konfigurierten HA-Statusentität pausieren nicht verfügbare
oder unerwartete Zustände; ein unverändert gemeldeter Netzbetriebszustand hält den
laufenden Betrieb auch ohne neue Meldung aufrecht, weil HA unveränderte Zustände
nicht erneut melden muss. Das Panel zeigt in der Pause **Steuerung pausiert ·
warte auf bestätigte Netzwiederkehr** und die Warnung „Netzbetriebsstatus
unbekannt“. Erst ein frischer Netzbetriebsstatus hebt die Pause auf. Lesefehler
von Speicher oder Wallbox während dieser Pause schalten die Steuerung nicht aus.
Nicht bestätigte Freigaben bleiben sichtbar und werden vor dem Wiederanlauf
erneut versucht. Dies gilt auch für mehrere Wallboxen mit gemeinsamem Speicher.

Notstrom erscheint als neutrale Statusinformation. In diesem Zustand entfallen
die Warnungen für erwartbar nicht verfügbare Netz- und Hausverbrauchsmessungen.
Andere Messwert-, Konfigurations- und Freigabefehler bleiben sichtbar.
Wenn die konfigurierten Wechselrichter ihre AC-Ausgangsleistung bereitstellen,
verwendet das Backend im bestätigten Notstrom diese Leistung als Gesamtverbrauch.
Bei mehreren Geräten müssen alle AC-Werte frisch und vollständig sein; sie werden
summiert. Die Rohwerte der normalen Haus-/Netzsensoren bleiben unverändert.
Gemessene Wallbox- und Wärmepumpenverbräuche werden wie im Netzbetrieb separat
abgezogen. Fehlt ein benötigter Verbraucherwert, bleibt der verbleibende
Hausverbrauch unbekannt. Nach Netzwiederkehr gilt wieder die normale Hausquelle.
Fehlende, negative oder veraltete AC-Leistung wird nicht als 0 W gewertet.

E-Auto-Laden ist während der eingeschalteten Notstrompause standardmäßig gesperrt.
Auch erneut gestartete Ladevorgänge werden gestoppt; fehlende Stopbestätigungen
bleiben sichtbar und werden erneut versucht. Unter **Technische Grenzen** kann
**Manuelles E-Auto-Laden im Notstrom erlauben (EOS bleibt pausiert)** ausdrücklich
aktiviert werden. Dann darf extern/manuell geladen werden; die Energiezentrale
startet im Notstrom selbst keine Ladung und hält die EOS-Regelung pausiert.
Ein ausdrücklich ausgeschalteter Regler übernimmt keine neue Gerätesteuerung.

Home Assistant erhält einen Binärsensor **Notstrombetrieb** am Gerät
**EOS Energiezentrale**: `on` bei bestätigtem Notstrom, `off` bei bestätigtem Netz
und `unavailable` bei unbekanntem, veraltetem oder nicht unterstütztem Status.
Die Attribute enthalten den Betriebsstatus, den Statuszeitstempel und die
Regelpause. Die eindeutige Kennung bleibt beim Umbenennen erhalten; die konkrete
Entitäts-ID kann von Home Assistant vergeben bzw. vom Nutzer geändert werden.
Die normale Notstrominformation aktiviert den Problembinärsensor nicht.

0 W Netzleistung, ein fehlender Netzsensor oder Batterieentladung allein sind
kein Notstromnachweis.

- **Fronius über Home Assistant:** Der zum konfigurierten Fronius-Gerät gehörende
  Binärsensor für Notstrombetrieb wird automatisch über die Entity Registry
  zugeordnet. Umbenannte Entitäten bleiben erkennbar. Es wird nur der Sensor
  derselben Fronius-Konfiguration verwendet; mehrere mögliche Quellen werden
  nicht willkürlich ausgewählt. Home Assistants Fronius-Integration muss den
  Status bereitstellen und der Sensor aktiviert sein.
- **Fronius direkt über Modbus:** Die standardmäßig aktive Notstromerkennung
  liest ergänzend `/solar_api/v1/GetPowerFlowRealtimeData.fcgi` und dessen
  `Body.Data.Site.BackupMode`. Die Solar API muss am Wechselrichter aktiviert
  sein. Ohne eigene URL wird `http://<Modbus-Host>` verwendet; bei einem
  Modbus-Gateway oder anderem HTTP-Port die Solar-API-URL des Wechselrichters
  explizit konfigurieren. Der Abruf erfolgt höchstens alle 30 Sekunden im
  Executor und prüft Antwortstatus, booleschen Wert und Zeitstempel. Der
  Zeitstempel muss zur Systemzeit beim Abschluss des Abrufs passen (höchstens
  5 Sekunden voraus, weniger als 120 Sekunden zurück); die Wechselrichteruhr
  sollte daher per NTP synchronisiert sein.
  Ein Ausfall dieser ergänzenden API lässt gültige Modbus-Leistungen verfügbar.
  Die Notstromerkennung kann im Plugin ausgeschaltet werden.
  Bei aktivierter Erkennung führt auch ein fehlendes `BackupMode`-Feld zu
  „Netzbetriebsstatus unbekannt“ und einer Backend-Meldung (`backup_status`),
  statt die Erkennung still als nicht unterstützt zu behandeln. Zur Diagnose
  die obige URL direkt am Wechselrichter öffnen und `Head.Status`,
  `Head.Timestamp` und `Body.Data.Site` prüfen. Ein ausgefallener Smart Meter
  verhindert die Erkennung eines gültigen `BackupMode: true` nicht.
- **Victron GX direkt:** Register 826 (`/Ac/ActiveIn/Source`) liefert
  240 für Inselbetrieb und 1 für Netzbetrieb. Unbekannte Werte, Generator oder
  Landstrom werden nicht als bestätigter Netz- oder Notstrombetrieb ausgegeben.
- **Andere Systeme oder explizite Quelle:** Unter **Quellsensoren** kann ein
  optionaler Notstromstatus aus `binary_sensor` oder `sensor` gewählt werden.
  Die Felder für aktiven/inaktiven Zustand legen die Zuordnung fest
  (Standard: `on` = Notstrom, `off` = Netz). Die ausgewählte Quelle hat Vorrang;
  bei ihrem Ausfall wird nicht still auf eine andere Quelle gewechselt.

Ein Status muss innerhalb der letzten 120 Sekunden gemeldet worden sein.
Fehlende, ungültige, zukünftige oder veraltete Statusmeldungen ergeben
„unbekannt“, keine behauptete Rückkehr zum Netz. Unterstützt ein Gerät keine
Statusquelle, bleibt die bisherige Darstellung erhalten. Bei Speichergruppen
hat der ausgewählte gemeinsame Netzmesspunkt Vorrang; sonst müssen die
Statusmeldungen aller beteiligten Speicher übereinstimmen.

Das Backend protokolliert Auftreten, Ursachenwechsel und Behebung unabhängig
von geöffneten Browsern unter den Kennungen `backup_power_active` und
`backup_power_unknown`. Unveränderte Meldungen werden dedupliziert.

Protokollreferenzen: [HA-Fronius-Notstromsensor](https://github.com/home-assistant/core/blob/dev/homeassistant/components/fronius/binary_sensor.py),
[Victron-Zustände](https://github.com/victronenergy/venus-html5-app/blob/master/TOPICS.md).

## Victron GX und Victron Venus MQTT / HACS

Ohne weitere HA-Integration: **Victron GX direct Modbus TCP** (`victron_modbus`)
verbindet das GX-Gerät direkt über dessen IP-Adresse. Es liest Systemmesswerte
und bietet optionale ESS-Mode-2-Steuerung mit bestätigten Registerwerten.
[Direkte Anbindung einrichten](VICTRON_MODBUS.md).

`victron_gx` verbindet die offizielle HA-Integration **Victron GX**;
`victron_ha` verbindet **Victron Venus MQTT** aus HACS. Beide übernehmen Messwerte
und optional bestätigte ESS-Mode-2-Steuerung. Die Plugins starten lesend; Entitäten,
Grenzen und Rückgabewerte werden explizit zugeordnet.
[Einrichtung, Entitätszuordnung und Grenzen](VICTRON.md).

Die Energiezentrale entdeckt lokale Plugins beim Start aus
`custom_components/eos_energiezentrale/energy/plugins/`. Ein Registry-Eintrag im
Controller ist nicht nötig. Änderungen an installiertem Python-Code werden nach
Neustart von Home Assistant wirksam. Fronius, NRGkick und die beiden generischen
HA-Plugins nutzen denselben Vertrag. Vorhandene IDs `fronius`, `nrgkick` und `none`
bleiben erhalten.

## Einrichtung in Home Assistant

Unter **Einstellungen → Geräte & Dienste → EOS Energiezentrale → Konfigurieren**:

1. **Geräte → Gerät hinzufügen:** Speicher/Hybrid-Wechselrichter, reinen
   PV-Wechselrichter oder Wallbox auswählen.
2. Für genau dieses Gerät ein installiertes Plugin wählen. Die Liste zeigt Hersteller und
   Anbindung („Huawei SUN2000/LUNA2000 (Modbus)“, „Anderer Speicher über Home Assistant“ …)
   alphabetisch. Vorgewählt ist beim Speicher das Plugin zur Integration des Akkus im
   Energie-Dashboard, sonst zu einer vorhandenen Integration (`huawei_solar`, `victron_gx`,
   `victron_mqtt`, `fronius_modbus`, `fronius`), sonst „Anderer Speicher über Home Assistant“;
   bei der Wallbox „Keine eigene Wallbox“. Anschließend erscheinen
   dessen eigene Felder, einschließlich Entitätsauswahl, Auswahllisten und Schaltern.
   Jeder Plugin-Parameter ist ein eigenes Feld mit Beschriftung und kurzem Hilfetext:
   Entitätsauswahl nur mit passenden Domänen (Leistungssensoren nur mit Geräteklasse
   Leistung), Auswahlliste, Schalter, Zahl oder Text. Optionale Entitäten dürfen leer
   bleiben. Zuordnungen als JSON (`mode_map`, `status_map`, `additional_inverters`)
   stehen eingeklappt unter **Erweitert** und sind mit einem gültigen Standard
   vorbelegt. Ein falscher oder fehlender Wert wird am Feld erklärt, etwa „Bitte einen
   Sensor oder eine Auswahlliste wählen.“; Fehler unter **Erweitert** erscheinen über
   dem Formular, weil Home Assistant in eingeklappten Bereichen keine Feldfehler zeigt.
   Texte folgen der Home-Assistant-Oberflächensprache (Deutsch, Englisch, Spanisch;
   Englisch als Rückfall), unabhängig von der Panel-Sprache.
3. Namen und stabile ID vergeben, Plugin konfigurieren und speichern. Die Seite
   **Geräte** zeigt alle bereits eingerichteten Geräte mit ihrem Namen und einem
   Pfeil zum Öffnen; neue Installationen starten mit leerer Liste. Unter der Liste
   steht **Gerät hinzufügen**. Einen vorhandenen Eintrag auswählen, um ihn zu
   bearbeiten. Die Bearbeitung erlaubt auch den Wechsel des Plugins;
   die bisherigen Plugin-Parameter werden dabei nicht in das neue Plugin übernommen.
   **Dieses Gerät entfernen** in der Plugin-Auswahl markieren und im folgenden
   Dialog **Entfernen bestätigen** aktivieren. Dies entfernt nur das ausgewählte
   Gerät aus der Integration. Ohne Bestätigung kehrt der Dialog zur Liste zurück.

Beim ersten Einrichten können mehrere Speicher und PV-Wechselrichter nacheinander
angelegt werden; **Weiter** führt zu den technischen Grenzen. Fahrzeuge/Wallboxen
lassen sich danach in den Optionen hinzufügen. Bestehende einzelne Speicher und
Fronius-Untergeräte erscheinen automatisch in der Liste; bis zur ersten gespeicherten
Geräteänderung wird die bestehende Konfiguration weiterverwendet. Die bisherigen
einzelnen Hardwarefelder bleiben für bestehende Konfigurationsclients kompatibel.

Die Geräteliste ist herstellerunabhängig: Fronius-Modbus und generische
HA-Speicher können gemeinsam betrieben werden. Für reine PV-Wechselrichter gibt es
ein direktes Fronius-Modbus-Plugin sowie ein generisches HA-Plugin mit PV- und
vorzeichenbehafteter AC-Leistung. Neue lokal installierte Plugins erscheinen in
der passenden Geräteart automatisch. Ein Hybrid-Wechselrichter mit Batterie wird
einmal als Speicher angelegt, um PV-/AC-Leistung nicht doppelt zu zählen.

Genau ein Gerät darf als Quelle des gemeinsamen Netzanschlusswerts markiert sein.
Die gewählte Plugin-Konfiguration muss diesen Wert anbieten. Bei Fronius steuert
dieser Schalter die Abfrage des Gateway-Zählers; die anderen Fronius-Geräte lesen
keinen weiteren Netzzähler. Alternativ bleibt der vorhandene allgemeine
Netzsensor konfiguriert. Allgemeine Quellsensoren haben weiterhin Vorrang.
PV-Leistungen werden summiert; Hausverbrauch wird nur bei vollständigen
AC-Messungen aller Geräte plus Netzleistung abgeleitet. Ein generischer Speicher
kann PV-, AC- und Netzleistung optional ebenfalls als Plugin-Messwerte liefern.
Fehlende Quellen bleiben in der UI als fehlende Konfiguration erkennbar.

Es sind bis zu acht Speicher/PV-Geräte möglich. Mehrere Batterien benötigen
jeweils ihre Kapazität und maximale Lade-/Entladeleistung. Das gemeinsame Budget
aus **Technische Grenzen** gilt zusätzlich. Meldet ein Speicher-Plugin aktuelle
Leistungsgrenzen, begrenzen diese die Zuteilung ebenfalls. Bei gemischten Plugins
werden vor jedem Wechsel von Modus oder Richtung zunächst neutrale Grenzen auf allen
Speichern bestätigt; bei unveränderter Richtung werden Reduzierungen vor Erhöhungen gesendet;
reine PV-Plugins besitzen keine Schreibmethoden. Bei Fehlern wird die Automatik-Rückgabe
auf allen Speichern versucht. Die letzte Batterie kann entfernt werden; ohne
Speicher bleibt die Speichersteuerung unbenutzbar und die Verbindungsansicht zeigt
einen Konfigurationshinweis.

**Planungsgrenze:** Mehrere Batterien werden weiterhin als gemeinsame
EOS-Speicherressource modelliert. Unterschiedliche SoC-Stände und Leistungsgrenzen
können dazu führen, dass eine geplante Gesamtleistung nicht erreichbar ist. Dies
wird in den Verbindungen als Näherung gekennzeichnet. Die Geräteliste erzeugt
keine unabhängigen EOS-Pläne pro Batterie.

Für weitere Fahrzeuge/Wallboxen: **Fahrzeuge und Wallboxen → Hinzufügen → Plugin auswählen
→ Fahrzeugdaten und Plugin-Felder ausfüllen → bestätigen**. Für jede zusätzliche
Wallbox wiederholen. Jede Wallbox benötigt eine eigene stabile Fahrzeug-ID, eine eigene
EOS-Ressource und eigene Steuerungs- und Leistungsmessentitäten. Bis zu acht Paare
werden unterstützt. Bearbeiten und Entfernen erfolgen im gleichen Verwaltungsmenü.
Der Hausspeicher bleibt eine gemeinsame Ressource. Sobald Fahrzeugprofile angelegt sind,
werden deren Wallboxen ausschließlich im Fahrzeugmenü bearbeitet; Hardware zeigt dann
nur die gemeinsame Speicherkonfiguration.

## Fronius GEN24 direkt über Modbus TCP

Das zusätzliche Speicher-Plugin **Fronius GEN24 direct Modbus TCP** (`fronius_modbus`)
liest und schreibt direkt auf dem Wechselrichter. Die bisherige Auswahl `fronius` für
`callifo/fronius_modbus` bleibt bestehen. Keine automatische Umstellung bestehender
Installationen; die neue Auswahl bewusst in der Hardwarekonfiguration vornehmen.

Voraussetzungen am GEN24: Modbus TCP aktivieren (üblicherweise Port 502),
**Wechselrichter-Steuerung über Modbus** zulassen und die Steuerprioritäten passend
setzen. Für Netzladung zusätzlich **Batterieladung aus dem öffentlichen Netz** erlauben.
Nur eine Anwendung darf den Speicher regeln; parallele EOS-/evcc-/HA-Regler deaktivieren.
Es werden GEN24-Geräte mit SunSpec-Modellen 124 und 160 unterstützt, keine RTU-Verbindung
und keine ausschließliche 700er-Modellimplementierung.

| Feld | Bedeutung |
| --- | --- |
| `host` | Lokale IP-Adresse oder Hostname des GEN24; keine URL. |
| `port` | TCP-Port, Standard 502. |
| `unit_id` | Unit-ID, Standard 1 (GEN24-Wechselrichter); keine Broadcast-ID 0. |
| `grid_meter_enabled` | Netzanschlusszähler über den GEN24 lesen, Standard an. Nur für einen tatsächlich am Netzanschlusspunkt installierten Primärzähler verwenden. |
| `grid_meter_unit_id` | Gateway-Unit-ID dieses Zählers, Standard 200. Dies ist nicht die Wechselrichter-ID 1. |
| `grid_meter_invert` | Vorzeichen des Zählers umkehren, Standard aus; im Panel muss Bezug positiv und Einspeisung negativ sein. |
| `grid_discharge_supported` | Erzwungene Netzentladung ausdrücklich erlauben, Standard aus. Die globale Exportfreigabe gilt zusätzlich. |
| `grid_meter_host` | Optionaler Host des Zähler-Gateways; leer verwendet den Hauptwechselrichter. Kann auch ein anderer Wechselrichter der Anlage sein. |
| `grid_meter_port` | Gateway-Port; Standard 0 übernimmt den Port des Hauptwechselrichters. |
| `battery_capacity_wh` | Kapazität der Batterie am Hauptwechselrichter in Wh, passend zu ihrer SoC-Skala. Bei mehreren Batterien erforderlich; 0 bedeutet im Einzelbetrieb unverändert die Kapazität aus EOS verwenden. |
| `additional_inverters` | JSON-Objekt mit bis zu sieben zusätzlichen Wechselrichtern. Standard `{}` erhält den Einzelbetrieb. Definition siehe unten. |

Beispiel der gespeicherten Plugin-Parameter (die Einrichtung bietet einzelne Felder):

```json
{
  "host": "192.0.2.10",
  "port": 502,
  "unit_id": 1,
  "grid_meter_enabled": true,
  "grid_meter_unit_id": 200,
  "grid_meter_invert": false,
  "grid_discharge_supported": false
}
```

SoC (`ChaState`) wird einschließlich Skalierungsfaktor aus Modell 124 gelesen.
Lade- und Entladeleistung stammen aus `DCW` der Batteriekanäle 3 und 4 in Modell 160;
PV-Kanäle 1 und 2 werden nicht als Batterie ausgewertet. Modelladressen und
Kanalanordnung werden erkannt. Alle drei Werte werden bei jedem Poll neu abgefragt,
ohne gespeicherte Altwerte als aktuelle Messungen auszugeben. Fehlende Kanäle,
nicht implementierte Register oder ungültige Skalierung bleiben unbekannt; echte
Nullwerte bleiben gültig. Gültig sind Skalierungsfaktoren im SunSpec-Bereich −10 bis +10:
Der GEN24 meldet kleine DC-Leistungen, etwa nachts, zeitweise mit feinerer Skalierung
(z. B. −5). Unplausible skalierte Werte bleiben unbekannt. Verbindungs- und Protokollfehler lösen den bestehenden
Steuerfehlerpfad einschließlich Rückgabeversuch aus.

### Mehrere Wechselrichter und Batteriespeicher

`host` bezeichnet weiterhin den **Hauptwechselrichter mit Batterie**. Unter
`additional_inverters` werden weitere Geräte anhand eindeutiger Namen angegeben.
Jedes Gerät besitzt einen eigenen `host`, optional `port` (Standard 502) und
`unit_id` (Standard 1). `battery: false` ist der Standard für reine PV-Geräte;
`battery: true` verlangt zusätzlich `capacity_wh`. Bei mehreren Batterien muss
auch `battery_capacity_wh` des Hauptgeräts gesetzt sein. Maximal acht
Wechselrichter einschließlich des Hauptgeräts sind erlaubt.

Beispiel: drei Wechselrichter, davon zwei mit Batterie:

```json
{
  "host": "192.0.2.10",
  "battery_capacity_wh": 10000,
  "grid_meter_enabled": true,
  "grid_meter_unit_id": 200,
  "additional_inverters": {
    "dach": {"host": "192.0.2.11", "battery": false},
    "garage": {"host": "192.0.2.12", "battery": true, "capacity_wh": 20000}
  }
}
```

`additional_inverters` bleibt als bisheriges JSON-Format lesbar. Neue Geräte
werden stattdessen einzeln unter **Geräte → Gerät hinzufügen** eingerichtet;
die allgemeine Liste erlaubt unterschiedliche Plugins pro Gerät. Beim Speichern
wird nur die Konfiguration geprüft; es werden
keine Verbindungen oder Steuerbefehle ausgelöst. Doppelte Kombinationen aus
Host, Port und Unit-ID sind unzulässig. Unterschiedliche DNS-/IP-Aliase desselben
physischen Geräts dürfen ebenfalls nicht mehrfach eingetragen werden.

Reine PV-Wechselrichter werden ausschließlich gelesen und brauchen kein
Speichermodell 124. Die PV-Leistung stammt aus MPP1/MPP2 in Modell 160 oder,
wenn dieses fehlt, aus `DCW` des SunSpec-Wechselrichtermodells 101–103/111–113.
Vorhandene, aber ungültige MPPT-Daten werden nicht durch andere Quellen ersetzt.
Ein als PV-Gerät konfigurierter Wechselrichter mit erkennbarer Batterieaktivität
wird als unvollständige Messquelle behandelt; seine Batterie muss konfiguriert werden.
Es gelten die offiziellen [SunSpec-Invertermodelle](https://github.com/sunspec/models/tree/master/json)
und die vorhandenen Fronius-Registerkonventionen; reine 700er-Modelle bleiben ausgeschlossen.

Die gemeinsame PV-Leistung ist die Summe aller PV-Messungen. Der Hausverbrauch
ist **Summe aller AC-Wechselrichterleistungen plus vorzeichenbehafteter Netzleistung**.
Akkuentladung und Netzladung sind bereits in den AC-Leistungen enthalten. Der
gemeinsame Zähler wird pro Poll einmal gelesen; mit `grid_meter_host` und
`grid_meter_port` kann sein Gateway auf einem anderen Gerät liegen. Ein fehlender
Teilwert macht die entsprechende Summe unbekannt. Ein ausgefallenes PV-Gerät
wird nicht als 0 W bewertet; weiterhin gültige Speicherwerte bleiben verfügbar.

Mehrere Batterien bilden **einen Speicherpool mit einer EOS-Ressource**. Ihr SoC
ist nach den eingestellten Kapazitäten gewichtet; Lade- und Entladeleistung werden
summiert. Im Beispiel ergeben 20 % von 10 kWh und 80 % von 20 kWh einen gemeinsamen
SoC von 60 %. Die Gesamtleistungsgrenzen unter **Grenzen** sind Budgets für den
gesamten Pool. Sie werden zusammen mit der Summenkapazität und den SoC-Grenzen
auch bei ausgeschalteter Steuerfreigabe an die vorhandene EOS-Speicherressource
übertragen und zurückgelesen. Die Ressource muss bereits in EOS existieren.
Kapazität und Kostenerfassung verwenden dieselbe Gruppenkapazität; separate
EOS-Speicherpläne oder Kostenbestände je physischer Batterie werden nicht angelegt.
Die gemeinsamen Lade-/Entladewirkungsgrade bleiben aus EOS oder den manuellen
Bilanzparametern einstellbar. Bei unterschiedlichen Batterien sind passende
gemeinsame Wirkungsgrade als Näherung zu verwenden.

Vor Gruppenbefehlen werden alle Batterien frisch gelesen. Ladeleistung wird nach
freier Kapazität, Entladeleistung nach Energie oberhalb der SoC-Untergrenze verteilt,
jeweils begrenzt durch die Gerätereferenzleistung. Die SoC-Grenzen gelten für jede
Batterie einzeln, auch die höhere Grenze bei PV-Ladeunterstützung. Für normalen
Eigenverbrauch wird eine gemeinsame Richtung und ein gemeinsames Leistungsbudget
verwendet. Jede Hybridanlage muss für die passende Eigenverbrauchsregelung am
gemeinsamen Netzanschlusspunkt eingerichtet sein. Unabhängige parallel schreibende
Regler sind weiterhin unzulässig. Ein Ladestart mit Speicherunterstützung verlangt
genügend freigegebene Gruppenleistung vor dem Einschalten des Fahrzeugs.

Bei Richtungswechsel oder verändertem Steuerzustand werden zunächst neutrale
Grenzen auf allen Batterien bestätigt. Bei Umverteilung werden Reduzierungen vor
Erhöhungen geschrieben. Scheitert eine Gruppensteuerung, wird die Rückgabe an
Automatik auf allen Speichergeräten versucht; Fehler werden weiterhin gemeldet.
Ohne vollständigen Speicher-SoC oder Speichertelemetrie wird keine Teilgruppe als
vollständiger Speicher gesteuert. Unter **Einstellungen → Verbindungen** erscheinen
Anzahl, Kapazität und die Messwerte jedes Geräts. Die Mehrgeräte-Funktion ist mit
lokalen Modbus-TCP-Geräteemulatoren geprüft; ein Test an realer Hardware steht aus.

### Messwerte und Steuerung

Für dieses Plugin sind keine zusätzlichen HA-Sensoren, Templates oder
`select`-/`number`-Steuerentitäten erforderlich. Für den Netzanschlusswert unter
**Quellsensoren** die Netzsensor-Auswahl leeren. Ein dort ausgewählter Sensor hat
weiterhin Vorrang. Der am GEN24 angebundene Netzanschlusszähler wird über seine
Gateway-Unit-ID gelesen; SunSpec 201–203 und 211–213 werden erkannt. Fehlt der Zähler
oder ist er unerreichbar, bleibt der Netzwert unbekannt, während die verfügbaren
Speichermesswerte weiter angezeigt werden. Bei deaktivierter Zählerabfrage meldet
das Plugin Netzleistung und abgeleiteten Hausverbrauch nicht als Fähigkeiten.
Die PV-Leistung wird unabhängig davon direkt gelesen. Keine neuen
Python-Abhängigkeiten nötig. Ältere Entwicklungsversionen dieses Plugins mit
Sensorparametern bei der Einrichtung erneut auswählen bzw. die veralteten
`soc`-/`charge_power`-/`discharge_power`-Parameter entfernen.

Die drei allgemeinen Sensorfelder **PV-Leistung**, **Gesamter Hausverbrauch** und
**Netzleistung** können bei diesem Plugin gemeinsam leer bleiben:

| Leeres Sensorfeld | Wert aus `fronius_modbus` |
| --- | --- |
| `pv_entity` | Summe der PV-Leistung aller konfigurierten Wechselrichter; MPP1/MPP2 aus SunSpec 160, bei reinen PV-Geräten alternativ DCW aus dem Wechselrichtermodell. Aktuelle DC-Leistung in W, kein kumulativer kWh-Zähler. |
| `grid_entity` | AC-Wirkleistung des konfigurierten Primärzählers; Bezug positiv, Einspeisung negativ. |
| `house_entity` | Gesamter Hausverbrauch einschließlich Fahrzeugen und Wärmepumpe: Summe der AC-Leistungen aller konfigurierten Wechselrichter plus vorzeichenbehaftete Netzleistung. SunSpec 101–103 und 111–113 werden unterstützt. |

Für Netz- und Hausleistung muss die Zählerabfrage aktiviert und der Primärzähler
am Netzanschlusspunkt vorhanden sein. Die Hausbilanz setzt voraus, dass die
AC-Leistung aller konfigurierten Wechselrichter die Erzeuger am Messpunkt erfasst.
Weitere Fronius-Geräte in `additional_inverters` eintragen. Bei anderen, nicht
erfassten Erzeugern einen eigenen Hausverbrauchssensor wählen;
dieser hat weiterhin Vorrang. Akkuentladung und Netzladung sind bereits in der
AC-Leistung enthalten und werden nicht nochmals addiert oder subtrahiert.
Fehlende Teilmessungen und negative, widersprüchliche Hausbilanzen bleiben unbekannt.

Fronius meldet PV- und Batteriekanäle als **DC-Leistung**. Die Werte werden ohne
unbelegte Umrechnung in W übernommen. In einer AC-basierten Hausbilanz können
Umwandlungsverluste deshalb Abweichungen der Quellenzuordnung und Kostenbewertung
verursachen; größere Bilanzabweichungen bleiben gemäß Bilanzmodell unbekannt.
Der Hausverbrauch selbst wird aus den AC-Messwerten berechnet.
Ältere Influx-Historien der bisherigen externen Speichersensoren werden diesem
Plugin ohne deren Entitätszuordnung nicht automatisch zugerechnet. Die interne
Aufzeichnung der neuen Live-Messungen läuft regulär weiter.

Der Treiber erkennt SunSpec-Modell 124 dynamisch und prüft den Hersteller. Er liest
Referenzleistung und Skalierungsfaktoren vom Gerät. Lade-/Entladegrenzen werden
gemeinsam geschrieben und zurückgelesen; eine Registerbestätigung bestätigt den
Sollwert, nicht das Erreichen der gewünschten Leistung. Geräteschutz und Prioritäten
können die tatsächliche Leistung begrenzen. Eine fehlerhafte oder ausbleibende
Rückbestätigung wird als Steuerfehler behandelt.

Jeder Steueraufruf erneuert `InOutWRte_RvrtTms` auf 300 Sekunden. Ohne weitere
Aufrufe laufen die externen Leistungsgrenzen am Wechselrichter aus. Firmware, die
diesen Wert nicht schreiben und zurückbestätigen kann, wird nicht ohne Zeitbegrenzung
weitergesteuert. Bei normaler Rückgabe wird `StorCtl_Mod=0` bestätigt und die zuvor
gelesene Netzladefreigabe wiederhergestellt. Nach einem Prozessabbruch wird bei der
nächsten Rückgabe die externe Leistungssteuerung deaktiviert; eine vorherige
Netzladefreigabe kann dann mangels ursprünglichem Zustand nicht rekonstruiert werden.
Der Timer setzt nur die Leistungsgrenzen zurück, nicht alle sonstigen Einstellungen.

Modbus TCP bietet weder Verschlüsselung noch Anmeldung. Nur im geschützten lokalen
Netz betreiben und den Port nicht ins Internet freigeben. Die Implementierung ist
mit einem lokalen TCP-Geräteemulator getestet und läuft an einem GEN24 mit Speicher
im Dauerbetrieb. Andere Firmwarestände und Anlagen können abweichen; ein Test am
eigenen GEN24 inklusive Verbindungsausfall und Automatik-Rückgabe ist vor
unbeaufsichtigtem Betrieb erforderlich.

Referenzen: [Fronius GEN24 Modbus-Handbuch](https://manuals.fronius.com/html/4204102649/en-US.html),
[SunSpec-Modell 124](https://github.com/sunspec/models/blob/master/json/model_124.json),
[SunSpec-Modell 160](https://github.com/sunspec/models/blob/master/json/model_160.json).

## Deye SUN-12K-SG04LP3-EU direkt über Modbus

Das Plugin **Deye SUN-12K-SG04LP3-EU / Modbus TCP gateway** (`deye_modbus`)
liest den dreiphasigen 12-kW-Niedervolt-Wechselrichter lokal. Eine zusätzliche
Home-Assistant-Integration oder HA-Mess-/Steuerentitäten sind nicht erforderlich.
Benötigt wird ein **echtes Modbus-TCP↔Modbus-RTU-Gateway** zum passenden seriellen
Monitoring-Anschluss des Wechselrichters. Das Protokoll nennt 9600 Baud, 8 Datenbits,
keine Parität, 1 Stoppbit; die Gateway-Einstellung und die Geräteadresse müssen
zur tatsächlichen Wechselrichtereinstellung passen.

Die RJ45-Buchse mit Aufschrift „Modbus“ ist kein Ethernet-Anschluss. Das aktuelle
Deye-Handbuch bezeichnet sie als reserviert; ältere Handbuchstände zeigen eine
RS485-Belegung mit dem Hinweis, dass der Anschluss bei manchen Hardwareversionen
nicht nutzbar ist. Vor Beschaffung/Verdrahtung des Gateways den für die konkrete
Hardwareversion freigegebenen Monitoring-Anschluss bei Deye bestätigen lassen.
BMS-, Meter- und Parallel-Anschlüsse nicht als gleichwertige Netzwerkbuchsen behandeln.
Ein transparenter TCP-Serialserver mit unveränderten RTU-Frames ist für dieses
Plugin ebenso wenig geeignet wie ein ausschließlich Solarman-V5-fähiger Logger
auf Port 8899. Dieses Plugin implementiert standardisiertes Modbus TCP mit MBAP.
Cloud-API, Solarman-V5 und direkt angeschlossene USB-Serielladapter sind nicht enthalten.

Als ESPHome-Gateway ist die
[Modbus Bridge von rosenrot00](https://github.com/rosenrot00/esphome_modbus_bridge)
vom Protokoll her geeignet: echte MBAP↔RTU-Umsetzung, FC03/FC16, passende
Puffergrenzen sowie Erhalt von Unit- und Transaktions-ID. Geprüfter Stand:
2026.10.2 (`9119ba5b036af146eb8fb1e4a59aef29d4f63089`). Ein Test mit ESP und Deye
steht aus. [Anleitung, Verdrahtungsvoraussetzungen und ESPHome-Beispiel](deye-esphome-gateway.md).

Einrichtung: **Inbetriebnahme → Geräte → Gerät hinzufügen → Speicher /
Hybrid-Wechselrichter → Deye ...**. Für einen Deye ohne Batterie die gleichnamige
ausschließlich lesende Variante unter **PV-Wechselrichter ohne Batterie** wählen.

| Parameter | Bedeutung |
| --- | --- |
| `host` | Lokale IP / Hostname des TCP↔RTU-Gateways, nicht die Cloud-Adresse. |
| `port` | Standard-Modbus-TCP-Port, Vorgabe 502. |
| `unit_id` | Eingestellte Modbus-Adresse des Deye, Vorgabe 1. |
| `grid_meter_enabled` | Netz-/Hauswerte bereitstellen. In der Geräteliste bestimmt dies die Auswahl der gemeinsamen Netzzählerquelle. |
| `grid_meter_invert` | Vorzeichen der Netzleistung bei abweichender Messrichtung umkehren; kanonisch ist Bezug positiv. |
| `remote_control` | Speichersteuerung für nachweislich kompatible Remote-Firmware freischalten; Vorgabe **aus**, Messwerterfassung funktioniert unabhängig davon. |
| `grid_discharge_supported` | Erzwungene Batterieeinspeisung ausdrücklich erlauben, Vorgabe aus. |
| `minimum_soc`, `maximum_soc` | Zusätzliche individuelle SoC-Grenzen, Vorgabe 10 / 100 %. Die aktuellen Grenzen der Energiezentrale gelten zusätzlich, ebenso die höhere PV-Ladeuntergrenze. |

Die allgemeinen Sensorfelder für PV, Netz und Haus können leer bleiben. Ein
weiterhin ausgewählter HA-Sensor hat Vorrang. Gelesen werden SoC 588,
vorzeichenbehaftete DC-Batterieleistung 590, PV1/PV2 672/673 und die
32-Bit-Leistungen für Netz 625/690, Wechselrichter-AC 636/694 und nativen
Hausverbrauch 653/659 (jeweils Low-/High-Word). Batterieentladung ist positiv;
negative Batterieleistung wird als Ladung ausgegeben. Messwerte werden nicht aus
fehlenden Registern als 0 erfunden. Die Identifikation verlangt LV-Dreiphasentyp,
12000 W Nennleistung, zwei MPPT und höchstens einen Batterieeingang. Andere
Deye-Typen, insbesondere HP3 oder einphasige Geräte, benötigen ein eigenes Profil.

**Remote-Steuerung:** Die Firmware muss Register 1100/1101 sowie 1104/1105/1109
gemäß dem verlinkten V105-Protokoll unterstützen. Bei freigeschalteter Steuerung
wird ein 300-Sekunden-Watchdog bestätigt, Batterie-Leistungsregelung gewählt und
der Remote-Modus zuletzt aktiviert. Jeder Befehl erneuert den Watchdog.
Leistung wird mit 0,1 % der geprüften 12 kW quantisiert (12 W je Schritt), stets
zum kleineren Betrag. Negative Sollleistung lädt, positive entlädt. PV läuft bei
der gewählten Batterieseitenregelung weiter. Normale Eigenverbrauchsregelung
passt den Batteriesollwert pro Regelzyklus anhand der aktuellen Netz- und
Batterieleistung an; sofortige, unterbrechungsfreie Nullbezugsregelung ist damit
nicht garantiert. Ohne eigene Netzzählerquelle wird der gemeinsame frische Bedarf
der Energiezentrale verwendet. Netzladung/-einspeisung verwenden explizite Sollwerte.

Lade-/Entladeleistung wird durch die konfigurierten Budgets, Register 108/109
und bei Lithiumkonfiguration die BMS-Stromfreigaben 212/213 begrenzt.
Fehlende Batterietelemetrie verhindert neue Speicherbefehle. Ohne erfolgreiche
Rückbestätigung wird kein Erfolg gemeldet. Eine fremde aktive Remote-Regelung
wird nicht übernommen. Nach einem Prozessabbruch kann deshalb bis zum Ablauf des
Watchdogs eine aktive alte Remote-Regelung gemeldet werden. Die normale Rückgabe
bestätigt Remote-Modus 0; fehlgeschlagene Rückgaben bleiben sichtbar.
Es werden keine ToU-Zeitpläne, Netzstandards oder Batterie-Grundparameter geändert.
Bei älterer oder abweichender Firmware bleiben die Messwerte nutzbar, während
Remote-Schreibbefehle abgewiesen werden. Kein automatischer EEPROM-Fallback.

Die Implementierung ist mit einem lokalen Modbus-TCP-Geräteemulator, einschließlich
gemischter Deye-/Fronius-Anlagen, geprüft. Ein Test am konkreten Deye und seiner
Firmware steht aus; vor Freigabe der Remote-Steuerung sind Richtung, Skalierung,
SoC-Verhalten, Watchdog und Rückgabe am Gerät zu bestätigen.

Quellen: [Deye-Betriebshandbuch V3.3](https://www.deyeinverter.com/deyeinverter/2026/03/19/BManualSUN-5-12K-SG04LP3-EU20260319en.pdf),
[Deye-Dreiphasenprotokoll V105.4, insbesondere S. 3–5, 33–38 und 41](https://github.com/user-attachments/files/22990113/MODBUS.RTU.V105.4-20240814.pdf).

## Huawei SUN2000 mit LUNA2000 über Modbus TCP

Das Plugin **Huawei SUN2000 with LUNA2000 / Modbus TCP** (`huawei_modbus`) liest
einen Huawei-Hybridwechselrichter der Reihe SUN2000 samt LUNA2000-Akku und
Huawei-Netzzähler (z. B. DTSU666-H) lokal über den **SDongle**. Wechselrichter,
Zähler und Akku liegen in derselben Registertabelle. Deshalb gibt es ein Plugin mit
zwei Varianten:

- **Speicher / Hybrid-Wechselrichter → Huawei SUN2000 with LUNA2000** für Anlagen
  mit LUNA2000.
- **PV-Wechselrichter ohne Batterie → Huawei SUN2000 / read-only Modbus TCP** für
  einen SUN2000 ohne Akku. Diese Variante liest nur und fragt keine Akkuregister ab.

Eine zusätzliche Home-Assistant-Integration ist nicht nötig. Ein bereits gewählter
HA-Sensor hat weiterhin Vorrang.

**Voraussetzungen**

- SDongle (z. B. SDongleA-05) im lokalen Netz mit fester IP-Adresse.
- In der FusionSolar-App unter **Einstellungen → Kommunikationskonfiguration →
  Dongle-Parametereinstellungen → Modbus TCP** die Verbindung auf
  **Aktivieren (uneingeschränkt)** stellen. Mit „eingeschränkt“ lehnt der SDongle
  Schreibbefehle ab; Messwerte gehen dann weiterhin.
- Der SDongle verträgt nur wenige gleichzeitige Modbus-Verbindungen. Keine zweite
  Modbus-Integration parallel betreiben, die den Akku steuert.
- Der WLAN-Zugangspunkt des Wechselrichters (Port 6607) wird nicht unterstützt, weil
  er für Schreibbefehle eine Installateur-Anmeldung verlangt. Die Cloud-API
  (FusionSolar Northbound) ist nicht enthalten.

| Parameter | Bedeutung |
| --- | --- |
| `host` | Lokale IP / Hostname des SDongle. |
| `port` | Modbus-TCP-Port, Vorgabe 502. |
| `unit_id` | Modbus-Adresse des Wechselrichters, Vorgabe 1. Bei mehreren kaskadierten Wechselrichtern den mit Akku und Zähler wählen. |
| `grid_meter_enabled` | Netz- und Hauswerte aus dem Huawei-Netzzähler bereitstellen. In der Geräteliste bestimmt dies die Auswahl der gemeinsamen Netzzählerquelle. |
| `grid_meter_invert` | Vorzeichen der Netzleistung umkehren, wenn der Zähler andersherum eingebaut ist; kanonisch ist Bezug positiv. |
| `remote_control` | Akkusteuerung freischalten, Vorgabe **aus**. Messwerte funktionieren unabhängig davon. |
| `grid_discharge_supported` | Erzwungene Einspeisung aus dem Akku ausdrücklich erlauben, Vorgabe aus. |

**Messwerte:** Gelesen werden SoC 37760, Akkuleistung 37765 (positiv laden),
Akkustatus 37762, die PV-Strings ab 32016 (Spannung × Strom je String), die
AC-Leistung 32080 sowie Status 37100 und Wirkleistung 37113 des Netzzählers. Der
Zähler meldet Einspeisung positiv; die Energiezentrale dreht das auf Bezug positiv.
Der Hausverbrauch ist AC-Leistung plus Netzbezug. Da beide Werte nacheinander gelesen
werden, kann die Summe bei schwankender Leistung (etwa beim Laden aus dem Netz) leicht
negativ werden; bis −200 W gilt sie als 0 W. Eine stärker negative Summe wird nicht
ausgegeben und mit dem Grund `out_of_range` (Stufe `house_total`) protokolliert. Ein Akku im Status „offline“ oder
„Fehler“ liefert keinen SoC und keine Leistung. Ein offline gemeldeter oder nicht
lesbarer Zähler blendet nur Netz und Haus aus. Fehlende Werte werden nie als 0
ausgegeben. Vor dem ersten Abruf prüft das Plugin Modellname (`SUN2000…`),
Nennleistung, Stringanzahl und für den Akku das Produktmodell LUNA2000 (47000).
Bricht eine Verbindung ab, etwa nach einer Zeitüberschreitung, wiederholt es diese
Prüfung nur, wenn die letzte mehr als 15 Minuten zurückliegt; so bekommt ein
überlasteter SDongle keine zusätzlichen Anfragen. Nach dem Verbindungsaufbau
wartet es eine Sekunde, weil der Wechselrichter vorher keine Anfragen beantwortet.

**Zeitverhalten:** Der SDongle antwortet unter Last langsam und übernimmt einen
geschriebenen Wert erst nach einer Weile. Das Plugin wartet deshalb bis zu
10 Sekunden auf eine Antwort und liest einen geschriebenen Wert bis zu 15 Sekunden
lang im Sekundenabstand zurück. Ein Befehl verwendet den SoC und Akkustatus aus dem
Abruf desselben Regelzyklus und die Leistungshöchstwerte des Akkus bis zu
10 Minuten lang erneut, statt sie jedes Mal neu zu lesen. Bleibt eine Bestätigung
trotzdem kurz aus, sendet die Regelung den Befehl im nächsten Zyklus erneut (siehe
`LOGGING.md`).

**Steuerung:** Der Akku muss in der FusionSolar-App im Arbeitsmodus **Maximaler
Eigenverbrauch** laufen. In jedem anderen Modus, etwa Time-of-Use, lehnt das
Plugin Befehle ab und ändert den Modus nicht.

- **Grenzen und Entladesperre** setzen die maximale Lade- und Entladeleistung
  (47075/47077). Die Regelung auf null Netzbezug übernimmt weiterhin der
  Wechselrichter. Unveränderte Werte werden nicht erneut geschrieben.
- **Netzladung** startet eine erzwungene Ladung (47100 = 1) mit der gewünschten
  Leistung (47247) für 5 Minuten (47083). Jeder Befehl erneuert die Dauer; ohne
  Erneuerung endet die Ladung von selbst. Dafür muss in der App **Laden aus dem
  Netz** eingeschaltet sein (47087). Ist es aus, schreibt das Plugin nichts und löst
  `GridChargeUnavailable` aus; die Steuerung läuft weiter, hält den Ladestand
  (Entladesperre, PV-Laden bleibt möglich) und zeigt die Warnung
  `battery_grid_charge`.
- Verbietet der Zustand des Geräts einen Befehl, schreibt das Plugin nichts und nennt
  die Ursache als `reason`: `storage_mode` (nicht „Eigenverbrauch maximieren“),
  `forcible_foreign` (fremde erzwungene Ladung/Entladung), `telemetry_missing`
  (kein gültiger Akkuzustand), `device_identity` oder `power_limits_invalid`.
- **Netzeinspeisung** arbeitet genauso als erzwungene Entladung (47100 = 2, 47249)
  und nur mit `grid_discharge_supported`.
- Die Leistung wird auf die vom Akku gemeldeten Höchstwerte (37046/37048) begrenzt
  und auf ganze Watt abgerundet.
- Jeder Schreibbefehl wird zurückgelesen. Ohne Bestätigung innerhalb von
  15 Sekunden gilt er als fehlgeschlagen. Scheitert der Start einer erzwungenen
  Ladung, stoppt das Plugin sie.
- Eine erzwungene Ladung oder Entladung, die nicht vom Plugin stammt, wird nicht
  übernommen; Befehle werden dann abgewiesen und die Steuerung schaltet sich ab.
  Bis knapp 6 Minuten nach dem letzten eigenen Start (5 Minuten Laufzeit plus
  Bestätigungszeit) gilt eine aktive erzwungene Ladung oder Entladung als eigene:
  Der SDongle übernimmt einen Start mitunter erst nach Ablauf der Bestätigung. Sie
  wird dann wie eine eigene erneuert oder beendet. Nach einem Neustart von Home
  Assistant kennt das Plugin seine eigene, noch laufende nicht mehr; Befehle
  werden abgewiesen, bis sie nach höchstens 5 Minuten endet.

**Rückgabe:** Eine eigene erzwungene Ladung oder Entladung wird beendet, und die
maximale Lade- und Entladeleistung werden auf die Höchstwerte des Akkus
zurückgesetzt. Das geschieht auch, wenn nach einem Neustart noch eine Grenze von
0 W stehen geblieben ist. Andere Werte, die nicht vom Plugin stammen, bleiben
unverändert. Die Leistungsgrenzen sind dauerhafte Einstellungen ohne Watchdog:
Bricht Home Assistant ab, bleiben sie bis zur nächsten Rückgabe oder bis zur
Änderung in der App bestehen. Arbeitsmodus, Time-of-Use-Zeitpläne,
Backup-SoC und Netzparameter ändert das Plugin nicht.

Die Implementierung ist mit einem lokalen Modbus-TCP-Geräteemulator geprüft. Ein
Test an einem echten SUN2000 mit LUNA2000 steht aus. Vor dem Einschalten der
Steuerung sind Vorzeichen, erzwungene Ladung und deren Dauer sowie die Rückgabe
am Gerät zu bestätigen.

Quelle: Huawei, „Solar Inverter Modbus Interface Definitions“ (SUN2000).

## go-e Charger direkt über die lokale HTTP-API v2

Das Plugin **go-e Charger – lokale HTTP-API v2** (`goe_http_v2`) steuert einen
lokal erreichbaren go-e Charger über `/api/status` und `/api/set`. Die API-Version
steht ausdrücklich im auswählbaren Namen. Benötigt werden die in der go-e-App
freigeschaltete **lokale HTTP-API v2** und Firmware **051.4 oder neuer** für das
verwendete CSV-Statusfilterformat. Ältere Geräte mit ausschließlich HTTP-API v1
benötigen ein anderes Plugin. Cloud-API und Cloud-Token werden nicht verwendet.

Einrichtung: **Inbetriebnahme → Geräte → Gerät hinzufügen → Wallbox mit
Fahrzeug → go-e Charger – lokale HTTP-API v2**. Danach Fahrzeugdaten und
Plugin-Felder ausfüllen. Mehrere go-e Charger können als getrennte Fahrzeuge mit
eigenen URLs und EOS-Ressourcen angelegt werden.

| Parameter | Bedeutung |
| --- | --- |
| `url` | Lokale Basisadresse, z. B. `http://192.168.1.50`, ohne `/api`, Pfad, Zugangsdaten oder Cloud-Token. |
| `phase_switching` | 1-/3-Phasenumschaltung für unterstützte Hardware ausdrücklich freigeben; Vorgabe aus. Verfügbarkeit wird zusätzlich aus API-Messungen und Phasensteuerung geprüft. |
| `nominal_voltage` | Nennspannung zwischen Phase und Neutralleiter für die EOS-Leistungsrechnung, Vorgabe 230 V. Keine schwankenden Momentanwerte als neue Gerätenennleistung synchronisieren. |
| `simulate_unplugging` | Ausstecken simulieren, wenn ein freigegebenes Fahrzeug nach einer Ladepause nicht weiterlädt; Vorgabe aus. Siehe unten. |

Eine separate go-e-Integration und Sensoren/Steuerentitäten für Ladeleistung,
Strom, Ladefreigabe und Phasen sind nicht erforderlich. Der Fahrzeug-SoC wird
von diesen Basis-API-Feldern nicht geliefert und muss bei Bedarf aus einer eigenen
Fahrzeugquelle kommen. Die bestehende UI zeigt eine fehlende SoC-Quelle an.

`nrg[11]` wird gemäß API-v2-Format als **Watt** gelesen; es erfolgt keine
API-v1-Skalierung. `car` unterscheidet kein Fahrzeug, verbunden/wartend,
ladend und Fehler. Ein abgeschlossenes Laden (`car=4`) bedeutet weiterhin ein
angeschlossenes Fahrzeug. `err` wird zusätzlich ausgewertet. Fehlende oder ungültige
Messwerte bleiben unbekannt, insbesondere wird ein ausgefallener Charger nicht
als 0 W verbucht. Als optionaler Ladepunkt wird er bei Ausfall oder fehlendem Auto
für die EOS-Ladeplanung inaktiv behandelt.

Maximalstrom entsteht konservativ aus `var` (11 kW / 16 A oder 22 kW / 32 A),
`ama`, angeschlossenem Typ-2-Kabel `cbl` und Adapterkennung `adi`.
Phasenverfügbarkeit wird aus `pha` beziehungsweise den vorhandenen Spannungen
bestimmt; `psm`, `pnp` und gegebenenfalls `fsp` liefern Phasenmodus/-rückmeldung.
Ohne zuverlässige Grenzen wird kein Ladeprofil erfunden. Die gemeinsame Regelung
arbeitet mit **6 A Mindeststrom**; `mca` muss deshalb 6 melden. Bei fehlendem oder
abweichendem Mindeststrom bleiben Messwerte sichtbar, der Ladestart wird blockiert.
Die zusätzliche Maximalstromgrenze des Fahrzeugs in der Energiezentrale gilt weiter.
Diese Daten beschreiben die Ladestation, nicht automatisch die maximale Ladeleistung
des fahrzeugeigenen Ladegeräts.

Steuerung erfolgt ausschließlich über `amp` (ganze Ampere), `frc=1` (Pause),
`frc=2` (Freigabe) und bei aktivierter Phasenumschaltung `psm=1`/`2` (1-/3-phasig).
Schreiben verlangt sowohl eine positive API-Antwort als auch passende zurückgelesene
Werte. Die go-e-Ladelogik aktualisiert ihre Ergebnisse etwa einmal pro Sekunde;
das Plugin wartet begrenzt auf die Bestätigung. Jede HTTP-Anfrage endet spätestens
2 Sekunden nach ihrer Inaktivitätsfrist (normal 3 Sekunden), auch wenn das Gerät
Antwortdaten nur tröpfchenweise sendet. Eine noch offene abgebrochene Anfrage lässt
weitere Abfragen an dieses Gerät sofort scheitern; ein Stoppbefehl (`frc=1`) wird
trotzdem gesendet. Vor dem Einschalten werden
Kabel-/Adaptergrenzen, Fahrzeuganwesenheit und Phasen erneut geprüft. Strom wird
vor Freigabe gesetzt. Eine fehlgeschlagene Vorgabe löst einen bestätigten
Pauseversuch aus; nicht bestätigte Pausen bleiben Steuerfehler. Ein Lesefehler allein
stoppt die Wallbox nicht: Scheitert die Statusabfrage vor einer Vorgabe oder fehlt
darin die Leistung, sendet das Plugin nichts, und die Regelung behält bis zu 120
Sekunden den zuletzt bestätigten Befehl (siehe [LOGGING.md](LOGGING.md)). Eine schnell
fehlgeschlagene oder unvollständige Statusabfrage wird einmal sofort wiederholt, eine
Zeitüberschreitung nicht. Eine leicht negative Gesamtleistung bis −50 W gilt als 0 W.

Die Phasenumschaltung pausiert zuerst, verlangt danach zwei frische stromfreie
Messungen mit mindestens drei Sekunden Abstand und prüft neben höchstens 30 W
auch maximal 0,2 A je Phase. Anschließend wird die Einstellung geschrieben und
auf die Phasenrückmeldung gewartet, bevor wieder geladen werden darf. Eine offene
Umschaltung blockiert den Ladestart; fehlende Bestätigung wird nach 45 Sekunden als
Fehler gemeldet. Ein zweiphasiger Netzanschluss wird vom 1-/3-Phasenmodell nicht
als vollständige Ladequelle behandelt. Bei deaktivierter automatischer Umschaltung
einen passenden festen Phasenmodus in der go-e-App einstellen.

Manche Fahrzeuge beenden ihren Ladevorgang, sobald die Wallbox pausiert, melden
danach „fertig“ (`car=4`) oder warten ohne Stromanforderung (`car=3`) und laden erst
nach erneutem Einstecken wieder, obwohl die Wallbox freigibt. Mit
`simulate_unplugging` erkennt das Plugin diesen Zustand: Die Energiezentrale will
laden, die Freigabe ist bestätigt (`frc=2`, `alw`), der go-e meldet `car=3` oder
`car=4` und höchstens 30 W, und das hält 60 Sekunden ohne Unterbrechung an. Dann
schaltet es die go-e-Einstellung „Ausstecken immer simulieren“ (`sua`) ein, falls sie
noch aus ist, und startet den Ladevorgang mit bestätigter Pause und Freigabe neu
(`frc=1`, `frc=2`). Dabei simuliert der go-e das Aus- und Einstecken. Die Einstellung
bleibt danach eingeschaltet. Je Fahrzeugsitzung erfolgen höchstens zwei Versuche,
jeweils nach einer weiteren Minute ohne Leistung. Die Zählung beginnt erst neu, wenn
das Fahrzeug abgesteckt wird oder mindestens 60 Sekunden lang mit mehr als 30 W lädt.
Meldet der go-e nach einem Neustart nur kurz „lädt“ und danach wieder „fertig“, zählt
das nicht als neuer Ladevorgang. Wie bei
evcc hängen manche Fahrzeuge nach einer Phasenumschaltung; nach einer bestätigten
Umschaltung ist deshalb ein weiterer Versuch möglich. Ein fehlgeschlagener Versuch
endet wie jede fehlgeschlagene Vorgabe mit einem bestätigten Pauseversuch. Jeder
Versuch steht als INFO-Eintrag `go-e simulated unplugging` mit Versuchsnummer und
Fahrzeugzustand im Log. Ein tatsächlich volles Fahrzeug meldet nach den Neustarts
weiter „fertig“; weitere Versuche folgen nicht.
Nach einer Freigabe (`frc=2`) kann der go-e das Laden aus eigenem, zeitlich
begrenztem Grund noch zurückhalten und antwortet dabei mitunter langsam
(`modelStatus` 22 Ausstecken simulieren, 23 Phasenumschaltung, 24 Mindestpause
`mcpd`, 29 Wiederzuschaltverzögerung). Eine Freigabe gilt in diesen Zuständen als
bestätigt; die Bestätigung einer Freigabe wartet bis zu 10 Sekunden und wiederholt
dabei langsame Statusabfragen. Wartet der go-e auf eine Zugangskontrolle
(`modelStatus` 2), bleibt die Freigabe unbestätigt. Ein Stopp (`frc=1`) wird durch
keinen dieser Zustände bestätigt.

Lädt ein freigegebenes Fahrzeug nicht, liefert das Plugin über `idle_reason()` die
Begründung des go-e als feste Ursache für den Hinweis „Fahrzeug lädt trotz Freigabe
nicht“, etwa `access_control`, `load_management`, `min_pause`, `vehicle_complete`
oder `vehicle_waiting`. Die Simulation wirkt über das Steuersignal des Ladesteckers. Ein Gerät,
das dieses Signal nicht auswertet, etwa ein eigenes Ladegerät an einem Adapter,
erkennt dadurch kein Ab- und Anstecken.

Die Energiezentrale verwendet eine erzwungene Freigabe (`frc=2`), die native
Ladezeitpläne übersteuern kann. Für denselben Ladepunkt nur einen schreibenden
Energieregler verwenden. Die lokale API im geschützten LAN betreiben;
keine Internet-Portweiterleitung einrichten. Außer der ausdrücklich aktivierten
Einstellung `sua` (siehe oben) verändert das Plugin keine Gerätekonfiguration, insbesondere keine WLAN-,
RFID-, Cloud- oder Sicherheitskonfiguration und umgeht keine elektrischen
Schutzfunktionen der Wallbox.

Lädt ein freigegebenes Fahrzeug nicht, zeigt die eigene Begründung der Wallbox
(`modelStatus`) den Grund, etwa Zugangskontrolle, Lastmanagement oder ein anderer
Regler. Das Plugin protokolliert jede Änderung dieser Werte als INFO-Eintrag
`go-e charger status` und legt den letzten Stand in den Diagnosedaten unter
`wallbox_status` ab (siehe [LOGGING.md](LOGGING.md)).

Getestet mit lokalem HTTP-Geräteemulator und den nativen HA-Konfigurationsformularen.
Ein Test mit realem go-e Charger und konkreter Firmware steht aus.

Quellen: [Hersteller: lokale HTTP-API v2](https://github.com/goecharger/go-eCharger-API-v2/blob/main/http-en.md),
[API-Felder](https://github.com/goecharger/go-eCharger-API-v2/blob/main/API_KEYS_FIRMWARE/apikeys-en.md),
[Phasensteuerung `psm`](https://github.com/goecharger/go-eCharger-API-v2/blob/main/modbus-en.md),
[Aktualisierung der Ladelogik](https://github.com/goecharger/go-eCharger-API-v2/blob/main/introduction-en.md).

## NRGkick Gen2 direkt über die lokale JSON-API

Das Wallbox-Plugin **NRGkick Gen2 local JSON API** (`nrgkick_local`) benötigt keine
zusätzliche NRGkick-Integration und keine HA-Mess- oder Steuerentitäten. Das bisherige
Plugin `nrgkick` bleibt für bestehende HA-Entitäten erhalten. Die Einrichtung erfolgt
unter **Konfigurieren → Hardware** oder im Plugin-Schritt eines Fahrzeugs unter
**Fahrzeuge und Wallboxen**. Vorher die lokale JSON-API in der NRGkick-App aktivieren.
Unterstützt wird die dokumentierte Gen2-API, nicht die ältere Gen1-Anbindung.

| Feld | Bedeutung |
| --- | --- |
| `url` | Lokale API-Basisadresse, z. B. `http://192.0.2.20`; optional mit Port. Keine Zugangsdaten, API-Pfade oder Query-Parameter in die URL eintragen. |
| `phase_switching` | Standard aus. Nur aktivieren, wenn die Phasenumschaltung in der NRGkick-App eingeschaltet und am Gerät unterstützt ist. Einphasige Adapter/Netzanschlüsse deaktivieren diese Fähigkeit zur Laufzeit. Die NRGkick meldet eine neue Phasenzahl erst einige Sekunden nach dem Befehl; der Wechsel gilt als bestätigt, sobald die pausierte, leistungslose Box die angeforderte Phasenzahl meldet, spätestens nach 45 s sonst als Fehler. Bis dahin wird kein Ladestrom freigegeben. |
| `username` | Optionaler Benutzername der in der NRGkick-App eingerichteten Basic-Auth-Anmeldung. |
| `password_env` | Optionaler Name einer Umgebungsvariable mit dem API-Passwort im Home-Assistant-Core-Prozess; gemeinsam mit `username` konfigurieren. |

```json
{
  "url": "http://192.0.2.20",
  "phase_switching": false,
  "username": "",
  "password_env": ""
}
```

Bei aktivierter Anmeldung beispielsweise `username: "local"` und
`password_env: "NRGKICK_API_PASSWORD"` eintragen. Die Variable vor dem Start des
HA-Core-Prozesses bereitstellen; eine Variable nur in einem separaten Add-on genügt
nicht. Das Passwort wird erst für die Anfrage gelesen und nicht als Plugin-Parameter
gespeichert. Konfiguration und Diagnosen enthalten keine Passwortkopie. HTTP Basic
Auth verschlüsselt die Übertragung nicht; die API ausschließlich im geschützten
lokalen Netz betreiben. HTTPS wird mit Zertifikatsprüfung verwendet, sofern am
Gerät verfügbar. Weiterleitungen und Umgebungs-Proxys werden nicht benutzt.

`/info` liefert Geräte-/Adaptergrenzen und die angeschlossenen Phasen; `/values`
liefert aktuelle Gesamtwirkleistung und Gerätestatus; `/control` liefert die
eingestellten Ladeparameter. Es werden frische Abfragen ohne alten Messwertcache
verwendet. Fehlende, fehlerhafte oder ungültige Daten bleiben unbekannt. Eine leicht
negative Gesamtwirkleistung bis −100 W, wie sie die NRGkick in den ersten Sekunden eines
Ladevorgangs meldet, gilt als 0 W. Beim Laden zählt die Phasenzahl der geschlossenen
Relais (`relay_state`); sind beim Start oder Ende noch alle Relais offen, gilt die
eingestellte Phasenzahl. Die gültige
Maximalstromstärke ist durch Gerät und Adapter begrenzt und wird vor Ladebefehlen
erneut geprüft. Der Regler berücksichtigt zusätzlich die eigenen technischen
Grenzen und die gemeinsame Netzanschlussleistung. Stromvorgaben erfolgen in 0,1 A.

Die maximale nutzbare Phasenzahl ergibt sich aus `connector.phase_count`, den
erkannten `grid.phases` und der erlaubten Phaseneinstellung. Die Ladeleistung
wird aus Phasenzahl, `grid.voltage` und dem kleinsten Wert von Geräte-, Adapter-
und konfigurierter Stromgrenze berechnet. Beispielsweise ergibt ein einphasiger
10-A-Adapter bei 230 V höchstens 2.300 W. Das Plugin meldet diese Grenzen im
Status. EOS erhält `max_charge_power_w`, `min_charge_power_w` und passende
`charge_rates`; ein eigenes Feld für maximale Phasenzahl bietet das geprüfte
EOS-Schema nicht. Die Synchronisierung liest die EOS-Konfiguration zurück,
erhält andere Fahrzeuge und läuft in Home Assistant im Hintergrund. Neue
EOS-Ladepläne werden erst nach Bestätigung der Grenzen verwendet.

Bei abgestecktem Fahrzeug oder nicht erreichbarem NRGkick bleibt das Fahrzeug
in der Ansicht ausgegraut. EOS erhält `charge_rates: [0.0]` und gelöschte
Ladeziele, während die erforderliche positive Leistungsgrenze erhalten bleibt.
Der gespeicherte Zeitplan bleibt lokal erhalten und wird beim Wiederverbinden
mit den dann aktuellen Anschlussgrenzen wiederhergestellt. Dafür muss das
Fahrzeug bereits als eigene Ressource in EOS konfiguriert sein. Fehler dieser
Wallbox schalten Speicherregelung und andere erreichbare Fahrzeuge nicht ab.
Ein frischer gemeinsamer Netzleistungsmesswert und konservative Reservierungen
begrenzen weiterhin die Gesamtlast. Fehlende Fahrzeugleistung bleibt für die
Bilanz unbekannt und wird nicht als gemessener Nullverbrauch gespeichert.

Jeder Schreibaufruf wird durch einen separaten Leseaufruf auf `/control` bestätigt.
Zum Start wird zuerst der Strom bestätigt und erst danach eine bestehende Pause
aufgehoben. Vorhandene Energie-Limits oder andere NRGkick-Einstellungen werden
nicht gelöscht. `charge_permitted` und Gerätefehler werden gelesen; das Plugin
umgeht keine Schutzfunktionen des NRGkick. Fehler-/RCD-Zustände verhindern neue
Ladefreigaben. Auch bei ausgefallener Messwertabfrage wird beim Stoppen eine
unabhängige, bestätigte Pause über `/control` versucht.
Jede Anfrage hat neben 3 Sekunden Inaktivitätsfrist eine Gesamtfrist von
5 Sekunden, auch bei langsam tröpfelnden Antworten. Solange eine abgebrochene
Anfrage noch offen ist, scheitern weitere Abfragen an dasselbe Gerät sofort als
Gerätefehler; Abfragen, Ausschalten und das Entladen der Integration werden dadurch nicht blockiert.
Ein Stoppbefehl wird trotzdem gesendet; dafür ist eine zusätzliche Anfrage reserviert.

Die optionale Phasenumschaltung verwendet nur 1 und 3 Phasen. Sie pausiert zuerst,
wartet auf zwei neue Nullleistungsmessungen mit mindestens drei Sekunden Abstand,
schreibt dann die Phaseneinstellung und wartet auf deren erneute Rückmeldung.
Die dokumentierte Einstellung ist eine maximale Phasenanzahl; bei geöffneten
Relais wird diese bestätigte Vorgabe angezeigt, beim Laden die Relaisrückmeldung.
Eine unbestätigte Umschaltung führt nach 45 Sekunden zu einem Steuerfehler.

Für mehrere Fahrzeuge jeden physischen NRGkick genau einmal zuordnen. Identische
Adressen einschließlich normalisierter Standardports werden zurückgewiesen;
unterschiedliche Hostnamen/IP-Aliase desselben Geräts nicht parallel verwenden.
Die Leistungsreservierung benötigt keine HA-Steuerentitäten und berücksichtigt
auch bereits freigegebene Geräte, deren Leistungsaufnahme noch nicht gemeldet ist.
Der Fahrzeug-SoC kommt weiterhin aus einer eigenen Fahrzeugdatenquelle: Die
NRGkick-API liefert keinen Fahrzeug-Akkuladestand. Verbrauch und Kosten werden aus
der API-Leistung in der bestehenden Bilanz erfasst.

Die dokumentierte API bietet keinen Lade-Watchdog. Bei vollständigem Netzausfall
kann ein Ladestopp nicht bestätigt oder garantiert werden; ein fehlgeschlagener
Stop bleibt als eigener Hinweis sichtbar und wird bei aktiver Regelung erneut
versucht. Ein Kommunikationsausfall kann auch ein weiterhin ladendes Gerät
betreffen. Getestet wird gegen einen
lokalen HTTP-Geräteemulator; an einem NRGkick Gen2 läuft das Plugin im Dauerbetrieb.
Andere Firmwarestände können abweichen. Vor unbeaufsichtigtem Betrieb am eigenen Gerät
Ladestopp, Stromgrenzen und gegebenenfalls Phasenumschaltung prüfen.

Quelle: [Offizielle NRGkick-Gen2-API-Dokumentation](https://nrgkick.com/wp-content/uploads/local_api_docu_simulate-1.html).

## OCPP 1.6J direkt anbinden

Das Plugin **OCPP 1.6J – direct connection** (`ocpp`) ist selbst der zentrale
OCPP-Server. Die Wallbox verbindet sich direkt; es sind keine HA-Steuerentitäten
und keine zusätzliche OCPP-Integration erforderlich. Unterstützt wird **OCPP
1.6J** über WebSocket mit Smart Charging. OCPP 2.x, Abrechnung, RFID-Verwaltung und
automatische Phasenumschaltung sind nicht enthalten. Den Fahrzeug-SoC weiterhin über
die Fahrzeugdatenquelle konfigurieren.

### Einrichtung

1. Ein eigenes Passwort mit 16–200 Zeichen wählen und im Plugin-Feld
   **OCPP-Passwort** hinterlegen. Es wird in der HA-Konfiguration gespeichert,
   aber nie als Vorgabewert an den Dialog zurückgegeben; beim Bearbeiten erneut
   eingeben. Alternativ das Passwortfeld leer lassen und in der HA-Prozessumgebung
   die Variable `EOS_OCPP_PASSWORD` setzen; der Variablenname ist konfigurierbar.
   Ein Eintrag in `secrets.yaml` legt keine Prozessumgebungsvariable an.
2. Unter **Fahrzeuge und Wallboxen** das Plugin `ocpp` auswählen. Als
   **Lokale HA-IP-Adresse** die lokale Schnittstellenadresse des HA-Rechners
   eintragen; der Standard `127.0.0.1` erlaubt nur lokale Verbindungen. Den
   Port, standardmäßig 9000, vom Wallbox-Netz aus erreichbar machen. Bei Containern
   auch den Port veröffentlichen oder Host-Netzwerk verwenden.
3. Die **Ladepunktkennung**, beispielsweise `wallbox`, in Wallbox und Plugin
   identisch konfigurieren. Die vollständige Serveradresse lautet beispielsweise
   `ws://<HA-IP>:9000/wallbox`. Wenn die Wallbox ihre Kennung selbst an die
   Basisadresse anhängt, nur `ws://<HA-IP>:9000` als Basis eintragen.
4. In der Wallbox OCPP 1.6J und HTTP-Basic-Anmeldung (OCPP-Sicherheitsprofil 1)
   mit Benutzername `wallbox` (der Ladepunktkennung) und dem Passwort aus Schritt 1
   einstellen. Wallboxen ohne diese Anmeldung werden nicht unterstützt.
5. Anschluss-ID, tatsächlich genutzte Phasen (1 oder 3) und die maximal erlaubte
   Stromstärke passend zum Gerät/Fahrzeug eintragen. Pro Ladepunkt wird genau ein
   Anschluss geregelt. Jede weitere Wallbox benötigt einen eigenen Port; identische
   Listener werden in derselben Fahrzeugliste zurückgewiesen. Den gleichen Port
   nicht parallel mit einem anderen OCPP-Server verwenden.

Für **WSS/TLS** beide optionalen Felder `tls_cert` und `tls_key` auf im
HA-Prozess lesbare Zertifikat-/Schlüsseldateien setzen; die Wallbox muss der
Zertifikatskette vertrauen. Der Schlüssel muss ohne interaktive Passworteingabe
lesbar sein; verschlüsselte Schlüssel werden abgewiesen. Die Adresse beginnt
dann mit `wss://`. Mit `ws://` werden Zugangsdaten unverschlüsselt übertragen;
dies ist nur für ein entsprechend geschütztes lokales Netz vorgesehen. Den
OCPP-Port nicht öffentlich freigeben.

### Automatische Einrichtung der Wallbox

Nach jeder Verbindung und jedem Neustart der Wallbox fragt das Plugin deren
Konfiguration ab (`GetConfiguration`): höchste erlaubte Profilebene
(`ChargeProfileMaxStackLevel`), erlaubte Einheit für Ladeprofile (Ampere oder Watt),
unterstützte Funktionsprofile (Smart Charging, Remote Trigger) und die eingestellten
Messwerte. Ladeprofile verwenden danach die höchste erlaubte Ebene, damit
voreingestellte Profile des Herstellers sie nicht überstimmen, und Watt, wenn die
Wallbox keine Ampere-Profile annimmt. Meldet die Wallbox kein Smart Charging, steht
eine Warnung im Log.

Mit **Messwerte in der Wallbox automatisch einrichten** (Standard: an) stellt das
Plugin `MeterValuesSampledData` auf `Power.Active.Import,Current.Offered`, falls die
Wallbox noch keine Wirkleistung meldet, und `MeterValueSampleInterval` auf
10 Sekunden, falls kein Intervall bis 30 Sekunden eingestellt ist. Vorhandene
passende Einstellungen bleiben unverändert. Ist die Option aus, die Wallbox selbst
so einstellen, dass sie mindestens alle 30 Sekunden `Power.Active.Import` in W oder kW
meldet. Unterstützt die Wallbox Remote Trigger, fordert das Plugin Status und
Messwerte nach der Einrichtung und immer dann an, wenn 30 Sekunden lang keine
Messwerte eingetroffen sind. Ergebnis und Einstellungen stehen als INFO-Eintrag
`OCPP charge point setup` im Log und in den Plugin-Diagnosedaten (Hersteller und
Modell der Wallbox, ohne Seriennummer).

### Laden, Pausieren und Messwerte

Die Energiezentrale regelt über ein Standard-Ladeprofil des Anschlusses
(`TxDefaultProfile`): Laden setzt den Zielstrom, **Pausieren setzt 0 A**. Ein
laufender Ladevorgang bleibt dabei geöffnet; Fahrzeuge, die nach dem Ende eines
Ladevorgangs nicht von selbst weiterladen, bleiben so in ihrer Sitzung. Meldet die
Wallbox ein angeschlossenes Fahrzeug, das auf eine Freigabe wartet (`Preparing`
ohne Ladevorgang), startet das Plugin den Ladevorgang mit `RemoteStartTransaction`
und der **Autorisierungskennung für den Fernstart** (Standard `EOS`); der Start gilt
erst mit der zugehörigen `StartTransaction` als bestätigt. Ladevorgänge, die die
Wallbox selbst startet (RFID-Karte, freies Laden), nimmt das Plugin an und regelt
sie ebenfalls über das Ladeprofil. Die Energiezentrale übernimmt keine
Zugangskontrolle; diese bleibt Aufgabe der Wallbox.

Jeder Befehl gilt erst mit `Accepted` der Wallbox als bestätigt; Protokollantworten
werden bis zu acht Sekunden abgewartet. Ablehnungen, Zeitüberschreitungen und ein
nicht bestätigter Start bleiben als Fehler sichtbar. Ein OCPP-`Accepted` ist keine
unabhängige elektrische Messbestätigung. Positive Ladeströme werden nur bei gesundem
Status und frischen Messwerten gesendet; 0 A ist immer möglich. Ein laufendes Profil
wird bei unveränderter Vorgabe spätestens nach 30 Sekunden erneuert, solange gültige
Messwerte vorliegen. Bleibt die Erneuerung aus, fällt der Strom nach **180 Sekunden
auf 0 A**; diese Rücknahme setzt eine korrekte Smart-Charging-Umsetzung der Wallbox
voraus. Ladeprofile beginnen eine Minute vor der aktuellen Zeit, damit eine leicht
nachgehende Uhr der Wallbox sie trotzdem sofort anwendet. Pausiert die
Energiezentrale die Wallbox und gibt die Steuerung ab, bleibt das 0-A-Profil
bestehen; zum Laden ohne Energiezentrale das Profil in der Wallbox entfernen oder
die Steuerung wieder übernehmen.

Das Alter von Messwerten bemisst das Plugin an der eigenen Empfangszeit, nicht an der
Uhr der Wallbox; ab 120 Sekunden sind Leistungswerte ungültig. Den Zeitstempel der
Wallbox nutzt es nur zur Reihenfolge, Momentaufnahmen zu Beginn und Ende eines
Ladevorgangs werden für die Leistung ignoriert. Eine Gesamtleistung hat Vorrang vor
Phasenwerten; Phasenwerte werden nur als vollständiger Satz für die konfigurierte
Phasenzahl summiert. Ohne Ladevorgang meldet ein freier oder wartender Anschluss
0 W. Meldet die Wallbox `Available` (abgesteckt), gilt ein gemerkter Ladevorgang
als beendet, auch ohne `StopTransaction`. Nach einem Neustart der Wallbox
entscheidet der erste eindeutige Status: `Preparing` beendet einen gemerkten
Ladevorgang, `Charging` oder eine Ladepause behält ihn. Nach einem Neustart der
Energiezentrale wird ein laufender Ladevorgang aus `MeterValues.transactionId`
wiedererkannt.

Lädt ein freigegebenes Fahrzeug nicht, liefert `idle_reason()` die Ursache aus dem
OCPP-Status für den Hinweis „Fahrzeug lädt trotz Freigabe nicht“: `access_control`
(wartet auf Freigabe), `vehicle_waiting` (`SuspendedEV`), `charger_logic`
(`SuspendedEVSE`), `vehicle_complete` (`Finishing`, erneut einstecken) oder
`charger_error`.

Netzwerk und Protokollverarbeitung laufen in einem eigenen Hintergrundthread;
Steuerbefehle bleiben im serialisierten Backend. Nach bestätigter Rückgabe beim
Entladen/HA-Stopp wird der Listener geschlossen. Bei unbestätigter Rückgabe bleibt
sie sichtbar und die Integration zum erneuten Pausieren verfügbar.
Protokoll-Rohdaten, Passwörter und RFID-/Transaktionskennungen werden nicht geloggt.

Geprüft mit einem lokalen OCPP-Ladepunktsimulator; eine Freigabe an realer
Wallbox-Hardware steht noch aus. Grundlage sind die
[OCPP-Python-Bibliothek](https://github.com/mobilityhouse/ocpp) und ihre
[OCPP-1.6-Schemas](https://github.com/mobilityhouse/ocpp/tree/master/ocpp/v16/schemas).
Die Laufzeitabhängigkeit `ocpp` (ab 2.1.0, unter 3) wird von Home Assistant
installiert; `aiohttp` stellt Home Assistant bereits bereit.

## Generische HA-Wallbox

Das Plugin `generic` bindet native HA-Entitäten oder Helfer an:

| Feld | Zulässige Entitäten / Bedeutung |
| --- | --- |
| `power` | `sensor`, tatsächliche Leistung in W oder kW. |
| `status` | Optionaler `sensor`/`input_select`; `status_map` bildet Gerätestatus auf den Vertrag ab. |
| `plugged` | Optionaler `binary_sensor`/`input_boolean`; an/aus. Status oder Steckerkennung ist erforderlich. |
| `enable` | Optional. `switch`/`input_boolean`, Ladefreigabe. |
| `current` | Optional. `number`/`input_number`, Sollstrom in A mit `step` und `max`; z. B. 0,1 A. |
| `phases` | Optional. Steuerung über `number`/`input_number`/`select`/`input_select`. Ohne Umschaltung ist auch ein `sensor` möglich. Werte 1 oder 3. |
| `phase_feedback` | Tatsächliche Phasenanzahl aus `sensor`/`number`/`select`. Bei Phasen-Helfern und aktivierter Umschaltung erforderlich. |
| `phase_switching` | Gibt die tatsächlich vorhandene Fähigkeit an. Bei `false` fordert der Regler keinen Phasenwechsel an. |
| `status_map` | JSON-Objekt: gemeldeter Status → `connected`, `charging`, `wakeup`, `disconnected`, `unknown`, `unavailable` oder `error`. Groß-/Kleinschreibung der Eingänge wird normalisiert. |

`enable`, `current` und `phases` gehören zusammen: alle drei oder keines. Ohne sie wird
die Wallbox nur gemessen und angezeigt (`WallboxFeatures.control` ist `False`): EOS plant
das Fahrzeug, der Steuerungsschalter des Fahrzeugs wird nicht angelegt, und das Plugin
sendet keine Befehle. `charging` kommt dann allein aus der gemessenen Leistung.

Bei reiner Steckerkennung wird `charging` aus Ladefreigabe und gemessener Leistung
abgeleitet. Ein Stopp gilt erst als erfolgreich, wenn `enable` den Zustand `off`
meldet. Bei nicht verfügbarer oder fehlender Ladefreigabe wird der Stopp trotzdem
angefordert; ohne Bestätigung bleibt er ein sichtbarer Fehler. Ist die Wallbox
dabei nicht erreichbar, wird der Stopp in jedem Zyklus wiederholt, ohne die
Steuerung auszuschalten; eine erreichbare Wallbox ohne Stoppbestätigung bleibt ein
Steuerfehler. Bei Helfern müssen eigene HA-Automationen die Befehle zur Hardware
weitergeben. Die Messsensoren müssen echte Rückmeldungen liefern. Die Rückmeldung
eines Helfers bestätigt nur dessen Zustand, nicht den Zustand der Hardware.
Der Phasenwechsel wartet weiterhin auf deaktivierte Ladung, neue Nullleistungsmessungen
und die tatsächliche Rückmeldung der Phasenanzahl. Eine Einstellung ohne Umschaltfähigkeit
bleibt bei der vorhandenen Phasenanzahl, auch wenn die globale Phasenautomatik aktiviert ist.

Beispiel für eine Wallbox mit fester Phasenanzahl:

```json
{
  "power": "sensor.meine_wallbox_leistung",
  "plugged": "binary_sensor.meine_wallbox_eingesteckt",
  "enable": "input_boolean.eos_wallbox_laden",
  "current": "input_number.eos_wallbox_strom",
  "phases": "sensor.meine_wallbox_phasen",
  "phase_switching": false
}
```

## Schaltbare Steckdose (Ein/Aus, fester Ladestrom)

Für ein mobiles Ladegerät an einer schaltbaren Steckdose, etwa einen Juice Booster an
einer CEE-Steckdose hinter einem schaltbaren Hutschienenmodul (z. B. Sonoff POWR320D).
Das Ladegerät lädt immer mit dem am Gerät eingestellten Strom; die Energiezentrale
schaltet nur die Steckdose ein oder aus.

| Feld | Bedeutung |
| --- | --- |
| Schalter der Steckdose | `switch` oder `input_boolean`; jeder Schaltbefehl wird bestätigt. |
| Ladeleistung | Leistungssensor der Steckdose (`W` oder `kW`). |
| Fester Ladestrom am Ladegerät | Am Ladegerät eingestellter Strom, 6 bis 32 A. |
| Vom Ladegerät genutzte Phasen | Einphasig oder dreiphasig; keine Phasenumschaltung. |
| Stecker verbunden (optional) | `binary_sensor` oder `input_boolean`, z. B. aus der Fahrzeugintegration. |
| Fahrzeug-SoC (optional) | SoC in `%`, z. B. aus der Fahrzeugintegration; nur bei verbundenem Fahrzeug verwendet. |

Regelung: Die Steckdose wird nur eingeschaltet, wenn die volle Leistung (Strom × Phasen ×
230 V) gewünscht und möglich ist, sonst ausgeschaltet. PV-Überschussladen startet erst,
wenn der Überschuss die volle Leistung deckt, nach der üblichen PV-Wartezeit; geplantes
Netzladen aus dem EOS-Plan schaltet ab der Hälfte der vollen Leistung ein. Die
Netzbezugsgrenze muss die volle Leistung zulassen. Ist der Maximalstrom der Einrichtung
kleiner als der feste Ladestrom, bleibt die Steckdose aus, weil das Ladegerät die Grenze
nicht einhalten kann.

Ohne Stecker-Sensor kann eine ausgeschaltete Steckdose nicht erkennen, ob ein Fahrzeug
angeschlossen ist; das Plugin meldet das Fahrzeug dann als verbunden. Fließt nach dem
Einschalten keine Leistung (Fahrzeug voll oder nicht angeschlossen), erkennt das die
Leerlauferkennung der Regelung. Für Ladeziele und „Spät laden“ wird ein Fahrzeug-SoC
benötigt, etwa aus der Fahrzeugintegration.

EOS muss wissen, dass das Ladegerät nur aus oder volle Leistung kann. Der
**EOS-Assistent** (Einstellungen → EOS-Assistent) schreibt dafür für das Fahrzeug die
maximale Ladeleistung aus festem Ladestrom × Phasen × 230 V (einphasig bei einem
einphasigen Fahrzeug) und `charge_rates: [0, 1]`. Das Feld für die Ladeleistung ist im
Assistenten dann nicht editierbar. Nach dem Einrichten oder Ändern des Plugins den
Assistenten einmal durchlaufen. Anders als bei go-e, NRGkick und OCPP überträgt die
Energiezentrale diese Grenzen nicht laufend.

## Generischer HA-Speicher / Wechselrichter

| Feld | Bedeutung |
| --- | --- |
| `soc` / `soc_scale` | SoC-Sensor; Prozent 0–100 oder Anteil 0–1. Einziges Pflichtfeld. |
| `battery_power` / `battery_power_sign` | Optional. Ein Sensor mit Vorzeichen in W/kW für beide Richtungen; `charging_positive` (Vorgabe) oder `discharging_positive`. Die Akkuleistung des Energie-Dashboards ist beim Entladen positiv. |
| `charge_power` / `discharge_power` | Optional, statt `battery_power`. Separate, nichtnegative Sensorwerte in W/kW; beide oder keiner. |
| `mode` | Optional. `select`/`input_select` für den normalisierten Betriebsmodus. |
| `charge_limit` / `discharge_limit` | Optional. `number`/`input_number` in W/kW; `min<=0`, `max>0`, `step>0`. |
| `grid_charge_supported` | Fähigkeit zum erzwungenen Laden aus dem Netz. |
| `grid_discharge_supported` | Fähigkeit zum erzwungenen Einspeisen aus dem Akku; standardmäßig aus. Die globale Exportfreigabe bleibt zusätzlich erforderlich. |
| `mode_map` | Normalisierter Modus → Option der eigenen HA-Entität. Ein nicht zugeordneter Modus wird nicht genutzt. |

Ohne `mode`, `charge_limit` und `discharge_limit` wird der Speicher nur gemessen: EOS plant
mit ihm, der Steuerungsschalter des Speichers wird nicht angelegt, und das Plugin sendet
keine Befehle. Ohne Leistungssensor bleiben Lade- und Entladeleistung unbekannt; EOS plant
mit Ladestand und Größe.

Standardmodi sind `auto`, `limits`, `block_discharge`, `grid_charge`, `grid_discharge`.
Die Limits werden vor dem Modus gesetzt. Bei `block_discharge` und `grid_charge` wird
das Entladelimit auf 0 gesetzt. Bei `grid_discharge` wird das Ladelimit auf 0 gesetzt.
`release()` gibt den Modus an `auto` zurück. Die Helfer aus
`examples/generic_hardware_helpers.yaml` können für eigene Automationen verwendet werden.
Es werden keine beliebigen HA-Dienste aus Konfigurationstext ausgeführt.

## Eigenes Plugin entwickeln

Ein Plugin ist ein Modul in `energy/plugins/` und importiert ausschließlich die
öffentliche Plugin-API aus `energy/sdk/` sowie gemeinsame Transporte aus
`energy/plugins/_transport/` (Modbus TCP, OCPP, Fronius):

```python
from ..sdk import (
    BatteryDriver, BatteryFeatures, BatteryReading, Measurement, PluginField, PluginInfo,
    parameters, plugin_operation,
)
from ._transport.modbus_tcp import ModbusTCP
```

`energy/sdk/__init__.py` listet alle öffentlichen Namen. Andere Module unter `energy/`
sind intern; `tests/tooling/test_architecture.py` weist Importe daraus in Plugins ab.
Module und Pakete mit führendem `_` werden nicht als Plugin geladen.

Direkt angebundene Wallboxen ohne HA-Entitäten können `device_key` als stabile,
konfigurationsbasierte Gerätekennung setzen (beispielsweise normalisierte
API-Adresse ohne Zugangsdaten). Der Standard ist `None` für bisherige Plugins.
Eine identische Kennung darf nicht zwei Fahrzeugen zugeordnet werden. Für direkte
Wallboxen reserviert die Flottenregelung bestätigte Stromvorgaben unabhängig von
HA-Serviceaufrufen. Die erforderlichen `ids`-Schlüssel bleiben vorhanden, dürfen
bei direktem Zugriff aber leere Werte enthalten.

### Zusätzliche Messwerte als Sensoralternative

Die Plugin-API 2 erhält eine additive, optionale Erweiterung. Vorhandene Plugins
bleiben kompatibel. `measurement_keys` deklariert als Tupel die vom eingerichteten
Plugin bereitgestellten Werte; nach der Parameterprüfung darf das Tupel von den
tatsächlich aktivierten Fähigkeiten abhängen. Im Panel werden neben den
Steuerfähigkeiten auch diese Messfähigkeiten angezeigt.

Zusätzliche Werte stehen im Feld `measurements` von `BatteryReading` bzw.
`WallboxReading`, jeweils als `Measurement(value, sample)`. `sample` ist ein
zeitzonenbehafteter Beobachtungszeitpunkt. Werte sind in W, SoCs/Auslastung in %
und Preise in ct/kWh zu liefern. Netzleistung ist positiv bei Bezug und negativ
bei Einspeisung. Die Basis-`read()`-Methode prüft deklarierte Schlüssel, Datentypen,
Wertebereiche und Messwertalter. Fehlende oder veraltete Werte werden niemals 0.
Die bisherigen festen Felder für Speicher und Wallbox bleiben bestehen.

```python
measurement_keys = BatteryDriver.measurement_keys + ("grid",)
# Im Ergebnis von _read(), zusätzlich zu den normalen Speicherfeldern:
extra = {"grid": Measurement(grid_watts, grid_observed_at)}
result = BatteryReading(soc, charge, discharge,
                        soc_at, charge_at, discharge_at, measurements=extra)
```

Für die allgemeinen Quellsensoren unterstützt die Auflösung `solar`, `grid`,
`house_total`, `heat`, `price`, `car_soc` und `heat_load`. Explizit konfigurierte
HA-Sensoren haben Vorrang, auch bei einem Ausfall; es gibt dabei keinen stillen
Wechsel auf einen anderen Messpunkt. Ohne Sensor wird zuerst das Speicher-,
anschließend das Wallbox-Plugin berücksichtigt. Die Auswahl wird je Poll für
Regelung, Anzeige, Live-Verlauf und Kostenbilanz gemeinsam angewendet. In der
Mehrfahrzeugregelung bleiben bereits reservierte Netzleistungen berücksichtigt.

Ohne Quelle zeigt das Panel die konkret fehlende Konfiguration. Eine konfigurierte
Quelle ohne gültigen Messwert erhält einen separaten Verfügbarkeitshinweis.
Deaktivierte optionale Verbraucher benötigen keine Messquelle. Preise und
Fahrzeug-SoC bleiben bei fehlenden Werten unbekannt; die Hinweise ersetzen keine
Messwerte und heben keine Sicherheitsbedingungen der Regelung auf. Das Wetter
bleibt bei seiner bisherigen optionalen HA-Wetterquelle.

Der Vertrag ist in `energy/sdk/contracts.py`, die zentrale Prüfung in `energy/sdk/sanitiser.py`,
die Erkennung in `energy/control/plugin_registry.py` definiert. API-Version 2 verlangt:

- Eine konkrete Unterklasse von `BatteryDriver`, `WallboxDriver` oder `InverterDriver`.
- `info = PluginInfo(identifier, name, kind, api_version=2)` mit stabiler ID,
  Anzeigename und Art `battery`/`wallbox`/`inverter`.
- Typisierte `BatteryFeatures` bzw. `WallboxFeatures`. Fähigkeiten dürfen konfigurationsabhängig
  im Konstruktor gesetzt werden; es sind echte boolesche Werte erforderlich.
- `configuration`: ein Tupel aus `PluginField`-Deskriptoren. Jeder beschreibt Schlüssel,
  Label, Typ (`entity`, `boolean`, `number`, `choice`, `json`, `text`), Pflichtfeld,
  Standardwert und gegebenenfalls Entitätsdomänen/Auswahlwerte. Das Formular zeigt jedes
  Feld einzeln (`flow/plugin_forms.py`). Beschriftung und Hilfetext stehen je Art einmal in
  `strings.json` und `translations/*.json` unter `data`/`data_description` des Schritts
  `config_subentries.storage.step.device` (Speicher), `config_subentries.inverter.step.device`
  (PV-Wechselrichter) bzw. `config_subentries.vehicle.step.control` (Wallbox), JSON-Felder unter
  `sections.advanced`; derselbe Schlüssel hat bei allen Plugins einer Art denselben Text.
  `python tools/plugin_form_texts.py` kopiert sie in die übrigen Schritte; ein Test meldet
  fehlende oder veraltete Kopien. Auswahlwerte werden unter
  `selector.plugin_<art>_<id>_<schlüssel>.options` übersetzt, der Name in der Geräteauswahl
  unter `selector.plugin_choice_<art>.options.<id>` (ohne Übersetzung gilt der Name aus `PluginInfo`).
- Konstruktor `__init__(self, ha, params)` ohne zusätzliche Argumente.
- Ein `ids`-Mapping mit den kanonischen Entitätsnamen (siehe vorhandene Implementierungen),
  das nach Konstruktion geprüft und schreibgeschützt wird.
- Export `PLUGINS = (MeineImplementierung,)` auf Modulebene.

Speicher implementieren `_read(self, states, now)`, `_apply(self, command, states)`
und `_release(self, states)`. Wallboxen implementieren `_read(self, states, now)`,
`_pause(self, state)`, `_phase(self, phases, state)` und `_charge(self, amps, state)`.
Optional ist `_hold(self, amps, state)`: Die Regelung ruft es auf, wenn eine bestehende
Ladefreigabe mit unverändertem Strom weiterläuft und deshalb kein `_charge` folgt.
Standardmäßig sendet es nichts; ein Plugin kann damit etwa ein Fahrzeug neu starten,
das trotz Freigabe von selbst aufgehört hat (siehe go-e `simulate_unplugging`).
Startet `_hold` ein Fahrzeug neu, erhöht das Plugin vorher das Feld `restarts` um eins und
setzt es nie zurück. Die Regelung vergleicht `restarts` vor und nach jedem `hold`: Ein neu
gestartetes Fahrzeug kann wieder seine volle Leistung beziehen, deshalb zählt sie für die
Netzbezugsgrenze wie eine neue Freigabe, auch wenn der Neustart scheitert.
Ebenfalls optional ist `idle_reason(self)` ohne Geräteabfrage: Es erklärt, warum ein
freigegebenes, angeschlossenes Fahrzeug keinen Strom aufnimmt, mit einer festen Ursache
aus `energy/sdk/failures.py` (`IDLE_REASONS`) oder `None`. Die Energiezentrale nutzt
sie nur für den Hinweis „Fahrzeug lädt trotz Freigabe nicht“; Fehler darin ändern die
Regelung nicht.
Schaltet ein Wallbox-Plugin über einen HA-Schalter frei, beweist dessen „aus“ kurz nach dem
Start noch keinen Stopp: Home Assistant zeigt den eigenen Start womöglich noch nicht.
`PendingStart` aus `energy/sdk` merkt sich den eigenen Start (`begin()` vor dem Einschalten,
`observe(row)` mit dem gelesenen Schalter) und schaltet mit `stop(ha, entity)` aus. Der Stopp
gilt erst durch ein nach der ersten Stopp-Anfrage gemeldetes „aus“ als bestätigt, auch wenn
es erst bei einer Wiederholung ankommt; Meldungen mit einem Zeitpunkt in der Zukunft zählen nie.
Sonst löst `stop()` `DeviceConfirmationError` aus und die Regelung wiederholt ihn. `active()` sagt, ob ein Start
noch aussteht. Ein nach `START_EXPIRY_S` (60 s) noch unbestätigter Start gilt als verloren: `active()` vergisst
ihn samt Stopp-Anfrage und liefert `False`, `observe()` und `stop()` prüfen ebenso. Dann bestätigt das gelesene
„aus“ den Stopp, auch wenn Home Assistant einen unveränderten Zustand nicht neu meldet (etwa ein Zigbee-Schütz).
`EntityWallbox` und `switched_socket` nutzen es bereits und legen es beim ersten Zugriff an (Property
`pending_start`); so fehlt es auch Unterklassen mit eigenem `__init__` ohne `super().__init__()` nicht.
Ein optionales `close(self)` beendet nach bestätigter Geräterückgabe beim Entladen
der Integration eigene Listener oder Verbindungen (siehe OCPP). Feldtyp `password`
zeigt ein verdecktes Eingabefeld; der gespeicherte Wert wird nie als Vorgabewert an
den Dialog zurückgegeben.
Die öffentlichen Methoden `read`, `apply`, `release`, `pause`, `phase`, `charge`, `hold`
bleiben dem Vertrag vorbehalten und dürfen nicht überschrieben werden. Sie führen
die zentrale Prüfung aus. `_phase` liefert ausschließlich `bool`, die anderen
Schreiboperationen `None`. Asynchrone oder abweichende Signaturen werden abgewiesen.

Antwortet das Gerät nicht, löst `_read` einen `OSError`/`ValueError` aus oder liefert
eine Ablesung ohne Werte: beim Speicher `soc`, `charge` und `discharge` alle `None`,
bei der Wallbox `watts=None` mit Status `unavailable`/`unknown`. Eine zum Laden
freigegebene Wallbox mit angestecktem Fahrzeug, die nur keine Leistung liefert, gibt `watts=None` mit Status
`connected` bzw. `charging` und sonst unveränderten Werten zurück. Die Regelung
überbrückt das bis zu 30 Sekunden (Wallbox: 120 Sekunden) mit der letzten gültigen
Ablesung und sendet dem Gerät in dieser Zeit keinen neuen Befehl (siehe `LOGGING.md`).
Kann ein Wallbox-Plugin das Gerät unmittelbar vor einem Ladebefehl nicht lesen, löst
es `DeviceReadError` aus (`energy.failures`), ohne etwas zu senden oder die Wallbox
selbst zu stoppen; die Regelung behält dann den zuletzt bestätigten Befehl. Ein Plugin braucht
deshalb keine eigene Wiederholung über mehrere Regelzyklen und darf keine
veralteten Werte als neue Messung ausgeben.

Lehnt ein Speicher einen `grid_charge`-Befehl wegen einer eigenen Einstellung ab (etwa
„Laden aus dem Netz“ aus), löst das Plugin vor jedem Schreibzugriff
`GridChargeUnavailable` aus (`energy.sdk`). Das ist kein Gerätefehler: Die Regelung
sendet stattdessen `block_discharge` mit derselben Ladegrenze und zeigt die Warnung
`battery_grid_charge`, statt die Steuerung abzuschalten. Für andere Befehle bleibt die
Ausnahme ein gewöhnlicher Fehler.

Reine PV-Wechselrichter verwenden `PluginInfo(..., kind="inverter")` und
implementieren ausschließlich `_read(self, states, now) -> InverterReading`.
`InverterReading.measurements` enthält deklarierte `Measurement`-Werte für `solar`,
`inverter_ac` und optional `grid`. `inverter_ac` ist vorzeichenbehaftete AC-Leistung
des einzelnen Wechselrichters, kein Hausverbrauch. Die öffentliche Methode `read`
bleibt auch hier unverändert; Schreibmethoden sind nicht Teil dieses Vertrags.
Die IDs der Plugins sind je Geräteart eindeutig; `fronius_modbus` und `generic`
dürfen daher sowohl als Speicher- als auch als PV-Plugin vorkommen.

`provides_site_consumption = True` kennzeichnet eine gemessene Haus-Gesamtleistung
der Anlage in `house_total`. Die gewählte Netzquelle darf damit einen direkten
Hausverbrauch liefern. Ohne diese Kennzeichnung wird eine geräteweise aus Netz
und Wechselrichterleistung abgeleitete Messung nicht als Standortsumme verwendet.

Speicher können `power_limits(self, states)` implementieren und aktuelle
Hardwaregrenzen als Tupel `(max_charge_w, max_discharge_w)` melden. `None` verwendet
die je Gerät konfigurierten Grenzen. Das Lesen darf keine Steuerbefehle auslösen;
ungültige Grenzen verhindern neue Gruppenbefehle. Fronius-Modbus und der generische
HA-Speicher melden ihre Register- beziehungsweise Leistungsentitätsgrenzen.

`BatteryCommand` enthält zusätzlich optionale Angaben für Speicherpools:
`min_soc`, `max_soc`, `net_demand_w` und `required_discharge_w` (Standard 0).
Die beiden SoC-Werte sind pro Gerät anzuwendende Entlade-/Ladegrenzen.
`net_demand_w` beschreibt den gemeinsamen Bedarf vor Speicherunterstützung;
positiv bedeutet Entladebedarf, negativ Ladeüberschuss. `required_discharge_w`
verlangt eine vor dem PV-Ladestart verfügbare Gruppenleistung. Sie ist kein Entladeziel:
Solange das Fahrzeug noch nichts bezieht, würde eine erzwungene Entladung ins Netz fließen.
In einer Speichergruppe erhält jeder entladende Speicher nicht den gesamten
Entladebedarf, sondern den Anteil von `net_demand_w`, der seinem Anteil an der zugeteilten
Entladeleistung entspricht (`net_demand_w × discharge_w / Summe aller discharge_w`).
Die Summe der Anteile ergibt wieder den gemeinsamen Bedarf, sodass mehrere Speicher, die
jeweils auf ihren Wert regeln, den Bedarf nicht mehrfach decken. Speicher ohne Entladeanteil
sowie ein Ladeüberschuss (`net_demand_w` ≤ 0) erhalten den Wert unverändert.
Einzelgeräte können
diese Angaben weiterhin ignorieren. Ein Plugin mit
`requires_dispatch_context = True` erhält sie vom Controller; fehlender oder
ungültiger Kontext darf keine ungesicherte Gruppensteuerung auslösen.
Ein einzelnes Speicher-Plugin kann mit `uses_dispatch_context = True` dieselben
Angaben anfordern, ohne eine Speichergruppe oder Kapazitätssynchronisation zu melden.
Die allgemeine Geräteliste reicht diese Angaben auch an einzelne Speicher weiter.

`_read` liefert unveränderliche `BatteryReading`- bzw. `WallboxReading`-Werte.
Einheiten sind Prozent, Watt, Ampere, Phasen 1/3 und zeitzonenbehaftete Zeitstempel.
Ungültige, negative oder nicht endliche Messwerte werden als fehlend behandelt,
nicht auf 0 geklemmt. Nicht vertragsgemäße Datentypen führen zu einem Vertragsfehler.
Akkutreiber müssen für jeden vorhandenen Wert den zugehörigen zeitzonenbehafteten
Messzeitpunkt in `BatteryReading.soc_sample`, `charge_sample` bzw. `discharge_sample`
liefern. Fehlende, zukünftige oder 120 Sekunden alte Messwerte werden verworfen;
der Messzeitpunkt darf nicht durch den Zeitpunkt des Leseaufrufs ersetzt werden.
Nur für SoC darf ein Treiber mit `soc_max_age` ein begründetes Meldeintervall bis
höchstens 360 Sekunden angeben (Victron: 360 s). Standard und Leistungsfrist
bleiben 120 Sekunden; auch ein Speicherpool validiert jedes Gerät zuerst einzeln.
Wallbox-Leistungsmessungen ohne aktuelle Zeitmarke werden nicht zur Regelung verwendet.
Nicht unterstützte Befehle und ungültige Strom-/Leistungsvorgaben werden vor dem
Hardwareaufruf abgewiesen.

Die Erkennung prüft Metadaten, Version, Konfiguration und Methodensignaturen. Defekte
Module oder doppelte IDs werden abgewiesen und in den Integrationsdiagnosen unter
`plugin_errors` ausgewiesen; andere Plugins bleiben verfügbar. Unbekannte Typnamen
werden nicht als Python-Importpfade interpretiert. Es wird nur vertrauenswürdiger,
lokal installierter Python-Code aus dem Plugin-Paket geladen. Ein Plugin läuft im
HA-Prozess; der Sanitiser ist eine Daten-/Vertragsgrenze und keine Sandbox für fremden Code.

Der bereitgestellte Hardwareadapter erlaubt ausschließlich Entitäten, die das Plugin
über sein validiertes `ids`-Mapping zugeordnet hat. Während des Konstruktors ist noch
kein Entitätszugriff möglich. Dies schützt vor versehentlichen Zugriffen, stellt
aber keine Sicherheits-Sandbox für bösartigen Python-Code dar.
