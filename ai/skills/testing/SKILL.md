---
name: testing
description: Use when adding or updating pytest tests, fixing bugs, or changing behavior that needs test coverage.
---

# Testing

## When to use

- Any behavior change or bug fix.

## Rules

- **Group the tests of one unit in a test class** (`Test<Unit>`, e.g.
  `TestToTimezone` for `to_timezone()`) in the existing test module of that
  code: add a test to the unit's class, and create the class when a unit gets
  its second test. Extend the relevant class/module rather than creating new
  files.
- Create a new test module only when:
  - functionality is a distinct aspect that does not fit any existing module, or
  - it targets a different component/test target.
- Follow existing conventions, fixtures, and markers.
- Prefer deterministic, isolated tests; mock external services/devices.
- Cover boundary conditions and error paths.
- Do not weaken tests to accommodate implementation defects.
- A test that starts an EOS or EOSdash server on the fixed ports uses the server
  fixtures (`server_setup_for_class`, `server_setup_for_function`), which mark it
  `eos_server` through the `xprocess` fixture. If a test must bind these ports
  without them, mark it `@pytest.mark.eos_server` itself: CI runs these tests in
  their own job, all others in parallel.

## Size and runtime of the suite

The suite grew from 1232 to 4216 test functions between September and December 2026, 7686 cases
with all variants. Every push of every pull request runs them. Each test has to earn its place.

The limits apply to tests you add or change. Leave other existing tests as they are, even if they
exceed the limits; they are shortened in separate pull requests. A change inside an existing test
function does not oblige you to reduce or to justify the variants it already has.

- **Look for an existing test first.** Extend it, or add a variant to its `parametrize`. Write a new
  function only for behavior no test covers yet, or if the existing function has reached the limit
  for its variants (see below).
- **One fault, one test.** A bug fix needs the test that fails without the fix, not one per
  caller, layer or input that reaches the same line.
- **At most eight variants per test function.** Choose the boundaries: below, at and above a limit,
  empty, invalid. Every variant has to be able to fail alone. No full cartesian product of
  independent axes: vary one axis and keep the others fixed. If a function needs more than eight
  variants, e.g. one per provider, say why in its docstring in a line `Variants: <reason>`. The
  parameters of a fixture and of the class count as variants too. An existing function that has
  more than eight without such a reason gets no further variant: write the new case as a function
  of its own and leave the existing variants as they are. CI checks both with
  `scripts/check_test_budget.py`. The existing functions are listed in `scripts/test_budget.json`.
  The list only gets shorter: do not add an entry or raise a number there (for the exception of a
  revert see "Keep Tests Fast" in `docs/develop/develop.md`). If you rename or move a listed test,
  rename its entry. If you shorten or remove one, run the check with `--update` and commit the
  list.
- **Below one second per case.** No real-time sleeps or wait loops, use synthetic timestamps. For
  the search and the trained forecasts, use the shortest horizon, the fewest devices and the
  smallest training set that still show the behavior. Share an expensive result that the tests only
  read in a fixture with module scope. If a case cannot get below one second, say why in the
  docstring of the test.
- **Do not test what others test:** Pydantic field types, the standard library, or a value that is
  only copied from the code into the test.
- **Remove what a change makes obsolete.** Replaced behavior takes its tests along. Never delete or
  loosen a test only because it is slow or fails; name every removed test in the pull request,
  with the test that still covers the behavior or the change that made the behavior obsolete.
- Before the push, run the changed test modules with `--durations=0 --durations-min=1`: it lists
  every setup, call and teardown that takes one second or more. Shorten the ones of the tests you
  added or changed, or give the reason in the docstring (see above). The CI log lists the 25
  slowest tests of each shard.

## Verify

- Run the relevant pytest tests and checks with the project's configured
  commands and environment before declaring the change complete.
- Run a full test run:
  - Only one run at a time. Stop any running full test run before start of a new.
  - Run the equivalent of make gen-docs before a full run.
