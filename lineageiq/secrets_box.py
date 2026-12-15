"""Encryption of secrets at rest (tokens, passwords) in the saved connection files.

Set LINEAGEIQ_SECRET_KEY (any passphrase; in a Databricks App take it from a secret resource) and every secret is stored as
`enc:v1:<ciphertext>` (Fernet: AES-128-CBC + HMAC). Without a key values are stored as before, so a local run needs no setup.
Values saved earlier in plain text are still read, and are encrypted the next time the file is written.
"""

from __future__ import annotations

import base64
import hashlib
import os

PREFIX = "enc:v1:"


def _fernet():
    key = os.environ.get("LINEAGEIQ_SECRET_KEY", "")
    if not key:
        return None
    from cryptography.fernet import Fernet

    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode("utf-8")).digest()))


def enabled() -> bool:
    return bool(os.environ.get("LINEAGEIQ_SECRET_KEY"))


def seal(value: str) -> str:
    """The text to store for a secret."""
    f = _fernet()
    if not value or f is None or value.startswith(PREFIX):
        return value
    return PREFIX + f.encrypt(value.encode("utf-8")).decode("ascii")


def unseal(value: str) -> str:
    """The secret behind a stored value (plain values pass through)."""
    if not value.startswith(PREFIX):
        return value
    f = _fernet()
    if f is None:
        raise ValueError("A saved secret is encrypted: set LINEAGEIQ_SECRET_KEY to the key it was saved with.")
    from cryptography.fernet import InvalidToken

    try:
        return f.decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise ValueError("A saved secret cannot be decrypted: LINEAGEIQ_SECRET_KEY differs from the key it was saved with.") from None
