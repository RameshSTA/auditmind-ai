"""Time-based one-time passwords (RFC 6238 / RFC 4226), pure stdlib.

No third-party TOTP library is needed: the algorithm is HMAC-SHA1 over an 8-byte big-endian
counter, dynamic truncation, mod 10^6. Keeping it here (domain, no I/O, no framework) makes the
verification logic unit-testable against the RFC 6238 test vectors without any dependency.

Secrets are 160-bit (20 bytes), base32-encoded without padding in the provisioning URI — the
same shape Google Authenticator / Microsoft Authenticator / 1Password expect.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets as _secrets
import struct
import time
import urllib.parse

TOTP_DIGITS = 6
TOTP_PERIOD_SECONDS = 30
TOTP_SECRET_BYTES = 20
# Accept the current step plus one step either side: covers normal clock skew between the
# server and the user's phone without widening the window enough to matter (a code is still
# only valid for ~90 seconds total).
TOTP_VERIFY_WINDOW_STEPS = 1


def generate_secret() -> str:
    """A fresh 160-bit TOTP secret, base32-encoded (no padding) for the provisioning URI."""
    return base64.b32encode(_secrets.token_bytes(TOTP_SECRET_BYTES)).decode("ascii").rstrip("=")


def provisioning_uri(*, secret: str, account_name: str, issuer: str = "auditmind") -> str:
    """The ``otpauth://`` URI an authenticator app scans (or the user types the secret from).

    The issuer is the product name only — never a third-party product name.
    """
    label = urllib.parse.quote(f"{issuer}:{account_name}", safe=":")
    query = urllib.parse.urlencode(
        {
            "secret": secret,
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": TOTP_DIGITS,
            "period": TOTP_PERIOD_SECONDS,
        }
    )
    return f"otpauth://totp/{label}?{query}"


def _hotp(secret: str, counter: int) -> str:
    """One HOTP value (RFC 4226) for ``counter``."""
    padded = secret.upper() + "=" * (-len(secret) % 8)
    key = base64.b32decode(padded, casefold=True)
    message = struct.pack(">Q", counter)
    digest = hmac.new(key, message, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (
        ((digest[offset] & 0x7F) << 24)
        | ((digest[offset + 1] & 0xFF) << 16)
        | ((digest[offset + 2] & 0xFF) << 8)
        | (digest[offset + 3] & 0xFF)
    )
    return str(code % (10**TOTP_DIGITS)).zfill(TOTP_DIGITS)


def verify_code(secret: str, code: str, *, now: float | None = None) -> bool:
    """Verifies a 6-digit TOTP code against ``secret`` at ``now`` (default: current time).

    Compares in constant time and accepts the neighbouring time steps (see
    ``TOTP_VERIFY_WINDOW_STEPS``). A malformed secret or non-numeric code fails closed.
    """
    if len(code) != TOTP_DIGITS or not code.isdigit():
        return False
    timestamp = now if now is not None else time.time()
    step = int(timestamp // TOTP_PERIOD_SECONDS)
    try:
        return any(
            hmac.compare_digest(_hotp(secret, step + delta), code)
            for delta in range(-TOTP_VERIFY_WINDOW_STEPS, TOTP_VERIFY_WINDOW_STEPS + 1)
        )
    except Exception:
        return False


def generate_recovery_codes(*, count: int = 10) -> list[str]:
    """Recovery codes: ``XXXX-XXXX`` groups of unambiguous characters (no 0/O, 1/I/l).

    Shown to the user once, at generation; only bcrypt hashes are persisted (see
    ``AuthWaveService``), so a database read alone can never recover a usable code.
    """
    alphabet = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
    codes: list[str] = []
    for _ in range(count):
        raw = "".join(_secrets.choice(alphabet) for _ in range(8))
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes


def normalize_recovery_code(code: str) -> str:
    """Canonical form for comparison: upper-cased, whitespace stripped, dash optional."""
    return code.strip().upper().replace(" ", "").replace("-", "")
