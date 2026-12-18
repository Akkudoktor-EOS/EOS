# Changelog, Release und PR

Ausführlich in `AGENTS.md` und `docs/CI.md`; hier die Kurzfassung für die Umsetzung.

## Changelog (`CHANGELOG.md`)
- Nur `## New Version` mit allen vier Kategorien `Features`, `Bugfixes`, `Breaking Changes`,
  `Security`; leer bleibt `- Keine.`. Veröffentlichte Abschnitte nie anfassen.
- Ein Stichpunkt je zusammenhängender Änderung, im tatsächlichen Verhalten beschrieben
  (was Nutzer/Installation merken, was gleich bleibt). Deutsch.
- Versionssprung ergibt sich aus den Kategorien: Breaking → Major, Feature → Minor, sonst Patch.
  Keine Versionen oder Daten von Hand; Manifest bleibt `0.0.0`.
- Abhängigkeiten: Name, alte → neue Version/SHA, betroffener Einsatz. Ein Versionsupdate ist
  ohne Beleg keine behobene Sicherheitslücke. Major-Updates immer mit eigenem Stichpunkt.
- Für Nutzer nötige Schritte (z. B. alte Dateien löschen, Plugin-Importe anpassen) nennen.

## Branch und Push
- Arbeitsbranch `feature/`, `bug/` oder `bugfix/` von aktuellem `main`.
- Vor dem ersten Push: `python tools/release.py clean-draft`.
- Nach einem Bot-Commit der CI vor weiteren Änderungen `git pull --ff-only`.
- Commit/Push/PR nur auf Auftrag; Merge, Freigaben im Environment `release`, Tags und Releases
  nie eigenmächtig.

## PR-Beschreibung
Problem → Verhalten → Änderungen → Kompatibilität/Migration → Prüfungen mit Ergebnis →
Einschränkungen. Vor dem Merge müssen `tests`, `frontend`, `security`, `integration`,
`release_metadata` und `required` für den aktuellen Stand grün sein (`gh pr checks <nr>`).
