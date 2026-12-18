---
name: energiezentrale-change
description: Arbeitsweise für jede Code-, Test-, CI-, Abhängigkeits- oder Doku-Änderung und jedes Review in diesem Repository (EOS Energiezentrale, HA-Integration). Enthält Prioritäten (Sicherheit zuerst), verhaltensorientierte Tests inkl. Fehlerfällen, Performance, Fehlerbehandlung, Changelog/Release-Regeln, Doku-Pflege und ein Prüfskript, das nur Ergebnisse ausgibt. Vor Änderungen laden, nicht für reine Fragen.
---

# Änderungen an der Energiezentrale

`AGENTS.md` ist bereits im Kontext und bleibt maßgeblich; hier steht nur die Arbeitsweise.
Referenzen nur laden, wenn der Änderungsumfang sie betrifft.

## Prioritäten (bei Konflikten gilt die obere)
1. Sicherheit und Datenschutz → [references/security.md](references/security.md)
2. Korrekte Regelung und Fehlerbehandlung → [references/robustness.md](references/robustness.md)
3. Verhaltenstests, auch für Fehlerfälle → [references/testing.md](references/testing.md)
4. Performance (HA-Eventloop, Laufzeit der Tests und der CI) → robustness.md
5. Vollständigkeit: Changelog, Doku, Übersetzungen → [references/release.md](references/release.md), [references/docs.md](references/docs.md)

## Ablauf
1. Branch/Diff prüfen (`git status -sb`, `git diff --stat origin/main...`); fremde Änderungen erhalten.
2. Nur betroffene Stellen lesen. Struktur: `custom_components/eos_energiezentrale/` (HA-Schicht),
   `energy/` (HA-freier Kern: `sdk/` Plugin-API, `model/`, Fachpakete, `adapters/`, `plugins/`),
   `tests/` spiegelt das; Importregeln prüft `tests/tooling/test_architecture.py`.
3. Ändern; Fehlerfälle und Grenzen zuerst bedenken, dann den Normalfall.
4. Tests ergänzen: zuerst den Test, der das Problem/Verhalten zeigt; gezielt laufen lassen.
5. Changelog `New Version` und betroffene Doku im selben Schritt anpassen.
6. `python .claude/skills/energiezentrale-change/scripts/checks.py --run` (Projekt-Interpreter).
7. Übergabe: Problem, Verhalten, Prüfungen mit Ergebnis, offene Einschränkungen. Nicht
   ausgeführte Prüfungen nie als erfolgreich bezeichnen.

## Tokens sparen
- Suchen statt lesen: `Grep`/`git grep -n`, dann `Read` mit `offset`/`limit`.
- Nicht lesen: `panel/web/vue/`, `frontend/node_modules/`, `package-lock.json`, die nummerierte
  Changelog-Historie (nur `sed -n 1,25p CHANGELOG.md`), `docs/screenshots/`.
- Tests gezielt: `python -m pytest -q -x --no-cov -p no:cacheprovider tests/energy/<bereich>`;
  volle Suite nur einmal am Ende über das Prüfskript.
- Lange Ausgaben kürzen (`| tail -n 30`, `grep -E "FAILED|Error"`); CI-Logs über
  `gh run view --log-failed | tail`.
- Bekanntes nicht erneut ableiten; Entscheidungen des Nutzers nicht neu verhandeln.
- Mechanische Massenänderungen per Skript im Scratchpad statt vieler Einzel-Edits.
