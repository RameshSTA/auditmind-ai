"""Domain entities for the PBC (Prepared By Client) Client Portal context.

Pure data — no SQL, no HTTP, no engine imports. This context owns Wave 3 of
the Power Plan: structured evidence requests per engagement, client access
(magic links, no forced login), AI prescreen on upload, per-request comments,
reminder scheduling, completeness tracking, roll-forward templates, and the
feed of accepted uploads into the RAG corpus.

A client is identified by their assignee email, never by an engagement
membership row: client seats are free and a one-off client has no account at
all. A client sees only the requests assigned to their own email — enforced
in the service (Python) and again in the database (RLS policy on the
magic-link token, see the migration).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum


class RequestStatus(str, Enum):
    REQUESTED = "requested"
    RECEIVED = "received"
    OVERDUE = "overdue"
    WAIVED = "waived"


class RequestPriority(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class PrescreenVerdict(str, Enum):
    """What the prescreen concluded about an upload, before any human looked.

    ``MATCH`` is the only verdict that may be accepted without a human in the
    review queue; every other verdict — and any ``MATCH`` below the confidence
    threshold — goes to a human, never auto-accepted.
    """

    MATCH = "match"
    WRONG_DOCUMENT = "wrong_document"
    INCOMPLETE = "incomplete"
    UNREADABLE = "unreadable"
    NEEDS_REVIEW = "needs_review"


class PrescreenStatus(str, Enum):
    PENDING_REVIEW = "pending_review"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class UploadVia(str, Enum):
    PORTAL = "portal"
    MAGIC_LINK = "magic_link"
    EMAIL = "email"


class ReminderKind(str, Enum):
    DUE_SOON = "due_soon"
    OVERDUE = "overdue"


class ReminderStatus(str, Enum):
    SCHEDULED = "scheduled"
    SENT = "sent"
    SKIPPED = "skipped"


#: Below this confidence a prescreen is never auto-accepted, whatever its
#: verdict — it goes to the human review queue. The service reads the same
#: value from settings (``PbcConfig.prescreen_confidence_threshold``) so a
#: deployment can tighten it; this constant is the default and the floor the
#: domain tests pin.
DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD = 0.70

#: The Wave 1 cheap-tier alias the prescreen classifies through. The LLM leg
#: is reached through the agent-orchestrator gateway when configured; when it
#: is not, the deterministic heuristic prescreener runs instead and the result
#: says so (``llm_used: false``) — never silently presented as an LLM verdict.
PRESCREEN_MODEL_ALIAS = "audit-cheap"


@dataclass(frozen=True)
class ExtractedField:
    """One field the prescreen pulled out of the document, with the source
    snippet beside it — the DataSnipper pattern from the research report: the
    reviewer verifies the value in one glance, without opening the file."""

    field: str
    value: str
    source_snippet: str
    confidence: float


@dataclass(frozen=True)
class PbcRequest:
    """One structured evidence request: what the auditor needs, from whom,
    by when, and what document type is expected."""

    id: str
    engagement_id: str
    period_label: str
    title: str
    description: str
    document_type_expected: str
    assignee_name: str
    assignee_email: str
    due_date: date | None
    status: RequestStatus
    priority: RequestPriority
    created_by: str | None = None
    waived_reason: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def effective_status(self, today: date) -> RequestStatus:
        """The status the UI shows: a still-requested item past its due date
        is overdue, whether or not a job has run to re-label it. Received
        and waived items never become overdue."""
        if (
            self.status is RequestStatus.REQUESTED
            and self.due_date is not None
            and self.due_date < today
        ):
            return RequestStatus.OVERDUE
        return self.status


@dataclass(frozen=True)
class PbcUpload:
    """One file uploaded against a request. Versioning is by
    ``version_number``: v2 replaces v1 as the current version, the old row
    (and its prescreen) stays retrievable — the trail is never rewritten."""

    id: str
    request_id: str
    engagement_id: str
    filename: str
    mime_type: str
    sha256_hash: str
    version_number: int
    uploaded_by: str | None
    uploaded_via: UploadVia
    document_id: str | None = None
    # Where the staged file bytes live (blob storage URI) until the upload
    # is accepted and ingested. ``None`` when no blob storage was wired —
    # the prescreen still ran on the in-memory bytes, but a later human
    # accept fails closed instead of ingesting bytes it cannot retrieve.
    storage_uri: str | None = None
    is_current: bool = True
    created_at: datetime | None = None


@dataclass(frozen=True)
class PrescreenResult:
    """The AI prescreen of one upload: verdict, confidence, the extracted
    fields (each with its source snippet), and the gaps it found. ``llm_used``
    is false when the deterministic heuristic ran because no LLM gateway was
    configured — the result is labelled honestly either way."""

    id: str
    upload_id: str
    request_id: str
    engagement_id: str
    verdict: PrescreenVerdict
    confidence: float
    model_alias: str
    llm_used: bool
    extracted_fields: list[ExtractedField] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    reasoning: str = ""
    status: PrescreenStatus = PrescreenStatus.PENDING_REVIEW
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime | None = None

    @property
    def needs_human_review(self) -> bool:
        """Low confidence, or any verdict other than a confident match, goes
        to a human — never auto-accepted."""
        if self.status is not PrescreenStatus.PENDING_REVIEW:
            return False
        if self.confidence < DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD:
            return True
        return self.verdict is not PrescreenVerdict.MATCH


@dataclass(frozen=True)
class PbcComment:
    """One entry in a request's comments thread — auditor or client."""

    id: str
    request_id: str
    engagement_id: str
    author_kind: str  # "auditor" | "client"
    author_label: str
    author_id: str | None
    body: str
    created_at: datetime | None = None


@dataclass(frozen=True)
class PbcReminder:
    """One scheduled nudge for a request. The DB is the queue (same pattern
    as the Xero job queue): ``run-due`` marks due reminders sent. Sending
    itself is the deployment's mail step — see docs/pbc-portal-wave3.md; a
    reminder is never marked sent without that step running."""

    id: str
    request_id: str
    engagement_id: str
    kind: ReminderKind
    scheduled_for: datetime
    status: ReminderStatus = ReminderStatus.SCHEDULED
    sent_at: datetime | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class MagicLink:
    """One magic-link grant for a one-off client: the token is stored only
    as its SHA-256 hash (plaintext is returned once, at creation, and never
    again). Reusable until expiry or revocation — no login, no account, no
    engagement membership row; the link is scoped to one assignee email."""

    id: str
    engagement_id: str
    assignee_email: str
    assignee_name: str
    token_hash: str
    expires_at: datetime
    revoked: bool = False
    last_used_at: datetime | None = None
    created_by: str | None = None
    created_at: datetime | None = None

    def is_usable(self, now: datetime) -> bool:
        return not self.revoked and self.expires_at > now


@dataclass(frozen=True)
class PbcTemplateItem:
    title: str
    document_type_expected: str
    priority: RequestPriority = RequestPriority.MEDIUM
    due_offset_days: int = 14
    description: str = ""


@dataclass(frozen=True)
class PbcTemplate:
    """A roll-forward template: last period's request list, saved so the
    next period starts as a draft instead of a blank page."""

    id: str
    engagement_id: str
    name: str
    period_label: str
    items: list[PbcTemplateItem] = field(default_factory=list)
    created_by: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class Completeness:
    """Live completeness for one engagement (and period): the counts the
    auditor and the client both see."""

    engagement_id: str
    period_label: str | None
    total: int
    received: int
    outstanding: int
    overdue: int
    waived: int
    percent_complete: float

    @property
    def counts(self) -> dict[str, int]:
        return {
            "total": self.total,
            "received": self.received,
            "outstanding": self.outstanding,
            "overdue": self.overdue,
            "waived": self.waived,
        }


def compute_completeness(
    *,
    engagement_id: str,
    period_label: str | None,
    requests: list[PbcRequest],
    today: date,
) -> Completeness:
    """Pure completeness math over effective statuses. Waived items count
    as done (they no longer block the engagement); overdue items are a
    subset of outstanding, not a separate bucket."""
    total = len(requests)
    received = 0
    waived = 0
    overdue = 0
    for request in requests:
        status = request.effective_status(today)
        if status is RequestStatus.RECEIVED:
            received += 1
        elif status is RequestStatus.WAIVED:
            waived += 1
        elif status is RequestStatus.OVERDUE:
            overdue += 1
    outstanding = total - received - waived
    done = received + waived
    percent = round((done / total) * 100.0, 1) if total else 100.0
    return Completeness(
        engagement_id=engagement_id,
        period_label=period_label,
        total=total,
        received=received,
        outstanding=outstanding,
        overdue=overdue,
        waived=waived,
        percent_complete=percent,
    )
