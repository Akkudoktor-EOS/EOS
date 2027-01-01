"""Tests for diagnostics before EOS imports its numerical dependencies."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


class TestNumpyStartup:
    """Check diagnostics for NumPy failures during startup."""

    @pytest.mark.parametrize("baseline_error", [True, False])
    def test_numpy_import_failure_is_reported(self, tmp_path: Path, baseline_error: bool) -> None:
        """Only a NumPy baseline failure gets CPU guidance; both errors remain visible."""
        error = (
            "NumPy was built with baseline optimizations: (X86_V2) "
            "but your machine doesn't support: (X86_V2)"
            if baseline_error
            else "unrelated NumPy failure"
        )
        (tmp_path / "numpy.py").write_text(f"raise RuntimeError({error!r})\n", encoding="utf-8")
        src = Path(__file__).resolve().parents[1] / "src"
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(tmp_path), str(src)))
        result = subprocess.run(
            [sys.executable, "-m", "akkudoktoreos.server.eos"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0
        assert error in result.stderr
        assert ("EOS cannot start: NumPy requires CPU instructions" in result.stderr) is baseline_error
        if baseline_error:
            assert "x86-64-v2 in Proxmox" in result.stderr
            assert "CPU passthrough in QNAP" in result.stderr
            assert (
                "https://akkudoktor-eos.readthedocs.io/en/latest/develop/install.html"
                "#numpy-x86-v2-startup-error"
            ) in result.stderr
            assert "or NumPy build" not in result.stderr

    @pytest.mark.parametrize("stream_error", ["OSError", "ValueError"])
    def test_numpy_error_survives_unavailable_stderr(self, tmp_path: Path, stream_error: str) -> None:
        """A broken diagnostic stream must not replace the NumPy failure."""
        (tmp_path / "numpy.py").write_text(
            "raise RuntimeError('NumPy was built with baseline optimizations: (X86_V2)')\n",
            encoding="utf-8",
        )
        src = Path(__file__).resolve().parents[1] / "src"
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(tmp_path), str(src)))
        script = """
    import sys
    class BrokenStderr:
        def write(self, text):
            raise STREAM_ERROR('stderr unavailable')
        def flush(self):
            pass
    sys.stderr = BrokenStderr()
    try:
        import akkudoktoreos.server.eos
    except Exception as exc:
        print(type(exc).__name__, str(exc))
    """.replace("STREAM_ERROR", stream_error)
        result = subprocess.run(
            [sys.executable, "-c", textwrap.dedent(script)],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "RuntimeError NumPy was built with baseline optimizations" in result.stdout
