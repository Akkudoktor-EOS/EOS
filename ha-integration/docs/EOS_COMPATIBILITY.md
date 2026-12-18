# EOS-Versionen und Batterieprofile

Die Energiezentrale unterstützt die bisherige flache Batterie-/Fahrzeugkonfiguration
und die Profilstruktur des EOS-Add-ons **0.3.0.dev2611122196862169**. Erkennung pro
Gerät über die zurückgegebenen Konfigurationsfelder, nicht über eine fest kodierte
Liste von Entwicklungsversionsnummern. Verschiedene Geräte bleiben getrennt;
die vorhandene Serialisierung von Konfigurationsänderungen bleibt erhalten.

| Bedeutung | Bisher | Profilstruktur |
| --- | --- | --- |
| Installierte Kapazität schreiben | `capacity_wh` | `profile_adjustment.nominal_capacity_wh` |
| Ladeleistung schreiben | `max_charge_power_w` | `profile_adjustment.max_charge_power_w` |
| Entladeleistung schreiben | `max_discharge_power_w` | `profile_adjustment.max_discharge_power_w` |
| Kapazität für Kosten lesen | `capacity_wh` | `effective_nominal_capacity_wh` |
| Ladewirkungsgrad lesen | `charging_efficiency` | `effective_charging_efficiency` |
| Entladewirkungsgrad lesen | `discharging_efficiency` | `effective_discharging_efficiency` |
| Leistungsabhängige Wirkungsgrade für Kosten lesen | – | `GET /v1/profile/battery/<battery_profile>` (`charge_efficiency`, `discharge_efficiency` über `c_rate`) und `GET /v1/profile/inverter/<inverter_profile>` des Wechselrichters mit passender `battery_id` (`ac_to_dc_efficiency`, `dc_to_ac_efficiency` über `load_fraction`, Nennleistung `effective_nominal_power_w`) |

SoC-Ziele, Ladefaktoren (`charge_rates`) und Mindestladeleistung bleiben auf der
bisherigen Ebene. Ausgewählte Batterieprofile und zusätzliche Einstellungen
(beispielsweise Intervalle für Vollladungen) werden nicht ersetzt. Berechnete
`effective_*`- und `measurement_*`-Ausgaben werden beim Schreiben weggelassen;
EOS berechnet sie selbst erneut.

## Nach dem Speichern einer Einzelladung

Ein geändertes Ladeziel wird zunächst an EOS übertragen und bestätigt. Für die
geplante Fahrzeugladung wird anschließend eine Plan-Generation benötigt, deren
`generated_at` mindestens 120 Sekunden nach der letzten Bestätigung des Ladeziels
und der Fahrzeug-Ladegrenzen liegt. Ein älterer Plan wird durch bloßen Zeitablauf
nicht passend. Die Dauer hängt deshalb auch vom Optimierungsintervall in EOS ab;
die Energiezentrale fragt Pläne im HA-Betrieb alle 15 Sekunden ab.

Das Panel unterscheidet die Übertragung der Fahrzeugvorgaben vom Warten auf diese
Plan-Generation. Das Speichern unveränderter Speichergrenzen erhält deren
Bestätigung und laufende Abgleiche. Die erstmalige Übernahme der Grenzen bleibt
auch dann aktiv, wenn die Standardwerte unverändert gespeichert werden.

Ein fehlgeschlagener Ziel- oder Grenzenabgleich wird nach 30 Sekunden erneut
versucht; bestätigte Speicher- und Fahrzeuggrenzen werden alle 60 Sekunden
nachgeprüft. Kommunikations- und Bestätigungsfehler bleiben Warnungen.
Fehlgeschlagene Abgleiche werden beim ersten Auftreten mit Vorgang und
Fehlerklasse im HA-Protokoll festgehalten, ohne private Fehlermeldungen.
Die EOS-Ersatzplan-Warnung entsteht durch einen fehlgeschlagenen Planabruf, nicht
allein durch eine laufende Neuberechnung. Ein vorhandener gültiger Plan darf
dann höchstens fünf Minuten weiterverwendet werden. Fehlende oder veraltete
PV-Messwerte bleiben ebenfalls sichtbar und werden nicht durch null ersetzt.

## Wenn eine Bestätigung weiterhin fehlt

Die Energiezentrale prüft nach einem Update sowohl die übernommene Anpassung als
auch die aufgelöste Kapazität bzw. Leistung. Ein Profil kann einen eingetragenen
Installationswert zusätzlich begrenzen. Dann passt der Bezugswert für die
Planfaktoren nicht zur lokalen Steuerung; die Abweichung bleibt deshalb sichtbar.
Die Warnung darf nicht durch eine bloße Schreibbestätigung unterdrückt werden.

In EOS prüfen:

- Ist das konfigurierte Fahrzeug bzw. der Speicher unter derselben Ressourcen-ID vorhanden?
- Ist `battery_profile` verfügbar und für das tatsächliche Gerät geeignet?
- Enthält `profile_adjustment.nominal_capacity_wh` bei generischen Profilen die korrekte Kapazität?
- Stimmen die `effective_max_*_power_w`-Werte nach der Anpassung mit den Grenzen
  überein, welche die Energiezentrale übertragen soll?

Das Plugin wechselt keine Profile automatisch und erhöht keine technischen
Profilgrenzen. Für einen echten Konflikt muss die Konfiguration fachlich passend
korrigiert werden. Das neue EOS-Profilmodell verlangt **positive** Leistungs-
Anpassungen; null kann dort nicht als Lade-/Entladesperre übertragen werden.
Solche Synchronisierungen bleiben unbestätigt, statt einen Ersatzwert von 1 W
oder eine unbegrenzte Leistung zu verwenden. Lokale Hardwaregrenzen bleiben aktiv.

Für abwesende Fahrzeuge wird `charge_rates=[0]` gesetzt und das Ladeziel entfernt.
Im Profilmodell bleibt die konfigurierte SoC-Spanne 0–100 %, damit technische
Profilgrenzen auflösbar bleiben. Eine unveränderte positive Nennleistung ist
dabei keine Ladefreigabe. Beim Wiederverbinden werden die erkannten Ladegrenzen
und anschließend das geplante Ladeziel erneut synchronisiert.

Ein gelöschtes Ladeziel eines verbundenen Fahrzeugs mit Profil setzt die obere
SoC-Grenze auf das technische Minimum des Profils statt auf 0 %. Eine Grenze
darunter ergäbe eine leere SoC-Spanne, mit der EOS die gesamte Planung ablehnt.

Die Kostenschätzung verwendet die `effective_*`-Kapazität und Wirkungsgrade aus
EOS. Diese Profilwerte gelten am Referenzbetriebspunkt und sind eine Näherung,
keine zeitaktuelle Messung der Verluste. Fehlen sie, wird keine Null-Effizienz
oder Null-Kapazität erfunden; die bestehende Kostenlogik behandelt den Abruf als
vorübergehend nicht verfügbar und erhält ihren letzten gültigen Bestand.

Vertragsgrundlage:
[EOS-Batterieeinstellungen im betroffenen Build](https://github.com/Akkudoktor-EOS/EOS/blob/7e10f64048657795271df2a62b1cfbb92ca0329c/src/akkudoktoreos/devices/settings/batterysettings.py).
Die Regressionstests verwenden einen lokalen API-Vertrag mit alten und neuen
Antworten; ein Test gegen die konkrete laufende Kundeninstallation steht aus.

## Optimierer OHMRAKEL42 (ab EOS 0.4.0rc4)

Die Diagramme lesen die nativen Antworten des Optimierers:

- `/v1/energy-management/optimization/solution/OHMRAKEL42` (jede Minute): Lauf, Start,
  Slotlänge, geplanter Anteil des ersten Slots, Speicherdaten.
- `/v1/energy-management/optimization/solution` (nur nach einem neuen Lauf): Verläufe je
  Slot für Netz, Last, PV, Preis und **jeden** Speicher und **jedes** Fahrzeug. Beide
  Antworten müssen zum selben Lauf gehören (`optimization_solution_id`); sonst wird einmal
  neu gelesen und danach `start_unknown` gemeldet.
- `/v1/prediction/series` (nur nach einem neuen Lauf): PV, Last und Preis nach dem Ende des
  Plans als Rohwerte. Aufbereitete Reihen wiederholen hinter der letzten Prognose endlos den
  letzten Wert und werden deshalb nicht verwendet. Jeder Slot zeigt den Mittelwert
  und fehlt, wenn EOS ihn nicht ganz kennt. Sind die Rohwerte nicht lesbar, bleibt
  der geplante Zeitraum sichtbar.

Damit erscheinen Prognosen auch dort, wo EOS das GENETIC-Format mit HTTP 409 ablehnt:
bei mehreren Speichern, Wechselrichtern oder Fahrzeugen und bei Plänen mit anteiliger
Entladegrenze. Als Speicherverlauf gilt der Speicher mit der eingestellten EOS-Ressource.
Die geplante Ladeleistung des Speichers ist die Leistung an den Zellen ohne Ladeverluste,
weil die native Antwort keinen Ladewirkungsgrad enthält. Sie liegt deshalb um diese Verluste
unter der aufgenommenen Leistung; auch die lokale PV-Schätzung für Fahrzeuge rechnet damit.

**Entladegrenze:** Bei OHMRAKEL42-Plänen (`id` beginnt mit `plan-ohmrakel42@`) ist
`operation_mode_factor` im Modus `SELF_CONSUMPTION` der erlaubte Anteil der
Entladeleistung, mit der EOS geplant hat (`storage_limits.<Ressource>.max_discharge_power_w`).
Die Energiezentrale begrenzt den Speicher auf diese Leistung, höchstens auf
`battery_discharge_w`. Ist die Angabe von EOS noch nicht gelesen, gilt der Anteil von
`battery_discharge_w`. Frühere Optimierer
meinten mit demselben Faktor das Laden aus PV; dort begrenzt er die Entladung nicht.
Ein Anteil von 1 schränkt nicht ein: Dann gilt allein `battery_discharge_w`. Auch der Anteil
beim Netzladen (`FORCED_CHARGE`, `GRID_SUPPORT_IMPORT`), bei der Entladung ins Netz und beim
Laden eines Fahrzeugs bezieht sich auf die Leistung, mit der EOS geplant hat
(`max_charge_power_w`, `max_discharge_power_w`), höchstens auf die lokale Einstellung.
Netzladen bleibt außerdem unter der Leistung, die EOS dem Wechselrichter dafür zugrunde legt
(`max_grid_charge_power_dc_w`). Solange die Lösung zu einem neuen Plan noch nicht gelesen ist,
gilt als Bezug der kleinere Wert aus bisheriger Angabe und lokaler Einstellung; die Lösung wird
nach einem neuen Plan sofort gelesen.
Während der ausdrücklich erlaubten PV-Unterstützung des Fahrzeugs gilt weiter die
eingestellte Entladeleistung.

**Spitzenlast:** Ist für den Speicher in EOS `adapter_supports_peak_shaving` gesetzt, nennt jede
Anweisung die Bezugsgrenze `peak_shaving_threshold_w`. Die Energiezentrale verringert dann das
Netzladen bis zu dieser Grenze und deckt Bezug darüber in jedem Modus aus dem Speicher, soweit
Ladestand und `battery_discharge_w` es zulassen. Gerade gestartete, am Zähler noch nicht sichtbare
Fahrzeuge und Haushaltsgeräte zählen dabei mit. `grid_limit_w` gilt unabhängig davon weiter.

Anonymisierte Antworten eines echten Laufs mit zwei Speichern und zwei Fahrzeugen liegen
in `tests/fixtures/eos/` (`solution_OHMRAKEL42.json`, `solution.json`,
`plan_OHMRAKEL42.json`, `prediction_outlook.json`).

## Haushaltsgeräte (ab EOS 0.4.0)

Jeder Lauf wird als eigenes Gerät unter `devices/home_appliances` geschrieben: `schedule_mode` `ONCE`,
Lastprofil in 15-Minuten-Schritten, `earliest_start_datetime` und `deadline_datetime` mit
`deadline_policy` `STRICT`. EOS zählt einen gemeldeten Lauf für den ganzen Tag; mit einer festen
Gerätekennung würde ein zweiter Lauf am selben Tag nicht mehr geplant. Die eigene Kennung je Lauf
verhindert außerdem, dass eine Anweisung aus einem älteren Plan einen neuen Lauf startet. Der Start wird
als Messwert `<gerät>.run_started_at` gemeldet, sobald das Gerät ihn bestätigt hat; EOS hält den Lauf dann im Plan und verschiebt ihn nicht.

EOS holt aus `devices/home_appliances` entfernte Geräte zurück, wenn danach die gesamte Konfiguration über
`PUT /v1/config` geschrieben wird (geprüft mit 0.4.0.dev). Die Integration merkt sich ihre Kennungen deshalb
90 Tage lang und entfernt zurückgekehrte Läufe bei der nächsten Prüfung, spätestens nach etwa fünf Minuten.

Liegt `devices/max_home_appliances` unter der Zahl der Geräte, lehnt EOS die gesamte Planung ab
(HTTP 422), auch für den Speicher. Die Integration hebt den Wert deshalb vor dem Schreiben an und
prüft ihn danach regelmäßig, auch wenn er später gesenkt wird.

## Prognose aus der GENETIC-Lösung

Kennt EOS den nativen Endpunkt nicht (HTTP 404 oder 422), liest die Energiezentrale die
GENETIC-Lösung (`/v1/energy-management/optimization/solution/GENETIC`). Antworten im
Kompatibilitätsformat von EOS 0.4.0 haben drei Unterschiede zu älteren Versionen:

- `start_solution_datetime` ist leer. Die Startzeit von Slot 0 kommt dann aus
  `/v1/health` (`energy-management.start_datetime`). `start_hour` ist die Stunde in
  der in EOS eingestellten Zeitzone (`general.timezone` aus `/v1/config`, höchstens
  stündlich neu gelesen); `/v1/health` kann die Zeit auch in UTC (`…Z`) liefern.
  Die Startzeit wird deshalb in diese Zeitzone umgerechnet; ohne gültige Zeitzone
  gilt ihr eigener Versatz. Passt die Stunde nicht, wird die Lösung verworfen und
  beim nächsten Abruf neu gelesen.
- Die Eingangsreihen in `parameters.ems` (PV, Last, Preise) beginnen um Mitternacht
  der EOS-Zeitzone statt bei Slot 0. Den Versatz bestimmt die seitdem tatsächlich
  vergangene Zeit, unabhängig von der Schreibweise der Startzeit und auch an Tagen mit
  Zeitumstellung; die geplanten Preise der Ergebnisreihe bestätigen die richtige Stunde.
- Der erste Ergebnis-Slot deckt nur `first_slot_fraction` seines Intervalls ab;
  seine Energie wird über diese kürzere Dauer in Leistung umgerechnet.

Ältere Versionen ohne `first_slot_fraction` werden unverändert gelesen, ohne
zusätzlichen Abruf von `/v1/health`.

Anonymisierte echte Antworten von EOS (Health, stündliche GENETIC-Lösung und
Preisprognose, Zeiten in UTC) liegen in `tests/fixtures/eos/`. Die Tests lesen sie
in beiden Schreibweisen der Startzeit (`…Z` und lokaler Versatz). Neue Formate einer
EOS-Version kommen dort als weitere anonymisierte Antwort dazu: Struktur und Zeiten
bleiben original, Mess- und Verbrauchswerte, Standort und Zugangsdaten werden ersetzt
bzw. entfernt.

## Prognoseübersicht (Seite Prognosen)

Die Seite **Prognosen** liest `GET /v1/prediction/overview` (Parameter `past_days` und `future_days`). Der
Endpunkt liefert Prognosen, Messwerte und Pläne in einer Antwort; jeder Abschnitt fehlt (`null`), wenn EOS
dafür keine Daten hat. Die Liste `notes` sagt, warum: Je Abschnitt (`pv`, `load`, `price`, `battery`,
`weather`, `heat`, `days`) steht ein Code (`not_configured`, `no_data`, `no_plan`,
`measurement_not_configured`, `no_measurements`; beim Heizplan zusätzlich `thermal_not_planned`,
`thermal_heat_plan_failed` und `thermal_protection_violated` mit dem Text von EOS). Die Seite graut den
Reiter eines fehlenden Abschnitts mit Hinweis aus; ein EOS ohne `notes` zeigt nur die Abschnitte mit
Daten. Der Abschnitt `heat` erscheint, sobald eine Wärmequelle eingerichtet ist (ohne Plan mit leeren
Zonen und einem Hinweis). Er enthält die laufende und die nächste Abwesenheit aus dem
Abwesenheitsspeicher, solange die Präsenzprognose `PresenceHistory` eingestellt ist; ohne sie
ignoriert der Planer Abwesenheiten, und die Seite zeigt sie nicht.

Antwortet EOS auf diesen Pfad mit HTTP 404 oder 405, kennt es den Endpunkt noch nicht: Die Integration
meldet der Seite den Status `unsupported`, und die Seite verlangt ein EOS-Update. Der Preisbereich mit
Unsicherheitsband setzt den Preisanbieter `ElecPriceResidualLoad` voraus, der Heizplan den Optimierer
OHMRAKEL42, die gelernten PV-Korrekturen den adaptiven PV-Anbieter.

## Kennfelder bearbeiten (Einstellungen → Kennfelder)

Die Ansicht nutzt die Profil-Schnittstelle von EOS: `GET /v1/profile`, `GET /v1/profile/{kind}`,
`GET /v1/profile/{kind}/schema`, `GET`, `PUT` und `DELETE /v1/profile/{kind}/{name}` für die Arten `battery` und `inverter`;
die Zuordnung zum Gerät über `GET /v1/config/devices` und `PUT /v1/config/devices/…`, dauerhaft über `PUT /v1/config/file`.
Nichts davon ist in der Integration festgelegt: Profilnamen, Standardprofile und Dokumente kommen aus EOS. Die Kurven eines
Elektroautos sind Batterieprofile (`devices.electric_vehicles`, `battery_profile`), die der Wärmepumpe liegen als
`custom_profile` am Gerät (`devices/heat_sources/<id>/heat_pump`). Die Kurven, die der Endpunkt liefert, gelten **vor der
Anpassung an das Gerät**; die Ansicht sagt das an den Kurven.

Was die Ansicht von EOS nutzt, und was sie ohne die jeweilige Funktion tut (eine ältere EOS-Version lässt die Funktion weg,
die Ansicht bietet dann nur an, was es gibt):

| Funktion in EOS | Seit | Ansicht |
| --- | --- | --- |
| `source` (`package` oder `user`) und `packaged` je Profil in `GET /v1/profile/{kind}` | 0.4.1 | Plakette „Standard von EOS“, „Benutzerdefiniert“ oder „Benutzerdefiniert (ersetzt ein Standardprofil)“. Eine Benutzerdatei gleichen Namens hat in EOS Vorrang vor dem Paketprofil. |
| `DELETE /v1/profile/{kind}/{name}` | 0.4.1 | „Eigene Datei entfernen“ nur für eine Benutzerdatei, die ein Paketprofil ersetzt, und nur nach Bestätigung mit der Liste aller Geräte, die das Profil nutzen. Danach gilt das Paketprofil wieder. Antwortet EOS mit 409 („in use“), erscheint dessen Meldung. |
| `profile_adjustment.charge_efficiency`, `discharge_efficiency`, `dc_to_ac_efficiency`, `ac_to_dc_efficiency` | 0.4.1 | Eingabe „Bekannter Wirkungsgrad dieses Geräts (%)“ unter jeder Wirkungsgradkurve; gespeichert wird der Bruchteil (94 % → 0.94). Entfernen bringt die Kurve des Profils zurück. Ein Wirkungsgrad 0 gibt es nur für `ac_to_dc_efficiency` und schaltet das Laden aus dem Netz aus. |
| Profilfeld `scale_efficiency_curves` (PR Akkudoktor-EOS/EOS#1751) | Hauptzweig | Hat das Profil das Feld, skaliert EOS die Kurve so, dass sie bei der größten Leistung der Richtung (vor vorübergehender Drosselung) genau den bekannten Wert ergibt. Die Integration rechnet die umgerechnete Kurve mit der Regel von EOS (Panelaktion `profiles`, Operation `curve`), legt das Verlustmodell darauf und zeigt sie als „Ihr Gerät“. Ohne das Feld (EOS 0.4.1, `legacy-flat`) ist der Wert ein konstanter Wirkungsgrad, und die Ansicht zeigt eine waagerechte Linie. |
| Batterieprofil `generic-ev` und `efficiency_reference_capacity_wh` (PR Akkudoktor-EOS/EOS#1750) | Hauptzweig | Fahrzeuge ohne eigenes `battery_profile` nutzen `generic-ev` (AC-Kette einschließlich Bordladegerät, feste Referenzkapazität 50 000 Wh). Die Ansicht nimmt es als Standard des Fahrzeugs, wenn EOS es als mitgeliefert auflistet; ohne es zeigt sie das Batterieprofil, das EOS wirklich nutzt, mit einem Hinweis. |
| Wechselrichterprofil `standby_power_w` | Hauptzweig | Feld „Eigenverbrauch im Leerlauf (W)“ mit dem Hinweis, dass die 13 W des Standardprofils eine Schätzung sind und bei Hauslast mit Eigenverbrauch 0 W im eigenen Profil gehören. Ein Dokument ohne das Feld zeigt es nicht. |
| `HTTP 400/409/422` mit `detail` bei einer abgelehnten Änderung | 0.4.1 | Die Meldung von EOS erscheint als einfacher Text unter dem festen Hinweis (höchstens 600 Zeichen, ohne Steuerzeichen, nicht im Protokoll). Alle Eingaben bleiben stehen. |

**Verlustmodell der Wirkungsgradkurven.** Die Ansicht zeichnet jede Richtung als `η = x / (x + a + b·x + c·x²)` mit `a, b, c ≥ 0`
(`x` der Lastanteil des Wechselrichters oder Laders, beim Akku die absolute C-Rate): Leerlaufverlust `a`, lastabhängiger Verlust
`b` und Widerstandsverlust `c`. Angepasst wird ein gewichteter Kleinste-Quadrate-Fit von `1/η − 1` über die sieben nicht leeren
Teilmengen von {a, b, c}; gewählt wird die Teilmenge mit der kleinsten Abweichung, bei Gleichstand (Unterschied höchstens
`max(1e-9 · Bestwert, 1e-16)`) die mit weniger Termen, dann in der Reihenfolge a, b, c, wie im EOS-Kern. Aus
weniger als drei verschiedenen Leistungen wird nicht angepasst. Gespeichert werden Stützwerte auf einem Raster wie im EOS-Kern (Wechselrichter und Lader
Lastanteil 0,01 bis 1,00 in Schritten von 0,01, bei letzter Stützstelle unter 1 an dieser abgeschnitten und bei einer über 1 um sie
ergänzt; Akku 100 Schritte bis zur höheren von höchster C-Rate eines Geräts der Kurve und letzter gespeicherter C-Rate, solange diese höchstens 3 C
beträgt, darüber nur bis zur C-Rate der Geräte, ohne Gerätewerte 3 C. Ein Akku mit dem Profil `legacy-flat` hat die Stützstellen 0 und 1000 C; mit der Achse bis
1000 C läge die Form des Modells weit außerhalb jedes Geräts; liegt die erste gespeicherte Stützstelle unter dem Rasteranfang, kommt sie wie
im Kern als Punkt dazu) in dem Schema, das das
Profil schon hat; ein Akku-Dokument bekommt `interpolation: linear` und `out_of_range_behavior: clamp_to_nearest`, ein
Wechselrichter-Dokument behält seine Schlüssel (`description`, `load_fraction`, `efficiency`). Auf dem gleichmäßigen Raster würde die
lineare Interpolation in den ersten Zellen unterhalb von etwa 5 % Last, wo der Wirkungsgrad steil fällt, bis etwa 1,7 Prozentpunkte
vom Modell abweichen. Deshalb wird eine Zelle halbiert, solange die Mitte der Geraden um mehr als 0,05 Prozentpunkte vom Modell
abweicht (höchstens sechsmal); alle Punkte des gleichmäßigen Rasters bleiben dabei zunächst. Die Abstände der Punkte zur Sehne werden
an den exakten Modellwerten gemessen wie im EOS-Kern, erst die gespeicherten Werte sind auf sechs Stellen gerundet. Dieses verfeinerte Raster (102 bis 115
Punkte) wird ausgedünnt, weil jeder Stützpunkt EOS bei jedem Nachschlagen Zeit kostet (Douglas-Peucker): Erster und letzter Punkt bleiben;
für ein Segment bleibt der Rasterpunkt, an dem die Sehne am weitesten vom Modell abweicht, wenn das mehr als 4·10⁻⁴ (0,04 Prozentpunkte)
ist, und beide Hälften werden weiter geteilt. Danach wird der wahre Höchstfehler der Geraden gegen das exakte Modell auf einem zehnfach
feineren Gitter geprüft; er muss höchstens 5·10⁻⁴ betragen, sonst bleibt das verfeinerte Raster ganz erhalten. Bei den mitgelieferten
Kurven bleiben so 36 (generic-hybrid DC→AC), 38 (AC→DC), 10 (generic-lfp Laden), 12 (Entladen) und 47 Punkte (generic-ev Laden) übrig;
die Gerade weicht nirgends um mehr als 0,05 Prozentpunkte vom Modell ab (gemessen höchstens 0,049). Die Rechnung liegt in
`energy/eos/profile_loss.py`, die Ansicht in `profile_view.py`, die Prüfungen in `profile_checks.py`; das Panel sendet nur Griffe,
getippte Werte und die Operation `check`.

**Physikalische Prüfungen.** Grenzkarten und COP werden nicht angepasst, sondern geprüft (Operation `check`, reine Rechnung ohne
EOS-Zugriff): Leistungsgrenzen nie negativ, null außerhalb der harten Abschaltgrenzen, über der Temperatur erst steigend, dann
fallend, Ladegrenze bei Ladestand ab 50 % nicht steigend, Entladegrenze bis 50 % nicht fallend; COP über 1 und höchstens
`(T_Vorlauf + 273,15) / (T_Vorlauf − T_außen)`, mit der Außentemperatur steigend, mit der Vorlauftemperatur fallend. Bei einem
Verstoß erscheint ein Hinweis; nichts wird stillschweigend geändert. „Stimmig machen“ senkt nur die unmöglichen Werte in einem
Durchgang und erhöht nie einen. Ein COP über dem Carnot-Wert wird beim Eintippen auf den Carnot-Wert begrenzt.

Gespeichert wird ein bekannter Wirkungsgrad immer am Gerät (`profile_adjustment`), nie im Profil; eine eigene Kurve ist ein
vollständiges Dokument unter einem neuen Namen (`PUT /v1/profile/{kind}/{name}`), das erst nach der geprüften Antwort von EOS dem
Gerät zugewiesen wird. Ändert man ein Profil unter seinem eigenen Namen, ändert es sich für alle Geräte, die es nutzen; die Ansicht
nennt sie und verlangt eine Bestätigung, sonst entsteht eine Kopie nur für dieses Gerät. Eine selbst gezeichnete Wirkungsgradkurve gilt
genau so wie gezeichnet: Beim Speichern entfernt die Ansicht den bekannten Wirkungsgrad des Geräts für genau diese Richtung aus
`profile_adjustment`, sonst würde EOS die Messpunkte damit ein zweites Mal skalieren (mit `scale_efficiency_curves`) oder durch
eine Konstante ersetzen (ohne); ein Satz in der Speichermeldung sagt das. EOS entscheidet je Richtung
(`_device_efficiency_curves`, `inverterresolution`), deshalb bleiben das Profildokument mit seinem Flag und die andere Richtung
mit ihrem Wert unverändert. Eine 0 für `ac_to_dc_efficiency` (Laden aus dem Netz aus) ist ein Schalter und bleibt. Trägt man später
einen Wert für eine eigene Kurve ein, warnt die Ansicht vor der erneuten Skalierung.

Was EOS dafür noch fehlt (die Ansicht behilft sich, wie angegeben):

| Lücke in EOS | Folge in der Ansicht |
| --- | --- |
| Kein Endpunkt für die Kennfelder der Wärmepumpen-Presets (COP, Heizleistung); die Preset-Namen stehen nur im Enum von `/openapi.json` (`HeatPumpConfiguration.preset`). | Ein Preset wird nur mit Namen gezeigt; ein eigenes Kennfeld beginnt leer (Typ und maximale Heizleistung eingeben, COP-Werte eintragen). |
| Kein Endpunkt für die wirksame Kurve eines Geräts. | Die Umrechnung eines bekannten Wirkungsgrads spiegelt die Regeln von EOS und kann abweichen, wenn EOS sie ändert. |
| Das Verlustmodell (`a + b·x + c·x²`) kennt EOS 0.4.1 nicht; EOS interpoliert die gespeicherten Stützwerte. | Die Ansicht speichert nur die Stützwerte, die die Gerade braucht (bei den Standardkurven 10 bis 47, unten dicht, im flachen Teil dünn) mit linearer Interpolation; sie weichen höchstens 0,05 Prozentpunkte vom Modell ab. |
| Überschreibt ein eigenes Profil ein mitgeliefertes gleichen Namens, liefert kein Endpunkt das mitgelieferte Dokument; es gibt es erst nach `DELETE` wieder. | Die gestrichelte Vergleichskurve fehlt, „Standard wiederherstellen“ ist gesperrt; „Eigene Datei entfernen“ bringt das Original zurück. |
| Kein Endpunkt „welche Geräte nutzen dieses Profil“ (nur in der Antwort von `DELETE`). | Die Integration rechnet es aus `GET /v1/config/devices`. |
| Das Schema nennt nur den Aufbau, nicht die Regeln (streng steigende Achsen, Wirkungsgrad in (0, 1], Kennfeld passend zu den Achsen). | Die Ansicht prüft diese Regeln selbst und lehnt vor dem Senden ab. |
| `source` sagt nur „Paket“ oder „Benutzer“; welches Gerät oder welche Messung hinter einem eigenen Profil steht, erfährt man nicht (Dokumente mit `extra=forbid`). | Die Herkunft einer eigenen Kurve bleibt unbekannt. |
| `PUT /v1/config/file` kann mit HTTP 409 scheitern. | Die Ansicht meldet „gespeichert, aber nicht dauerhaft“. |

**Wirksame Kurve eines Geräts.** EOS wertet das Profil je Gerät aus (`batteryresolution.py`, `inverterresolution.py`): Die
Wirkungsgradkurven einer Batterie gelten über C-Rate mal `efficiency_reference_capacity_wh` des Profils, sonst mal der wirksamen
Kapazität des Geräts; die Grenzkennfelder gelten über C-Rate mal wirksamer Kapazität, danach begrenzen Profil und Anlage die
Leistung (ein generisches Profil ohne eigene Leistungsgrenze, etwa `generic-ev`, auf 5000 W, solange `profile_adjustment` keine
Grenze setzt). Beim Wechselrichter gelten die Kurven über den Lastanteil der Nennleistung, die Optimierer lesen sie über den
Lastanteil der abgeregelten Maximalleistung. Die Ansicht bildet die Achsenumrechnung nach (Watt der Wirkungsgrade über die
Referenzkapazität des Profils, sonst die Gerätekapazität; Watt der Wechselrichter über die Nennleistung) und zeigt die wirksamen
Werte von EOS (`effective_*`) daneben. Die Schätzung eines bekannten Wirkungsgrads spiegelt zusätzlich `PrecomputedCurve.with_efficiency_at`
(`1 − Faktor · (1 − Wirkungsgrad)` mit Faktor `(1 − Wert) / (1 − Profilwert am Bezugspunkt)`, sonst konstant), `_device_efficiency_curves`
und `_adjusted_profile_values`; die Bezugsleistung einer Batterie nimmt sie aus `effective_max_charge_power_w` und
`effective_max_discharge_power_w` von EOS, die eines Wechselrichters aus Nennleistung, `max_power_w` und `max_ac_charge_power_w` des
Geräts. Geänderte Grenzkennfelder, die Temperaturabregelung und die vom Optimierer abgetasteten Kurven rechnet sie nicht nach;
eine geänderte Leistungsgrenze wirkt in der Schätzung erst nach dem Speichern. Was fehlt: ein Endpunkt, der die wirksamen Kurven
**eines Geräts** liefert, etwa `GET /v1/config/devices/{collection}/{id}/effective_curves`, mit Wirkungsgrad über Leistung in Watt
(Laden und Entladen, beim Wechselrichter DC→AC und AC→DC), den Leistungsgrenzen in Watt über Ladestand und Temperatur (Batterie)
bzw. `max_power_w`, `power_fraction`, `max_ac_charge_power_w` und `standby_power_w` (Wechselrichter) beim angefragten Betriebspunkt
(Temperatur, Ladestand). Wozu: Die Ansicht müsste die Regeln von EOS nicht mehr nachbilden und könnte die Kurve zeigen, die der
Optimierer wirklich benutzt, samt Anlagengrenzen und Abregelung.

## English

Both legacy flat EOS settings and the battery-profile API in development build
0.3.0.dev2611122196862169 are supported. Detection uses returned fields per device,
not version string comparisons. Capacity and power adjustments are merged into
`profile_adjustment`; selected profiles, unrelated adjustments and other devices
are preserved. Computed `effective_*` and `measurement_*` outputs are not sent back.
Targets, charging rates and minimum charging power remain at the top level.

Confirmation checks both configured adjustments and their resolved effective
values. An unresolved profile or a different effective power remains an error:
local control and EOS factors must use matching power ratings. Select a suitable
profile and correct capacity in EOS; the integration does not replace profiles
or raise their technical limits. Zero power adjustments are unsupported by the
new API and rejected before writing, never replaced with a fictitious positive
or unlimited rating.

Absent vehicles use zero charge rates and cleared goals, with the profile's
configured SoC policy range kept at 0–100 %. Clearing the goal of a connected vehicle with
a profile sets the upper SoC limit to the technical minimum of the profile rather than
0 %: EOS refuses the whole plan for an empty SoC range. Positive nameplate power does not
enable charging. Reconnection re-synchronizes limits and goals. Accounting reads
resolved effective capacity/efficiencies at the profile reference point; missing
values remain unavailable, while the existing ledger retains its last valid data.
Tests cover both API contracts; validation against the customer's running EOS
instance remains outstanding.

After saving a one-time charging goal, EOS must confirm the new inputs and publish
a plan whose `generated_at` is at least 120 seconds after the last goal/charger
limits confirmation. Elapsed wall-clock time does not make an older generation
usable. Actual waiting time therefore also depends on EOS's optimization interval;
HA polls plans every 15 seconds. The panel distinguishes syncing vehicle settings
from waiting for the updated plan. Unchanged battery bounds retain their existing
confirmation and pending sync; saving default bounds for the first time still
enables synchronization.

Failed goal/limits requests retry after 30 seconds; confirmed battery and charger
limits are rechecked every 60 seconds. Real communication/readback failures remain
warnings. Failed synchronizations log their operation and exception class on first
occurrence, without private exception messages. The cached-plan warning means a
plan fetch failed, rather than simply that a new optimization is running.
A valid cached plan can be used for at most
five minutes. Missing/stale PV readings remain visible and are never replaced
with zero.

### Optimizer OHMRAKEL42 (EOS 0.4.0rc4 and newer)

The charts read the native answers: `/solution/OHMRAKEL42` every minute, and for each new run
`/solution` with the curves of every storage and vehicle plus the raw PV, load and price
predictions after the planned slots. Both solution answers must belong to the same run
(`optimization_solution_id`). Plans that EOS refuses to express as GENETIC (HTTP 409: several
storages, inverters or vehicles, or a partial discharge limit) are therefore shown as well. The
planned charging power of the storage is the power at the cells, without charging losses. The slots after the plan
show the mean of the raw predictions and are left out when EOS does not know all of them.

In OHMRAKEL42 plans (`id` starts with `plan-ohmrakel42@`) the factor of `SELF_CONSUMPTION` is the
permitted share of the discharge power EOS planned with (`max_discharge_power_w`), and the storage is
limited to it, except while the opt-in PV support of a vehicle is active. Until that figure has been
read, the share applies to `battery_discharge_w`. Earlier optimizers used
that factor for charging from PV; there it never limits the discharge.
The shares of grid charging, of discharging into the grid and of vehicle charging also refer to the
power EOS planned with (`max_charge_power_w`, `max_discharge_power_w`), at most the local setting;
grid charging also stays below `max_grid_charge_power_dc_w`. Until the solution of a new plan has
been read, the smaller one of the former figure and the local setting is the base; the solution is
read at once after a new plan. If EOS names `peak_shaving_threshold_w` in an instruction
(`adapter_supports_peak_shaving`), grid charging stays below it and import above it is covered from
the storage in every mode, within its SoC and `battery_discharge_w`.

### Chart forecast from the GENETIC solution

An EOS without the native endpoint (HTTP 404 or 422) is read in the GENETIC format. EOS 0.4.0rc4 serves
it as a compatibility format, but without `start_solution_datetime`, with
`parameters.ems` indexed from midnight of the EOS timezone and with a first result slot covering
only `first_slot_fraction` of its interval. The start of slot 0 is then read from
`/v1/health` (`energy-management.start_datetime`) and must match `start_hour`; the
input offset is the real time since that midnight, whatever offset the start carries and
also on clock change days, confirmed by the planned prices.
Older answers without `first_slot_fraction` are read as before, without a health request.

Anonymized real EOS answers (health, hourly GENETIC solution and price prediction, UTC times)
are in `tests/fixtures/eos/`; the tests read them with both forms of the start time (`…Z`
and a local offset). New formats of an EOS version are added there as further anonymized
answers: structure and times stay original, measured values, location and credentials are
replaced or removed.

### Forecast overview (page Forecasts)

The page **Forecasts** reads `GET /v1/prediction/overview` (parameters `past_days` and `future_days`). The
endpoint returns forecasts, measurements and plans in one answer; every section is `null` when EOS has no
data for it. The list `notes` says why: each section (`pv`, `load`, `price`, `battery`, `weather`, `heat`,
`days`) has a code (`not_configured`, `no_data`, `no_plan`, `measurement_not_configured`,
`no_measurements`; for the heat plan also `thermal_not_planned`, `thermal_heat_plan_failed` and
`thermal_protection_violated` with the text of EOS). The page greys out the tab of a missing section and
gives the reason; an EOS without `notes` shows only the sections with data. The section `heat` appears as
soon as a heat source is set up (without a plan it has empty zones and a note). It carries the running
and the next absence of the absence store while the presence forecast `PresenceHistory` is set; without
it the planner ignores absences and the page does not show them.

If EOS answers this path with HTTP 404 or 405 it does not know the endpoint yet: the integration
reports the status `unsupported` to the page, which asks for an EOS update. The price section with its
uncertainty band needs the price provider `ElecPriceResidualLoad`, the heat plan needs the optimizer
OHMRAKEL42 and the learned PV corrections need the adaptive PV provider.

### Editing characteristic maps (Settings → Characteristic maps)

The view uses the profile interface of EOS: `GET /v1/profile`, `GET /v1/profile/{kind}`, `GET /v1/profile/{kind}/schema`, `GET`,
`PUT` and `DELETE /v1/profile/{kind}/{name}` for the kinds `battery` and `inverter`; the assignment to the device through
`GET /v1/config/devices` and `PUT /v1/config/devices/…`, made permanent through `PUT /v1/config/file`. None of it is fixed in the
integration: profile names, default profiles and documents come from EOS. The curves of an electric car are battery profiles
(`devices.electric_vehicles`, `battery_profile`), those of a heat pump are the `custom_profile` of the device
(`devices/heat_sources/<id>/heat_pump`). The curves the endpoint delivers apply **before the adjustment to the device**; the view
says so on the curves.

What the view uses from EOS, and what it does without the function (an older EOS version lacks it, and the view then offers only
what exists):

| Function in EOS | Since | View |
| --- | --- | --- |
| `source` (`package` or `user`) and `packaged` per profile in `GET /v1/profile/{kind}` | 0.4.1 | Badge "Standard from EOS", "Custom" or "Custom (replaces a standard profile)". A user file of the same name takes precedence over the packaged profile in EOS. |
| `DELETE /v1/profile/{kind}/{name}` | 0.4.1 | "Remove own file" only for a user file that replaces a packaged profile, and only after a confirmation that lists every device that uses the profile. Afterwards the packaged profile applies again. If EOS answers 409 ("in use") its message is shown. |
| `profile_adjustment.charge_efficiency`, `discharge_efficiency`, `dc_to_ac_efficiency`, `ac_to_dc_efficiency` | 0.4.1 | Input "Known efficiency of this device (%)" under each efficiency curve; the fraction is stored (94 % → 0.94). Removing it brings the curve of the profile back. An efficiency of 0 exists only for `ac_to_dc_efficiency` and switches off charging from the grid. |
| Profile field `scale_efficiency_curves` (PR Akkudoktor-EOS/EOS#1751) | main | If the profile has the field, EOS scales the curve so that it gives exactly the known value at the maximum power of the direction (before temporary throttling). The integration computes the converted curve with the rule of EOS (panel action `profiles`, operation `curve`), lays the loss model on it and shows it as "Your device". Without the field (EOS 0.4.1, `legacy-flat`) the value is one constant efficiency and the view shows a horizontal line. |
| Battery profile `generic-ev` and `efficiency_reference_capacity_wh` (PR Akkudoktor-EOS/EOS#1750) | main | Vehicles without their own `battery_profile` use `generic-ev` (AC chain including the on-board charger, fixed reference capacity 50,000 Wh). The view uses it as the vehicle default when EOS lists it as packaged; without it, it shows the battery profile EOS really uses, with a note. |
| Inverter profile `standby_power_w` | main | Field "Own consumption at idle (W)" with the note that the 13 W of the standard profile are an estimate and belong as 0 W in an own profile if the house load already contains it. A document without the field does not show it. |
| `HTTP 400/409/422` with `detail` for a refused change | 0.4.1 | The message of EOS appears as plain text under the fixed note (at most 600 characters, no control characters, not in the log). Every input stays. |

**Loss model of the efficiency curves.** The view draws every direction as `η = x / (x + a + b·x + c·x²)` with `a, b, c ≥ 0`
(`x` the load share of the inverter or charger, for a battery the absolute C-rate): idle loss `a`, load-dependent loss `b` and
resistive loss `c`. A weighted least-squares fit of `1/η − 1` runs over the seven non-empty subsets of {a, b, c}; the subset with
the smallest deviation wins, ties (a difference of at most `max(1e-9 · best, 1e-16)`) go to the one with fewer terms, then in
the order a, b, c, as in the EOS core. Fewer than three different powers are not fitted. What is
stored are samples on a grid like in the EOS core (inverter and charger load share 0.01 to 1.00 in steps of 0.01, cut off at the last
breakpoint if that is below 1 and extended by it if above 1; battery 100 steps up to the higher of the highest C-rate any device of the curve
reaches and the last stored C-rate while that is at most 3 C, above that only up to the C-rate of the devices, without device values 3 C. A battery with the profile `legacy-flat` has the
breakpoints 0 and 1000 C; with the axis up to 1000 C the shape of the model would lie far outside every device; a first stored breakpoint below the start of the grid is added as a point, like in the core) in the schema the profile already has; a battery document gets `interpolation: linear` and
`out_of_range_behavior: clamp_to_nearest`, an inverter document keeps its keys (`description`, `load_fraction`, `efficiency`).
On the uniform grid, linear interpolation would differ from the model by up to about 1.7 percentage points in the first cells
below about 5 % load, where the efficiency falls steeply. So a cell is halved while the middle of its line differs from the
model by more than 0.05 percentage points (at most six times); all points of the uniform grid stay at first. The distances of the points
from the chord are measured at the exact model values like in the EOS core; only the stored values are rounded to six decimals. This refined grid
(102 to 115 points) is thinned, because every stored point costs EOS time on each lookup (Douglas-Peucker): the first and the last point
stay; for a segment, the grid point where the chord is farthest from the model stays if that is more than 4·10⁻⁴ (0.04 percentage
points), and both halves are examined again. The true maximum error of the line against the exact model is then checked on a grid ten
times finer; it must be at most 5·10⁻⁴, otherwise the whole refined grid is kept. The packaged curves keep 36 (generic-hybrid DC to AC),
38 (AC to DC), 10 (generic-lfp charge), 12 (discharge) and 47 points (generic-ev charge); the line nowhere differs from the model by
more than 0.05 percentage points (at most 0.049 measured). The computation lives in `energy/eos/profile_loss.py`, the view in `profile_view.py` and the checks in `profile_checks.py`; the panel only sends
handles, typed values and the operation `check`.

**Physical checks.** Limit maps and COP are not fitted but checked (operation `check`, a pure computation without EOS access):
power limits never negative, zero outside the hard cut-offs, rising and then falling over temperature, charge limit not rising
for a state of charge from 50 %, discharge limit not falling up to 50 %; COP above 1 and at most
`(T_flow + 273.15) / (T_flow − T_outdoor)`, rising with the outdoor temperature, falling with the flow temperature. A violation
shows a warning; nothing is changed silently. "Make consistent" lowers only the impossible values in one pass and never raises
one. A COP above the Carnot value is limited to the Carnot value when typed.

A known efficiency is always stored on the device (`profile_adjustment`), never in the profile; an own curve is a complete
document under a new name (`PUT /v1/profile/{kind}/{name}`) that is assigned to the device only after EOS answered and the answer
was checked. Changing a profile under its own name changes it for every device that uses it; the view names them and asks for a
confirmation, otherwise a copy for this device only is made. An efficiency curve the person drew applies exactly as drawn: on saving, the view
removes the known efficiency of the device for exactly that direction from `profile_adjustment`, as EOS would otherwise scale
the measured points a second time (with `scale_efficiency_curves`) or replace them by a constant (without it); one sentence in
the save message says so. EOS decides per direction (`_device_efficiency_curves`, `inverterresolution`), so the profile document
with its flag and the other direction with its value stay as they are. A 0 for `ac_to_dc_efficiency` (charging from the grid off)
is a switch and stays. If a value for an own curve is entered later, the view warns that it scales the curve again.

What EOS still lacks for this (the view works around it as stated):

| Gap in EOS | Consequence in the view |
| --- | --- |
| No endpoint for the maps of the heat pump presets (COP, heating power); the preset names exist only in the enum of `/openapi.json` (`HeatPumpConfiguration.preset`). | A preset is shown by name only; an own map starts empty (enter type and maximum heating power, then the COP values). |
| No endpoint for the effective curve of one device. | The conversion of a known efficiency mirrors the rules of EOS and can deviate if EOS changes them. |
| EOS 0.4.1 does not know the loss model (`a + b·x + c·x²`); it interpolates the stored samples. | The view stores only the samples the line needs (10 to 47 on the packaged curves, dense at the low end, thin in the flat part) with linear interpolation; they deviate from the model by at most 0.05 percentage points. |
| If an own profile overrides a packaged one of the same name, no endpoint delivers the packaged document; it is back only after `DELETE`. | The dashed comparison curve is missing, "Restore standard" is disabled; "Remove own file" brings the original back. |
| No endpoint "which devices use this profile" (only in the answer of `DELETE`). | The integration works it out from `GET /v1/config/devices`. |
| The schema gives the structure only, not the rules (strictly increasing axes, efficiency in (0, 1], map matching the axes). | The view checks these rules itself and refuses before sending. |
| `source` only says "package" or "user"; which device or measurement stands behind an own profile is not known (documents are `extra=forbid`). | The origin of an own curve stays unknown. |
| `PUT /v1/config/file` can fail with HTTP 409. | The view reports "saved, but not permanent". |

**Effective curve of a device.** EOS evaluates the profile per device (`batteryresolution.py`, `inverterresolution.py`): the
efficiency curves of a battery apply over C-rate times `efficiency_reference_capacity_wh` of the profile, otherwise times the
effective capacity of the device; the limit maps apply over C-rate times the effective capacity, after which profile and
installation cap the power (a generic profile without its own power limit, such as `generic-ev`, at 5000 W as long as
`profile_adjustment` sets no limit). For an inverter the curves apply over the load fraction of the nominal power; the
optimizers read them over the load fraction of the derated maximum power. The view mirrors the axis conversion (watt of the
efficiencies over the reference capacity of the profile, otherwise the device capacity; watt of the inverter over its nominal
power) and shows the effective values of EOS (`effective_*`) next to it. The estimate of a known efficiency also mirrors
`PrecomputedCurve.with_efficiency_at` (`1 − factor · (1 − efficiency)` with factor `(1 − value) / (1 − profile value at the
reference point)`, otherwise constant), `_device_efficiency_curves` and `_adjusted_profile_values`; the reference power of a
battery comes from `effective_max_charge_power_w` and `effective_max_discharge_power_w` of EOS, that of an inverter from the
nominal power, `max_power_w` and `max_ac_charge_power_w` of the device. Changed limit maps, temperature derating and the curves
the optimizer samples are not recomputed; a changed power limit shows in the estimate only after it is saved. What is missing: an
endpoint returning the effective curves **of one device**, for example `GET /v1/config/devices/{collection}/{id}/effective_curves`,
with efficiency over power in watt (charging and discharging; for an inverter DC→AC and AC→DC), the power limits in watt over
state of charge and temperature (battery) or `max_power_w`, `power_fraction`, `max_ac_charge_power_w` and `standby_power_w`
(inverter), at the requested operating point (temperature, state of charge). Why: the view would not have to copy the rules of
EOS and could show the curve the optimizer really uses, including installation limits and derating.
