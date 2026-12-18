# Tests

## Was getestet wird
- **Fachlich:** was eine Installation erlebt: gesendete Gerätebefehle, Ladeentscheidungen,
  Hinweise, Logeinträge, an EOS übertragene Werte, gespeicherter Zustand, Berichte.
- **Technisch:** Verträge an Grenzen: HTTP/Modbus/OCPP gegen lokale Emulatoren, HA über die
  echte State-Machine, Plugin-Schnittstelle, Release-Werkzeuge gegen ein Fake-GitHub.
- Nicht an der Implementierung festmachen: keine Aufrufe privater Funktionen zählen, keine
  internen Zwischenwerte prüfen, keine Mocks der eigenen Logik. Ein Refactoring ohne
  Verhaltensänderung darf keinen Test brechen.
- Testnamen sind Aussagen über Verhalten: `test_stale_grid_power_never_starts_charging`.

## Pflichtfälle
- Jede Fehlerbehebung bekommt einen Regressionstest, der vorher fehlschlägt.
- Fehlerpfade je Grenze: nicht erreichbar, Zeitüberschreitung, abgelehnt, unvollständige oder
  ungültige Antwort, veraltete/fehlende Messwerte, beschädigte gespeicherte Daten, gleichzeitige
  Änderungen, Neustart mitten im Ablauf, Wiederherstellung und deren Logeintrag.
- Eingabevalidierung: jede Ablehnung mit Feld und Grund (`BackendError.reason/fields`).
- Sicherheitsgrenzen: dass etwas *nicht* gesendet/geloggt/gespeichert wird.

## Struktur
- `tests/energy/<paket>/` spiegelt `energy/<paket>/` (sdk, model, control, …, adapters, plugins);
  `tests/integration/`, `tests/tooling/` (inkl. Architekturregeln), `tests/js/`.
- Hilfen nur aus `tests/helpers/`; nie aus einer Testdatei importieren (ein importierter
  `TestCase` läuft sonst doppelt). Basisklassen ohne Tests (`ControllerCase`, `FleetCase`),
  gemeinsame Verträge als Mixin ohne `TestCase` (`VictronContract`).
- Gemeinsame Fixtures in `tests/conftest.py`; Pfade über `helpers.common.ROOT`/`FIXTURES`.
- HA-Grenze: von `helpers.homeassistant.HomeAssistantCase` erben; `poll()` statt
  `_async_update_data()`, `async_set_updated_data()` + `data` statt `_present()`, `settle()`
  statt interne Tasks abwarten. Panel-API über `WebSocketClient` (echter Dispatcher, Schema,
  Admin-Prüfung) und die Antwort prüfen, die der Browser bekommt.
- Fehlerantworten: `reason` und `fields` nur aus den Allow-Lists; eingereichte Werte erscheinen
  nie in der Antwort.
- Neue Fälle derselben Regel parametrisieren statt Testfunktionen kopieren; vor dem Ergänzen
  nach vorhandenen Tests derselben Regel suchen (`git grep -n "def test_.*<stichwort>" tests`).

## Laufzeit
- Keine echten Wartezeiten: Zeitlimits sind Modulkonstanten (`CONFIRM_S`, `REQUEST_TIMEOUT_S`,
  `COMMAND_TIMEOUT_S` …) und werden per `monkeypatch` verkürzt; Zeit als Parameter `now` übergeben.
- Tests sind unabhängig und parallel lauffähig (`-n auto`): keine globalen Zustände, eigene
  temporäre Verzeichnisse (`temporary_project_directory`), freie Ports über Port 0.
- Ein einzelner Test über ~1 s ist ein Befund; mit `--durations=15` prüfen.

## Frontend
- Vitest mit den echten Sprachpaketen und dem echten Backend-Vertrag (`tests/js/backend.cjs`);
  Berechnungen nicht im Frontend nachbauen, sondern das Backend-Ergebnis darstellen.
