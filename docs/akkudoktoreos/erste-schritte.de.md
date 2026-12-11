# Installation und erste Einrichtung

[Deutsche README](../../README.de.md) · [Add-on-Anleitung](../../DOCS.de.md) ·
[English documentation](https://akkudoktor-eos.readthedocs.io/en/latest/)

## 1. EOS starten

Installiere das [Home-Assistant-Add-on](../../README.de.md#installation-als-home-assistant-add-on)
oder verwende [Docker](../../README.de.md#installation-mit-docker). Öffne die Weboberfläche
über Home Assistant oder, bei direkter Installation, `http://localhost:8504`.

Wähle **Deutsch → Übernehmen**. EOSdash speichert die Wahl in einem Browser-Cookie.
Ohne gespeicherte Wahl wird die bevorzugte unterstützte Browsersprache verwendet; sonst Englisch.
Du kannst jederzeit zurückwechseln. Technische Schlüssel und gültige Eingabeformate ändern
sich durch die Sprache nicht.

## 2. Ausgangszustand sichern

Sichere eine bereits vorhandene Konfiguration und Datenbank vor Änderungen. Im HA-Add-on
verwendest du dafür die Home-Assistant-Sicherung. Die Seite **Verwaltung** bietet außerdem
Konfigurationsexport und Wiederherstellung; ein Konfigurationsexport ersetzt keine Datensicherung.

## 3. Prognosen einrichten

Öffne **Einrichtung** und arbeite die Schritte durch:

1. **Standort:** Breiten- und Längengrad festlegen. EOS ermittelt die Zeitzone;
   `general.timezone_override` überschreibt sie bei Bedarf.
2. **Zeiträume und Energiemanagement:** `prediction.hours` muss mindestens
   `optimization.horizon_hours` abdecken. Mit `ems.mode = PREDICTION` kannst du zunächst
   Prognosen prüfen. `DISABLED` schaltet regelmäßige Läufe ab; `OPTIMIZATION` berechnet
   zusätzlich einen Plan. `ems.interval` ist der Abstand in Sekunden.
3. **PV-Anlage:** Prognoseanbieter und gegebenenfalls Modulflächen eintragen. Angaben in kW,
   W und Grad unterscheiden. Ein Ost-West-Dach besteht typischerweise aus zwei Flächen.
4. **Wetter:** Anbieter auswählen, zum Beispiel `OpenMeteo`.
5. **Preise und Entgelte:** Netzbezugspreis und Einspeisevergütung hinterlegen. Prüfen, ob ein
   Anbieter bereits Steuern und Netzentgelte liefert, damit sie nicht doppelt addiert werden.
6. **Verbrauch:** Jahresverbrauch und Prognoseanbieter auswählen. `LoadAkkudoktorAdjusted`
   benötigt zusätzlich passende Verbrauchsmessungen.

Auf **Prognose** kannst du Ergebnisse und Zeiträume kontrollieren. Fehlende Daten sollten
zuerst geklärt werden, bevor du den Plan zur Gerätesteuerung verwendest.

## 4. Geräte und Profile

Trage Speicher, Wechselrichter, Elektrofahrzeuge und Haushaltsgeräte unter **Geräte** ein.
Jedes Gerät hat eine dauerhafte `device_id`. Profile beschreiben unter anderem Wirkungsgrade
und Leistungsgrenzen. Prüfe passende Werte für dein konkretes Gerät; allgemeine Profile
ersetzen keine gerätespezifischen technischen Angaben.

- Kapazität: `nominal_capacity_wh` in Wh, zum Beispiel `10000` für 10 kWh.
- Leistung: Werte mit `_w` in W, zum Beispiel `5000` für 5 kW.
- Speichergrenzen: `min_soc_percentage` und `max_soc_percentage` in Prozent.
- Bei Elektrofahrzeugen ist `min_soc_percentage` der bis zur Abfahrt zu erreichende Ladezustand.

Anpassungen gehören in `profile_adjustment`. Die Seite **Profile** zeigt Kurven und Grenzen.

## 5. Aktuelle Messwerte

Der Ladezustand wird als `<device_id>-soc-factor` mit einem Faktor von `0.0` bis `1.0`
übermittelt: 55 % entsprechen `0.55`. Verwende aktuelle und verfügbare Messwerte. Für
OHMRAKEL42 gilt `optimization.measurement_max_age_seconds`; ein zu alter Ladezustand wird
nicht verwendet, und die Planung nimmt dann eine leere Batterie an.

Als HA-Add-on kann EOS über den Adapter `HomeAssistant` Messwerte einlesen. Ordne im Feld
`adapter.homeassistant.device_measurement_entity_ids` die EOS-Messwertschlüssel den
entsprechenden HA-Entitäten zu. Außerhalb des Add-on-Systems muss deine Integration die
Werte selbst an die API senden.

Energiezähler sind Zählerstände in **kWh**, nicht momentane Leistung in W. Sie sollen
monoton steigen (`total_increasing`); Resets und Messlücken müssen zur Datenquelle passen.

## 6. Erst planen, dann gezielt integrieren

Prüfe zunächst nur Prognose und Plan. Setze danach `ems.mode` auf `OPTIMIZATION` und
kontrolliere auf **Plan** den Zeitraum, Ladezustandsverlauf, Kosten und Betriebsanweisungen.

Ein berechneter Plan ist **keine ausgeführte Gerätesteuerung**. Beim HA-Adapter schreibt EOS
nur ausdrücklich konfigurierte Ausgabeentitäten. Eine separate HA-Automation setzt deren
Anweisungen anschließend in Geräteaktionen um. Wenn du nur testen möchtest, lasse
`device_instruction_entity_ids` und `solution_entity_ids` unkonfiguriert und richte keine
Aktor-Automation ein.

## 7. Speichern und prüfen

Mit `general.config_save_mode = AUTOMATIC` werden Einstellungen automatisch gespeichert.
Bei `MANUAL` musst du sie ausdrücklich speichern, sonst gehen sie beim Neustart verloren.
Die Schaltfläche **Konfiguration speichern** schreibt die Datei sofort.

Prüfe nach der Einrichtung, dass Einstellungen einen Neustart überstehen und neue Prognosen
sowie Pläne erfolgreich entstehen. Für technische API-Details und weitere Anbieter dient die
[englische Dokumentation](https://akkudoktor-eos.readthedocs.io/en/latest/).
