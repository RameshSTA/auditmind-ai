"""Domain entities for the Audit Trail context.

Plain, framework-free dataclasses. This context exists to reconcile the SOX/GDPR retention
tension: an append-only record of who (or what) did what, that no application role can ever
update or delete — see the migration's docstring for how that guarantee is actually enforced,
not just documented.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any


class ActorType(str, Enum):
    """An event is attributable to a human, an autonomous agent run, or the system itself
    (e.g. a scheduled job) — never left ambiguous."""

    HUMAN = "human"
    AGENT = "agent"
    SYSTEM = "system"


@dataclass(frozen=True)
class AuditEvent:
    id: str
    engagement_id: str
    actor_type: ActorType
    action: str
    subject_type: str
    occurred_at: datetime
    # Polymorphic: a plain id whose meaning is given by `actor_type`/`subject_type`, not a foreign
    # key into one fixed table. `actor_id` is nullable because a `SYSTEM` actor (e.g. a scheduled
    # job) may have no specific user or agent run to attribute the event to.
    actor_id: str | None = None
    subject_id: str | None = None
    before_state: dict[str, Any] | None = None
    after_state: dict[str, Any] | None = None
    # Hash chain (Wave 3): `prev_hash` is the previous entry's `entry_hash`
    # in this engagement's chain (`GENESIS_PREV_HASH` — 64 zeroes — for the
    # first hashed entry); `entry_hash` is SHA-256 over this entry's content
    # plus `prev_hash`. Both are None for legacy rows written before chaining
    # existed — verification reports those separately, never as broken.
    prev_hash: str | None = None
    entry_hash: str | None = None


@dataclass(frozen=True)
class ChainVerification:
    """The result of re-computing one engagement's hash chain, oldest first.

    ``intact`` is True only when every hashed entry's stored hash matches a
    recomputation and every link points at its predecessor. Legacy (unhashed)
    entries do not break the chain — they predate chaining and are counted in
    ``legacy_unhashed`` — but the first hashed entry after them must still
    link to the genesis hash, so a legacy row can never be used to hide a
    break. ``checked`` counts hashed entries actually verified.
    ``retention_truncated`` counts chain restarts authorised by a retention
    truncation marker (see ``RETENTION_TRUNCATED_ACTION``): each is a
    documented deletion of the expired prefix, not a break.
    """

    intact: bool
    checked: int
    legacy_unhashed: int
    first_broken_event_id: str | None = None
    first_broken_reason: str | None = None
    retention_truncated: int = 0


@dataclass(frozen=True)
class RetentionSetting:
    """How long one engagement's audit trail is retained.

    ``retain_years`` is the configured value (default 7 when no row exists —
    ``is_default`` says so); ``updated_by``/``updated_at`` are None for the
    default. The setting is the retention job's source of truth:
    ``scripts/retention_enforce.py`` deletes events older than it and writes
    a truncation marker (``RETENTION_TRUNCATED_ACTION``) so chain
    verification can tell a documented deletion from tampering.
    """

    engagement_id: str
    retain_years: int
    is_default: bool
    updated_by: str | None = None
    updated_at: datetime | None = None


#: The audit action a retention enforcement run records when it deletes an
#: expired prefix of an engagement's trail. The marker is a normal
#: hash-chained event (actor ``system``, subject ``retention``) whose
#: ``after_state`` carries ``deleted_count``, the ``cutoff`` applied, the
#: ``retain_years`` in force, and ``deleted_head_hash`` — the entry hash of
#: the newest deleted event. Chain verification treats a link into a
#: ``deleted_head_hash`` named by such a marker as an authorised restart,
#: never as a break; without the marker, the same gap reports broken.
RETENTION_TRUNCATED_ACTION = "audit.retention_truncated"


@dataclass(frozen=True)
class RetentionEnforcementResult:
    """One engagement's outcome from a retention enforcement run."""

    engagement_id: str
    retain_years: int
    cutoff: datetime
    expired_count: int
    deleted_count: int
    truncated: bool


#: The default retention period, in years, when no per-engagement setting
#: exists. Seven years matches the Australian record-keeping expectations
#: this platform targets (see docs/engineering/AU_HOSTING.md).
DEFAULT_RETENTION_YEARS = 7
#: Retention is configurable within this range (years).
MIN_RETENTION_YEARS = 1
MAX_RETENTION_YEARS = 10
