# Sicherheit und Datenschutz

Gilt vor jeder anderen Abwägung. Bei Zweifel: blockieren, protokollieren, nachfragen.

## Daten
- Keine Zugangsdaten, Tokens, IPs/Hostnamen von Nutzern, Seriennummern oder privaten Messwerte in
  Code, Tests, Logs, Fixtures, Commits, PRs, Issues oder Berichten. Testdaten sind synthetisch.
- Nutzerdaten (Logs, Diagnosen) bleiben lokal; Namen von Testern nicht in die Doku.
- Fehlermeldungen geben strukturierte Gründe aus `energy/sdk/failures.py` zurück, nie Rohantworten
  oder Eingabewerte. Die Schwärzung in SARIF-Berichten (`tools/security_sarif.py`) bleibt.

## Steuerung
- Gerätebefehle nur mit Bestätigung (Rücklesen). Unbestätigte Rückgaben bleiben sichtbar.
- Fehlende, veraltete, unplausible oder zukünftige Messwerte sind nie Regelgrundlage.
- Ausschalten, Stopp und Fehler verhindern neue Regelbefehle; Freigaben nach Neustart sind
  explizit. Plugins laufen nur über `PluginFactory`/`ScopedHardwareAdapter` und `sanitiser`.
- Positive Befehle (Laden starten, Leistung > 0) verlangen einen gesunden, frischen Zustand.

## Home Assistant und Panel
- Authentifizierung und Admin-Prüfung über HA erhalten; `panel.js` ist die einzige Stelle mit
  HA-Authentifizierung. Kein `v-html`, kein Laufzeit-Templatecompiler.
- Kein blockierender HTTP-, Datei- oder SQLite-Zugriff im Eventloop (Executor nutzen).
- Netzwerkzugriffe nur mit Zeitlimit und Größenbegrenzung; nur erlaubte Domains/Entitäten.

## Lieferkette und CI
- Actions mit vollständiger SHA und passendem Versionskommentar; npm exakt gepinnt,
  Lifecycle-Skripte aus; Python-Requirements gepinnt. Neue Abhängigkeiten nur mit Bedarf.
- Workflow-Berechtigungen minimal, `persist-credentials: false`, kein `pull_request_target`
  mit fremdem Code. Scanner (Bandit, Semgrep, pip-audit, npm audit, Trivy, CodeQL) und deren
  Fehlerauswertung nie abschwächen; Befunde beheben statt unterdrücken. `nosec` nur mit Begründung.
- Keine Release-Freigaben, Tags oder Releases von Hand; Merge nur auf ausdrücklichen Auftrag.

## Tests
- Der Netzwerkschutz in `tests/conftest.py` bleibt: nur `localhost`/Loopback. Emulatoren
  (Modbus, HTTP, OCPP) laufen lokal. Kein Test darf ein reales HA, EOS oder Gerät erreichen.
