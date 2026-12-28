"""Keep secrets out of REST API responses.

The configuration holds credentials such as access tokens and API keys of forecast and
price providers or a Home Assistant long-lived token. The REST API has no
authentication, so it must not hand them out: every configuration response is
redacted, and a masked value that comes back (EOSdash export/import, a client that
writes back what it read) leaves the stored secret unchanged.

The only exception is the full backup, ``/v1/config/export/secrets`` (GET readable, POST encrypted
with a password of the client). It is off unless the environment variable
``EOS_CONFIG_EXPORT_SECRETS`` switches it on. That is no configuration setting: a client could change
it.

Secrets are set through environment variables, the configuration file or a PUT with
the real value.
"""

from __future__ import annotations

import os
import re
from typing import Any

MASK = "***"

# Environment variable that switches on the export of the configuration with secrets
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
# URLs can hold a password, a token or a secret ID, e.g. of a webhook. The API shows them, only the
# configuration to share masks them: the user, the password and the query, or all but the scheme. The
# mask is a URL, too: some settings accept nothing else.
_SECRET_URL_NAMES = {"notify_url"}
# Settings with the address that the secrets next to them are sent to
_ADDRESS_NAMES = ("base_url", "host")
_URL_SCHEME = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]{0,30}")
_DSN_PASSWORDS = (
    re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@]*:)([^@]*)(?=@)"),
    re.compile(r"([?&](?:password|pwd)=)([^&#]*)", re.IGNORECASE),
    re.compile(r"(?<!\S)((?:password|pwd)\s*=\s*)('(?:\\.|[^'\\])*'|\S+)", re.IGNORECASE),
)


def is_secret_key(name: str) -> bool:
    """True when a configuration key names a secret."""
    lowered = str(name).lower()
    return lowered in _SECRET_NAMES or lowered.endswith(_SECRET_SUFFIXES)


def _split_url(value: str) -> tuple[str, str]:
    """Split a URL after ``://``. The first part is empty if there is no scheme."""
    scheme, separator, rest = value.partition("://")
    if separator and _URL_SCHEME.fullmatch(scheme):
        return scheme + separator, rest
    return "", value


def _is_url(key: str, value: Any) -> bool:
    """True for the value of a setting that is a URL, but no secret as a whole."""
    return (
        isinstance(value, str)
        and not is_secret_key(key)
        and (key.lower().endswith("url") or _split_url(value)[0] != "")
    )


def mask_value(key: str, value: Any) -> Any:
    """Mask a secret value or the secret parts of a URL.

    Empty values and the parts of a DSN besides the password are kept.
    """
    if value is None or value == "":
        return value
    if _is_url(key, value):
        if key.lower() in _SECRET_URL_NAMES:
            return f"{'https' if value.lower().startswith('https:') else 'http'}://{MASK}"
        scheme, rest = _split_url(value)
        if "@" in "".join(re.split(r"[?#]", rest, maxsplit=1)[1:]):
            # It is in the query, or in a password with a ? that is not encoded: the host is unclear.
            return f"{scheme}{MASK}"
        # The last @: a password can hold one, or a / that is not encoded.
        _, separator, host = rest.rpartition("@")
        address = re.split(r"[?#]", host, maxsplit=1)[0]
        query = "" if address == host else f"?{MASK}"
        return f"{scheme}{MASK + separator if separator else ''}{address}{query}"
    if key.lower() == "dsn" and isinstance(value, str):
        for pattern in _DSN_PASSWORDS:
            value = pattern.sub(lambda match: match.group(1) + MASK, value)
        return value
    return MASK


def redact(obj: Any, shared: bool = False) -> Any:
    """Copy of a JSON-like structure with every secret value masked.

    Args:
        obj: The structure.
        shared: Also mask the secret parts of URLs, for the configuration to share.
    """
    if isinstance(obj, dict):
        return {
            key: (
                mask_value(key, value)
                if (is_secret_key(key) or (shared and _is_url(key, value)))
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
    if _is_url(key, value):
        rest = _split_url(value)[1]
        return rest == MASK or rest.startswith(f"{MASK}@") or rest.endswith(f"?{MASK}")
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


def _has_other_address(obj: dict[str, Any], current: dict[str, Any]) -> bool:
    """True if the settings to restore name another address than the current ones.

    Args:
        obj: The settings to restore, at the level of the secrets.
        current: The current settings, at the same level.
    """
    for key in _ADDRESS_NAMES:
        address, known = obj.get(key), current.get(key)
        if not isinstance(address, str) or not address:
            continue
        if _is_masked_secret(key, address):
            known = mask_value(key, known)
        if not isinstance(known, str) or address.rstrip("/").lower() != known.rstrip("/").lower():
            return True
    return False


def restore_masked(
    obj: dict[str, Any],
    current: dict[str, Any],
    unsaved: list[dict[str, Any]],
    path: str = "",
    addresses: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Replace the masked secrets of a configuration to restore by the current ones.

    A current secret belongs to the current address: with another one, e.g. in the file of another
    user, it would be sent there.

    Args:
        obj: The configuration to restore, not changed.
        current: The current configuration with its secrets, at the same level.
        unsaved: The settings of the sources that are not saved to the configuration file, e.g.
            the environment, at the same level. A secret that comes from there is left out, so
            that the source keeps supplying it.
        path: The path of the level, for the result.
        addresses: The migrated configuration to restore, at the same level. It holds the addresses
            that the file names in another way, e.g. ``{"adapter/mqtt/host": "broker"}``.

    Returns:
        The configuration without masked values, and the paths of the secrets that have no
        current value for the address in the configuration.
    """
    addresses = addresses or {}
    other_address = _has_other_address(obj, current) or _has_other_address(addresses, current)
    result: dict[str, Any] = {}
    missing: list[str] = []
    for key, value in obj.items():
        key_path = f"{path}/{key}" if path else key
        if _is_masked_secret(key, value):
            secret = current.get(key)
            if (
                not secret
                or mask_value(key, secret) != value
                or (other_address and is_secret_key(key))
            ):
                missing.append(key_path)
            elif all(source.get(key) != secret for source in unsaved):
                result[key] = secret
        elif isinstance(value, dict):
            member, address = current.get(key), addresses.get(key)
            result[key], missing_below = restore_masked(
                value,
                member if isinstance(member, dict) else {},
                [below for source in unsaved if isinstance(below := source.get(key), dict)],
                key_path,
                address if isinstance(address, dict) else {},
            )
            missing += missing_below
        else:
            result[key] = strip_masked(value)
    return result, missing


def export_secrets_enabled() -> bool:
    """True if the environment switches on the export of the configuration with secrets."""
    value = os.environ.get(EXPORT_SECRETS_ENV, "").strip().lower()
    return value in {"1", "true", "yes", "on"}
