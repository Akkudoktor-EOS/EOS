# Changelog fragments

A pull request describes a change that users notice in a file of its own in this directory, a
changelog fragment. Do not edit `CHANGELOG.md`: pull requests that change the same section
conflict with each other. The fragments are moved to `CHANGELOG.md` when a release is prepared.

## When to add a fragment

Add a fragment if users notice the change: a new feature, a fix, a changed setting or a changed
answer of the REST API. Tests, CI, refactoring and developer documentation need no fragment.

Each file becomes one entry of the changelog. If a pull request has changes for several
categories, or several independent changes in one category, add one fragment for each of them.

## File name

`<name>.<category>.md`, for example `config-startup.fix.md`.

- `<name>` is the branch name without its type prefix: `fix/config-startup` gives
  `config-startup`. It consists of lowercase letters, digits, `.`, `_` and `-`, and starts with a
  letter or digit. For a further entry in the same category, extend the name:
  `config-startup-log.fix.md`. The entries of a category are sorted by `<name>`, so that entry
  follows the one of `config-startup.fix.md`.
- `<category>` is one of the categories below.
- The file name has at most 64 characters.

| Category | Heading in the changelog |
|---|---|
| `breaking` | Breaking changes |
| `feature` | Features |
| `planning` | Planning and control |
| `forecast` | Forecasts and measurements |
| `adapter` | Adapters |
| `config` | Configuration |
| `api` | REST API and EOSdash |
| `docker` | Docker |
| `security` | Security |
| `fix` | Fixes |
| `upgrading` | Upgrading |

## What to write

Write what changed for the user and what they have to do, in a few sentences. Several lines and
paragraphs are allowed. Write the text only:

- Do not start with a list marker such as `-`. The script adds it. A list of several entries in
  one file is not split: use one file per entry.
- Do not use headings. The category sets the heading.
- Write links to files relative to the root of the repository, as in `CHANGELOG.md`.

Example, `changelog.d/config-startup.fix.md`:

```markdown
**Invalid value in the configuration file.** EOS no longer stops at the start. It names the setting
in the log and runs with the default configuration until the file is corrected
([#1234](https://github.com/Akkudoktor-EOS/EOS/issues/1234)).
```

## Check

```bash
uv run python scripts/changelog_collect.py --check
```

The command prints one line for each problem, and nothing if all fragments are valid. pre-commit
and CI run it too. `--dry-run` instead of `--check` shows the entries as they will be added.
