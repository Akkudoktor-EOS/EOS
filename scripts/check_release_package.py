"""Check that a candidate sdist builds a wheel with the same version and runtime data.

Run with ``uv run --extra dev python scripts/check_release_package.py``.
The project environment supplies runtime dependencies for the installed-wheel smoke check.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = "0.4.0rc4"
INSTALLED_WHEEL_CHECK = """
import sys
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path

target = Path(sys.argv[1])
expected_version = sys.argv[2]
sys.path.insert(0, str(target))

from akkudoktoreos.core.version import __version__
from akkudoktoreos.optimization import planner
from akkudoktoreos.server.rest import legacysolution

for module in (planner, legacysolution):
    if not Path(module.__file__).is_relative_to(target):
        raise RuntimeError(f"{module.__name__} imported from {module.__file__}, outside {target}")
metadata_version = version("akkudoktor-eos")
if __version__ != expected_version or metadata_version != expected_version:
    raise RuntimeError(
        f"Expected {expected_version}; imported {__version__}, wheel metadata has {metadata_version}"
    )
package = files("akkudoktoreos")
for resource in (
    "data/profile/battery/legacy-flat.json",
    "data/load_profiles.npz",
    "data/cec_modules.csv",
    "data/regular_grid_interpolator.pkl",
    "server/dash/assets/favicon/favicon.ico",
    "server/dash/assets/js/menu.js",
    "server/dash/assets/js/requests.js",
):
    if not package.joinpath(resource).is_file():
        raise FileNotFoundError(f"Installed wheel is missing {resource}")
"""


def check_release_package(work_dir: Path, uv: str) -> None:
    """Build, install and import a candidate wheel using a temporary project copy.

    Args:
        work_dir: Temporary parent directory for the source, artifacts and installation.
        uv: Path of the uv executable.
    """
    source = work_dir / "source"
    shutil.copytree(
        PROJECT_ROOT / "src/akkudoktoreos",
        source / "src/akkudoktoreos",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE"):
        shutil.copyfile(PROJECT_ROOT / name, source / name)

    build = [uv, "build", "--quiet", "--python", sys.executable, "--out-dir", str(work_dir)]
    build_env = os.environ.copy()
    build_env.pop("EOS_BUILD_VERSION", None)
    subprocess.run(  # noqa: S603
        [*build, "--sdist", str(source)],
        env={**build_env, "EOS_BUILD_VERSION": CANDIDATE},
        check=True,
    )
    (sdist,) = work_dir.glob("*.tar.gz")
    subprocess.run([*build, "--wheel", str(sdist)], env=build_env, check=True)  # noqa: S603
    (wheel,) = work_dir.glob("*.whl")

    target = work_dir / "installed"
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
    subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", INSTALLED_WHEEL_CHECK, str(target), CANDIDATE],
        cwd=work_dir,
        env=build_env,
        check=True,
    )


def main() -> None:
    """Run the candidate packaging check using uv from PATH."""
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("The release packaging check requires uv on PATH.")
    with TemporaryDirectory(prefix="eos-release-") as temporary_dir:
        check_release_package(Path(temporary_dir), uv)
    print(f"Release candidate {CANDIDATE} built and imported successfully.")


if __name__ == "__main__":
    main()
