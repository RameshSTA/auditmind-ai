"""Small encoding helpers shared by the auth wave's domain and infrastructure layers.

Base64url (RFC 4648 §5, no padding) is the wire encoding WebAuthn and OIDC use for challenges,
credential ids, and keys. It lives in the domain so the application layer can use it without
importing infrastructure — ``infrastructure/webauthn.py`` re-exports these names.
"""

from __future__ import annotations

import base64

from auditmind_api.shared.errors import ValidationError

_B64URL_ALPHABET = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(value: str) -> bytes:
    if not value or any(ch not in _B64URL_ALPHABET for ch in value):
        raise ValidationError("Value is not valid base64url.")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
