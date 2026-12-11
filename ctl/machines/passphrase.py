"""The takeover passphrase (docs/multi-machine-plan.md, 16.5 and 16.7).

The stand-in machine's page has no other sign-in while the home is off, so the passphrase is the
only key to it. Only its scrypt hash is kept on that machine (``state/takeover.hash``, 0600); the
passphrase itself goes to the administrators' vaults. Standard library only: the agent uses it.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

FILE = "takeover.hash"
MINIMUM_LENGTH = 10
# scrypt's interactive-login cost (2**15, 8, 1) needs 32 MiB; maxmem leaves room above it.
N, R, P = 2**15, 8, 1
_MAXMEM = 64 * 1024 * 1024
_FORMAT = re.compile(r"scrypt\$(\d+)\$(\d+)\$(\d+)\$([0-9a-f]{32})\$([0-9a-f]{64})")


def problem(passphrase: str) -> str:
    """Why the passphrase can't be used, as a sentence; empty when it can."""
    if len(passphrase.strip()) < MINIMUM_LENGTH:
        return f"The passphrase needs at least {MINIMUM_LENGTH} characters."
    return ""


def _derive(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=n, r=r, p=p, maxmem=_MAXMEM, dklen=32)


def hash_text(passphrase: str) -> str:
    """``scrypt$n$r$p$<salt>$<hash>``, safe to store."""
    salt = secrets.token_bytes(16)
    return f"scrypt${N}${R}${P}${salt.hex()}${_derive(passphrase, salt, N, R, P).hex()}"


def valid_hash(text: str) -> bool:
    match = _FORMAT.fullmatch(text.strip())
    return (
        match is not None and int(match.group(1)) <= 2**20 and int(match.group(2)) <= 32 and int(match.group(3)) <= 16
    )


def matches(passphrase: str, text: str) -> bool:
    """Whether ``passphrase`` is the one ``text`` was made from; a malformed hash never matches."""
    match = _FORMAT.fullmatch(text.strip())
    if match is None or not valid_hash(text):
        return False
    n, r, p = (int(match.group(i)) for i in (1, 2, 3))
    derived = _derive(passphrase, bytes.fromhex(match.group(4)), n, r, p)
    return hmac.compare_digest(derived, bytes.fromhex(match.group(5)))
