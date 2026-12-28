"""Encrypt a backup of the configuration with a password.

An encrypted backup is a JSON object, too::

    {"format": "eos-config-encrypted-1", "salt": "<base64>", "data": "<Fernet token>"}

The key is derived from the password with scrypt. Fernet encrypts the content and detects a wrong
password and any change of the data. The parameters of scrypt belong to the format and are not read
from the file: a prepared file could ask for any amount of memory. Other parameters need another
format name.
"""

import base64
import json
import os
import threading
import unicodedata
from typing import Any

FORMAT = "eos-config-encrypted-1"

# Shortest password for a new backup
PASSWORD_MIN_LENGTH = 8

_SALT_BYTES = 16
# 64 MiB of memory, also available on a small single-board computer
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**16, 8, 2
# Parallel requests must not multiply the memory.
_one_key_at_a_time = threading.Lock()


def is_encrypted(data: dict[str, Any]) -> bool:
    """Return whether the content of a file is an encrypted backup."""
    return str(data.get("format", "")).startswith("eos-config-encrypted-")


def _key(password: str, salt: bytes) -> bytes:
    """Derive the Fernet key from the password."""
    # Imported here, like below: only few users need it, and it is a large library.
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    # The same letter, e.g. "ä", has several encodings, depending on the system it is typed on.
    secret = unicodedata.normalize("NFC", password).encode("utf-8")
    kdf = Scrypt(salt=salt, length=32, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    with _one_key_at_a_time:
        return base64.urlsafe_b64encode(kdf.derive(secret))


def encrypt_config(content: str, password: str) -> str:
    """Encrypt the content of a configuration file.

    Args:
        content (str): The content of the file.
        password (str): The password.

    Returns:
        str: The content of the encrypted backup, a JSON object.
    """
    from cryptography.fernet import Fernet

    salt = os.urandom(_SALT_BYTES)
    token = Fernet(_key(password, salt)).encrypt(content.encode("utf-8"))
    encrypted = {
        "format": FORMAT,
        "salt": base64.b64encode(salt).decode("ascii"),
        "data": token.decode("ascii"),
    }
    return json.dumps(encrypted, indent=4)


def decrypt_config(encrypted: dict[str, Any], password: str) -> dict[str, Any]:
    """Decrypt a backup of `encrypt_config`.

    Args:
        encrypted (dict[str, Any]): The content of the encrypted backup.
        password (str): The password.

    Returns:
        dict[str, Any]: The content of the configuration file.

    Raises:
        ValueError: If the format is unknown, the password is missing or wrong, or the data is
            damaged.
    """
    from cryptography.fernet import Fernet, InvalidToken

    if encrypted.get("format") != FORMAT:
        raise ValueError("The backup was encrypted by a newer version of EOS.")
    if not password:
        raise ValueError("The backup is encrypted: its password is missing.")
    try:
        salt = base64.b64decode(encrypted["salt"], validate=True)
        content = Fernet(_key(password, salt)).decrypt(encrypted["data"])
    except (InvalidToken, KeyError, TypeError, ValueError) as e:
        raise ValueError("The password is wrong, or the backup is damaged.") from e
    data: dict[str, Any] = json.loads(content)
    return data
