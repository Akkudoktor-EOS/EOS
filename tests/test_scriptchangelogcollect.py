"""Tests for the script that collects the changelog fragments into the changelog."""

import importlib.util
import tomllib
from pathlib import Path
from types import ModuleType

import pytest


def _load_collect_module() -> ModuleType:
    """Load the collect script directly from its source file.

    Returns:
        The imported collect script module.

    Raises:
        ImportError: If the module cannot be loaded.
    """
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "changelog_collect.py"
    spec = importlib.util.spec_from_file_location("changelog_collect", script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load the collect script from {script_path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_collect = _load_collect_module()

HEAD = "# Changelog\n\nAll notable changes.\n\n"
FEATURES = "### Features\n\n- Old feature,\n  second line.\n\n"
FIXES = "### Fixes\n\n- Old fix.\n\n"
RELEASE = "## 0.4.2\n\n### Features\n\n- Released feature.\n\n### Fixes\n\n- Released fix.\n"
CHANGELOG = f"{HEAD}## Unreleased\n\n{FEATURES}{FIXES}{RELEASE}"


class Project:
    """A changelog and a fragments directory in a temporary directory."""

    def __init__(self, root: Path) -> None:
        """Create the files.

        Args:
            root: The temporary directory.
        """
        self.changelog = root / "CHANGELOG.md"
        self.changelog.write_bytes(CHANGELOG.encode())
        self.fragments = root / "changelog.d"
        self.fragments.mkdir()
        (self.fragments / "README.md").write_text("# Changelog fragments\n", encoding="utf-8")

    def add(self, name: str, text: str) -> None:
        """Write a fragment.

        Args:
            name: The file name.
            text: The content.
        """
        (self.fragments / name).write_bytes(text.encode())

    def state(self) -> dict[str, bytes]:
        """Read all files.

        Returns:
            The content by file name.
        """
        paths = [self.changelog, *self.fragments.iterdir()]
        return {path.name: path.read_bytes() for path in paths}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    """Point the script to a temporary changelog and fragments directory."""
    result = Project(tmp_path)
    monkeypatch.setattr(_collect, "CHANGELOG_FILE", result.changelog)
    monkeypatch.setattr(_collect, "FRAGMENTS_DIR", result.fragments)
    return result


class TestCheck:
    """The names and the content the script accepts."""

    @pytest.mark.parametrize(
        "name",
        [
            "config-startup.fix.md",
            "1689_reserve.planning.md",
            "v0.4.3-notes.upgrading.md",
            f"{'a' * 57}.fix.md",
        ],
    )
    def test_valid_name(self, project: Project, name: str) -> None:
        """The longest name has the 64 characters of the filename linter."""
        project.add(name, "Text.\n")

        assert _collect.main(["--check"]) == 0

    def test_name_length_is_the_one_of_the_filename_linter(self) -> None:
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        settings = tomllib.loads(pyproject.read_text(encoding="utf-8"))["tool"]

        assert _collect.MAX_NAME_LENGTH == settings["eos-filename-linter"]["max_filename_length"]

    @pytest.mark.parametrize(
        ("name", "message"),
        [
            ("config-startup.md", "<name>.<category>.md"),
            ("config-startup.fix.txt", "<name>.<category>.md"),
            ("Config.fix.md", "lowercase"),
            ("-config.fix.md", "lowercase"),
            ("config startup.fix.md", "lowercase"),
            (".fix.md", "lowercase"),
            ("config-startup.bugfix.md", "unknown category 'bugfix'"),
            (f"{'a' * 58}.fix.md", "64"),
        ],
    )
    def test_invalid_name(
        self, project: Project, capsys: pytest.CaptureFixture[str], name: str, message: str
    ) -> None:
        project.add(name, "Text.\n")

        assert _collect.main(["--check"]) == 1
        (line,) = capsys.readouterr().err.splitlines()
        assert name in line
        assert message in line

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("", "empty"),
            (" \n\n", "empty"),
            ("Text.\n\n## Heading\n", "heading"),
            ("Heading\n---\n\nText.\n", "heading"),
            ("- Text.\n", "list marker, the script adds it; use one file per entry"),
            ("\n* Text.\n", "list marker"),
            ("1. Text.\n", "list marker"),
        ],
    )
    def test_invalid_content(
        self, project: Project, capsys: pytest.CaptureFixture[str], text: str, message: str
    ) -> None:
        project.add("a.fix.md", text)

        assert _collect.main(["--check"]) == 1
        (line,) = capsys.readouterr().err.splitlines()
        assert "a.fix.md" in line
        assert message in line

    def test_content_that_is_not_utf8(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (project.fragments / "a.fix.md").write_bytes(b"W\xe4rme\n")

        assert _collect.main(["--check"]) == 1
        assert "UTF-8" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "text",
        [
            "**Bold title.** Text.\n",
            "#1689 is fixed.\n",
            "Run this:\n\n```bash\n# a comment\nmake run\n```\n",
            "Two changes:\n\n- first\n- second\n",
            "First part.\n\n---\n\nSecond part.\n",
        ],
    )
    def test_text_that_only_resembles_a_heading_or_list(self, project: Project, text: str) -> None:
        project.add("a.fix.md", text)

        assert _collect.main(["--check"]) == 0

    def test_hidden_file_of_the_operating_system_is_skipped(self, project: Project) -> None:
        project.add(".DS_Store", "x")

        assert _collect.main(["--check"]) == 0

    def test_directory_with_the_name_of_a_fragment_is_a_problem(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (project.fragments / "a.fix.md").mkdir()

        assert _collect.main(["--check"]) == 1
        assert "a.fix.md: not a file" in capsys.readouterr().err

    def test_missing_directory_has_no_fragments(self, project: Project) -> None:
        (project.fragments / "README.md").unlink()
        project.fragments.rmdir()
        before = project.changelog.read_bytes()

        assert _collect.main(["--check"]) == 0
        assert _collect.main([]) == 0
        assert project.changelog.read_bytes() == before

    def test_unreadable_directory_is_one_line_and_no_traceback(
        self, project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def refuse(path: Path) -> None:
            raise PermissionError("no access")

        project.add("a.fix.md", "New fix.\n")
        monkeypatch.setattr(Path, "iterdir", refuse)

        assert _collect.main(["--check"]) == 1
        assert capsys.readouterr().err == "error: no access\n"

    def test_every_problem_is_one_line(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        project.add("a.fix.md", "- Text.\n\n# Heading\n")
        project.add("b.md", "Text.\n")

        assert _collect.main(["--check"]) == 1
        assert len(capsys.readouterr().err.splitlines()) == 3

    def test_check_changes_nothing(self, project: Project) -> None:
        project.add("a.fix.md", "New fix.\n")
        before = project.state()

        assert _collect.main(["--check"]) == 0
        assert project.state() == before


class TestCollect:
    """Moving the fragments into the changelog."""

    def test_entry_goes_to_the_end_of_its_subsection(self, project: Project) -> None:
        """Everything else in the changelog stays as it is."""
        project.add("a.feature.md", "New feature.\n")

        assert _collect.main([]) == 0
        features = "### Features\n\n- Old feature,\n  second line.\n- New feature.\n\n"
        assert (
            project.changelog.read_bytes()
            == f"{HEAD}## Unreleased\n\n{features}{FIXES}{RELEASE}".encode()
        )

    def test_subsection_without_entries_gets_the_entry(self, project: Project) -> None:
        project.changelog.write_text(
            f"{HEAD}## Unreleased\n\n### Features\n\n{FIXES}{RELEASE}", encoding="utf-8"
        )
        project.add("a.feature.md", "New feature.\n")

        assert _collect.main([]) == 0
        assert (
            project.changelog.read_text(encoding="utf-8")
            == f"{HEAD}## Unreleased\n\n### Features\n\n- New feature.\n\n{FIXES}{RELEASE}"
        )

    def test_heading_that_follows_without_a_blank_line_gets_one(self, project: Project) -> None:
        project.changelog.write_text(
            f"{HEAD}## Unreleased\n\n### Fixes\n\n- Old fix.\n{RELEASE}", encoding="utf-8"
        )
        project.add("a.fix.md", "New fix.\n")

        assert _collect.main([]) == 0
        assert (
            project.changelog.read_text(encoding="utf-8")
            == f"{HEAD}## Unreleased\n\n### Fixes\n\n- Old fix.\n- New fix.\n\n{RELEASE}"
        )

    @pytest.mark.parametrize(
        ("category", "before", "after"),
        [
            ("breaking", "", FEATURES + FIXES),
            ("security", FEATURES, FIXES),
            ("upgrading", FEATURES + FIXES, ""),
        ],
    )
    def test_missing_subsection_is_created_at_its_place(
        self, project: Project, category: str, before: str, after: str
    ) -> None:
        project.add(f"a.{category}.md", "New entry.\n")

        assert _collect.main([]) == 0
        new = f"### {_collect.CATEGORIES[category]}\n\n- New entry.\n\n"
        assert (
            project.changelog.read_text(encoding="utf-8")
            == f"{HEAD}## Unreleased\n\n{before}{new}{after}{RELEASE}"
        )

    def test_missing_unreleased_section_is_created_above_the_newest_release(
        self, project: Project
    ) -> None:
        project.changelog.write_text(HEAD + RELEASE, encoding="utf-8")
        project.add("a.fix.md", "New fix.\n")
        project.add("b.breaking.md", "New break.\n")

        assert _collect.main([]) == 0
        new = "### Breaking changes\n\n- New break.\n\n### Fixes\n\n- New fix.\n\n"
        assert (
            project.changelog.read_text(encoding="utf-8")
            == f"{HEAD}## Unreleased\n\n{new}{RELEASE}"
        )

    def test_empty_unreleased_section_above_a_release(self, project: Project) -> None:
        """The state of the changelog right after a release."""
        project.changelog.write_text(f"{HEAD}## Unreleased\n\n{RELEASE}", encoding="utf-8")
        project.add("a.fix.md", "New fix.\n")

        assert _collect.main([]) == 0
        assert (
            project.changelog.read_text(encoding="utf-8")
            == f"{HEAD}## Unreleased\n\n### Fixes\n\n- New fix.\n\n{RELEASE}"
        )

    def test_changelog_without_a_release_and_final_newline(self, project: Project) -> None:
        project.changelog.write_text("# Changelog\n\n## Unreleased", encoding="utf-8")
        project.add("a.fix.md", "New fix.\n")

        assert _collect.main([]) == 0
        assert (
            project.changelog.read_text(encoding="utf-8")
            == "# Changelog\n\n## Unreleased\n\n### Fixes\n\n- New fix.\n"
        )

    def test_fragments_of_a_category_are_in_the_order_of_their_names(
        self, project: Project
    ) -> None:
        """An extended name follows the shorter one, which the order of the file names would not."""
        for name in ("c", "a.1", "a-further", "b", "a"):
            project.add(f"{name}.fix.md", f"Fix {name}.\n")

        assert _collect.main([]) == 0
        assert (
            "- Old fix.\n- Fix a.\n- Fix a-further.\n- Fix a.1.\n- Fix b.\n- Fix c.\n\n## 0.4.2"
            in project.changelog.read_text(encoding="utf-8")
        )

    def test_further_lines_are_indented_and_blank_lines_stay_blank(self, project: Project) -> None:
        project.add("a.fix.md", "\n**Title.** First\nsecond.\n  \n- nested\n\n    code\n\n")

        assert _collect.main([]) == 0
        assert (
            "- Old fix.\n- **Title.** First\n  second.\n\n  - nested\n\n      code\n\n## 0.4.2"
            in project.changelog.read_text(encoding="utf-8")
        )

    def test_all_subsections_are_created_in_the_order_of_the_categories(
        self, project: Project
    ) -> None:
        project.changelog.write_text(HEAD + RELEASE, encoding="utf-8")
        for category in _collect.CATEGORIES:
            project.add(f"a.{category}.md", "New entry.\n")

        assert _collect.main([]) == 0
        unreleased = project.changelog.read_text(encoding="utf-8").split("## 0.4.2")[0]
        assert [line[4:] for line in unreleased.splitlines() if line.startswith("### ")] == [
            "Breaking changes",
            "Features",
            "Planning and control",
            "Forecasts and measurements",
            "Adapters",
            "Configuration",
            "REST API and EOSdash",
            "Docker",
            "Security",
            "Fixes",
            "Upgrading",
        ]

    def test_windows_line_endings_are_kept(self, project: Project) -> None:
        project.changelog.write_bytes(CHANGELOG.replace("\n", "\r\n").encode())
        project.add("a.fix.md", "New fix,\r\nsecond line.\r\n")

        assert _collect.main([]) == 0
        expected = CHANGELOG.replace("- Old fix.\n", "- Old fix.\n- New fix,\n  second line.\n")
        assert project.changelog.read_bytes() == expected.replace("\n", "\r\n").encode()

    def test_byte_order_mark_of_a_fragment_stays_out_of_the_changelog(
        self, project: Project
    ) -> None:
        (project.fragments / "a.fix.md").write_bytes(b"\xef\xbb\xbfNew fix.\n")

        assert _collect.main([]) == 0
        assert (
            project.changelog.read_bytes()
            == CHANGELOG.replace("- Old fix.\n", "- Old fix.\n- New fix.\n").encode()
        )

    def test_collected_fragments_are_deleted(self, project: Project) -> None:
        project.add("a.fix.md", "New fix.\n")
        project.add("b.feature.md", "New feature.\n")

        assert _collect.main([]) == 0
        assert [path.name for path in project.fragments.iterdir()] == ["README.md"]

    def test_nothing_changes_without_fragments(self, project: Project) -> None:
        project.changelog.write_text(HEAD + RELEASE, encoding="utf-8")
        before = project.state()

        assert _collect.main([]) == 0
        assert project.state() == before

    @pytest.mark.parametrize("failing_step", ["read_bytes", "write_bytes", "unlink"])
    def test_file_error_keeps_the_fragments(
        self,
        project: Project,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        failing_step: str,
    ) -> None:
        """Reading or writing the changelog fails, or deleting a fragment."""

        def refuse(path: Path, *args: object, **kwargs: object) -> None:
            raise PermissionError("no access")

        project.add("a.fix.md", "New fix.\n")
        monkeypatch.setattr(Path, failing_step, refuse)

        assert _collect.main([]) == 1
        assert "error: no access\nCheck CHANGELOG.md and changelog.d/ with git" in (
            capsys.readouterr().err
        )
        monkeypatch.undo()
        assert (project.fragments / "a.fix.md").read_text(encoding="utf-8") == "New fix.\n"

    def test_nothing_changes_if_one_fragment_is_invalid(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        project.add("a.fix.md", "New fix.\n")
        project.add("b.fix.md", "")
        before = project.state()

        assert _collect.main([]) == 1
        assert "b.fix.md" in capsys.readouterr().err
        assert project.state() == before


class TestDryRun:
    """Showing the entries without adding them."""

    def test_entries_are_printed_by_heading_and_nothing_changes(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        project.add("a.fix.md", "New fix,\nsecond line.\n")
        project.add("b.feature.md", "New feature.\n")
        before = project.state()

        assert _collect.main(["--dry-run"]) == 0
        assert (
            capsys.readouterr().out
            == "### Features\n\n- New feature.\n\n### Fixes\n\n- New fix,\n  second line.\n"
        )
        assert project.state() == before
