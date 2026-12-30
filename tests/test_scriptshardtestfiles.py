"""Tests for the script that splits the pytest modules into CI shards."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest


def _load_shard_module() -> ModuleType:
    """Load the shard script directly from its source file.

    Returns:
        The imported shard script module.

    Raises:
        ImportError: If the module cannot be loaded.
    """
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "shard_test_files.py"
    spec = importlib.util.spec_from_file_location("shard_test_files", script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load the shard script from {script_path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_shard = _load_shard_module()

MODULES = [f"tests/test_m{index}.py" for index in range(11)]
DURATIONS = {"tests/test_m0.py": 60.0, "tests/test_m1.py": 50.0, "tests/test_m2.py": 5.0}


class TestSplit:
    """Distribution of the test modules to the shards."""

    @pytest.mark.parametrize(
        ("shards", "durations"),
        [
            (1, DURATIONS),
            (2, {}),
            (4, DURATIONS),
            (20, DURATIONS),
        ],
    )
    def test_every_module_is_in_exactly_one_shard(
        self, shards: int, durations: dict[str, float]
    ) -> None:
        """No module is dropped or run twice, with or without runtimes."""
        result = _shard.split(MODULES, durations, shards)

        assert len(result) == shards
        assert sorted(module for shard in result for module in shard) == sorted(MODULES)

    def test_heavy_modules_go_to_different_shards(self) -> None:
        """The two modules that dominate the runtime do not share a shard."""
        result = _shard.split(MODULES, DURATIONS, 2)

        assert ["tests/test_m0.py" in shard for shard in result] == [True, False]
        assert ["tests/test_m1.py" in shard for shard in result] == [False, True]

    def test_split_does_not_depend_on_the_input_order(self) -> None:
        """All jobs of a workflow run compute the same distribution."""
        assert _shard.split(MODULES, DURATIONS, 4) == _shard.split(
            list(reversed(MODULES)), DURATIONS, 4
        )

    def test_non_positive_shard_count_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            _shard.split(MODULES, DURATIONS, 0)


class TestModuleList:
    """The modules the script distributes."""

    def test_modules_are_the_test_files_directly_in_tests(self) -> None:
        tests_dir = Path(__file__).resolve().parent
        modules = _shard.list_test_modules()

        assert f"tests/{Path(__file__).name}" in modules
        assert "tests/conftest.py" not in modules
        assert modules == sorted(set(modules))
        for module in modules:
            path = tests_dir / Path(module).name
            assert module == f"tests/{path.name}"
            assert path.name.startswith("test_") and path.is_file()


class TestDurations:
    """The stored runtimes and their update from junit reports."""

    def test_missing_file_counts_every_module_alike(self, tmp_path: Path) -> None:
        assert _shard.load_durations(tmp_path / "missing.json") == {}

    def test_stored_runtimes_are_seconds_by_module_path(self) -> None:
        durations = _shard.load_durations()

        assert durations
        assert all(
            name.startswith("tests/test_") and seconds >= 0 for name, seconds in durations.items()
        )

    def test_junit_cases_are_summed_by_module(self, tmp_path: Path) -> None:
        report = tmp_path / "junit.xml"
        report.write_text(
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuites><testsuite name="pytest">'
            '<testcase classname="tests.test_alpha.TestThing" name="test_a" time="1.25"/>'
            '<testcase classname="tests.test_alpha" name="test_b" time="0.5"/>'
            '<testcase classname="tests.test_beta.TestOther" name="test_c" time="2.004"/>'
            '<testcase classname="other.package" name="test_d" time="9"/>'
            "</testsuite></testsuites>",
            encoding="utf-8",
        )

        assert _shard.durations_from_junit([report]) == {
            "tests/test_alpha.py": 1.75,
            "tests/test_beta.py": 2.0,
        }


def _write_junit(path: Path, seconds_by_module: dict[str, float]) -> Path:
    """Write a junit report with one test case per module.

    Args:
        path: The report file to write.
        seconds_by_module: The runtime of the case by module name, e.g. ``test_a``.

    Returns:
        The report file.
    """
    cases = "".join(
        f'<testcase classname="tests.{module}" name="test_case" time="{seconds}"/>'
        for module, seconds in seconds_by_module.items()
    )
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<testsuites><testsuite name="pytest">{cases}</testsuite></testsuites>',
        encoding="utf-8",
    )
    return path


class TestBalance:
    """The measured load of the shards and the report on outdated runtimes."""

    BALANCE_MODULES = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]

    def _check(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        stored: dict[str, float],
        measured: dict[str, float],
        arguments: tuple[str, ...] = ("2",),
    ) -> int:
        """Run ``--check`` with stored and measured runtimes.

        Args:
            tmp_path: The directory for the junit report and the stored runtimes.
            monkeypatch: Replaces the module list and the stored runtimes of the script.
            stored: The stored runtime in seconds by module path.
            measured: The runtime in the junit report by module name, e.g. ``test_a``.
            arguments: The arguments before ``--check``, by default two shards.

        Returns:
            The exit code of the script.
        """
        monkeypatch.setattr(_shard, "list_test_modules", lambda: self.BALANCE_MODULES)
        monkeypatch.setattr(_shard, "load_durations", lambda: stored)
        monkeypatch.setattr(_shard, "DURATIONS_FILE", tmp_path / "test_durations.json")
        report = _write_junit(tmp_path / "junit-shard-0.xml", measured)
        return _shard.main([*arguments, "--check", str(report)])

    def test_loads_are_the_measured_seconds_of_each_shard(self) -> None:
        """A module without a measured runtime adds nothing."""
        shards = [["tests/test_a.py"], ["tests/test_b.py", "tests/test_c.py"], ["tests/test_d.py"]]
        measured = {"tests/test_a.py": 2.0, "tests/test_b.py": 30.0, "tests/test_c.py": 4.0}

        assert _shard.shard_loads(shards, measured) == [2.0, 34.0, 0.0]

    @pytest.mark.parametrize(
        ("loads", "expected"),
        [
            ([100.0, 300.0], 1.5),
            ([50.0, 50.0, 50.0], 1.0),
            ([0.0, 0.0], 1.0),
        ],
    )
    def test_imbalance_is_the_heaviest_shard_relative_to_the_mean(
        self, loads: list[float], expected: float
    ) -> None:
        assert _shard.imbalance(loads) == pytest.approx(expected)

    @pytest.mark.parametrize(
        ("stored", "measured", "stored_loads", "updated_loads", "warns"),
        [
            pytest.param(
                {},
                {"test_a": 60.0, "test_b": 2.0, "test_c": 58.0},
                "118 s, 2 s (heaviest: 1.97 times the mean)",
                "60 s, 60 s (heaviest: 1.00 times the mean)",
                True,
                id="an update balances the shards",
            ),
            pytest.param(
                {"tests/test_a.py": 60.0, "tests/test_b.py": 2.0, "tests/test_c.py": 58.0},
                {"test_a": 61.0, "test_b": 2.0, "test_c": 57.0},
                "61 s, 59 s (heaviest: 1.02 times the mean)",
                "61 s, 59 s (heaviest: 1.02 times the mean)",
                False,
                id="the shards are balanced",
            ),
            pytest.param(
                {},
                {"test_a": 50.0, "test_b": 40.0, "test_c": 10.0},
                "60 s, 40 s (heaviest: 1.20 times the mean)",
                "50 s, 50 s (heaviest: 1.00 times the mean)",
                False,
                id="the heaviest shard is below the warning ratio",
            ),
            pytest.param(
                {},
                {"test_a": 100.0, "test_b": 1.0, "test_c": 1.0},
                "101 s, 1 s (heaviest: 1.98 times the mean)",
                "100 s, 2 s (heaviest: 1.96 times the mean)",
                False,
                id="one module outweighs the others in every distribution",
            ),
        ],
    )
    def test_check_reports_the_loads_and_warns_only_when_an_update_helps(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        stored: dict[str, float],
        measured: dict[str, float],
        stored_loads: str,
        updated_loads: str,
        warns: bool,
    ) -> None:
        """Without stored runtimes ``test_a`` and ``test_c`` share the first of two shards."""
        exit_code = self._check(tmp_path, monkeypatch, stored, measured)

        output = capsys.readouterr().out
        assert exit_code == 0
        assert f"Test seconds per shard, summed over all workers: {stored_loads}" in output
        assert f"After an update of the runtimes: {updated_loads}" in output
        ratio = stored_loads.split("heaviest: ")[1].split(" ")[0]
        warning = (
            "::warning title=Test shards out of balance::The heaviest test shard carries "
            f"{ratio} times the mean test seconds of all shards."
        )
        assert (warning in output) == warns

    @pytest.mark.parametrize(
        ("arguments", "measured", "message"),
        [
            pytest.param((), {"test_a": 1.0}, "positive number of shards", id="no shards"),
            pytest.param(("0",), {"test_a": 1.0}, "positive number of shards", id="zero shards"),
            pytest.param(("2", "0"), {"test_a": 1.0}, "not a shard index", id="shard index"),
            pytest.param(("2",), {}, "contain no test", id="reports without tests"),
            pytest.param(
                ("2",), {"test_a": 5.0}, "no test of shard 1", id="report of a shard missing"
            ),
        ],
    )
    def test_check_rejects_input_it_cannot_report_on(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        arguments: tuple[str, ...],
        measured: dict[str, float],
        message: str,
    ) -> None:
        """The stored runtimes put ``test_b`` and ``test_c`` into the second of two shards."""
        stored = {"tests/test_a.py": 10.0, "tests/test_b.py": 9.0, "tests/test_c.py": 1.0}

        with pytest.raises(SystemExit) as error:
            self._check(tmp_path, monkeypatch, stored, measured, arguments)

        assert error.value.code == 2
        assert message in capsys.readouterr().err

    def test_check_and_update_exclude_each_other(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The stored runtimes are not rewritten when both options are given."""
        durations_file = tmp_path / "test_durations.json"
        monkeypatch.setattr(_shard, "DURATIONS_FILE", durations_file)
        report = _write_junit(tmp_path / "junit-shard-0.xml", {"test_a": 1.0})

        with pytest.raises(SystemExit) as error:
            _shard.main(["2", "--check", str(report), "--update", str(report)])

        assert error.value.code == 2
        assert not durations_file.exists()
