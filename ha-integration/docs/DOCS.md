# Einrichtung und Betrieb

## EOS-Verbindung

Die Basisadresse enthält nur Schema, Host und Port, zum Beispiel
`http://homeassistant.local:8503`. Kein `/v1/config` anhängen.
Die Verbindung wird bei der Einrichtung mit `GET /v1/config` geprüft.
Ein Optimierungsplan darf beim Start noch fehlen; Live-Werte bleiben dann nutzbar.
Ressourcen heißen standardmäßig `battery1` und `ev1` und müssen unterschiedlich sein.

## Quellsensoren

PV und Netz sollten lokal und zeitnah aktualisiert werden. Bei einer Neuinstallation
sind keine Sensoren vorbelegt; die Entitäten unten sind Beispiele:

| Größe | Entität | Erwartung |
|---|---|---|
| PV | `sensor.pv_power` | W oder kW, positiv |
| Netz | `sensor.grid_power` | W oder kW, Bezug positiv, Einspeisung negativ |
| Haus gesamt | `sensor.house_power` | einschließlich Auto und Wärmepumpe |
| Wärmepumpe | `sensor.heat_pump_power` | W oder kW |
| Auto-SoC | `sensor.ev_soc` | Faktor 0–1; alternativ Prozent im Dialog wählen |

Preis: EUR/kWh oder ct/kWh. Die Anzeige erfolgt in ct/kWh.
Für den dargestellten Hausverbrauch werden Auto und Wärmepumpe vom Gesamtverbrauch
abgezogen. Fehlende Messwerte werden nicht als Null ausgegeben.

## Hardware

Die Fronius-Modbus- und NRGkick-Integrationen müssen bereits eingerichtet sein.
Die Energiezentrale nutzt deren native Dienste und prüft Gerätebestätigungen.
Die Defaults im jeweiligen Treiber lassen sich mit JSON-Objekten überschreiben,
zum Beispiel `{"mode":"select.mein_speicher_modus"}` oder
`{"current":"number.mein_ladestrom"}`. Zulässig sind ausschließlich die im Treiber
definierten Schlüssel und Entitätsdomänen. Kein frei ausführbarer Plugin-Code im UI.

Neue Treiber implementieren `BatteryDriver` oder `WallboxDriver` in
`custom_components/eos_energiezentrale/energy/control/drivers.py` und werden in der
entsprechenden Registry sowie der Typauswahl registriert. Fachliche Tests ergänzen.

## Regelung

Die Integration prüft alle fünf Sekunden, einschließlich jeder vollen Minute.
EOS-Pläne werden höchstens alle 15 Sekunden, Prognosen alle 60 Sekunden abgerufen.
Vor jedem Planabruf wird zusätzlich der EOS-Health-Status gelesen. Eine laufende
Berechnung beziehungsweise das Warten auf einen aktuellen Plan wird oben im Panel
mit Laufzeit angezeigt. Bei erreichbarem EOS erhalten temporäre Abrufprobleme
bis zu fünf Minuten ohne Fehlermeldung; erneute Versuche verlängern das Fenster
nicht. Ein nicht mehr frischer Status unterdrückt keine Warnung. Alte EOS-Versionen
ohne Phasenstatus werden anhand ihrer Start- und Abschlusszeitpunkte ausgewertet;
bei mehrdeutigen gerundeten Zeitpunkten wird nur das Warten auf den Plan angezeigt.
Plangültigkeit, Stopps und Gerätefehler gelten weiterhin unverändert.
Bereits gelesene zukünftige Anweisungen werden anhand ihrer Ausführungszeit aktiviert.
Das Strom-Regelintervall begrenzt die Schreibfrequenz; eine neue Netzmessung nach dem
letzten Schreibvorgang ist ebenfalls erforderlich.
Ein unveränderter PV-Wert von 0 bis einschließlich 2 W bleibt nachts bis zu
12 Stunden gültig, auch bei Sensoren mit kW-Einheit nach Umrechnung. Für
PV-Leistung über 2 W gilt weiterhin die kurze Aktualitätsprüfung von 45 Sekunden.
Bei zeitweilig fehlendem Wert wird die PV-Quellenwarnung fünf Minuten
zurückgestellt. Nach zuletzt 0–2 W gilt stattdessen die längere Frist bis
12 Stunden nach dem ursprünglichen Messzeitpunkt. Der letzte kleine Wert bleibt
mit Altersangabe sichtbar; fehlende aktuelle Werte bleiben dennoch für die
Regelung ungültig. Diese Frist wird auch bei wiederholt fehlenden Modbus-Werten
nicht verlängert. Gerätefehler und ungültige Einheiten werden dadurch nicht verdeckt.

Das PV-Regelbudget berücksichtigt Netzleistung und Speicherentladung. Während
laufender PV-Autoladung darf die optionale Speicherunterstützung die EOS-Sperre
aufheben, soweit Speichergrenzen und Messwerte das zulassen. Für Fronius gilt
standardmäßig 4760 W als Lade- und Entladebasis. Netzlimit: 17250 W.

Phasenwechsel benötigen stabilen Überschuss beziehungsweise Mangel über die
eingestellte Wartezeit (standardmäßig 60 s). Vor dem Umschalten werden frische
Nullleistungsmessungen nach Abschalten verlangt. Stromauflösung und maximaler
Strom werden aus der Wallbox-Entität berücksichtigt; 0,1 A sind bei passender
Geräte-Schrittweite möglich.

`NON_EXPORT` sperrt hier die Speicherentladung; es setzt keine anlagenweite
dynamische Null-Einspeisung um. Fehlender oder abgelaufener Plan gibt den Speicher
zurück. Fehler bei Gerätebefehlen deaktivieren die Regelung. Eine unbestätigte
Rückgabe bleibt als Störung sichtbar und kann mit Ausschalten erneut versucht werden.

## Netzbezugsgrenze

`grid_limit_w` begrenzt den gesamten Netzbezug. Fahrzeuge und das Netzladen des Speichers
teilen sich die Grenze. EOS kennt sie nicht und plant das Netzladen weiter mit voller
Leistung; die Energiezentrale kürzt den Befehl auf das, was die übrigen Lasten übrig lassen.
Ohne frischen Netzmesswert wird der Speicher nicht aus dem Netz geladen.

Geräte und Netzzähler melden zu verschiedenen Zeiten. Kurz nach einem Befehl kann das Gerät
schon die neue Leistung zeigen und der Zähler noch die alte, oder umgekehrt. Damit dieselbe
Leistung nicht zweimal vergeben wird, gilt (`energy/control/storage_power.py`,
`GRID_FEEDBACK_S` = 10 s):

| Zeit | Ereignis | Was die Regelung annimmt |
|---|---|---|
| 0 s | Befehl „Speicher 3000 W aus dem Netz laden“ | 3000 W gelten sofort als belegt, schon vor der Bestätigung: Auch ein unbeantworteter Befehl kann ausgeführt werden. |
| 2 s | Speicher meldet 3000 W | Der Zähler kann sie noch nicht enthalten; die 3000 W bleiben reserviert. |
| 5 s | Netzzähler meldet einen Wert | Zu kurz nach dem Befehl: Er gilt als Wert ohne die neue Leistung, außer er ist seit dem Befehl um die neue Leistung gestiegen (schnelle Zähler). |
| 12 s | Netzzähler meldet einen Wert | Mindestens 10 s nach dem Befehl: Er enthält die gemessene Leistung. Bis zum Ende der Einschwingzeit (`command_settle_s`, 60 s) bleibt nur reserviert, was der Speicher noch nicht erreicht hat. |
| 60 s | Befehl „auf 1000 W verringern“ | Die 2000 W werden erst frei, wenn der Speicher eine Leistung von mindestens 10 s nach der Verringerung meldet. Eine ältere Meldung mit 3000 W gibt nichts frei. |
| 360 s | Befehl „wieder auf 2500 W erhöhen“ (frühestens 300 s nach der letzten Änderung, siehe Hysterese unten) | Bis eine Speichermeldung von nach der Verringerung kommt, gilt höchstens die verringerte Leistung (1000 W) als gemessen, auch nach der Erhöhung. |

Ist eine Gerätemeldung neuer als die Netzmessung, zählt nur die Leistung, die das Gerät bis zum
Zeitpunkt der Netzmessung gemeldet hatte: Ein Fahrzeug kann auch erst 15 s nach der Freigabe
anlaufen. Eine Freigabe des Speichers gilt wie eine Verringerung auf 0 W.

Für Fahrzeuge gilt dasselbe mit dem freigegebenen Ladestrom; ein Befehl, der wegen eines
Lesefehlers nicht gesendet wurde (`DeviceReadError`), reserviert nichts; startet ein Plugin ein Fahrzeug
neu (`WallboxDriver.restarts`, siehe [PLUGINS.md](PLUGINS.md)), zählt das wie eine neue Freigabe.

Haushaltsgeräte mit automatischem Start (siehe [README.md](../README.md)) starten nur, wenn ihre
mittlere Leistung noch in die Grenze passt. Wartet ein Start oder ist ein gestartetes Gerät noch
nicht am Zähler sichtbar (bis 60 s), lassen Speicher und Fahrzeuge dessen Leistung frei
(`bridge/appliances.py`, `Controller.appliance_reserve_w`). Ein Gerät über der ganzen Grenze wartet
auf PV-Überschuss, ohne Leistung zu reservieren.

Nahe der Grenze schwankt die Hauslast von Zyklus zu Zyklus. Jede neue Netzladeleistung ist
ein Gerätebefehl, Start und Stopp der Zwangsladung sind bei manchen Speichern (z. B. Huawei)
mehrere Schreibzugriffe. Deshalb gilt eine Hysterese (`energy/model/domain.py`):

- Eine Kürzung wirkt sofort und in 100-W-Schritten, die Grenze hält also immer.
- Eine Erhöhung, auch der Start, folgt frühestens 300 s nach der letzten Änderung der
  Netzladeleistung (`GRID_CHARGE_HOLD_S`), auch nach einem Stopp. Eine Kürzung landet knapp
  unter der Grenze; ohne Haltezeit würde die nächste kleinere Hauslast sofort wieder erhöhen
  und die nächste Lastspitze erneut kürzen.
- Außerdem muss die Erhöhung mindestens 500 W betragen, oder danach müssen noch mindestens
  500 W bis zur Grenze frei bleiben (`GRID_CHARGE_STEP_W`).

Bei 20 s Regelintervall, 5 kW geplantem Netzladen knapp über der freien Leistung und einer
gleichverteilt um ±300 W (±800 W) schwankenden Hauslast ändert sich die Ladeleistung so etwa
23-mal (26-mal) pro Stunde statt etwa 45-mal (110-mal) ohne Haltezeit. Dafür bleibt nach
einer Kürzung bis zu 5 Minuten Ladeleistung ungenutzt.

## Speichergrenzen

Mindest- und Maximal-SoC werden unter Panel → Einstellungen → Hausspeicher oder
über die zugehörigen Zahlenentitäten eingestellt. Mindest-SoC muss kleiner als
Maximal-SoC sein; gültiger Gesamtbereich ist 0–100 %. Lokale Regelung und EOS
verwenden dieselben gewünschten Grenzen.

Beim Speichern beziehungsweise Ändern der Zahlenentitäten werden die Werte auch
im Lesemodus an `devices.batteries.<battery_resource>` in EOS übergeben und
zurückgelesen. Ein eigener Status im Panel und ein Binärsensor zeigen die
Bestätigung. Die Geräteansteuerung wird dadurch nicht aktiviert. Bestehende
EOS-Grenzen werden ohne diese ausdrückliche Übergabe nicht automatisch übernommen.

Gespeicherte Vorgaben werden nach Neustarts weiter synchronisiert. Bei Fehlern
erfolgt nach 30 Sekunden ein weiterer Versuch; bestätigte Werte werden alle
60 Sekunden überprüft und bei externen Abweichungen wiederhergestellt. Andere
Batterieparameter und Geräte bleiben erhalten. Die nächste EOS-Optimierung
erstellt den Plan unter Berücksichtigung der geänderten Konfiguration.

## Alltagsplanung

Unter **Auto → Ladeplanung** stehen PV-Überschussladen mit eigenem PV-Ziel,
Schnellladen mit Standard-/Schnellladeziel und automatische Phasenwahl. Schnellladen
wird nach Neustart nicht automatisch wieder eingeschaltet. Die Liste mit bis zu
32 Ladezielen je Fahrzeug enthält einmalige oder wiederkehrende Abfahrten,
jeweils mit eigenem Ziel-SoC und Aktivschalter. Beim Löschen wird eine Bestätigung
abgefragt; Änderungen gelten nach dem Speichern. Das Backend wählt das nächste
aktive Ziel, bei gleichzeitigem Termin den höheren Ziel-SoC, und synchronisiert
es mit EOS. Ein abgelaufener Einzeltermin wird nicht automatisch gelöscht.

Einmalige Termine verwenden im API einen ISO-Zeitstempel mit Zeitzone. Im Panel
interpretiert das Backend die lokale Datumsauswahl in der Anlagenzeitzone.
Wiederkehrende Termine verwenden ebenfalls diese Zeitzone und Wochentage,
optional ergänzt durch gesetzliche Feiertage. Auch reine Feiertagspläne sind
möglich. Unter **Einstellungen** werden Bundesland und örtliche Feiertagsregeln
für Deutschland festgelegt; die Berechnung erfolgt lokal über `holidays`.
Allgemeine Speichergrenzen und E-Auto-Regelparameter gelten für alle Fahrzeuge.
Bestehende Einzelpläne werden beim ersten Speichern in die neue Liste übernommen;
danach erfolgt die Bearbeitung im Fahrzeugpanel anstelle der bisherigen nativen
Zeitplan- und Abfahrtsentitäten.

## Verlauf und Speicherung

Lokale Mess- und Modusdaten werden minütlich für zwei Tage in SQLite gespeichert.
InfluxDB 1.x ergänzt die letzten 24 Stunden; diese Verbindung ist optional.
Konfiguriere einen reinen Lesebenutzer. Zugangsdaten bleiben in der HA-Konfiguration
und werden weder an den Browser geschickt noch in Diagnosen ausgegeben.
Aktiviere die normale Home-Assistant-InfluxDB-Integration für die gewünschten
nativen Energiezentrale-Entitäten, wenn sie langfristig aufgezeichnet werden sollen.

Eigene Daten liegen unter `.storage/eos_energiezentrale/<config-entry-id>/`.
Sie werden bei Updates nicht aus dem HACS-Codeverzeichnis überschrieben und sind
Teil einer vollständigen HA-Konfigurationssicherung. Beim Entfernen der Integration
bleiben sie zur Wiederherstellung erhalten.

## Sprache

`auto` übernimmt die Frontend-Sprache von Home Assistant; nicht unterstützte
Sprachen fallen auf Englisch zurück. Inbetriebnahme-Option: `auto`, `en`, `de`, `es`.
Panel-Sprachdateien liegen in `energy/i18n`, native Dialog- und Entitätstexte in
`translations`. Weitere Sprachen ergänzen beide Bereiche, die Sprachauswahl
(`LANGUAGES` in `const.py`), die Startmeldungen in `frontend/src/utils/startupMessages.ts`
und Tests. Deutsch, Englisch und Spanisch (`es`) werden vollständig gepflegt; die Tests
verlangen für alle drei dieselben Schlüssel. Englisch bleibt der Rückfall.


## Persistente Steuerfreigabe

Ein- und Ausschalten der Energiesteuerung speichert die Freigabe separat in
`control.json` im Datenverzeichnis der Integration. Ein normaler HA-Stopp oder
Integrations-Reload gibt Geräte zurück, behält aber die gewünschte Freigabe.
Beim nächsten Start wartet eine gespeicherte Freigabe auf gültige Messwerte und
einen aktuellen EOS-Speicherplan, bevor Gerätebefehle wieder ausgeführt werden.
Der Wartezustand wird im Panel angezeigt. Regelfehler setzen die Freigabe dauerhaft
auf aus; ein Fehler beim Speichern wird sichtbar gemeldet.

Nach dem ersten Update auf diese Funktion die Steuerung einmal aktivieren, damit
die Freigabe gespeichert wird. Für eine Erstinstallation ohne gespeicherte
Freigabe bleibt der Lesemodus der Standard. Schnellladung wird weiterhin nicht
automatisch nach einem Neustart aktiviert.
