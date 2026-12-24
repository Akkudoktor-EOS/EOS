#!/usr/bin/env python3
"""Check the test budget: the variants of a test function and the tests a change adds.

The rules are in ``ai/skills/testing/SKILL.md``, section "Size and runtime of the suite". This
script checks the one for the variants. A test function has at most ``VARIANT_LIMIT`` variants,
unless its docstring gives the reason in a line ``Variants: <reason>``.

The script asks pytest for the collected tests in its own process. It gets the functions that
pytest would run, with their docstrings and the place of their definition, and it learns which
modules pytest skipped and which tests it deselected. It does not see a file that the
configuration of pytest ignores, or a test that a hook drops without reporting it.

The test functions that had more variants when the check was introduced are listed with their
number in ``scripts/test_budget.json``. They get no further variant. The list is meant to
shrink: ``--update`` only removes and lowers entries, and a pull request that adds an entry or
raises a number by hand has to say why.

Check the collected tests, as the ``test-checks`` job in CI does::

    python scripts/check_test_budget.py

Also report how many test functions the commits since a base add and remove::

    python scripts/check_test_budget.py --base origin/main

Remove the entries of the list that are no longer needed and lower the ones whose test lost
variants::

    python scripts/check_test_budget.py --update

The script returns 1 if a test function breaks the budget or the list is out of date, and 2 if
pytest cannot collect the tests, skips a module or deselects tests, or the list cannot be read
or written.
"""

import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BUDGET_FILE = REPO_ROOT / "scripts" / "test_budget.json"
SKILL = "ai/skills/testing/SKILL.md"

# Most variants of a test function without a reason in its docstring.
VARIANT_LIMIT = 8

# A change gets a warning if it adds more test functions than this, after subtracting the ones
# it removes. The warning never fails the check.
NEW_TESTS_WARNING = 30

# So many of the tests that pytest left out are named in the error message.
LEFT_OUT_SHOWN = 5

# How a docstring gives the reason, and what to do with an entry of the list that is out of
# date, as the messages say it.
REASON_LINE = '"Variants: <reason>"'
UPDATE_HINT = "Run the check with --update."

Kind = Literal["gone", "within", "reason", "fewer", "grown", "new"]

# The kinds of findings about an entry of the list that is out of date. --update removes or
# lowers such an entry.
STALE_KINDS: tuple[Kind, ...] = ("gone", "within", "reason", "fewer")

_REASON = re.compile(r"^[ \t]*Variants:(?P<reason>.*\w.*)$", re.MULTILINE)
_TEST_DEFINITION = re.compile(r"(?P<sign>[+-])\s*(?:async\s+)?def\s+(?P<name>test\w*)")


class BudgetError(Exception):
    """The budget cannot be checked."""


@dataclass(frozen=True)
class Finding:
    """A test function that fails the check.

    Attributes:
        function_id: The node id of the test function, without the parameters.
        kind: ``new`` or ``grown`` for a test that breaks the budget, one of ``STALE_KINDS`` for
            an entry of the list that is out of date.
        message: What is wrong and what to do about it.
    """

    function_id: str
    kind: Kind
    message: str

    @property
    def stale(self) -> bool:
        """Whether the finding is about an entry that ``--update`` removes or lowers."""
        return self.kind in STALE_KINDS


@dataclass(frozen=True)
class CollectedFunction:
    """A test function as pytest collected it.

    Attributes:
        cases: The number of collected tests of the function, one per variant.
        reason: The reason for the variants that the docstring gives, or None.
        path: The file with the definition of the function, relative to the repository.
        line: The first line of the definition, with its decorators, or None if pytest does
            not know it.
    """

    cases: int
    reason: str | None
    path: str
    line: int | None


def reason_in(docstring: str | None) -> str | None:
    """Give the reason for the variants that a docstring states.

    Args:
        docstring: The docstring of a test function, None for a function without one.

    Returns:
        The text after ``Variants:`` at the start of a line, up to the end of that line, or
        None if there is none.
    """
    match = None if docstring is None else _REASON.search(docstring)
    return None if match is None else match["reason"].strip()


def _function_id(item: pytest.Item) -> str:
    """Give the node id of the test function of a collected test.

    Args:
        item: The collected test.

    Returns:
        The node id without the parameters.
    """
    if isinstance(item, pytest.Function):
        return item.nodeid.removesuffix(item.name) + item.originalname
    return item.nodeid


class CollectedSuite:
    """Plugin for pytest that records the collected test functions and what pytest left out."""

    def __init__(self) -> None:
        """Start without tests."""
        self.functions: dict[str, CollectedFunction] = {}
        self.left_out: list[str] = []

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        """Note a file or class whose tests pytest did not collect.

        Args:
            report: The result of collecting a directory, a file or a class.
        """
        if report.outcome != "passed":
            self.left_out.append(f"{report.nodeid} ({report.outcome})")

    def pytest_deselected(self, items: Sequence[pytest.Item]) -> None:
        """Note the tests that an option like ``-k`` or ``-m`` left out.

        Args:
            items: The deselected tests.
        """
        self.left_out.extend(f"{item.nodeid} (deselected)" for item in items)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        """Record the collected tests by function.

        Args:
            session: The session with the collected tests.
        """
        cases = Counter(_function_id(item) for item in session.items)
        for item in session.items:
            function_id = _function_id(item)
            docstring = item.function.__doc__ if isinstance(item, pytest.Function) else None
            path, line, _ = item.location
            self.functions[function_id] = CollectedFunction(
                cases[function_id], reason_in(docstring), path, None if line is None else line + 1
            )


def collect_functions(root: Path) -> dict[str, CollectedFunction]:
    """Ask pytest for all test functions.

    pytest runs in this process and does not print: what it writes is kept for the error
    message. Options from the shell in ``PYTEST_ADDOPTS`` are not used: a file or ``--ignore``
    there would leave tests out without a trace.

    Args:
        root: The directory to collect in, the root of the repository.

    Returns:
        The collected test functions by node id without the parameters.

    Raises:
        BudgetError: If pytest cannot collect the tests, skips a module or deselects tests.
    """
    suite = CollectedSuite()
    output = io.StringIO()
    shell_options = os.environ.pop("PYTEST_ADDOPTS", None)
    try:
        with (
            contextlib.chdir(root),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            exit_code = pytest.main(["--collect-only"], plugins=[suite])
    finally:
        if shell_options is not None:
            os.environ["PYTEST_ADDOPTS"] = shell_options
    if exit_code != pytest.ExitCode.OK:
        tail = "\n".join(output.getvalue().splitlines()[-15:])
        raise BudgetError(f"pytest cannot collect the tests (exit code {exit_code}):\n{tail}")
    if suite.left_out:
        shown = ", ".join(suite.left_out[:LEFT_OUT_SHOWN])
        further = len(suite.left_out) - LEFT_OUT_SHOWN
        more = f" and {further} more" if further > 0 else ""
        raise BudgetError(
            f"pytest left tests out, the check needs all of them: {shown}{more}. Skip tests with "
            "a marker instead of skipping their module at import, and do not select tests in "
            "the configuration of pytest."
        )
    return suite.functions


def load_budget(path: Path) -> dict[str, int]:
    """Read the list of the test functions above the limit.

    Args:
        path: The file with the list.

    Returns:
        The allowed number of variants by node id without the parameters.

    Raises:
        BudgetError: If the file cannot be read or is not such a list.
    """
    try:
        budget = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BudgetError(f"{path.name} cannot be read: {error}") from error
    valid = isinstance(budget, dict) and all(
        isinstance(variants, int) and not isinstance(variants, bool) and variants > 0
        for variants in budget.values()
    )
    if not valid:
        raise BudgetError(f"{path.name} has to map test functions to their number of variants.")
    return budget


def check_budget(
    counts: dict[str, int], budget: dict[str, int], reasons: set[str]
) -> tuple[list[Finding], dict[str, int]]:
    """Compare the variants of the test functions with the limit and the list.

    Args:
        counts: The number of variants by test function.
        budget: The list: the allowed number of variants by test function.
        reasons: The test functions that give the reason for their variants in the docstring.

    Returns:
        The findings, and the list without the entries that are no longer needed and with the
        numbers of the tests that lost variants.
    """
    name = BUDGET_FILE.name
    findings: list[Finding] = []
    needed: dict[str, int] = {}
    for function_id, allowed in sorted(budget.items()):
        count = counts.get(function_id)
        kind: Kind
        if count is None:
            kind = "gone"
            message = (
                f"is listed in {name} but is not collected. If the test was renamed or moved, "
                "rename its entry. If it was removed, run the check with --update."
            )
        elif count <= VARIANT_LIMIT:
            kind = "within"
            message = (
                f"is listed in {name} but has {count} variants, which is within the limit. "
                f"{UPDATE_HINT}"
            )
        elif function_id in reasons:
            kind = "reason"
            message = (
                f"is listed in {name} but gives the reason for its variants in its docstring. "
                f"{UPDATE_HINT}"
            )
        elif count < allowed:
            kind = "fewer"
            message = f"has {count} variants, {name} still allows {allowed}. {UPDATE_HINT}"
            needed[function_id] = count
        else:
            needed[function_id] = allowed
            if count == allowed:
                continue
            kind = "grown"
            message = (
                f"has {count} variants, {name} allows {allowed}. A test of this list gets no "
                "further variant: write the new case as a test function of its own. If the "
                "variants follow the code under test, e.g. one per provider, give the reason in "
                f"its docstring, in a line {REASON_LINE}; its entry is then no longer needed."
            )
        findings.append(Finding(function_id, kind, message))
    for function_id, count in sorted(counts.items()):
        if count > VARIANT_LIMIT and function_id not in budget and function_id not in reasons:
            message = (
                f"has {count} variants, the limit is {VARIANT_LIMIT}. Parameters of fixtures and "
                "of the class count as well. Keep the boundary cases or split the test. If it "
                f"needs them all, give the reason in its docstring, in a line {REASON_LINE} (see "
                f"{SKILL})."
            )
            findings.append(Finding(function_id, "new", message))
    return findings, needed


def function_balance(diff: str) -> tuple[int, int]:
    """Count the test functions that a diff adds and removes.

    A definition that is removed and added in the same file counts as changed, not as added.

    Args:
        diff: The output of ``git diff`` for the test directory.

    Returns:
        The number of added and of removed test functions.
    """
    added = 0
    removed = 0
    for section in re.split(r"^diff --git ", diff, flags=re.MULTILINE):
        signs: dict[str, Counter[str]] = {"+": Counter(), "-": Counter()}
        for line in section.splitlines():
            match = _TEST_DEFINITION.match(line)
            if match is not None:
                signs[match["sign"]][match["name"]] += 1
        added += (signs["+"] - signs["-"]).total()
        removed += (signs["-"] - signs["+"]).total()
    return added, removed


def diff_of_tests(base: str) -> str:
    """Get the changes of the test directory since a base.

    Args:
        base: The commit to compare with; the changes since the common ancestor count.

    Returns:
        The output of ``git diff``.

    Raises:
        BudgetError: If git cannot be run or does not know the base.
    """
    options = ["--no-color", "--no-ext-diff", "-M"]
    command = ["git", "diff", *options, f"{base}...HEAD", "--", "tests"]
    try:
        result = subprocess.run(  # noqa: S603
            command,
            cwd=REPO_ROOT,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as error:
        raise BudgetError(f"git cannot be run: {error}") from error
    if result.returncode != 0:
        raise BudgetError(f"git cannot compare with {base}: {result.stderr.strip()}")
    return result.stdout


def _escaped(text: str, in_property: bool = False) -> str:
    """Escape a text for a workflow command of GitHub Actions.

    Args:
        text: The text.
        in_property: Whether the text is the value of a property, e.g. the file.

    Returns:
        The text without the characters that end the command or the property.
    """
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if in_property else text


def report(
    level: Literal["error", "warning", "notice"],
    message: str,
    path: str | None = None,
    line: int | None = None,
) -> None:
    """Print a finding, in GitHub Actions as an annotation of the file.

    Args:
        level: ``error``, ``warning`` or ``notice``.
        message: The text of the finding.
        path: The file that the finding belongs to.
        line: The line in that file.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        print(f"{level}: {message}")
        return
    location = "" if path is None else f" file={_escaped(path, in_property=True)}"
    if path is not None and line is not None:
        location += f",line={line}"
    print(f"::{level}{location}::{_escaped(message)}")


def report_balance(base: str) -> None:
    """Print how many test functions the commits since a base add and remove.

    The balance informs and never fails the check, also if git cannot give it.

    Args:
        base: The commit to compare with.
    """
    try:
        added, removed = function_balance(diff_of_tests(base))
    except BudgetError as error:
        report("notice", f"No balance of the test functions: {error}")
        return
    print(f"Test functions since {base}: {added} added, {removed} removed.")
    if added - removed > NEW_TESTS_WARNING:
        report(
            "warning",
            f"This change adds {added - removed} test functions more than it removes. Check for "
            f"each one whether an existing test can be extended instead (see {SKILL}).",
        )


def update_budget(budget: dict[str, int], needed: dict[str, int], findings: list[Finding]) -> None:
    """Write the list without the entries that are out of date, and say what changed.

    Args:
        budget: The list as it is.
        needed: The list as it should be.
        findings: The findings of the check; the stale ones say what changes.

    Raises:
        OSError: If the list cannot be written.
    """
    content = json.dumps(needed, indent=1, sort_keys=True) + "\n"
    BUDGET_FILE.write_text(content, encoding="utf-8", newline="\n")
    for finding in findings:
        if finding.stale:
            print(f"{'lowered' if finding.kind == 'fewer' else 'removed'}: {finding.function_id}")
    print(f"Updated {BUDGET_FILE.name}: {len(budget)} entries before, {len(needed)} now.")
    if any(finding.kind == "gone" for finding in findings):
        print("If a removed test was renamed or moved, put its entry back under the new name.")


def main(argv: list[str] | None = None) -> int:
    """Check the test budget.

    Args:
        argv: The command line arguments; ``sys.argv[1:]`` if omitted.

    Returns:
        The process exit code: 1 if a test function breaks the budget or the list is out of
        date, 2 if pytest cannot collect the tests or leaves tests out, or the list cannot be
        read or written, otherwise 0.
    """
    parser = argparse.ArgumentParser(
        description="Check the number of variants of the test functions."
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help=f"remove and lower the entries of {BUDGET_FILE.name} that are out of date",
    )
    parser.add_argument(
        "--base",
        metavar="COMMIT",
        help="also report the test functions that the commits since this one add and remove",
    )
    args = parser.parse_args(argv)

    try:
        budget = load_budget(BUDGET_FILE)
        functions = collect_functions(REPO_ROOT)
    except BudgetError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    counts = {function_id: function.cases for function_id, function in functions.items()}
    reasons = {
        function_id
        for function_id, function in functions.items()
        if function.cases > VARIANT_LIMIT and function.reason is not None
    }
    findings, needed = check_budget(counts, budget, reasons)

    if args.update and needed != budget:
        try:
            update_budget(budget, needed, findings)
        except OSError as error:
            print(f"error: {BUDGET_FILE.name} cannot be written: {error}", file=sys.stderr)
            return 2
        findings = [finding for finding in findings if not finding.stale]
        budget = needed

    print(
        f"{len(counts)} test functions, {sum(counts.values())} cases. Entries in "
        f"{BUDGET_FILE.name}: {len(budget)}, they allow {sum(budget.values())} cases. Functions "
        f"with the reason for more than {VARIANT_LIMIT} variants in the docstring: {len(reasons)}."
    )
    for finding in findings:
        function = functions.get(finding.function_id)
        if function is None:
            report("error", f"{finding.function_id} {finding.message}")
        else:
            message = f"{finding.function_id} {finding.message}"
            report("error", message, function.path, function.line)
    if any(finding.stale for finding in findings):
        print(
            f'Run "uv run python scripts/check_test_budget.py --update" and commit '
            f"{BUDGET_FILE.name}: it removes and lowers the entries that are out of date. "
            "Rename the entry of a renamed or moved test before that."
        )
    if args.base is not None:
        report_balance(args.base)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
