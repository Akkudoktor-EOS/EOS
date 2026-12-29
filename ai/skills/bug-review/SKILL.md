---
name: bug-review
description: Runs the bug review of a code change in EOS. Compares the behavior the change touches with the base branch and has an independent reviewer with a fresh context prove bugs of the change. Use before changing code, before the self-review of a code change and before every later push of one, or when asked for a "bug review", an "independent review", to "look for regressions" or to "compare with main". Not for checking the project rules or the task, which is the self-review with the code-review skill.
---

# Bug review

The self-review checks the project rules and the task, not whether the change breaks something.
The bug review does that, before the self-review. It carries out "Protect existing behavior" in
`AGENTS.md`.

## Important

- Every bug needs a proof: a test that fails or a run whose output shows it. No proof, no fix.
- The reviewer starts with a fresh context and never gets your reasoning.
- Stop when a round proves no bug of the change. After three rounds that each proved new bugs, ask
  the user.
- Bugs that also exist on the base branch are reported, never fixed in the same pull request.
  Behavior that the change is meant to add or to fix is the exception: if it fails, fix it.

## Which changes

The kind of file decides, not its directory:

- **Text-only change:** it changes only hand-written Markdown files (documentation, changelog
  fragments, skills, templates), or only comments and docstrings. It needs no bug review; write
  `Bug review: 0 rounds, 0 fixed, 0 unproven`. Tests read some of these texts: endpoint docstrings
  end up in `openapi.json` and `docs/_generated/`, all docstrings must be valid reStructuredText,
  and tests quote skills. Run `tests/test_doc.py`, `tests/test_docstringrst.py`, `tests/test_ai.py`
  and the tests that `grep -rl <changed file name> tests` finds. If one fails, the change is a code
  change. Generated Markdown such as `docs/_generated/` is never text-only.
- **Code change:** every other change, e.g. to Python, shell scripts, YAML, TOML, JSON,
  `Dockerfile`, `Makefile` or `uv.lock`, also inside `ai/` or `.github/`. It needs a bug review.
- **Small fix** (a task that needs no task plan): one round is enough. If that round proves a bug
  of the change, continue with further rounds as for any code change.

## 1. Collect the affected behavior

Before you change code:

- Find the callers of the code you change (`grep`, the tests that import it) and the features that
  share its state: configuration, stored data, REST API, adapters, EOSdash.
- Write the affected features into the task plan, if there is one, and the intended changes of
  existing behavior. Each intended change goes into the pull request under **Breaking:**.

## 2. Compare with the base branch

Before the first reviewer round, check that each affected feature still works as on the base
branch, also on error paths (invalid input, unreadable file, failing provider) and after a
restart.

- If a test covers the behavior, run it.
- If none does, run the behavior on both branches and compare. Check out the base branch in a
  worktree outside the workspace, with its own environment and data directory:

  ```bash
  git fetch https://github.com/Akkudoktor-EOS/EOS.git <base> &&
  git worktree add --detach "$HOME/.cache/eos-base" "$(git merge-base FETCH_HEAD HEAD)" && {
  # for a new test that the base branch does not have, copy it first:
  # cp tests/test_bugreview<n>.py "$HOME/.cache/eos-base/tests/"
  (
    cd "$HOME/.cache/eos-base" &&
    unset EOS_DATA_DIR &&  # it would win over EOS_DIR
    export UV_PROJECT_ENVIRONMENT="$HOME/.cache/eos-venv-base" \
      EOS_DIR="$HOME/.cache/eos-data-base" EOS_CONFIG_DIR="$HOME/.cache/eos-data-base" &&
    rm -rf "$EOS_DIR" && mkdir -p "$EOS_DIR" &&
    uv sync --frozen --extra dev &&
    uv run --frozen pytest tests/test_<module>.py -k <name>
    # or start EOS and call the REST API; only then write a configuration file first:
    # echo '{}' > "$EOS_DIR/EOS.config.json"
  )
  result=$?
  git worktree remove --force "$HOME/.cache/eos-base"
  (exit "$result")  # the result of the run, not of the clean-up
  }
  ```

  `<base>` is the base branch of the pull request, usually `main`. Fetch it from the project, not
  from `origin`: that is the fork in a contributor's clone, and its `main` may be old. The **base
  commit** is `git merge-base FETCH_HEAD HEAD`, not the tip of the base branch: what the base
  branch changed after your branch started is not a regression of your change. The subshell keeps
  the variables away from your other commands. Without an `EOS.config.json` in `EOS_DIR`, EOS uses,
  migrates and saves the developer's own configuration, with its data folder. With one, the test
  suite fails. Run the same command in the workspace, with your usual environment and another
  `EOS_DIR` and `EOS_CONFIG_DIR`, prepared the same way, and without `EOS_DATA_DIR`. Start EOS
  servers one after the other: both use the same ports. Never point the base branch at the workspace
  data or the workspace `.venv`.
- A new test, such as `tests/test_bugreview<n>.py`, does not exist in the base worktree: copy it as
  the comment in the snippet shows. A bug is pre-existing only if the test runs on the base commit
  and fails there with the same error. `file or directory not found`, `no tests ran`, a failed
  import or a failed `uv sync` proves nothing. Behavior that the change is meant to add or to fix is
  never pre-existing: if it fails, that is a bug of the change, also if the base commit fails the
  same way.
- Real devices are out of reach: use the adapter's mocks. What cannot be run is reported as
  unproven (see below), not assumed to work.
- Add a test only if no test covers the behavior and a later change could break it unnoticed.
  Follow the `testing` skill: extend an existing test first.

## 3. Independent reviewer rounds

A round reviews commits: commit the change before each round, so that the diff command shows it.
Start a sub-agent with a fresh context for each round. Give it only:

- the diff command: `git diff <base commit>..HEAD` with the SHA of the base commit (section 2) for
  the first rounds, `git diff <last reviewed>..HEAD` before a later push (see below), and the base
  branch,
- what the change is meant to add or to fix, as a list of behavior without reasons, so that it can
  tell an incomplete change from a pre-existing bug,
- the intended changes of existing behavior (the **Breaking:** list) and the affected features,
  so that it does not report what the change is meant to do.

Do not give it your reasoning, the task plan's rationale or the findings of earlier rounds: they
anchor the reviewer on your view.

Prompt template:

```text
Look for bugs that the change `<diff command>` brings into this repository. The base branch is
<base>. The change is meant to add or to fix: <list>. If any of this fails, it is a bug of the
change, also if the base commit fails the same way. These changes of existing behavior are
intended, do not report them: <Breaking list, or "none">. Affected features: <list>.

Prove every bug: with a test that fails on HEAD, or with a run whose output shows it. Compare with
the base branch as described in ai/skills/bug-review/SKILL.md, section 2. Do not change existing
files in the workspace. Put a test that proves a bug into a new file `tests/test_bugreview<n>.py`
and name it in the report. Report in this form, nothing else:

proven:       <file:line> <what fails> | <test or command> | <output that shows it>
unproven:     <file:line> <suspicion> | <why it could not be shown>
pre-existing: <file:line> <bug> | <proof that it fails on the base commit with the same error>
none:         if you found nothing
```

If your tool has no sub-agents, ask the user to start a new session with this prompt and to paste
its answer back.

## 4. Act on the findings

Wait for the reviewer before you change files again: it works in the same workspace.

- **proven:** fix it. A test that proves the bug becomes the regression test of the fix: move it
  into the existing test module of the code, following the `testing` skill. Delete every
  `tests/test_bugreview<n>.py`, commit the fix, then start a new reviewer.
- **unproven:** do not fix on suspicion. Report it to the user with the reason, and list it in the
  self-review.
- **pre-existing:** report it to the user. Do not fix it in the same pull request.

Stop when a round proves no bug of the change. After three rounds that each proved new bugs, stop
and ask the user how to go on.

## Before a later push

Before every push of further commits, e.g. fixes after review feedback, run a new round for the
commits since the last reviewed one (`git diff <last reviewed>..HEAD`), with the base branch for
the comparison. If the base branch was merged into the branch or the branch was rebased since then,
that diff also holds the changes of the base branch: use `git diff <base commit>..HEAD` with the
new base commit instead. Text-only commits need no round. Then rerun the self-review.

Code fixes that the self-review leads to need a round, too, also before the first push: commit
them, run the round, then rerun the self-review.

## Record

The self-review section of the pull request body carries one line, summed over all rounds of the
pull request:

```text
Bug review: <r> rounds, <f> fixed, <u> unproven
```

List each unproven and pre-existing finding below it as `- unproven: ...` or
`- pre-existing: ...`.

## Example

A change moves the reviewer how-to from `AGENTS.md` into this skill. Round 1 reports:

```text
proven:       ai/skills/bug-review/SKILL.md:49 worktree add fails if main is checked out
              | git worktree add ../wt main | fatal: 'main' is already used by worktree, rc=128
unproven:     ai/skills/bug-review/SKILL.md:48 origin may be a fork | origin is upstream here
```

Actions: fix the snippet (`--detach`), commit, start round 2 with a new sub-agent; report the
unproven finding to the user and list it in the self-review. Round 2 reports `none`: write
`Bug review: 2 rounds, 1 fixed, 1 unproven`.

## Troubleshooting

### Error: `fatal: '.../eos-base' already exists`

- **Cause:** another comparison is still running, also one of another clone, or an aborted run left
  the worktree behind.
- **Solution:** wait for a running comparison, never delete its worktree. If none is running:
  `rm -rf "$HOME/.cache/eos-base"`, then `git worktree prune`.

### Error: `failed to delete '.git/worktrees/eos-base': Permission denied`

- **Cause:** the workspace is in a folder that OneDrive synchronizes. `git worktree remove` deleted
  the worktree, but not its entry in `.git/worktrees`; `git worktree prune` fails the same way.
- **Solution:** if `git worktree list` no longer shows the worktree, delete only the
  entry that the message names, e.g.
  `rm -rf "$(git rev-parse --git-common-dir)/worktrees/eos-base"`. After several runs it can also
  be `eos-base1`.

### Error: `fatal: '<base>' is already used by worktree at ...`

- **Cause:** `git worktree add` with a local branch name such as `main`, which is checked out in
  another worktree.
- **Solution:** check out the base commit with `--detach`, as the snippet in section 2 does.

### Error: `uv` reports `Removed virtual environment at: .venv`

- **Cause:** `UV_PROJECT_ENVIRONMENT` was not set in the command that ran `uv`.
- **Solution:** see the `python-environment` skill; do not repair the workspace `.venv`.

### Symptom: the reviewer reports an empty diff or misses your last fix

- **Cause:** the change is not committed; the diff command only shows commits.
- **Solution:** commit, then start the round again.

### Symptom: the reviewer reports what the change is meant to do

- **Cause:** the **Breaking:** list in the prompt is missing or incomplete.
- **Solution:** complete the list; the finding does not count as proven.

### Symptom: EOS does not start in the second branch, the port is in use

- **Cause:** the server of the first branch still runs.
- **Solution:** stop the server you started, by its process id, before you start the other one.
