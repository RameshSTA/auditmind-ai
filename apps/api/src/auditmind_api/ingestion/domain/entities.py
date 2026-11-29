"""Domain entities for the Ingestion context.

Plain, framework-free dataclasses — no SQLAlchemy, no FastAPI.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum, StrEnum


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
