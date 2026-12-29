"""Settings from secret files and from the options of the Home Assistant add-on.

Both are read once at the start of EOS and become environment variables, so EOS never saves them
to the configuration file. Reading them once, before EOS switches to a user without root
privileges, allows files that only root can read.
"""

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from loguru import logger

from akkudoktoreos.config.configabc import is_home_assistant_addon

SECRETS_DIR_ENV = "EOS_SECRETS_DIR"
# The directory a former process read, inherited at a restart of EOS.
_SECRETS_READ_ENV = "EOS_SECRETS_DIR_READ"
# The names of the files a former process read.
_NAMES_READ_ENV = "EOS_SECRETS_NAMES_READ"
DEFAULT_SECRETS_DIR = Path("/run/secrets")
ADDON_OPTIONS_FILE = Path("/data/options.json")

# Only settings (EOS_<group>__<name>), not e.g. EOS_DATA_DIR. Same pattern as in config.yaml.
SETTING_NAME = re.compile(r"EOS_[A-Z0-9_]+__[A-Z0-9_]+")

# Named like a setting, but EOSdash reads it from the environment only.
ENVIRONMENT_ONLY = frozenset({"EOS_SERVER__EOSDASH_SESSKEY"})


def _has_broken_secret(key: str, value: Any) -> bool:
    """Look for a secret with a line break, also in the settings of a group."""
    from akkudoktoreos.server.rest.secrets import is_secret_key

    if isinstance(value, dict):
        return any(_has_broken_secret(str(name), item) for name, item in value.items())
    if isinstance(value, list):
        return any(_has_broken_secret(key, item) for item in value)
    # The added character makes a line break at the end count, too.
    return isinstance(value, str) and is_secret_key(key) and len(f"{value}.".splitlines()) > 1


def _is_usable(name: str, value: str) -> bool:
    """Check a value. A secret with a line break would be in the error message of a request."""
    if not value or "\0" in value:
        return False
    key = name.rpartition("__")[2]
    try:
        group = json.loads(value)
    except (ValueError, RecursionError):
        group = None
    return not _has_broken_secret(key, value) and not _has_broken_secret(key, group)


def _set_environment(name: str, value: str, origin: str) -> None:
    """Set the environment variable of a setting. The value is never logged.

    Args:
        name (str): Name of the environment variable, in upper or lower case.
        value (str): Value of the setting.
        origin (str): Where the value comes from, for the log.
    """
    # EOS ignores the case of the names: another spelling would compete with this one.
    for other in [key for key in os.environ if key.upper() == name.upper()]:
        del os.environ[other]
    os.environ[name.upper()] = value
    logger.info(f"Environment variable {name.upper()} is set from {origin}.")


def load_secret_files() -> list[str]:
    """Set the environment variables of the settings in secret files, e.g. Docker secrets.

    Each file in the directory ``EOS_SECRETS_DIR`` (default ``/run/secrets``) that has the name of
    the environment variable of a setting provides its value. It overrides that variable.

    Returns:
        list[str]: The names of the environment variables that were set.
    """
    configured = os.environ.get(SECRETS_DIR_ENV)
    directory = Path(configured) if configured else DEFAULT_SECRETS_DIR
    names: list[str] = []
    try:
        files = sorted(directory.iterdir())
    except OSError as ex:
        if os.environ.get(_SECRETS_READ_ENV) == str(directory):
            # After a restart as another user the values are inherited.
            logger.debug(f"Secret files in '{directory}' are not read again: {ex.strerror}.")
        elif configured:
            logger.error(f"Secret files in '{directory}' cannot be read: {ex.strerror}.")
        return names
    os.environ[_SECRETS_READ_ENV] = str(directory)
    read_before = os.environ.get(_NAMES_READ_ENV, "").split()
    for file in files:
        if not SETTING_NAME.fullmatch(file.name.upper()):
            continue
        try:
            if not stat.S_ISREG(file.stat().st_mode):
                # Reading e.g. a named pipe would block the start.
                logger.error(f"Secret file '{file}' is ignored: it is not a file.")
                continue
            # Editors on Windows can add a byte order mark.
            value = file.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeDecodeError) as ex:
            if file.name.upper() in read_before:
                # After a restart as another user the value is inherited.
                logger.debug(f"Secret file '{file}' is not read again: {type(ex).__name__}.")
            else:
                logger.error(f"Secret file '{file}' cannot be read: {type(ex).__name__}.")
            continue
        if not _is_usable(file.name, value):
            logger.error(
                f"Secret file '{file}' is ignored: it is empty, not a text file, or a secret with "
                "more than one line."
            )
            continue
        _set_environment(file.name, value, f"the secret file '{file}'")
        names.append(file.name.upper())
    os.environ[_NAMES_READ_ENV] = " ".join(sorted({*read_before, *names}))
    return names


def load_addon_options() -> list[str]:
    """Set the environment variables of the option ``env`` of the Home Assistant add-on.

    Returns:
        list[str]: The names of the environment variables that were set.
    """
    names: list[str] = []
    if not is_home_assistant_addon():
        return names
    try:
        options: Any = json.loads(ADDON_OPTIONS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return names
    except (OSError, ValueError) as ex:
        logger.error(f"Add-on options cannot be read: {type(ex).__name__}.")
        return names
    entries = options.get("env") if isinstance(options, dict) else None
    for number, entry in enumerate(entries if isinstance(entries, list) else [], start=1):
        name = entry.get("name") if isinstance(entry, dict) else None
        value = entry.get("value") if isinstance(entry, dict) else None
        if (
            not isinstance(name, str)
            or not SETTING_NAME.fullmatch(name)
            or not isinstance(value, str)
            or not _is_usable(name, value.strip())
        ):
            # Without the entry: a token may be in the wrong field.
            logger.error(f"Entry {number} of the add-on option 'env' is ignored: it is not valid.")
            continue
        _set_environment(name, value.strip(), "the add-on options")
        names.append(name)
    return names


def overridden_secrets(file: Any, higher: Any, path: str = "") -> list[str]:
    """Return the paths of the secrets in the configuration file that another source overrides.

    Args:
        file (Any): Settings of the configuration file.
        higher (Any): Settings of the source with the higher priority, e.g. the environment.
        path (str): Path of both in the configuration.

    Returns:
        list[str]: The configuration paths, e.g. ``elecprice/tibber/access_token``.
    """
    from akkudoktoreos.server.rest.secrets import is_secret_key, mask_value

    if not isinstance(file, dict) or not isinstance(higher, dict):
        return []
    paths: list[str] = []
    for key in file.keys() & higher.keys():
        key_path = f"{path}/{key}" if path else str(key)
        if is_secret_key(key):
            if mask_value(key, file[key]) != file[key]:
                paths.append(key_path)
        else:
            paths += overridden_secrets(file[key], higher[key], key_path)
    return sorted(paths)
