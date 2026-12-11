"""Magic-link tokens — pure functions, no I/O.

The token itself is a random URL-safe string. Only its SHA-256 hash is ever
stored (``MagicLink.token_hash``) or compared; the plaintext is returned once
at creation and never logged, never stored, never returned again.
"""

from __future__ import annotations

import hashlib
import secrets


def generate_magic_link_token() -> str:
    """A 256-bit random token, URL-safe so it can sit in a link path."""
    return secrets.token_urlsafe(32)


def hash_magic_link_token(token: str) -> str:
    """The stored form of a token — SHA-256 hex, comparable in constant time
    by the repository's equality lookup (the hash is the lookup key, so no
    timing oracle over the token space exists)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
