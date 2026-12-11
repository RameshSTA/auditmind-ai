"""Ports — the boundary the application service talks to.

The LLM classifier, the document ingester (RAG feed), the repository and the
audit recorder are all protocols: the service never knows which
implementation is wired. The ingester bridge follows the same rule every
other context follows — a context that needs another context's data defines
its own minimal port instead of importing that context; its implementation
lives in the composition root (``auditmind_api.composition.pbc_bridges``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from auditmind_api.pbc.domain.entities import (
    MagicLink,
    PbcComment,
    PbcReminder,
    PbcRequest,
    PbcTemplate,
    PbcUpload,
    PrescreenResult,
    PrescreenVerdict,
)


@dataclass(frozen=True)
class PrescreenInput:
    """What the classifier sees: the file itself, what was asked for, and
    the fields the request expects to find in it."""

    filename: str
    mime_type: str
    content: bytes
    document_type_expected: str
    expected_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class PrescreenClassifierResult:
    verdict: PrescreenVerdict
    confidence: float
    model_alias: str
    llm_used: bool
    extracted_fields: list[dict[str, object]]
    gaps: list[str]
    reasoning: str


class PrescreenClassifier(Protocol):
    """Classifies one upload against its request. The shipped implementation
    is the deterministic heuristic (``infrastructure/prescreener.py``); the
    LLM leg — Wave 1 ``audit-cheap`` through the agent-orchestrator gateway —
    is a second implementation of this same port, wired when
    ``AUDITMIND_PBC_AGENT_GATEWAY_URL`` is set (see docs/pbc-portal-wave3.md).
    Either way the service records which one ran (``llm_used``)."""

    async def classify(self, *, input: PrescreenInput) -> PrescreenClassifierResult: ...


class DocumentIngester(Protocol):
    """The bridge into Ingestion: an accepted upload is ingested through the
    real pipeline (chunked, embedded, searchable) and linked to its request,
    so the evidence is immediately citable in Ray and findings. Implemented
    by the composition root via ``IngestionService.ingest_document``."""

    async def ingest_document(
        self,
        *,
        engagement_id: str,
        filename: str,
        content: bytes,
        mime_type: str,
        ingested_by: str,
    ) -> str:
        """Ingests the file and returns the new (or deduped) document id."""
        ...


class UploadBlobStorage(Protocol):
    """Staging store for uploaded file bytes until the upload is accepted
    and ingested. Same shape as Ingestion's blob port, re-declared here so
    this context never imports another context's port. The local-filesystem
    implementation is wired in ``interface/dependencies.py``."""

    async def put(
        self, *, engagement_id: str, document_id: str, filename: str, content: bytes
    ) -> str: ...

    async def get(self, storage_uri: str) -> bytes: ...


class PbcRepository(Protocol):
    """Persistence for this context's own tables."""

    async def create_request(self, request: PbcRequest) -> PbcRequest: ...

    async def get_request(self, request_id: str) -> PbcRequest | None: ...

    async def list_requests(
        self,
        *,
        engagement_id: str,
        period_label: str | None = None,
        assignee_email: str | None = None,
    ) -> list[PbcRequest]: ...

    async def update_request(self, request: PbcRequest) -> PbcRequest: ...

    async def create_upload(self, upload: PbcUpload) -> PbcUpload: ...

    async def get_upload(self, upload_id: str) -> PbcUpload | None: ...

    async def list_uploads(
        self, *, request_id: str, include_superseded: bool = False
    ) -> list[PbcUpload]: ...

    async def update_upload(self, upload: PbcUpload) -> PbcUpload: ...

    async def latest_upload_version(self, request_id: str) -> int: ...

    async def create_prescreen(self, prescreen: PrescreenResult) -> PrescreenResult: ...

    async def get_prescreen(self, prescreen_id: str) -> PrescreenResult | None: ...

    async def get_prescreen_for_upload(self, upload_id: str) -> PrescreenResult | None: ...

    async def list_pending_prescreens(self, *, engagement_id: str) -> list[PrescreenResult]: ...

    async def update_prescreen(self, prescreen: PrescreenResult) -> PrescreenResult: ...

    async def create_comment(self, comment: PbcComment) -> PbcComment: ...

    async def list_comments(self, *, request_id: str) -> list[PbcComment]: ...

    async def create_reminder(self, reminder: PbcReminder) -> PbcReminder: ...

    async def list_reminders(self, *, engagement_id: str) -> list[PbcReminder]: ...

    async def list_due_reminders(
        self, *, engagement_id: str, now: datetime
    ) -> list[PbcReminder]: ...

    async def update_reminder(self, reminder: PbcReminder) -> PbcReminder: ...

    async def create_magic_link(self, link: MagicLink) -> MagicLink: ...

    async def get_magic_link_by_hash(self, token_hash: str) -> MagicLink | None: ...

    async def list_magic_links(self, *, engagement_id: str) -> list[MagicLink]: ...

    async def update_magic_link(self, link: MagicLink) -> MagicLink: ...

    async def create_template(self, template: PbcTemplate) -> PbcTemplate: ...

    async def get_template(self, template_id: str) -> PbcTemplate | None: ...

    async def list_templates(self, *, engagement_id: str) -> list[PbcTemplate]: ...


class AuditTrailRecorder(Protocol):
    """The one thing this context needs from ``audit_trail`` — its own minimal
    protocol, same reasoning as every other context's."""

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, object] | None,
        after_state: dict[str, object] | None,
    ) -> None: ...


__all__ = [
    "AuditTrailRecorder",
    "DocumentIngester",
    "PbcRepository",
    "PrescreenClassifier",
    "PrescreenClassifierResult",
    "PrescreenInput",
    "UploadBlobStorage",
]
