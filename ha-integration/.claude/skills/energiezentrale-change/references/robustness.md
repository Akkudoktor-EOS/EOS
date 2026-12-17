# Fehlerbehandlung und Performance

## Fehlerbehandlung
- Fehler nie still verschlucken. Jede abgefangene Ausnahme wird zu einem strukturierten Grund
  (`energy/sdk/failures.py`: `HardwareAPIError`, `DeviceReadError`, `BackendError` mit `reason`/`fields`)
  oder bewusst begründet ignoriert (Kommentar).
- Backend-Warnungen und -Fehler werden unabhängig von offenen Browsern protokolliert, mit
  gemeinsamer Kennung für Anzeige, Log und Diagnose. Unveränderte Probleme deduplizieren;
  Ursachenwechsel und Behebung protokollieren (`docs/LOGGING.md`).
- Kurzzeitige Störungen (eine fehlende Bestätigung, ein Lesefehler) führen zu Wiederholung,
  nicht zum Abbruch der Regelung; anhaltende Störungen pausieren sicher und werden sichtbar.
- Unsichere Zustände nach Fehlern: keine neuen positiven Befehle; Freigabe nur bestätigt.
- Beschädigte gespeicherte Daten werden abgelehnt, nicht geraten oder still überschrieben.
- Browserfehler bleiben im Browser; das Backend berechnet Status und Warnungen.

## Performance
- HA-Eventloop: nichts Blockierendes; synchrone Arbeit im Executor; Polling, Steuerbefehle,
  Einstellungen und Stoppen bleiben serialisiert.
- Jede Netzwerkoperation hat ein Gesamtzeitlimit (nicht nur Socket-Inaktivität) und begrenzte
  Antwortgrößen. Zeitlimits als benannte Modulkonstanten.
- Wiederholte teure Arbeit cachen, mit klarer Invalidierung (z. B. Signatur aus mtime/Größe);
  Aufrufer bekommen Kopien, wenn sie Ergebnisse verändern könnten.
- Pro Zyklus HA-Zustände einmal lesen und weitergeben, nicht je Wert neu abfragen.
- Frontend: keine schweren Berechnungen im Browser; Bundle-Größe im Blick behalten.
- CI: neue Prüfungen parallelisieren statt seriell anhängen; Caches (pip, npm) nutzen; die
  Wiederverwendungslogik (`reuse`, `required`) bei neuen Jobs mitziehen (`docs/CI.md`).
