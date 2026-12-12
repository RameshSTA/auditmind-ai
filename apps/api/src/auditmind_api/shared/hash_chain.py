"""Hash-chaining for the append-only audit trail (``audit_trail.events``).

Pure functions — no SQL, no framework — shared by both writers of the trail
so the chain is computed identically everywhere:

* ``audit_trail``'s own repository (``PostgresAuditEventRepository.create``),
* the shared raw-SQL recorder (``shared/audit_recorder.py``) every other
  context writes through.

Each entry's hash covers the entry's full content plus the previous entry's
hash, so reordering, editing, or deleting any entry breaks every later
hash. The chain is per engagement: entries from different engagements never
mix, and concurrent writers in one engagement serialize on a per-engagement
advisory lock (``shared/audit_lock.py``).

The row ``id`` is deliberately NOT part of the hash: the raw-SQL recorder
lets the database generate it, so the two writers cannot both know it
before the insert. The chain binds content + order, which is what tamper
evidence needs.

Canonical form: one JSON document, keys sorted, no insignificant
whitespace, datetimes as ISO strings, non-JSON values stringified — so the
same event hashes identically when computed at write time and at verify
time (verify recomputes from the stored, read-back values).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

#: The previous-hash of the first hashed entry in an engagement's chain.
GENESIS_PREV_HASH = "0" * 64


def canonical_event_payload(
    *,
    prev_hash: str,
    engagement_id: str,
    actor_type: str,
    actor_id: str | None,
    action: str,
    subject_type: str,
    subject_id: str | None,
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any] | None,
    occurred_at: datetime,
) -> dict[str, Any]:
    return {
        "prev_hash": prev_hash,
        "engagement_id": engagement_id,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "action": action,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "before_state": before_state,
        "after_state": after_state,
        "occurred_at": occurred_at.isoformat(),
    }


def compute_entry_hash(
    *,
    prev_hash: str,
    engagement_id: str,
    actor_type: str,
    actor_id: str | None,
    action: str,
    subject_type: str,
    subject_id: str | None,
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any] | None,
    occurred_at: datetime,
) -> str:
    payload = canonical_event_payload(
        prev_hash=prev_hash,
        engagement_id=engagement_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        before_state=before_state,
        after_state=after_state,
        occurred_at=occurred_at,
    )
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
