# AGENTS.md — Akkudoktor-EOS

Akkudoktor-EOS is a Python-based energy management and optimization system. It
provides energy forecasts, optimization, energy management plans, and
integrations with local energy devices and controllers.

The project prioritizes reliable local operation, clear interfaces,
maintainable code, testability, and type safety.

## Rules for every change

- Follow existing architecture and coding conventions.
- Prefer small, focused changes that preserve established interfaces and
  behavior.
- Use type annotations for functions, methods, and relevant variables.
- Write Google-style docstrings for modules, classes, and public
  functions/methods, following surrounding code.
- Keep code compatible with the supported Python version (`pyproject.toml`).
- Avoid introducing unnecessary dependencies.
- Use descriptive, domain-meaningful names.
- Never use production `assert` for input validation or runtime error
  handling; use explicit exceptions.
- Use existing logging facilities and conventions.
- Follow existing patterns for config, validation, error reporting, resource
  management.
- Preserve compatibility with existing tests and supported integrations unless
  a change explicitly requires otherwise.
- Record every breaking change and every new user-facing feature in the
  changelog in the same pull request: add a `changelog.d/<name>.<category>.md`
  fragment with the `breaking` or `feature` category (one file per entry). Also
  add a fragment for any other change users notice, see
  `changelog.d/README.md`. Do not edit `CHANGELOG.md` in a pull request, except
  in the one that prepares a release.
- **Create, parse, convert and compare dates, times, durations and time zones
  with `akkudoktoreos.utils.datetimeutil`** (`to_datetime`, `to_duration`,
  `to_timezone`, `to_time`, `compare_datetimes`, `DateTime`, `Duration`). Do not call
  `datetime`, `pendulum` or `dateutil` directly. Exceptions: `datetimeutil.py`
  itself, and boundaries where a third-party API needs its own type (pandas,
  NumPy, the standard library), converted right at the boundary. Applies to new
  and changed code; migrate existing direct calls only where the change touches
  them anyway. See the `timezones` skill for which zone to use.
- Validate optimization parameters before planning. Follow the `energy-domain`
  skill for supported fallbacks and for inputs that must fail the run.
- Keep the test suite small and fast: extend an existing test before writing a new one. The
  limits for the tests you add or change are in the `testing` skill.
- Do not load CI needlessly: push when the work is done and checked locally, not after every
  commit.
- Commits written or co-written by an agent end with the trailer
  `Assisted-by: <tool> (<model id>)`, see the `commit-messages` skill.
- Never use the workspace `.venv`: run `uv`, `make` and all Python tools in a
  virtual environment outside the workspace (`UV_PROJECT_ENVIRONMENT`), see
  `ai/skills/python-environment/SKILL.md`.

## Protect existing behavior

- Before changing code, find its callers and the features that share its state
  (configuration, stored data, REST API, adapters, EOSdash). List the affected
  ones in the task plan, if there is one.
- Name every intended change of existing behavior in the pull request under
  **Breaking:**. Anything else that worked before and fails now is a bug of the
  change: fix it before the pull request.
- How to check the affected behavior against the base branch, and the
  independent reviewer, are in the `bug-review` skill.

## Skills

Detailed rules live in `ai/skills/`. Load the relevant skill for the task:

| Skill | Load when |
|---|---|
| `ai/skills/application-configuration/SKILL.md` | Config, Pydantic models, defaults |
| `ai/skills/bug-review/SKILL.md` | Before changing code, and before the self-review or a later push of a code change |
| `ai/skills/commit-messages/SKILL.md` | Creating/checking commit messages |
| `ai/skills/energy-domain/SKILL.md` | Optimization, adapters, units/signs |
| `ai/skills/filename-conventions/SKILL.md` | Creating/renaming files |
| `ai/skills/python-environment/SKILL.md` | Before running uv, make, pytest, mypy, ruff or any Python |
| `ai/skills/python-quality/SKILL.md` | Writing/modifying Python |
| `ai/skills/rest-api/SKILL.md` | Adding/changing REST endpoints, API error responses |
| `ai/skills/testing/SKILL.md` | Adding/updating tests, bug fixes |
| `ai/skills/timezones/SKILL.md` | Date-times, time zones, host-independent results |

### Engineering skills

General engineering workflows from
[mattpocock/skills](https://github.com/mattpocock/skills) (MIT, see
`ai/skills/engineering/LICENSE`). The project rules above take precedence
where they overlap.

| Skill | Load when |
|---|---|
| `ai/skills/engineering/code-review/SKILL.md` | Reviewing a branch, PR or changes since a fixed point |
| `ai/skills/engineering/codebase-design/SKILL.md` | Designing module interfaces, seams, testability |
| `ai/skills/engineering/diagnosing-bugs/SKILL.md` | Diagnosing hard bugs and performance regressions |
| `ai/skills/engineering/domain-modeling/SKILL.md` | Domain terminology, glossary, ADRs |
| `ai/skills/engineering/pr/SKILL.md` | Writing a PR body |
| `ai/skills/engineering/prototype/SKILL.md` | Throwaway prototype to answer a design question |
| `ai/skills/engineering/research/SKILL.md` | Researching a question against primary sources |
| `ai/skills/engineering/tdd/SKILL.md` | Test-first features or bug fixes |
| `ai/skills/engineering/wizard/SKILL.md` | Interactive bash wizard for steps only a human can do |

Load these only when the user asks for them by name:

| Skill | Purpose |
|---|---|
| `ai/skills/engineering/ask-matt/SKILL.md` | Pick the skill or flow that fits a situation |
| `ai/skills/engineering/grill-with-docs/SKILL.md` | Interview to sharpen a plan, writing ADRs and glossary |
| `ai/skills/engineering/implement/SKILL.md` | Implement work from a spec or tickets |
| `ai/skills/engineering/implement-spec/SKILL.md` | Implement the result of `to-spec` and `to-tickets` |
| `ai/skills/engineering/improve-codebase-architecture/SKILL.md` | Report deepening opportunities, then grill one |
| `ai/skills/engineering/retro/SKILL.md` | Retrospective on a coding session |
| `ai/skills/engineering/setup-matt-pocock-skills/SKILL.md` | One-time setup of issue tracker, labels, domain docs |
| `ai/skills/engineering/to-spec/SKILL.md` | Turn the conversation into a spec on the tracker |
| `ai/skills/engineering/to-tickets/SKILL.md` | Break a plan into tracer-bullet tickets |
| `ai/skills/engineering/triage/SKILL.md` | Triage issues and external PRs |
| `ai/skills/engineering/wayfinder/SKILL.md` | Plan large work as decision tickets |

## Task plan and self-review

- Before writing code for a task beyond a small fix, agree on a plan with the
  user and write it to `.scratch/<branch>/plan.md` (the **task plan**, see
  `GLOSSARY.md`). `.scratch/` is ignored by git; never commit it. Keep the plan
  up to date when the user changes the task.
- Before the self-review of a code change, run the **bug review** with the
  `bug-review` skill: an independent reviewer with a fresh context proves bugs
  with a failing test or a run, you fix them, a new reviewer follows, until a
  round proves none; after three rounds with new bugs, ask the user. Text-only
  changes need none if the tests that read the text pass (see the skill), a
  small fix one round unless that round proves a bug. Report unproven findings
  and bugs that also exist on the base branch to the user; do not fix the
  latter in the same pull request.
- When the task is done, run the **self-review**: the `code-review` skill
  against the base branch (usually `main`). The spec is the GitHub issue the
  commits reference, if any, otherwise the task plan.
- The coding standards for the review are `CONTRIBUTING.md`, this file and the
  project skills in `ai/skills/` (not `ai/skills/engineering/`).
- Fix every **hard violation** (breach of a documented project rule) yourself,
  rerun the checks and the self-review. Report **judgement calls** (code
  smells, possible scope creep) to the user without acting on them.
- Write the pull request body to `.scratch/<branch>/pr.md` with the `pr` skill,
  in the structure of `.github/pull_request_template.md`: the skill's
  `## Summary`, `## Evidence` and `## Merge Danger` (with optional
  **Breaking:** and **Security:** lines), then `## Checklist` with the
  "AI-assisted" box ticked. It ends with a `## Self-review` section in
  exactly this format. CI requires the `Reviewed:` line and notes problems
  with the others, see `docs/develop/ai.md`:

  ```markdown
  ## Self-review

  Reviewed: <full 40-character SHA of the reviewed HEAD commit>
  Base: <base branch or commit>
  Standards: <n> hard, <m> judgement
  Spec: <k> open (source: <#issue | .scratch/<branch>/plan.md | none>)
  Bug review: <r> rounds, <f> fixed, <u> unproven

  - <one line per open finding, judgement call, unproven or pre-existing bug, and why it was left>

  Assisted-by: <tool> (<model id>)
  ```

  Keep footers the tool adds itself below it, e.g. Claude Code's
  `Generated with [Claude Code](https://claude.com/claude-code)`.

- The self-review runs once at the end of the task, not before every commit.
  Before every push (e.g. of fixes after review feedback), run a bug review
  round for new commits that change code, rerun the self-review and rewrite
  the section in `.scratch/<branch>/pr.md`; never just edit the SHA. The
  `Reviewed:` SHA must be the head of the pull request. The pull request body
  is replaced right after the push.

## Agent skills

### Issue tracker

GitHub issues of the upstream repository `Akkudoktor-EOS/EOS`. See
`docs/agents/issue-tracker.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repository root. See
`docs/agents/domain.md`.

## Completion checklist

Before considering a change complete:

- [ ] New and renamed files comply with the filename rules in `pyproject.toml`.
- [ ] The filename linter passes.
- [ ] Tests have been added or updated as appropriate.
- [ ] Relevant pytest tests pass.
- [ ] Affected existing behavior checked against the base branch.
- [ ] Ruff checks pass.
- [ ] Mypy checks pass where applicable.
- [ ] Configuration and documentation updated when necessary.
- [ ] Every breaking change and new user-facing feature has a changelog
      fragment in `changelog.d/`; other changes users notice have one too.
- [ ] No unrelated changes or unnecessary exceptions introduced.
- [ ] For code changes: the last bug review round proved no bug of the change,
      unproven findings are reported.
- [ ] Self-review done, hard violations fixed, judgement calls reported.
- [ ] `.scratch/<branch>/pr.md` holds an up-to-date `## Self-review` section.
