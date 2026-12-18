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

## Prognose für die Diagramme (EOS 0.4.0rc4)

Die Diagramme lesen die Prognose aus der GENETIC-Lösung
(`/v1/energy-management/optimization/solution/GENETIC`). Ab EOS 0.4.0rc4 rechnet
der Optimierer OHMRAKEL42; der GENETIC-Endpunkt bleibt als Kompatibilitätsformat
erhalten, aber mit drei Unterschieden:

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

### Chart forecast (EOS 0.4.0rc4)

The charts read the GENETIC solution. EOS 0.4.0rc4 (optimizer OHMRAKEL42) still
serves it as a compatibility format, but without `start_solution_datetime`, with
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
