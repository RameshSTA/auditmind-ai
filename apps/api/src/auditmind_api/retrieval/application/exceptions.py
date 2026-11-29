"""Retrieval-specific exceptions, built on the shared RFC 7807 error hierarchy."""

from __future__ import annotations

from fastapi import status

from auditmind_api.shared.errors import AuditMindError


class EmbeddingJobStoreMissingError(AuditMindError):
    """Raised when an embedding-job operation is attempted on a ``RetrievalService`` built
    without an ``EmbeddingJobRepository`` — a wiring misconfiguration, not a client error,
    so it maps to 500. The new async job endpoints must never silently fall back to the
    synchronous embed path when the job store is absent; failing loudly here is what
    prevents that."""

    type_slug = "embedding-job-store-missing"
    title = "Embedding job store is not configured"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
