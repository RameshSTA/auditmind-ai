"""Chain verification — re-computes one engagement's hash chain and reports
intact or broken. Pure: takes already-read events (oldest first) and returns
a ``ChainVerification``; no SQL, no HTTP.

Legacy (unhashed) entries — rows written before chaining existed — are
counted in ``legacy_unhashed`` and skipped, never treated as broken: the
first hashed entry after them must still link to the genesis hash, so a
legacy row can never be used to hide a break, and a tampered hashed entry
is still caught by its own recomputation.

Retention truncation — a documented deletion of an engagement's expired
prefix by ``scripts/retention_enforce.py`` — is the one authorised gap:
each enforcement run writes a ``audit.retention_truncated`` marker event
naming the entry hash of the newest deleted event (``deleted_head_hash``).
An entry whose ``prev_hash`` is a hash named by a marker in this same
history restarts the chain there (counted in ``retention_truncated``),
because the prefix it linked into was deleted by that documented run,
not tampered with. A gap with no marker still reports broken — the marker
is what distinguishes a retention deletion from an entry removal.
"""

from __future__ import annotations

from auditmind_api.audit_trail.domain.entities import (
    RETENTION_TRUNCATED_ACTION,
    AuditEvent,
    ChainVerification,
)
from auditmind_api.shared.hash_chain import GENESIS_PREV_HASH, compute_entry_hash


def verify_chain(events: list[AuditEvent]) -> ChainVerification:
    """Verifies ``events`` oldest-first. Callers must pass the engagement's
    full history in chronological order — a page of it would report a break
    at the page boundary that is not a break at all."""
    expected_prev = GENESIS_PREV_HASH
    checked = 0
    legacy_unhashed = 0
    retention_truncated = 0
    # The hashes a retention marker authorises a restart into: the newest
    # deleted event's hash of each enforcement run recorded in this history.
    truncated_heads: set[str] = set()
    for event in events:
        after_state = event.after_state or {}
        if event.action == RETENTION_TRUNCATED_ACTION and isinstance(
            after_state.get("deleted_head_hash"), str
        ):
            truncated_heads.add(str(after_state["deleted_head_hash"]))
    for event in events:
        if event.entry_hash is None:
            legacy_unhashed += 1
            continue
        if event.prev_hash != expected_prev:
            if event.prev_hash in truncated_heads:
                # Authorised restart: the prefix this entry linked into was
                # retention-deleted under a marker naming exactly this hash.
                # The entry's own hash is still recomputed below, so a
                # tampered entry cannot hide behind a marker.
                retention_truncated += 1
            else:
                return ChainVerification(
                    intact=False,
                    checked=checked,
                    legacy_unhashed=legacy_unhashed,
                    first_broken_event_id=event.id,
                    first_broken_reason=(
                        "prev_hash does not match the previous entry's hash — "
                        "the chain is broken or an entry was removed."
                    ),
                    retention_truncated=retention_truncated,
                )
        recomputed = compute_entry_hash(
            prev_hash=event.prev_hash,
            engagement_id=event.engagement_id,
            actor_type=event.actor_type.value,
            actor_id=event.actor_id,
            action=event.action,
            subject_type=event.subject_type,
            subject_id=event.subject_id,
            before_state=event.before_state,
            after_state=event.after_state,
            occurred_at=event.occurred_at,
        )
        if recomputed != event.entry_hash:
            return ChainVerification(
                intact=False,
                checked=checked,
                legacy_unhashed=legacy_unhashed,
                first_broken_event_id=event.id,
                first_broken_reason=(
                    "stored entry hash does not match a recomputation from "
                    "the stored content — this entry was altered after it "
                    "was written."
                ),
                retention_truncated=retention_truncated,
            )
        checked += 1
        expected_prev = event.entry_hash
    return ChainVerification(
        intact=True,
        checked=checked,
        legacy_unhashed=legacy_unhashed,
        retention_truncated=retention_truncated,
    )
