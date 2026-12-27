"""Update the third-party scripts and styles that EOSdash serves itself.

Downloads the pinned files to ``src/akkudoktoreos/server/dash/assets/vendor`` and builds the
stylesheets ``daisyui.css`` and ``eosdash.css`` there. They have the daisyUI and Tailwind classes
that EOSdash and MonsterUI use, so build them again after a change of the classes in the Python
code.

Usage:
    Download the files and build the stylesheets::

        uv run python scripts/update_dash_assets.py

    Only report differences, without changing files::

        uv run python scripts/update_dash_assets.py --check

Exit status:
    0: The files are up to date, or they were updated.
    1: ``--check`` was given and a file differs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess  # noqa: S404
import sys
import tempfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import requests
from monsterui import daisy, foundations, franken

DASH_DIRECTORY = Path(__file__).parent.parent / "src" / "akkudoktoreos" / "server" / "dash"
VENDOR_DIRECTORY = DASH_DIRECTORY / "assets" / "vendor"
TIMEOUT_S = 60

JSDELIVR = "https://cdn.jsdelivr.net"
HIGHLIGHT = f"{JSDELIVR}/gh/highlightjs/cdn-release@11.9.0"
HIGHLIGHT_COPY = f"{JSDELIVR}/gh/arronhunt/highlightjs-copy@2d80ab7f0f805adf7f1917c100187becb5fa7ba6"
TAILWIND = "https://github.com/tailwindlabs/tailwindcss/releases/download/v3.4.17"


@dataclass(frozen=True)
class Download:
    """A pinned file.

    Attributes:
        url: Where to download it.
        sha256: Checksum of its content.
    """

    url: str
    sha256: str

    def content(self) -> bytes:
        """Download the file.

        Returns:
            The content.

        Raises:
            ValueError: If the content does not have the pinned checksum.
        """
        response = requests.get(self.url, timeout=TIMEOUT_S)
        response.raise_for_status()
        checksum = hashlib.sha256(response.content).hexdigest()
        if checksum != self.sha256:
            raise ValueError(f"{self.url} has the checksum {checksum}, expected {self.sha256}")
        return response.content


FILES = {
    "htmx.min.js": Download(
        f"{JSDELIVR}/npm/htmx.org@2.0.7/dist/htmx.min.js",
        "60231ae6ba9db3825eb15a261122d5f55921c4d53b66bf637dc18b4ee27c79f9",
    ),
    "fasthtml.js": Download(
        f"{JSDELIVR}/gh/answerdotai/fasthtml-js@1.0.13/fasthtml.js",
        "17f60186771eea73bc396fbf053c0dbab9c29b2b3689d469f82f7d7ce15f0e67",
    ),
    "franken-ui.min.css": Download(
        f"{JSDELIVR}/npm/franken-ui@2.0.0/dist/css/core.min.css",
        "d4e7df4e1b133ca61d5936a600c86bf2ebc3596830d9114ed09e226f505b7756",
    ),
    "franken-ui.js": Download(
        f"{JSDELIVR}/npm/franken-ui@2.0.0/dist/js/core.iife.js",
        "dc8f1eb8ffeeecb8d391b40831a4ba51b22e2fc2c6821d54ade4aaebedf7365f",
    ),
    "franken-ui-icon.js": Download(
        f"{JSDELIVR}/npm/franken-ui@2.0.0/dist/js/icon.iife.js",
        "0f7736749d70c738320fb3a5524cf6c2065b85ee5a7a85b2ec8d578f17ce8b96",
    ),
    "highlight.min.js": Download(
        f"{HIGHLIGHT}/build/highlight.min.js",
        "837a6fa5b0c736b52bbde2b2b6190f305da3fc9ed41681db5321507057b5c846",
    ),
    "highlight-light.css": Download(
        f"{HIGHLIGHT}/build/styles/atom-one-light.css",
        "58597393821b7d76f64862249d305ea5dea2c54f617fbe4bd9d6e62ad83bf8ad",
    ),
    "highlight-dark.css": Download(
        f"{HIGHLIGHT}/build/styles/atom-one-dark.css",
        "5712e31de4df28eed107cd242eb50d280a6578e850fb671e20bc82a137de3fa1",
    ),
    "highlight-copy.min.js": Download(
        f"{HIGHLIGHT_COPY}/dist/highlightjs-copy.min.js",
        "0ee8cbc816c691a49869ff8b169d6c256949f5c916be1a71a6403534a990a97f",
    ),
    "highlight-copy.min.css": Download(
        f"{HIGHLIGHT_COPY}/dist/highlightjs-copy.min.css",
        "bbde18859d776d3b1c5357b75f739bdbb793094358917142c7bc520fc5cfeaa2",
    ),
    "license-htmx.txt": Download(
        f"{JSDELIVR}/npm/htmx.org@2.0.7/LICENSE",
        "d3d2456f76414f2456104660ebd65aff1c04cd7966b942bdabd63f3cdb316a38",
    ),
    "license-franken-ui.txt": Download(
        f"{JSDELIVR}/npm/franken-ui@2.0.0/LICENSE.md",
        "ab0beb920fcac7e620a5a84a05b07b5b03e2e5b5777f11fb9afe94737a8941a7",
    ),
    # Franken UI bundles the next three
    "license-lit.txt": Download(
        f"{JSDELIVR}/npm/lit@3.1.4/LICENSE",
        "45d31799d0db956cc3eb5469346abbd9b7025babc5ff29fab10d7095da992ef1",
    ),
    "license-lucide.txt": Download(
        f"{JSDELIVR}/npm/lucide@0.468.0/LICENSE",
        "1e7290b35280a048667bbf0ebabac1c7fd52a75300e8b2946ac165715997f2bc",
    ),
    "license-uikit.txt": Download(
        f"{JSDELIVR}/npm/uikit@3.22.2/LICENSE.md",
        "1aad791f51d28f466734553711181c9f676877a1899a760ac07171718213cee2",
    ),
    "license-highlight.txt": Download(
        f"{HIGHLIGHT}/LICENSE",
        "5f289f36595e0ef6c53d9f4b4e51d7cc1efc5e2b3ba6130a875d177c54789eaf",
    ),
    "license-highlight-copy.txt": Download(
        f"{HIGHLIGHT_COPY}/LICENSE.md",
        "6b0382b16279f26ff69014300541967a356a666eb0b91b422f6862f6b7dad17e",
    ),
    "license-fasthtml-js.txt": Download(
        f"{JSDELIVR}/gh/answerdotai/fasthtml-js@1.0.13/LICENSE",
        "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    ),
    "license-tailwindcss.txt": Download(
        f"{JSDELIVR}/npm/tailwindcss@3.4.17/LICENSE",
        "60e0b68c0f35c078eef3a5d29419d0b03ff84ec1df9c3f9d6e39a519a5ae7985",
    ),
    "license-daisyui.txt": Download(
        f"{JSDELIVR}/npm/daisyui@4.12.24/LICENSE",
        "8709e3ac65c84637c422dc8082b893d9997fce093751c77b2f1983bf29dbf9ea",
    ),
}
DAISYUI = Download(
    f"{JSDELIVR}/npm/daisyui@4.12.24/dist/full.min.css",
    "85ab76db67c89f094af6170e05109bdcfc3642f2d7c4bd5a62e931d6aede4792",
)
# Tailwind's command line tool by system and machine
TAILWIND_CLI = {
    ("Linux", "x86_64"): Download(
        f"{TAILWIND}/tailwindcss-linux-x64",
        "7d24f7fa191d2193b78cd5f5a42a6093e14409521908529f42d80b11fde1f1d4",
    ),
    ("Linux", "aarch64"): Download(
        f"{TAILWIND}/tailwindcss-linux-arm64",
        "69b1378b8133192d7d2feb12a116fa12d035594f58db3eff215879e4ad8cf39b",
    ),
    ("Darwin", "arm64"): Download(
        f"{TAILWIND}/tailwindcss-macos-arm64",
        "a1d0c7985759accca0bf12e51ac1dcbf0f6cf2fffb62e6e0f62d091c477a10a3",
    ),
    ("Darwin", "x86_64"): Download(
        f"{TAILWIND}/tailwindcss-macos-x64",
        "6cbdad74be776c087ffa5e9a057512c54898f9fe8828d3362212dfe32fc933a3",
    ),
    ("Windows", "AMD64"): Download(
        f"{TAILWIND}/tailwindcss-windows-x64.exe",
        "67f1c5e3f5a03406a7bf5badf5ada09b79f3ae78ec43450c15f7e983068da346",
    ),
}


def class_sources() -> list[str]:
    """Return the Python files whose texts may contain CSS classes of EOSdash.

    Returns:
        The paths, with ``/`` on every system as Tailwind expects them.
    """
    files = [
        DASH_DIRECTORY.parent / "eosdash.py",
        *DASH_DIRECTORY.glob("*.py"),
        *Path(str(franken.__file__)).parent.glob("*.py"),
    ]
    return sorted(path.resolve().as_posix() for path in files)


def composed_classes() -> list[str]:
    """Return the classes that MonsterUI composes at runtime, so no text in a file has them.

    Returns:
        The classes of its enumerations, e.g. ``loading-ring``, of ``Grid`` and of ``DividerLine``.
    """
    classes = {"my-4", "h-[2px]"}
    for module in (daisy, foundations, franken):
        for item in vars(module).values():
            if isinstance(item, type) and issubclass(item, Enum):
                classes.update(name for member in item for name in str(member.value).split())
    for prefix in ("", "sm:", "md:", "lg:", "xl:", "2xl:"):
        classes.update(f"{prefix}grid-cols-{columns}" for columns in range(1, 13))
    return sorted(classes)


def build_stylesheets() -> dict[str, bytes]:
    """Build the stylesheets with the classes that the sources use.

    Returns:
        The contents of the stylesheets by file name.

    Raises:
        RuntimeError: If there is no Tailwind tool for this system, or it fails.
    """
    system = (platform.system(), platform.machine())
    if system not in TAILWIND_CLI:
        raise RuntimeError(f"No Tailwind command line tool for {system}")
    # Two files, as the theme of MonsterUI has to come after daisyUI and before Tailwind
    sources = {
        "daisyui.css": f"@layer components {{\n{DAISYUI.content().decode()}\n}}\n"
        "@tailwind components;\n",
        "eosdash.css": "@tailwind base;\n@tailwind components;\n@tailwind utilities;\n",
    }
    contents = {}
    config = {
        "darkMode": "selector",
        "content": class_sources(),
        "safelist": composed_classes(),
    }
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        tool = directory / "tailwindcss.exe"
        tool.write_bytes(TAILWIND_CLI[system].content())
        tool.chmod(0o755)
        (directory / "config.js").write_text(
            f"module.exports = {json.dumps(config)}", encoding="utf-8"
        )
        command = [str(tool), "-c", "config.js", "-i", "input.css", "-o", "output.css"]
        for filename, source in sources.items():
            (directory / "input.css").write_text(source, encoding="utf-8")
            result = subprocess.run(  # noqa: S603
                command, cwd=directory, capture_output=True, text=True, check=False
            )
            if result.returncode != 0:
                raise RuntimeError(f"Tailwind failed:\n{result.stderr}")
            contents[filename] = (directory / "output.css").read_bytes()
    return contents


def main() -> int:
    """Update or check the files.

    Returns:
        The exit status.
    """
    parser = argparse.ArgumentParser(description="Update the third-party files of EOSdash.")
    parser.add_argument("--check", action="store_true", help="only report differences")
    check = parser.parse_args().check

    contents = {name: download.content() for name, download in FILES.items()}
    contents |= build_stylesheets()
    outdated = []
    for name, content in contents.items():
        path = VENDOR_DIRECTORY / name
        if path.is_file() and path.read_bytes() == content:
            continue
        outdated.append(name)
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    if not outdated:
        print("The files of EOSdash are up to date.")
        return 0
    print(f"{'Outdated' if check else 'Updated'}: {', '.join(outdated)}")
    if check:
        print("Run 'uv run python scripts/update_dash_assets.py' and commit the result.")
    return int(check)


if __name__ == "__main__":
    sys.exit(main())
