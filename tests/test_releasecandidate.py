"""Release candidate identity and transitions through the published version formats."""

# ruff: noqa: S101

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from akkudoktoreos.core.version import version

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.mark.parametrize(
    ("candidate", "rc", "date"),
    [("0.4.0rc4", "rc4", None), ("0.4.0rc12.dev26111612", "rc12", "26111612")],
)
def test_candidate_identity(
    monkeypatch: pytest.MonkeyPatch, candidate: str, rc: str, date: str | None
) -> None:
    monkeypatch.setattr("akkudoktoreos.core.version.__version__", candidate)
    assert version() == {
        "base": "0.4.0",
        "rc": rc,
        "date": date,
        "hash": None,
        "version": candidate,
    }


@pytest.mark.parametrize("invalid", ["0.4.0rc", "0.4.0rc0", "0.4.0rc4extra"])
def test_incomplete_candidate_is_rejected(monkeypatch: pytest.MonkeyPatch, invalid: str) -> None:
    monkeypatch.setattr("akkudoktoreos.core.version.__version__", invalid)
    with pytest.raises(ValueError, match="Invalid version format"):
        version()


def test_candidate_build_version() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPTS / "get_version.py")],
        env={**os.environ, "EOS_BUILD_VERSION": "0.4.0rc4"},
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "0.4.0rc4"


def test_candidate_then_stable_replaces_complete_versions(tmp_path: Path) -> None:
    forms = [
        '__version__ = "{version}"',
        'version = "{version}"',
        '"version": "{version}"',
        "VERSION ?= {version}",
        "VERSION={version}",
        'version: "{version}"',
    ]
    template = "\n".join(forms) + "\n"
    target = tmp_path / "versions.txt"
    target.write_text(template.format(version="0.4.0rc3"), encoding="utf-8")
    for release in ("0.4.0rc4", "0.4.0"):
        subprocess.run(  # noqa: S603
            [sys.executable, str(SCRIPTS / "update_version.py"), release, str(target)], check=True
        )
        assert target.read_text(encoding="utf-8") == template.format(version=release)


def test_candidate_wheel_from_sdist(tmp_path: Path, is_finalize: bool) -> None:
    """A source release produces an installable wheel with its original version and data."""
    uv = shutil.which("uv")
    if not is_finalize or uv is None:
        pytest.skip("Release packaging check requires --finalize and uv.")
    project = SCRIPTS.parent
    source = tmp_path / "source"
    shutil.copytree(
        project / "src/akkudoktoreos",
        source / "src/akkudoktoreos",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE"):
        shutil.copyfile(project / name, source / name)
    candidate = "0.4.0rc4"
    build = [uv, "build", "--quiet", "--python", sys.executable, "--out-dir", str(tmp_path)]
    env = os.environ.copy()
    env.pop("EOS_BUILD_VERSION", None)
    subprocess.run(  # noqa: S603
        [*build, "--sdist", str(source)],
        env={**env, "EOS_BUILD_VERSION": candidate},
        check=True,
    )
    (sdist,) = tmp_path.glob("*.tar.gz")
    subprocess.run([*build, "--wheel", str(sdist)], env=env, check=True)  # noqa: S603
    (wheel,) = tmp_path.glob("*.whl")
    target = tmp_path / "installed"
    subprocess.run(  # noqa: S603
        [
            uv,
            "pip",
            "install",
            "--offline",
            "--no-deps",
            "--python",
            sys.executable,
            "--target",
            str(target),
            str(wheel),
        ],
        check=True,
    )
    smoke_test = """
import sys
from pathlib import Path
from importlib.metadata import version
from importlib.resources import files
sys.path.insert(0, sys.argv[1])
from akkudoktoreos.core.version import __version__
from akkudoktoreos.optimization import planner
from akkudoktoreos.server.rest import legacysolution
for module in (planner, legacysolution):
    assert Path(module.__file__).is_relative_to(sys.argv[1])
assert __version__ == version("akkudoktor-eos") == sys.argv[2]
package = files("akkudoktoreos")
for resource in ("data/profile/battery/legacy-flat.json", "data/load_profiles.npz",
                 "data/cec_modules.csv", "data/regular_grid_interpolator.pkl",
                 "server/dash/assets/favicon/favicon.ico"):
    assert package.joinpath(resource).is_file(), resource
"""
    subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", smoke_test, str(target), candidate],
        cwd=tmp_path,
        env=env,
        check=True,
    )
