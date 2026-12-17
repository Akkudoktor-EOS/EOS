# Dokumentation aktuell halten

Doku gehört zum Änderungsumfang. Nur die Stellen ändern, die das neue Verhalten betreffen.

| Änderung | Mitpflegen |
|---|---|
| Für Nutzer sichtbare Funktion, Einrichtung | `README.md` |
| Plugin, Plugin-Parameter, Plugin-API (`energy/sdk/`) | `docs/PLUGINS.md`, `energy/sdk/__init__.py`, `strings.json` + `translations/de.json`/`en.json`/`es.json` |
| Victron, Deye, Fronius, Huawei usw. | jeweilige Seite in `docs/` |
| EOS-Inbetriebnahme, EOS-API | `docs/EOS_SETUP.md`, `docs/EOS_COMPATIBILITY.md` |
| Logmeldungen, Diagnosen | `docs/LOGGING.md` |
| CI, Release, Prüfbefehle | `docs/CI.md`, `AGENTS.md`, `CONTRIBUTING.md` (Befehle identisch halten) |
| Entwicklungsumgebung, Teststruktur | `CONTRIBUTING.md` |
| Panel-Texte | `energy/i18n/de.json`, `en.json` und `es.json` (gleiche Schlüssel; Englisch ist Rückfall); Startmeldungen in `frontend/src/utils/startupMessages.ts` |
| HA-Config-Flow, Entitäten | `strings.json`, `translations/de.json`, `translations/en.json`, `translations/es.json` |
| Projektstruktur, Arbeitsweise | `CONTRIBUTING.md` (Quell-/Teststruktur), `AGENTS.md`, dieser Skill, `tests/tooling/test_architecture.py` |

Regeln:
- Dateipfade in Texten und Links stimmen mit dem Repository überein; relative Links prüft
  `scripts/checks.py`.
- Keine maschinenabhängigen absoluten Pfade, keine privaten Daten, keine Tester-Namen.
- Bei Umbenennungen und Verschiebungen alle Verweise mitziehen (`git grep -n "<alter Pfad>"`).
