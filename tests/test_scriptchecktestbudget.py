"""Tests for the script that checks the test budget."""

import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

# The tests of the collection run pytest on a small project in a temporary directory.
pytest_plugins = ["pytester"]


def _load_budget_module() -> ModuleType:
    """Load the budget script directly from its source file.

    Returns:
        The imported budget script module.

    Raises:
        ImportError: If the module cannot be loaded.
    """
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "check_test_budget.py"
    spec = importlib.util.spec_from_file_location("check_test_budget", script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load the budget script from {script_path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_budget = _load_budget_module()

# The first test fails if it is run: the check only collects.
TWO_TESTS = "def test_one():\n    raise AssertionError\n\n\ndef test_two():\n    pass\n"
INI = "[pytest]\nasyncio_default_fixture_loop_scope = function\n"


class Project:
    """A repository root with a budget list and the test functions that pytest collects."""

    def __init__(self, root: Path) -> None:
        """Create an empty list.

        Args:
            root: The temporary directory.
        """
        self.root = root
        self.functions: dict[str, Any] = {}
        self.budget_file = root / "scripts" / "test_budget.json"
        self.budget_file.parent.mkdir()
        self.write_budget({})

    def write_budget(self, budget: dict[str, int]) -> None:
        """Write the list, in another layout than the script does.

        Args:
            budget: The allowed number of variants by test function.
        """
        self.budget_file.write_text(json.dumps(budget), encoding="utf-8")

    def read_budget(self) -> dict[str, int]:
        """Read the list.

        Returns:
            The allowed number of variants by test function.
        """
        return json.loads(self.budget_file.read_text(encoding="utf-8"))

    def add_test(
        self, function_id: str, variants: int, reason: str | None = None, line: int | None = 1
    ) -> None:
        """Add a test function to the collected ones.

        Args:
            function_id: The node id without the parameters.
            variants: The number of collected variants.
            reason: The reason for the variants that the docstring gives.
            line: The line of the definition.
        """
        path = function_id.split("::", 1)[0]
        self.functions[function_id] = _budget.CollectedFunction(variants, reason, path, line)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    """Point the script to a temporary repository and to its collected tests.

    The script cannot ask git: a test of the balance replaces ``diff_of_tests`` itself.
    """
    project = Project(tmp_path)

    def collect_functions(root: Path) -> dict[str, Any]:
        if root != tmp_path:
            raise AssertionError(f"The tests are collected in {root}, not in the repository.")
        return dict(project.functions)

    def diff_of_tests(base: str) -> str:
        raise AssertionError(f"git is asked for the changes since {base}, which no test expects.")

    monkeypatch.setattr(_budget, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_budget, "BUDGET_FILE", project.budget_file)
    monkeypatch.setattr(_budget, "collect_functions", collect_functions)
    monkeypatch.setattr(_budget, "diff_of_tests", diff_of_tests)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    return project


class TestCheck:
    """The check of the collected tests against the limit and the list."""

    def test_functions_within_the_budget_pass(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The limit itself and the listed number pass, and the totals are printed."""
        project.add_test("tests/test_a.py::test_at_the_limit", _budget.VARIANT_LIMIT)
        project.add_test("tests/test_a.py::TestA::test_single", 1)
        project.add_test("tests/test_a.py::test_old", 12)
        project.write_budget({"tests/test_a.py::test_old": 12})

        assert _budget.main([]) == 0
        out = capsys.readouterr().out
        assert "3 test functions, 21 cases. Entries in test_budget.json: 1, they allow 12" in out

    def test_new_function_above_the_limit_fails(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One variant more than the limit fails and says what to do."""
        project.add_test("tests/test_a.py::test_many", _budget.VARIANT_LIMIT + 1)

        assert _budget.main([]) == 1
        out = capsys.readouterr().out
        assert "error: tests/test_a.py::test_many has 9 variants, the limit is 8." in out
        assert "Parameters of fixtures and of the class count as well." in out
        assert 'give the reason in its docstring, in a line "Variants: <reason>"' in out
        assert "--update" not in out

    def test_reason_in_the_docstring_allows_more_variants(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A function above the limit that gives the reason passes and is counted."""
        project.add_test("tests/test_a.py::TestA::test_many", 20, reason="one per month")
        project.add_test("tests/test_a.py::test_few", 2, reason="one per sign")

        assert _budget.main([]) == 0
        assert "more than 8 variants in the docstring: 1." in capsys.readouterr().out

    def test_listed_function_gets_no_further_variant(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One variant more than listed fails, and the update is not offered as the way out."""
        project.add_test("tests/test_a.py::test_old", 13)
        project.write_budget({"tests/test_a.py::test_old": 12})

        assert _budget.main([]) == 1
        out = capsys.readouterr().out
        assert "tests/test_a.py::test_old has 13 variants, test_budget.json allows 12." in out
        assert 'give the reason in its docstring, in a line "Variants: <reason>"' in out
        assert "--update" not in out

    @pytest.mark.parametrize(
        ("variants", "reason", "message"),
        [
            (
                0,
                None,
                "is listed in test_budget.json but is not collected. If the test was renamed or "
                "moved, rename its entry. If it was removed, run the check with --update.",
            ),
            (
                8,
                None,
                "is listed in test_budget.json but has 8 variants, which is within the limit. "
                "Run the check with --update.",
            ),
            (
                11,
                None,
                "has 11 variants, test_budget.json still allows 12. Run the check with --update.",
            ),
            (
                12,
                "one per month",
                "is listed in test_budget.json but gives the reason for its variants in its "
                "docstring. Run the check with --update.",
            ),
        ],
        ids=["gone", "within the limit", "fewer variants", "reason"],
    )
    def test_entry_that_is_out_of_date_fails(
        self,
        project: Project,
        capsys: pytest.CaptureFixture[str],
        variants: int,
        reason: str | None,
        message: str,
    ) -> None:
        """An entry that is no longer needed or too high fails, and the update is offered."""
        if variants:
            project.add_test("tests/test_a.py::test_old", variants, reason)
        project.write_budget({"tests/test_a.py::test_old": 12})

        assert _budget.main([]) == 1
        out = capsys.readouterr().out
        assert "error: tests/test_a.py::test_old " in out
        assert message in out
        assert 'Run "uv run python scripts/check_test_budget.py --update"' in out
        assert "Rename the entry of a renamed or moved test before that." in out


class TestReason:
    """The reason for the variants in a docstring."""

    @pytest.mark.parametrize(
        ("docstring", "reason"),
        [
            (
                "Check.\n\n    Variants:   one per zone, the rule differs.  \n    ",
                "one per zone, the rule differs.",
            ),
            ("Variants: one per signal.", "one per signal."),
            (
                "Check.\n\n    Variants: one per provider,\n    read from the registry.\n",
                "one per provider,",
            ),
        ],
        ids=["after a paragraph", "only line", "continued on the next line"],
    )
    def test_reason_follows_the_keyword(self, docstring: str, reason: str) -> None:
        """The reason is the rest of the line of the keyword, however indented."""
        assert _budget.reason_in(docstring) == reason

    @pytest.mark.parametrize(
        "docstring",
        [
            None,
            "Check.\n\nVariants:",
            "Check the Variants: all of them.",
            "Check.\n\nVariants: ...",
            "Check.\n\n    Variants:\n        One per provider.\n    ",
        ],
        ids=["no docstring", "nothing after", "inside a line", "no word", "on the next line"],
    )
    def test_docstring_without_a_reason_gives_none(self, docstring: str | None) -> None:
        """Only words after the keyword at the start of a line, on that line, are a reason."""
        assert _budget.reason_in(docstring) is None


class TestCollection:
    """Asking pytest for the test functions of a project."""

    @pytest.fixture(autouse=True)
    def user_cwd(self, pytester: pytest.Pytester) -> None:
        """Undo the fixture of this name: pytest collects in the real ``Path.cwd``.

        ``pytester`` has changed to the directory of its project before, so ``config_eos`` does
        not look for a configuration file where the tests were started.
        """

    @pytest.fixture(autouse=True)
    def configuration(self, pytester: pytest.Pytester) -> None:
        """Give the project the setting that pytest-asyncio otherwise warns about."""
        pytester.makeini(INI)

    def test_variants_are_counted_by_function(self, pytester: pytest.Pytester) -> None:
        """The cases of a function belong together, whatever their parameters contain."""
        source = (
            "import pytest\n"
            "\n"
            "\n"
            '@pytest.mark.parametrize("value", ["a", "b[0]::c", "d e"])\n'
            "def test_three(value):\n"
            "    pass\n"
            "\n"
            "\n"
            "class TestA:\n"
            '    @pytest.mark.parametrize("value", [1, 2])\n'
            "    def test_two(self, value):\n"
            "        pass\n"
        )
        (pytester.path / "test_a.py").write_text(source, encoding="utf-8")
        (pytester.path / "test_b.py").write_text(TWO_TESTS, encoding="utf-8")

        functions = _budget.collect_functions(pytester.path)

        assert {function_id: function.cases for function_id, function in functions.items()} == {
            "test_a.py::test_three": 3,
            "test_a.py::TestA::test_two": 2,
            "test_b.py::test_one": 1,
            "test_b.py::test_two": 1,
        }

    def test_reason_and_place_are_the_ones_of_the_function_that_runs(
        self, pytester: pytest.Pytester
    ) -> None:
        """An inherited test has the docstring and the place of its definition."""
        shared = (
            "class Base:\n"
            "    def test_shared(self):\n"
            '        """Check.\n'
            "\n"
            "        Variants: one per provider.\n"
            '        """\n'
        )
        source = (
            "import pytest\n"
            "\n"
            "from budget_shared_tests import Base\n"
            "\n"
            "\n"
            "class TestA(Base):\n"
            '    @pytest.mark.parametrize("value", [1, 2])\n'
            "    def test_own(self, value):\n"
            '        """Check."""\n'
            "\n"
            "\n"
            "class Other:\n"
            "    def test_shared(self):\n"
            '        """Variants: of a class that pytest does not run."""\n'
        )
        (pytester.path / "budget_shared_tests.py").write_text(shared, encoding="utf-8")
        (pytester.path / "test_a.py").write_text(source, encoding="utf-8")

        functions = _budget.collect_functions(pytester.path)

        assert functions == {
            "test_a.py::TestA::test_shared": _budget.CollectedFunction(
                1, "one per provider.", "budget_shared_tests.py", 2
            ),
            "test_a.py::TestA::test_own": _budget.CollectedFunction(2, None, "test_a.py", 7),
        }

    def test_tests_are_collected_in_the_root_without_output(
        self,
        pytester: pytest.Pytester,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The directory of the caller does not matter, and the list of pytest is not printed."""
        (pytester.path / "test_a.py").write_text(TWO_TESTS, encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        functions = _budget.collect_functions(pytester.path)

        assert set(functions) == {"test_a.py::test_one", "test_a.py::test_two"}
        assert capsys.readouterr() == ("", "")
        assert Path.cwd() == tmp_path

    def test_options_of_the_shell_are_not_used(
        self, pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An option that would leave a file out without a trace has no effect."""
        (pytester.path / "test_a.py").write_text(TWO_TESTS, encoding="utf-8")
        monkeypatch.setenv("PYTEST_ADDOPTS", "--ignore=test_a.py")

        functions = _budget.collect_functions(pytester.path)

        assert set(functions) == {"test_a.py::test_one", "test_a.py::test_two"}
        assert os.environ["PYTEST_ADDOPTS"] == "--ignore=test_a.py"

    @pytest.mark.parametrize(
        ("dropped", "more"),
        [(5, ""), (7, " and 2 more")],
        ids=["as many as named", "more than named"],
    )
    def test_deselected_tests_are_an_error(
        self, pytester: pytest.Pytester, dropped: int, more: str
    ) -> None:
        """A selection in the configuration of the project is named, with its first tests."""
        source = "".join(f"def test_drop_{index}():\n    pass\n\n\n" for index in range(dropped))
        (pytester.path / "test_a.py").write_text(
            source + "def test_keep():\n    pass\n", encoding="utf-8"
        )
        pytester.makeini(INI + "addopts = -k keep\n")

        with pytest.raises(_budget.BudgetError) as error:
            _budget.collect_functions(pytester.path)

        assert str(error.value) == (
            "pytest left tests out, the check needs all of them: "
            + ", ".join(f"test_a.py::test_drop_{index} (deselected)" for index in range(5))
            + more
            + ". Skip tests with a marker instead of skipping their module at import, and do not "
            "select tests in the configuration of pytest."
        )

    def test_test_that_is_no_python_function_is_its_own_function(
        self, pytester: pytest.Pytester
    ) -> None:
        """A test of another kind has no docstring, keeps its name and may have no line."""
        pytester.makeconftest(
            """
            import pytest


            class CheckFile(pytest.File):
                def collect(self):
                    yield CheckItem.from_parent(self, name="first")
                    yield CheckItem.from_parent(self, name="second[x]")


            class CheckItem(pytest.Item):
                def runtest(self):
                    pass

                def reportinfo(self):
                    return self.path, None, self.name


            def pytest_collect_file(parent, file_path):
                if file_path.suffix == ".check":
                    return CheckFile.from_parent(parent, path=file_path)
            """
        )
        (pytester.path / "data.check").write_text("", encoding="utf-8")

        functions = _budget.collect_functions(pytester.path)

        assert functions == {
            "data.check::first": _budget.CollectedFunction(1, None, "data.check", None),
            "data.check::second[x]": _budget.CollectedFunction(1, None, "data.check", None),
        }

    @pytest.mark.parametrize(
        ("source", "options", "message"),
        [
            (
                'import pytest\n\npytest.importorskip("no_such_package_of_the_budget_tests")\n\n\n'
                + TWO_TESTS,
                "",
                r"left tests out, the check needs all of them: test_b\.py \(skipped\)\. Skip tests",
            ),
            (
                "def test_one(:\n",
                "",
                r"cannot collect the tests \(exit code 2\):\n(?s:.*)ERROR test_b",
            ),
            (None, "", r"cannot collect the tests \(exit code 5\):\n(?s:.*)no tests"),
            (
                TWO_TESTS,
                "--no-such-option-of-the-budget-tests",
                r"cannot collect the tests \(exit code 4\):\n(?s:.*)--no-such-option-of-the-budget",
            ),
        ],
        ids=["skipped module", "broken module", "no tests", "unknown option"],
    )
    def test_incomplete_collection_is_an_error(
        self, pytester: pytest.Pytester, source: str | None, options: str, message: str
    ) -> None:
        """Tests that pytest does not see are no reason to call their entries out of date.

        The message ends with what pytest wrote, also if it wrote it as an error.
        """
        if options:
            pytester.makeini(INI + f"addopts = {options}\n")
        if source is None:
            (pytester.path / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        else:
            (pytester.path / "test_a.py").write_text(TWO_TESTS, encoding="utf-8")
            (pytester.path / "test_b.py").write_text(source, encoding="utf-8")

        with pytest.raises(_budget.BudgetError, match=message):
            _budget.collect_functions(pytester.path)


class TestUpdate:
    """The update of the list."""

    def test_update_removes_and_lowers_entries(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Entries that are out of date go or shrink, the others stay, and the check passes."""
        project.add_test("tests/test_a.py::test_within", 8)
        project.add_test("tests/test_a.py::test_fewer", 10)
        project.add_test("tests/test_a.py::test_reason", 12, reason="one per month")
        project.add_test("tests/test_a.py::test_kept", 12)
        names = ["test_gone", "test_within", "test_fewer", "test_reason", "test_kept"]
        project.write_budget({f"tests/test_a.py::{name}": 12 for name in names})

        assert _budget.main(["--update"]) == 0
        assert project.read_budget() == {
            "tests/test_a.py::test_fewer": 10,
            "tests/test_a.py::test_kept": 12,
        }
        out = capsys.readouterr().out
        assert "removed: tests/test_a.py::test_gone\n" in out
        assert "lowered: tests/test_a.py::test_fewer\n" in out
        assert "kept" not in out
        assert "5 entries before, 2 now." in out
        assert "put its entry back under the new name" in out
        assert "Entries in test_budget.json: 2, they allow 22 cases." in out

    def test_update_adds_no_entry_and_raises_no_number(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The update is no way around the limit, also when it has an entry to remove."""
        project.add_test("tests/test_a.py::test_grown", 13)
        project.add_test("tests/test_a.py::test_new", 9)
        project.write_budget({"tests/test_a.py::test_grown": 12, "tests/test_a.py::test_gone": 12})

        assert _budget.main(["--update"]) == 1
        assert project.read_budget() == {"tests/test_a.py::test_grown": 12}
        changed = [line for line in capsys.readouterr().out.splitlines() if "removed: " in line]
        assert changed == ["removed: tests/test_a.py::test_gone"]

    def test_update_leaves_a_list_that_is_up_to_date_as_it_is(self, project: Project) -> None:
        """A list without stale entries is not written again."""
        project.add_test("tests/test_a.py::test_old", 12)
        project.write_budget({"tests/test_a.py::test_old": 12})
        before = project.budget_file.read_bytes()

        assert _budget.main(["--update"]) == 0
        assert project.budget_file.read_bytes() == before

    def test_update_writes_one_sorted_entry_per_line(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The list has one entry per line, sorted by test function, whatever the order before."""
        needed = {"tests/test_b.py::test_old": 12, "tests/test_a.py::test_old": 11}

        _budget.update_budget(dict(needed), needed, [])

        assert project.budget_file.read_bytes() == (
            b'{\n "tests/test_a.py::test_old": 11,\n "tests/test_b.py::test_old": 12\n}\n'
        )
        assert "put its entry back" not in capsys.readouterr().out

    def test_list_that_cannot_be_written_is_an_error(
        self, project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A failed write is reported in one line."""
        project.write_budget({"tests/test_a.py::test_gone": 12})

        def write_text(self: Path, *args: Any, **kwargs: Any) -> int:
            raise PermissionError("read-only")

        monkeypatch.setattr(Path, "write_text", write_text)

        assert _budget.main(["--update"]) == 2
        assert "error: test_budget.json cannot be written: read-only" in capsys.readouterr().err


class TestCannotCheck:
    """Failures that are not a verdict about the tests."""

    def test_missing_list_is_an_error(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Deleting the list is no way around the limit."""
        project.add_test("tests/test_a.py::test_many", 9)
        project.budget_file.unlink()

        assert _budget.main([]) == 2
        assert "error: test_budget.json cannot be read" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "content",
        ["{", "[]", '{"a": "12"}', '{"a": true}', '{"a": 0}', '{"a": 12.5}'],
        ids=["no JSON", "no object", "text", "truth value", "zero", "fraction"],
    )
    def test_list_with_other_content_is_an_error(self, project: Project, content: str) -> None:
        """The list maps test functions to whole numbers of variants."""
        project.budget_file.write_text(content, encoding="utf-8")

        assert _budget.main([]) == 2

    def test_failed_collection_is_an_error(
        self, project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The reason of pytest is passed on, and no entry counts as out of date."""
        project.write_budget({"tests/test_a.py::test_old": 12})

        def collect_functions(root: Path) -> dict[str, Any]:
            raise _budget.BudgetError("pytest cannot collect the tests (exit code 2):\nboom")

        monkeypatch.setattr(_budget, "collect_functions", collect_functions)

        assert _budget.main(["--update"]) == 2
        assert project.read_budget() == {"tests/test_a.py::test_old": 12}
        err = capsys.readouterr().err
        assert "error: pytest cannot collect the tests (exit code 2):\nboom" in err


def without_git_variables() -> dict[str, str]:
    """Give the environment without the variables that point git to another repository.

    Returns:
        The environment without ``GIT_DIR``, ``GIT_INDEX_FILE`` and the like, which git sets
        for a hook.
    """
    return {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}


def git(root: Path, *arguments: str) -> None:
    """Run git in a repository, without the hooks, the signing and the name of the user.

    Args:
        root: The repository.
        arguments: The command of git and its arguments.
    """
    settings = [
        "core.hooksPath=no-hooks",
        "commit.gpgsign=false",
        "user.name=test",
        "user.email=test@example.invalid",
    ]
    options = [part for setting in settings for part in ("-c", setting)]
    subprocess.run(
        ["git", *options, *arguments],
        cwd=root,
        env=without_git_variables(),
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="module")
def repository(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create a repository whose branch ``work`` changed tests since it left ``base``.

    The branch adds three test functions below ``tests/``, one of them in a file that is no
    UTF-8, renames a test module and adds a test function outside of ``tests/``. After that,
    ``base`` got a further test function.
    """
    root = tmp_path_factory.mktemp("repository")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_one():\n    pass\n", encoding="utf-8")
    (tests / "test_old.py").write_text(TWO_TESTS, encoding="utf-8")
    git(root, "init", "--quiet")
    git(root, "add", "--all")
    git(root, "commit", "--quiet", "--message", "base")
    git(root, "branch", "base")
    git(root, "checkout", "--quiet", "-b", "work")

    added = "def test_one():\n    pass\n\n\nasync def test_four():\n    pass\n\n\n"
    (tests / "test_a.py").write_text(added + "def test_five():\n    pass\n", encoding="utf-8")
    (tests / "test_latin.py").write_bytes(b"# caf\xe9\ndef test_six():\n    pass\n")
    (tests / "test_old.py").rename(tests / "test_new.py")
    (root / "test_outside.py").write_text("def test_outside():\n    pass\n", encoding="utf-8")
    git(root, "add", "--all")
    git(root, "commit", "--quiet", "--message", "work")

    git(root, "checkout", "--quiet", "base")
    (tests / "test_b.py").write_text("def test_seven():\n    pass\n", encoding="utf-8")
    git(root, "add", "--all")
    git(root, "commit", "--quiet", "--message", "base moves on")
    git(root, "checkout", "--quiet", "work")
    return root


class TestChangesSinceTheBase:
    """Asking git for the changes of the tests."""

    @pytest.fixture(autouse=True)
    def no_other_repository(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Remove the variables that point git to another repository: a hook has them."""
        for name in [name for name in os.environ if name.startswith("GIT_")]:
            monkeypatch.delenv(name)

    def test_only_the_changes_of_the_branch_below_tests_count(
        self, repository: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A renamed module, the base that moved on and other directories add nothing."""
        monkeypatch.setattr(_budget, "REPO_ROOT", repository)

        assert _budget.function_balance(_budget.diff_of_tests("base")) == (3, 0)

    @pytest.mark.parametrize(
        ("setting", "value"),
        [
            ("color.ui", "always"),
            ("diff.external", "no-such-program-of-the-budget-tests"),
            ("diff.renames", "false"),
        ],
        ids=["colours", "external diff program", "no rename detection"],
    )
    def test_settings_of_the_user_do_not_change_the_result(
        self, repository: Path, monkeypatch: pytest.MonkeyPatch, setting: str, value: str
    ) -> None:
        """The diff is read as text, whatever git is configured to show."""
        monkeypatch.setattr(_budget, "REPO_ROOT", repository)
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", setting)
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", value)

        assert _budget.function_balance(_budget.diff_of_tests("base")) == (3, 0)

    def test_unknown_base_is_an_error_of_the_balance(
        self, repository: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The caller decides what a missing balance means."""
        monkeypatch.setattr(_budget, "REPO_ROOT", repository)

        message = "git cannot compare with no-such-base: .*no-such-base"
        with pytest.raises(_budget.BudgetError, match=message):
            _budget.diff_of_tests("no-such-base")

    def test_missing_git_is_an_error_of_the_balance(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A machine without git gets no traceback."""
        monkeypatch.setattr(_budget, "REPO_ROOT", tmp_path)
        monkeypatch.setenv("PATH", str(tmp_path))

        with pytest.raises(_budget.BudgetError, match="git cannot be run: "):
            _budget.diff_of_tests("base")


def diff(*files: tuple[str, list[str]]) -> str:
    """Build the output of ``git diff``.

    Args:
        files: The path and the changed lines of each file, with their sign.

    Returns:
        The diff.
    """
    sections = []
    for path, lines in files:
        head = [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}", "@@ -1 +1 @@"]
        sections.append("\n".join(head + lines))
    return "\n".join(sections) + "\n"


class TestBalance:
    """The count of the test functions that a change adds and removes."""

    @pytest.mark.parametrize(
        ("lines", "other_file", "balance"),
        [
            ([], [], (0, 0)),
            (
                [
                    "+def test_one():",
                    "+    def test_two(self):",
                    "+def test_three[T](a: T):",
                    "+def test_four ():",
                ],
                [],
                (4, 0),
            ),
            (["+async def test_one():", "-def test_two():"], [], (1, 1)),
            (["-def test_one(a):", "+def test_one(a, b):"], [], (0, 0)),
            (["-def test_one():"], ["+def test_one():"], (1, 1)),
            (
                [
                    "+def helper():",
                    "+# def test_no():",
                    "+    test_call()",
                    '+    lines = ["+def test_quoted():"]',
                ],
                [],
                (0, 0),
            ),
        ],
        ids=["no change", "added", "added and removed", "changed", "moved", "no definitions"],
    )
    def test_definitions_are_counted_by_file(
        self, lines: list[str], other_file: list[str], balance: tuple[int, int]
    ) -> None:
        """A definition that only changes in its file is neither added nor removed."""
        changes = diff(("tests/test_a.py", lines), ("tests/test_b.py", other_file))

        assert _budget.function_balance(changes) == balance

    @pytest.mark.parametrize(
        ("added", "removed", "warned"),
        [(30, 0, False), (31, 0, True), (45, 15, False)],
        ids=["at the threshold", "above", "above before the removed ones"],
    )
    def test_many_new_test_functions_get_a_warning(
        self,
        project: Project,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        added: int,
        removed: int,
        warned: bool,
    ) -> None:
        """The balance is printed; if the suite grows by more than the threshold, it warns."""
        lines = [f"+def test_new_{index}():" for index in range(added)]
        lines += [f"-def test_old_{index}():" for index in range(removed)]
        monkeypatch.setattr(_budget, "diff_of_tests", lambda base: diff(("tests/test_a.py", lines)))

        assert _budget.main(["--base", "origin/main"]) == 0
        out = capsys.readouterr().out
        assert f"Test functions since origin/main: {added} added, {removed} removed." in out
        warning = f"warning: This change adds {added - removed} test functions more than"
        assert (warning in out) is warned

    def test_balance_is_printed_next_to_a_finding(
        self, project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A failing check still gets its balance, and the balance does not hide the failure."""
        project.add_test("tests/test_a.py::test_many", 9)
        lines = ["+def test_many():"]
        monkeypatch.setattr(_budget, "diff_of_tests", lambda base: diff(("tests/test_a.py", lines)))

        assert _budget.main(["--base", "origin/main"]) == 1
        out = capsys.readouterr().out
        assert "error: tests/test_a.py::test_many has 9 variants" in out
        assert "Test functions since origin/main: 1 added, 0 removed." in out

    def test_balance_that_git_cannot_give_does_not_fail_the_check(
        self, project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A shallow clone without the base still gets the verdict about the variants."""

        def diff_of_tests(base: str) -> str:
            raise _budget.BudgetError(f"git cannot compare with {base}: unknown revision")

        monkeypatch.setattr(_budget, "diff_of_tests", diff_of_tests)

        assert _budget.main(["--base", "HEAD^1"]) == 0
        out = capsys.readouterr().out
        assert "notice: No balance of the test functions: git cannot compare with HEAD^1" in out


class TestAnnotations:
    """The output in GitHub Actions."""

    def test_findings_are_annotations_of_their_definitions(
        self, project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The pull request shows a finding at the definition of the test, if pytest has one."""
        project.add_test("tests/test_a.py::test_fine", 1)
        project.add_test("tests/test_a.py::TestA::test_many", 9, line=5)
        project.add_test("tests/test_b.py::test_many", 9, line=None)
        project.write_budget({"tests/test_gone.py::test_old": 12})
        monkeypatch.setenv("GITHUB_ACTIONS", "true")

        assert _budget.main([]) == 1
        out = capsys.readouterr().out
        assert "::error file=tests/test_a.py,line=5::tests/test_a.py::TestA::test_many has 9" in out
        assert "::error file=tests/test_b.py::tests/test_b.py::test_many has 9" in out
        assert "::error::tests/test_gone.py::test_old is listed" in out

    def test_annotation_is_escaped(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A line break would end the annotation, a comma the name of the file."""
        monkeypatch.setenv("GITHUB_ACTIONS", "true")

        _budget.report("warning", "50 % more\r\nthan before", "tests/a,b:c.py", 3)

        assert capsys.readouterr().out == (
            "::warning file=tests/a%2Cb%3Ac.py,line=3::50 %25 more%0D%0Athan before\n"
        )


def test_limit_is_the_one_of_the_testing_skill() -> None:
    """The rule that agents read and the check agree on the number."""
    skill = Path(__file__).resolve().parents[1] / "ai" / "skills" / "testing" / "SKILL.md"
    words = {8: "eight"}

    rule = f"**At most {words[_budget.VARIANT_LIMIT]} variants per test function.**"
    assert rule in skill.read_text(encoding="utf-8")
