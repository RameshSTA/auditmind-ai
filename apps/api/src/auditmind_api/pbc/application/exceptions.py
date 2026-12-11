"""Application exceptions for the PBC context — typed ``AuditMindError``
subclasses, so the shared handler maps them to the right RFC 7807 status.
"""

from __future__ import annotations

from fastapi import status

from auditmind_api.shared.errors import AuditMindError


class PbcNotConfiguredError(AuditMindError):
    """503 — a deployment-level dependency (inbound-email key, ingestion
    bridge, LLM gateway) is missing. The detail names the exact setting."""

    type_slug = "pbc-not-configured"
    title = "PBC feature not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class PbcBridgeNotWiredError(AuditMindError):
    """503 — the cross-context bridge (ingestion) was not wired by the
    composition root. Fails closed instead of silently skipping the RAG feed."""

    type_slug = "pbc-bridge-not-wired"
    title = "PBC bridge not wired"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class PbcInvalidTokenError(AuditMindError):
    """401 — the magic-link token is unknown, expired, or revoked. Deliberately
    one message for all three cases, so an attacker cannot probe which."""

    type_slug = "pbc-invalid-token"
    title = "Magic link not valid"
    status_code = status.HTTP_401_UNAUTHORIZED
