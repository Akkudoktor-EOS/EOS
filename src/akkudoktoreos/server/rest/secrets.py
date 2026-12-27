"""Keep secrets out of REST API responses.

The configuration holds credentials such as access tokens and API keys of forecast and
price providers or a Home Assistant long-lived token. The REST API has no
authentication, so it must not hand them out: every configuration response is
redacted, and a masked value that comes back (EOSdash export/import, a client that
writes back what it read) leaves the stored secret unchanged.

The only exception is the full backup, ``GET /v1/config/export/secrets``. It is off in the Home
Assistant add-on, where a backup of Home Assistant holds the configuration. The environment
variable ``EOS_CONFIG_EXPORT_SECRETS`` switches it on or off. It is no configuration setting: a
client could change it.

Secrets are set through environment variables, the configuration file or a PUT with
the real value.
"""

from __future__ import annotations

import os
import re
from typing import Any

from akkudoktoreos.config.configabc import is_home_assistant_addon

MASK = "***"

# Environment variable that switches on or off the export of the configuration with secrets
EXPORT_SECRETS_ENV = "EOS_CONFIG_EXPORT_SECRETS"

_SECRET_NAMES = {
    "token",
    "access_token",
    "api_key",
    "apikey",
    "password",
    "passwd",
    "secret",
    "dsn",
    "sesskey",
    "eosdash_sesskey",
}
_SECRET_SUFFIXES = ("_token", "_password", "_secret", "_api_key", "_apikey", "_sesskey")
# URLs that can hold a password or a secret ID, e.g. of a webhook. The API shows them, only the
# configuration to share masks them. The mask is a URL, too: the settings accept nothing else.
_SHARED_URL_NAMES = {"notify_url"}
_MASKED_URL = re.compile(rf"(https?://){re.escape(MASK)}")
_DSN_PASSWORDS = (
    re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@]*:)([^@]*)(?=@)"),
    re.compile(r"([?&](?:password|pwd)=)([^&#]*)", re.IGNORECASE),
    re.compile(r"(?<!\S)((?:password|pwd)\s*=\s*)('(?:\\.|[^'\\])*'|\S+)", re.IGNORECASE),
)


def is_secret_key(name: str) -> bool:
    """True when a configuration key names a secret."""
    lowered = str(name).lower()
    return lowered in _SECRET_NAMES or lowered.endswith(_SECRET_SUFFIXES)


def mask_value(key: str, value: Any) -> Any:
    """Mask a secret value, preserving empty values and non-password parts of DSNs."""
    if value is None or value == "":
        return value
    if key.lower() in _SHARED_URL_NAMES and isinstance(value, str):
        return f"{'https' if value.lower().startswith('https:') else 'http'}://{MASK}"
    if key.lower() == "dsn" and isinstance(value, str):
        for pattern in _DSN_PASSWORDS:
            value = pattern.sub(lambda match: match.group(1) + MASK, value)
        return value
    return MASK


def redact(obj: Any, shared: bool = False) -> Any:
    """Copy of a JSON-like structure with every secret value masked.

    Args:
        obj: The structure.
        shared: Also mask the URLs that can hold a secret, for the configuration to share.
    """
    if isinstance(obj, dict):
        return {
            key: (
                mask_value(key, value)
                if (is_secret_key(key) or (shared and key.lower() in _SHARED_URL_NAMES))
                and not isinstance(value, (dict, list))
                else redact(value, shared)
            )
            for key, value in obj.items()
        }
    if isinstance(obj, list):
        return [redact(item, shared) for item in obj]
    return obj


def _is_masked_secret(key: str, value: Any) -> bool:
    """True for a masked value of a configuration response or of the configuration to share."""
    if key.lower() in _SHARED_URL_NAMES:
        return isinstance(value, str) and _MASKED_URL.fullmatch(value) is not None
    return is_secret_key(key) and is_masked(key, value)


def is_masked(key: str, value: Any) -> bool:
    """Check whether a secret value is the placeholder emitted by the API."""
    return value == MASK or (
        key.lower() == "dsn"
        and isinstance(value, str)
        and any(
            match.group(2) == MASK
            for pattern in _DSN_PASSWORDS
            for match in pattern.finditer(value)
        )
    )


def strip_masked(obj: Any) -> Any:
    """Copy without secret entries whose value is (still) masked; for config imports."""
    if isinstance(obj, dict):
        result = {}
        for key, value in obj.items():
            if _is_masked_secret(key, value):
                continue
            result[key] = strip_masked(value)
        return result
    if isinstance(obj, list):
        return [strip_masked(item) for item in obj]
    return obj


def restore_masked(
    obj: dict[str, Any],
    current: dict[str, Any],
    unsaved: list[dict[str, Any]],
    path: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """Replace the masked secrets of a configuration to restore by the current ones.

    Args:
        obj: The configuration to restore, not changed.
        current: The current configuration with its secrets, at the same level.
        unsaved: The settings of the sources that are not saved to the configuration file, e.g.
            the environment, at the same level. A secret that comes from there is left out, so
            that the source keeps supplying it.
        path: The path of the level, for the result.

    Returns:
        The configuration without masked values, and the paths of the secrets that have no
        current value.
    """
    result: dict[str, Any] = {}
    missing: list[str] = []
    for key, value in obj.items():
        key_path = f"{path}/{key}" if path else key
        if _is_masked_secret(key, value):
            secret = current.get(key)
            if not secret or mask_value(key, secret) != value:
                missing.append(key_path)
            elif all(source.get(key) != secret for source in unsaved):
                result[key] = secret
        elif isinstance(value, dict):
            member = current.get(key)
            result[key], missing_below = restore_masked(
                value,
                member if isinstance(member, dict) else {},
                [below for source in unsaved if isinstance(below := source.get(key), dict)],
                key_path,
            )
            missing += missing_below
        else:
            result[key] = strip_masked(value)
    return result, missing


def export_secrets_enabled() -> bool:
    """Return whether EOS exports the configuration with secrets.

    Returns:
        What the environment variable says. Without it, or with another value than a switch, False
        in the Home Assistant add-on and True otherwise.
    """
    value = os.environ.get(EXPORT_SECRETS_ENV, "").strip().lower()
    if value in {"0", "false", "no", "off"}:
        return False
    if value in {"1", "true", "yes", "on"}:
        return True
    return not is_home_assistant_addon()
