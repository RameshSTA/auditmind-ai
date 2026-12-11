"""Webhook verification — pure HMAC, no I/O.

Xero signs webhook deliveries with HMAC-SHA256 of the raw request body,
using the webhook key from the developer portal, sent as the
``x-xero-signature`` header (base64-encoded). Verification is a domain rule
(it decides whether a delivery is trusted), so it lives here — the
application service can import it without reaching into infrastructure.
"""

from __future__ import annotations

import base64
import hashlib
import hmac


def verify_webhook_signature(*, secret: str, payload: bytes, signature: str) -> bool:
    """Verifies Xero's ``x-xero-signature`` header: HMAC-SHA256 of the raw
    request body with the webhook key, base64-encoded (Xero's documented
    form). A hex digest is accepted as a fallback — the comparison is
    constant-time either way, and an unknown signature is a rejection, never
    a silent accept."""
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    expected_b64 = base64.b64encode(digest).decode("utf-8")
    expected_hex = digest.hex()
    return hmac.compare_digest(signature, expected_b64) or hmac.compare_digest(
        signature, expected_hex
    )
