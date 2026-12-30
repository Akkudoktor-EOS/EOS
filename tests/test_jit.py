"""The compile cache of the numeric functions (``devices/models/jit.py``).

The cache cases run in their own processes, as it matters only across processes. Their compiled
functions are two small modules: ``outer`` calls ``inner``, which uses a constant of a third one.
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional
from unittest.mock import AsyncMock

import pytest

import akkudoktoreos
from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.models import jit

EOS_SRC_DIR = Path(akkudoktoreos.__file__).resolve().parents[1]

MODULES = {
    "jitconstants.py": "FACTOR = 1.0\n",
    "jitinner.py": (
        "from akkudoktoreos.devices.models.jit import njit\n"
        "from jitconstants import FACTOR\n\n\n"
        "@njit\n"
        "def inner(x):\n"
        "    return x * FACTOR\n"
    ),
    "jitouter.py": (
        "from akkudoktoreos.devices.models.jit import njit\n"
        "from jitinner import inner\n\n\n"
        "@njit\n"
        "def outer(x):\n"
        "    return inner(x) + 0.5\n"
    ),
}

# Imports the modules from the folder argv[1] as if they were the EOS sources and calls outer().
RUN_OUTER = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import akkudoktoreos.devices.models.jit as jit
jit._sources = jit._read_sources(Path(sys.argv[1]))
from jitouter import outer
value = outer(10.0)
print(json.dumps({"value": value, "hits": sum(outer.stats.cache_hits.values())}))
"""


class JitProgram:
    """The modules in a folder of their own, run with a given environment."""

    def __init__(self, root: Path) -> None:
        self.source_dir = root / "source"
        self.home = root / "home"
        self.source_dir.mkdir()
        self.home.mkdir()
        for name, content in MODULES.items():
            (self.source_dir / name).write_text(content, encoding="utf-8")

    def run(
        self, script: str = RUN_OUTER, cache_dir: Optional[Path] = None, *args: str
    ) -> tuple[dict[str, Any], str]:
        """Run a script in a new process, return its JSON output and its error output."""
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("NUMBA_", "COV_", "COVERAGE_", "XDG_"))
        }
        env.update(
            HOME=str(self.home),
            PYTHONPATH=str(EOS_SRC_DIR),
            PYTHONDONTWRITEBYTECODE="1",
        )
        if cache_dir is not None:
            env["NUMBA_CACHE_DIR"] = str(cache_dir)
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-c", script, str(self.source_dir), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        # loguru colors its output on GitHub Actions, also without a terminal.
        log = re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)
        return json.loads(result.stdout.splitlines()[-1]), log

    def set_factor(self, factor: float) -> None:
        """Change the constant, which is in neither of the files with compiled functions."""
        (self.source_dir / "jitconstants.py").write_text(f"FACTOR = {factor}\n", encoding="utf-8")


@pytest.fixture
def jit_program(tmp_path: Path) -> JitProgram:
    """The compiled modules in a temporary folder."""
    return JitProgram(tmp_path)


class TestCacheFollowsTheSources:
    """Compiled code of other sources is never used."""

    @pytest.mark.parametrize("location", ["NUMBA_CACHE_DIR", "next to the source"])
    def test_a_change_in_another_file_is_compiled(
        self, jit_program: JitProgram, tmp_path: Path, location: str
    ) -> None:
        cache_dir = tmp_path / "cache" if location == "NUMBA_CACHE_DIR" else None
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 10.5, "hits": 0}
        # Unchanged sources use the cache.
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 10.5, "hits": 1}

        jit_program.set_factor(2.0)

        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 20.5, "hits": 0}
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 20.5, "hits": 1}

    def test_a_checkout_keeps_one_cache(self, jit_program: JitProgram) -> None:
        """The cache next to the source is overwritten, it does not grow with every edit."""
        for factor in (1.0, 2.0, 3.0):
            jit_program.set_factor(factor)
            assert jit_program.run()[0]["value"] == 10.0 * factor + 0.5
        cache_files = list((jit_program.source_dir / "__pycache__").rglob("*.nbc"))
        assert len(cache_files) == 2  # inner and outer

    @pytest.mark.parametrize("location", ["NUMBA_CACHE_DIR", "next to the source"])
    def test_sources_changed_after_the_import_are_not_cached(
        self, jit_program: JitProgram, tmp_path: Path, location: str
    ) -> None:
        """An update under a running server: its old code must not be saved as the new one."""
        cache_dir = tmp_path / "cache" if location == "NUMBA_CACHE_DIR" else None
        step = (
            "import os\n"
            "path = Path(sys.argv[1]) / 'jitconstants.py'\n"
            "stat = path.stat()\n"
            "path.write_text('FACTOR = 2.0\\n')\n"
            # Also with the same size, at the latest by the modification time.
            "os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))\n"
        )
        result, log = jit_program.run(RUN_AFTER_STEP, cache_dir, step)
        assert result["value"] == 10.5  # the imported code
        assert cache_warnings(log) == 1
        # The restarted process compiles the new sources.
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 20.5, "hits": 0}
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 20.5, "hits": 1}


# Like RUN_OUTER, but first runs argv[2] (Python code) after the import and reports the folder.
RUN_AFTER_STEP = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import akkudoktoreos.devices.models.jit as jit
jit._sources = jit._read_sources(Path(sys.argv[1]))
from jitouter import outer
exec(sys.argv[2])
value = outer(10.0)
print(json.dumps({
    "value": value, "hits": sum(outer.stats.cache_hits.values()), "path": outer.stats.cache_path
}))
"""


def cache_warnings(log: str) -> int:
    """Return the number of warnings on the cache; further problems are debug messages."""
    return sum("| WARNING" in line and "compile cache" in line for line in log.splitlines())


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a user without root rights"
)
class TestCacheIsOptional:
    """A cache that cannot be used costs compile time, never a plan."""

    @pytest.fixture(autouse=True)
    def writable_afterwards(self, tmp_path: Path) -> Iterator[None]:
        """Make all folders writable again, so that pytest can remove them."""
        yield
        for folder in [tmp_path, *(path for path in tmp_path.rglob("*") if path.is_dir())]:
            folder.chmod(0o755)

    def test_unreadable_source_file(self, jit_program: JitProgram, tmp_path: Path) -> None:
        """A source that cannot be read on import, e.g. during an update, only costs the cache."""
        cache_dir = tmp_path / "cache"
        unreadable = jit_program.source_dir / "unused.py"
        unreadable.write_text("", encoding="utf-8")
        unreadable.chmod(0o000)
        result, log = jit_program.run(cache_dir=cache_dir)
        assert result == {"value": 10.5, "hits": 0}
        assert log.count("Cannot read the EOS sources") == 1
        assert cache_warnings(log) == 0
        assert not list(tmp_path.rglob("*.nb[ic]"))

    def test_no_writable_folder(self, jit_program: JitProgram) -> None:
        """A read-only source folder and no home, e.g. a read-only container."""
        jit_program.source_dir.chmod(0o555)
        jit_program.home.chmod(0o555)
        result, log = jit_program.run()
        assert result == {"value": 10.5, "hits": 0}
        assert cache_warnings(log) == 1

    @pytest.mark.parametrize("location", ["NUMBA_CACHE_DIR", "next to the source"])
    def test_folder_not_writable_after_the_import(
        self, jit_program: JitProgram, tmp_path: Path, location: str
    ) -> None:
        """The rights change between import and first plan, as when EOS switches its user."""
        cache_dir = tmp_path / "cache" if location == "NUMBA_CACHE_DIR" else None
        folder = jit_program.source_dir if cache_dir is None else cache_dir
        step = (
            "for folder in [Path(r'{0}'), *Path(r'{0}').rglob('*')]:\n"
            "    if folder.is_dir(): folder.chmod(0o555)\n"
        ).format(folder)
        if cache_dir is not None:
            cache_dir.mkdir()
            jit_program.source_dir.chmod(0o555)
        jit_program.home.chmod(0o555)
        result, log = jit_program.run(RUN_AFTER_STEP, cache_dir, step)
        assert result["value"] == 10.5
        assert cache_warnings(log) == 1

    def test_set_folder_is_used(self, jit_program: JitProgram, tmp_path: Path) -> None:
        """The set folder is created and reused. NUMBA_CACHE_DIR comes before it."""
        folder = tmp_path / "eos" / "numba"
        step = f"jit.set_cache_folder(Path(r'{folder}'))"
        jit_program.source_dir.chmod(0o555)
        jit_program.home.chmod(0o555)
        for hits in (0, 1):
            result, log = jit_program.run(RUN_AFTER_STEP, None, step)
            assert (result["value"], result["hits"]) == (10.5, hits)
            assert Path(result["path"]).is_relative_to(folder)
            assert cache_warnings(log) == 0
        result, _ = jit_program.run(RUN_AFTER_STEP, tmp_path / "numba", step)
        assert Path(result["path"]).is_relative_to(tmp_path / "numba")

    def test_unwritable_set_folder_falls_back(
        self, jit_program: JitProgram, tmp_path: Path
    ) -> None:
        """Without rights on the set folder the cache is kept next to the source."""
        folder = tmp_path / "eos"
        folder.mkdir(mode=0o555)
        step = f"jit.set_cache_folder(Path(r'{folder}') / 'numba')"
        result, _ = jit_program.run(RUN_AFTER_STEP, None, step)
        assert result["value"] == 10.5
        assert Path(result["path"]) == jit_program.source_dir / "__pycache__"

    @pytest.mark.parametrize("suffix", ["nbi", "nbc"])
    @pytest.mark.parametrize("content", [b"", b"damaged"])
    def test_damaged_files_are_replaced(
        self, jit_program: JitProgram, tmp_path: Path, suffix: str, content: bytes
    ) -> None:
        """Damaged files, e.g. after a power failure, are compiled and saved again."""
        cache_dir = tmp_path / "cache"
        jit_program.run(cache_dir=cache_dir)
        files = list(cache_dir.rglob(f"*.{suffix}"))
        assert files
        for path in files:
            path.write_bytes(content)
        result, log = jit_program.run(cache_dir=cache_dir)
        assert result == {"value": 10.5, "hits": 0}
        assert cache_warnings(log) == 1
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 10.5, "hits": 1}

    def test_failed_write_leaves_no_index(self, jit_program: JitProgram, tmp_path: Path) -> None:
        """A write that fails after the index, e.g. on a full disk, leaves nothing to load."""
        cache_dir = tmp_path / "cache"
        step = (
            "from numba.core.caching import IndexDataCacheFile\n"
            "def full(self, name, data): raise OSError(28, 'No space left on device')\n"
            "IndexDataCacheFile._save_data = full\n"
        )
        result, log = jit_program.run(RUN_AFTER_STEP, cache_dir, step)
        assert result["value"] == 10.5
        assert cache_warnings(log) == 1
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 10.5, "hits": 0}
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 10.5, "hits": 1}

    def test_parallel_processes_share_the_cache(
        self, jit_program: JitProgram, tmp_path: Path
    ) -> None:
        """Several processes that fill the same cache at once all get the right result."""
        cache_dir = tmp_path / "cache"
        with ThreadPoolExecutor(3) as executor:
            runs = list(executor.map(lambda _: jit_program.run(cache_dir=cache_dir), range(3)))
        assert [result["value"] for result, _ in runs] == [10.5] * 3
        assert all(cache_warnings(log) == 0 for _, log in runs)
        assert jit_program.run(cache_dir=cache_dir)[0] == {"value": 10.5, "hits": 1}


@pytest.mark.asyncio
async def test_server_process_sets_the_cache_folder(
    config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process that plans sets the folder, also as the reload worker without run_eos()."""
    from akkudoktoreos.server import eos

    class StartupReached(Exception):
        """Ends the startup after the part under test."""

    monkeypatch.setattr(jit, "_cache_folder", None)
    monkeypatch.setattr(eos, "load_eos_state", AsyncMock(side_effect=StartupReached))
    with pytest.raises(StartupReached):
        async with eos.lifespan(eos.app):
            pass

    cache_path = config_eos.cache.path()
    assert cache_path is not None
    assert jit._cache_folder == cache_path / "numba"
