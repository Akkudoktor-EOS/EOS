#!/usr/bin/env python3
"""Update VERSION_BASE in version.py after a release tag.

Behavior:
- Read VERSION_BASE from version.py
- Increase the last number of a release and append ".dev"
- Keep a version that already has the ".dev" suffix
- Write back the updated file

A development version sorts before the release of the same number (PEP 440), so it
has to carry the number of the next version to sort after the last release:
    0.2.0        --> 0.2.1.dev
    0.4.0rc7     --> 0.4.0rc8.dev
    0.2.1.dev    --> 0.2.1.dev
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "src" / "akkudoktoreos" / "core" / "version.py"


def next_dev_version(version: str) -> str:
    """Return the development version that follows a version.

    Args:
        version: Release ``x.y.z``, release candidate ``x.y.zrcN`` or development version.

    Returns:
        The next patch version or release candidate with the suffix ``.dev``. A development
        version is returned unchanged.

    Raises:
        ValueError: If the version has none of these forms.
    """
    m = re.fullmatch(r"(\d+\.\d+\.(?:\d+rc)?)(\d+)(\.dev)?", version)
    if not m:
        raise ValueError(f"Invalid version: {version}")
    prefix, number, dev = m.groups()
    if dev:
        return version
    return f"{prefix}{int(number) + 1}.dev"


def bump_dev_version_file(file: Path) -> str:
    text = file.read_text(encoding="utf-8")

    # Extract current version
    m = re.search(r'^VERSION_BASE\s*=\s*["\']([^"\']+)["\']',
                  text, flags=re.MULTILINE)
    if not m:
        raise ValueError("VERSION_BASE not found")

    new_version = next_dev_version(m.group(1))

    # Replace inside file content
    new_text = re.sub(
        r'^VERSION_BASE\s*=\s*["\']([^"\']+)["\']',
        f'VERSION_BASE = "{new_version}"',
        text,
        flags=re.MULTILINE
    )

    file.write_text(new_text, encoding="utf-8")

    return new_version


def main():
    # Use CLI argument or fallback default path
    version_file = Path(sys.argv[1]) if len(sys.argv) > 1 else VERSION_FILE

    try:
        new_version = bump_dev_version_file(version_file)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    # MUST print to stdout
    print(new_version)


if __name__ == "__main__":
    main()
