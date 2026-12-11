"""Domain entities for the Ingestion context.

Plain, framework-free dataclasses — no SQLAlchemy, no FastAPI.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, StrEnum
from typing import Any


class DocumentStatus(str, Enum):
    RECEIVED = "received"
    PARSING = "parsing"
    PARSED = "parsed"
    FAILED = "failed"


class PipelineRunStatus(StrEnum):
    """Lifecycle of one ingestion pipeline run — one row per ``ingest_document`` call.

    ``StrEnum`` (not the ``str, Enum`` pair the older entities use — ruff UP042 flags that
    pair repo-wide) — behaviour is identical: members are strings with ``.value``.
    ``pending`` is the pre-start state (reserved for a future queued/async run; the current
    synchronous service creates runs directly as ``running``). ``succeeded`` covers the
    duplicate short-circuit too: re-uploading identical content is a successful no-op, and
    the run records it via ``rows_deduped == 1`` rather than a failure.
    """

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class PipelineRun:
    """One recorded run of the ingestion pipeline for one uploaded document.

    ``stage`` is the last completed stage (``received`` → ``stored`` → ``chunked``, or
    ``duplicate`` for the dedup short-circuit) — a free string, not an enum, so new stages
    can be added without a schema change. ``rows_in`` counts input rows (one document =
    one row); ``rows_deduped`` is 1 exactly when the run returned an existing document
    without re-parsing; ``chunks_created`` is the number of chunks persisted.
    """

    id: str
    engagement_id: str
    status: PipelineRunStatus
    stage: str
    rows_in: int
    rows_deduped: int
    chunks_created: int
    started_at: datetime
    document_id: str | None = None
    error: str | None = None
    finished_at: datetime | None = None
    # Retention archives runs instead of deleting them (the run history is an audit
    # record). Archived runs are excluded from the default list.
    archived: bool = False


@dataclass(frozen=True)
class ImageAsset:
    """Image-specific provenance for one image document (Wave A).

    The original bytes live in blob storage behind the ``Document`` row;
    this is the image's own record: pixel dimensions, format, EXIF /
    metadata as JSON (camera make/model, capture time when present — never
    a fabricated value), thumbnail + preview blob URIs, whether a deskew
    was applied, whether the image is a photo of a paper document, and
    the OCR mean confidence (``None`` when OCR never ran, e.g. the parse
    failed before OCR). One row per image document, upserted by
    ``document_id``.
    """

    id: str
    document_id: str
    engagement_id: str
    width: int
    height: int
    image_format: str
    exif_json: dict[str, Any]
    thumbnail_uri: str | None
    preview_uri: str | None
    deskew_applied: bool
    photo_of_document: bool
    ocr_mean_confidence: float | None
    created_at: datetime


@dataclass(frozen=True)
class ArchiveMember:
    """One member of an uploaded ZIP archive (Wave A): the parent archive
    document, the member's filename / mime type / SHA-256, the child
    document it was ingested as (``None`` when it could not be ingested),
    and its status (``ingested`` / ``duplicate`` / ``failed``) + error.
    Append-only — the archive's expansion is a record, never edited.
    Unsupported members are recorded here as ``failed`` with the reason,
    never silently dropped.
    """

    id: str
    parent_document_id: str
    engagement_id: str
    member_filename: str
    member_mime_type: str
    member_sha256: str
    child_document_id: str | None
    status: str
    error: str | None
    created_at: datetime


@dataclass(frozen=True)
class Document:
    id: str
    engagement_id: str
    source_connector: str
    original_filename: str
    storage_uri: str
    sha256_hash: str
    mime_type: str
    status: DocumentStatus
    ingested_at: datetime
    ingested_by: str
    duplicate_of: str | None = None


@dataclass(frozen=True)
class Chunk:
    id: str
    document_id: str
    engagement_id: str
    chunk_index: int
    text: str
    char_start: int
    char_end: int
    created_at: datetime
    # Audit-unit provenance (Wave 2, item 1): the audit unit this chunk belongs
    # to (``invoice`` / ``contract_clause`` / ``statement_line`` / ``general``),
    # its reference (e.g. ``INV-10456``), and the page/line span in the source
    # document — what makes a citation a clickable chunk with a highlighted span
    # instead of a bare chunk id. ``None`` on chunks created before this landed.
    unit_type: str | None = None
    unit_ref: str | None = None
    page_number: int | None = None
    line_start: int | None = None
    line_end: int | None = None


class ExtractionRouting(StrEnum):
    """Per-field confidence routing (Phase 1, item 1): >= 0.95 auto-posts,
    0.80–0.95 goes to review, < 0.80 (or a missing required field) rejects."""

    AUTO_POST = "auto_post"
    REVIEW = "review"
    REJECT = "reject"


@dataclass(frozen=True)
class ExtractionRecord:
    """The recorded outcome of running invoice extraction over one document.

    This is the audit record of the routing decision: ``routing`` is the worst
    routing among the document's required fields, ``verified`` is true only
    when routing is ``auto_post`` AND every applicable reconciliation check
    passed (a reconciliation failure blocks "verified" — see
    ``ingestion/application/extraction.py``). ``fields`` is the extracted
    values as JSON (dates/Decimals serialised to strings), ``field_confidences``
    the per-field confidence that produced the routing, and
    ``reconciliation_failures`` the failing check details — recorded, never
    silently ignored. One record per document; re-running extraction replaces
    the routing decision by creating a new record (the repository upserts by
    ``document_id``), so the latest decision is always the one on file.
    """

    id: str
    document_id: str
    engagement_id: str
    document_type: str
    routing: ExtractionRouting
    verified: bool
    reconciliation_passed: bool
    reconciliation_failures: tuple[str, ...]
    fields: dict[str, Any]
    field_confidences: dict[str, float]
    created_at: datetime
    # Line items are kept out of ``fields`` (they are a list, not a scalar):
    # ``line_items`` is the extracted lines as JSON dicts, or empty when the
    # document carries no per-line amounts.
    line_items: tuple[dict[str, Any], ...] = ()
    routing_reasons: tuple[str, ...] = ()
    # Wave 7 — source snippet beside every extracted value: per-field
    # ``{"page_number", "bbox", "text", "block_kind", "is_handwriting",
    # "is_chart_estimate"}`` (see ``application/layout.py``). Empty for
    # records created before Wave 7 landed; a missing snippet is a gap in
    # the record, never a silent claim that the value is unsourced.
    field_sources: dict[str, dict[str, Any]] = field(default_factory=dict)
