"""Unit tests for the hash-chained audit trail (Wave 3, item 5).

The chain is per engagement: each entry's hash covers its content plus the
previous entry's hash. Verification re-computes the chain oldest-first and
reports intact/broken, with legacy (pre-chaining) rows counted separately —
never as broken.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from auditmind_api.audit_trail.application.services import AuditTrailService
from auditmind_api.audit_trail.application.verification import verify_chain
from auditmind_api.audit_trail.domain.entities import (
    ActorType,
    AuditEvent,
    ChainVerification,
    RetentionSetting,
)
from auditmind_api.shared.errors import ValidationError
from auditmind_api.shared.hash_chain import GENESIS_PREV_HASH, compute_entry_hash


def _event(
    event_id: str,
    *,
    engagement_id: str = "eng-1",
    action: str = "finding.confirmed",
    occurred_at: datetime = datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
    prev_hash: str | None = None,
    entry_hash: str | None = None,
    after_state: dict[str, object] | None = None,
) -> AuditEvent:
    return AuditEvent(
        id=event_id,
        engagement_id=engagement_id,
        actor_type=ActorType.HUMAN,
        actor_id="user-1",
        action=action,
        subject_type="finding",
        subject_id="finding-1",
        before_state={"status": "draft"},
        after_state=after_state if after_state is not None else {"status": "confirmed"},
        occurred_at=occurred_at,
        prev_hash=prev_hash,
        entry_hash=entry_hash,
    )


def _chain(event: AuditEvent, prev_hash: str) -> AuditEvent:
    """Returns ``event`` with its chain fields filled, as the repository
    would store it."""
    entry_hash = compute_entry_hash(
        prev_hash=prev_hash,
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
    return dataclasses.replace(event, prev_hash=prev_hash, entry_hash=entry_hash)


def _chained_events(count: int = 3) -> list[AuditEvent]:
    events: list[AuditEvent] = []
    prev = GENESIS_PREV_HASH
    base = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    for index in range(count):
        event = _event(
            f"event-{index + 1}",
            action="finding.confirmed",
            occurred_at=base + timedelta(minutes=index),
            after_state={"status": "confirmed", "n": index},
        )
        chained = _chain(event, prev)
        prev = chained.entry_hash or GENESIS_PREV_HASH
        events.append(chained)
    return events


class FakeChainingRepository:
    """In-memory stand-in for the real repository: chains on create exactly
    the way ``PostgresAuditEventRepository.create`` does."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []
        self._latest: dict[str, str] = {}

    async def create(self, event: AuditEvent) -> AuditEvent:
        prev = self._latest.get(event.engagement_id, GENESIS_PREV_HASH)
        chained = _chain(event, prev)
        self.events.append(chained)
        assert chained.entry_hash is not None
        self._latest[event.engagement_id] = chained.entry_hash
        return chained

    async def list_for_engagement(
        self,
        engagement_id: str,
        *,
        action: str | None = None,
        actor_id: str | None = None,
        subject_type: str | None = None,
        limit: int = 200,
    ) -> list[AuditEvent]:
        events = [e for e in self.events if e.engagement_id == engagement_id]
        events.sort(key=lambda e: (e.occurred_at, e.id), reverse=True)
        return events[:limit]

    async def list_for_verification(self, engagement_id: str) -> list[AuditEvent]:
        events = [e for e in self.events if e.engagement_id == engagement_id]
        events.sort(key=lambda e: (e.occurred_at, e.id))
        return events


class FakeRetentionRepository:
    def __init__(self) -> None:
        self.settings: dict[str, tuple[int, str]] = {}

    async def get(self, engagement_id: str) -> RetentionSetting | None:
        stored = self.settings.get(engagement_id)
        if stored is None:
            return None
        retain_years, updated_by = stored
        return RetentionSetting(
            engagement_id=engagement_id,
            retain_years=retain_years,
            is_default=False,
            updated_by=updated_by,
            updated_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
        )

    async def set(
        self, *, engagement_id: str, retain_years: int, updated_by: str
    ) -> RetentionSetting:
        self.settings[engagement_id] = (retain_years, updated_by)
        stored = await self.get(engagement_id)
        assert stored is not None
        return stored


def test_compute_entry_hash_is_deterministic_and_content_bound() -> None:
    occurred_at = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    kwargs = {
        "prev_hash": GENESIS_PREV_HASH,
        "engagement_id": "eng-1",
        "actor_type": "human",
        "actor_id": "user-1",
        "action": "finding.confirmed",
        "subject_type": "finding",
        "subject_id": "finding-1",
        "before_state": {"status": "draft"},
        "after_state": {"status": "confirmed"},
        "occurred_at": occurred_at,
    }
    first = compute_entry_hash(**kwargs)
    assert first == compute_entry_hash(**kwargs)
    assert len(first) == 64
    assert compute_entry_hash(**{**kwargs, "action": "finding.rejected"}) != first
    assert compute_entry_hash(**{**kwargs, "prev_hash": "a" * 64}) != first
    assert compute_entry_hash(**{**kwargs, "after_state": {"status": "rejected"}}) != first


def test_verify_chain_intact_for_chained_events() -> None:
    result = verify_chain(_chained_events(3))
    assert result == ChainVerification(intact=True, checked=3, legacy_unhashed=0)


def test_verify_chain_empty_is_intact() -> None:
    result = verify_chain([])
    assert result == ChainVerification(intact=True, checked=0, legacy_unhashed=0)


def test_verify_chain_reports_tampered_entry() -> None:
    events = _chained_events(3)
    tampered = dataclasses.replace(events[1], after_state={"status": "rejected"})
    events[1] = tampered

    result = verify_chain(events)

    assert result.intact is False
    assert result.first_broken_event_id == "event-2"
    assert result.first_broken_reason is not None
    assert "altered" in result.first_broken_reason


def test_verify_chain_reports_removed_entry() -> None:
    events = _chained_events(3)
    del events[1]

    result = verify_chain(events)

    assert result.intact is False
    assert result.first_broken_event_id == "event-3"
    assert "removed" in result.first_broken_reason


def test_verify_chain_counts_legacy_entries_without_calling_them_broken() -> None:
    base = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    legacy = _event("event-legacy", occurred_at=base)
    chained = _chained_events(2)
    # The chained pair starts at the genesis hash even though a legacy row
    # precedes them — the legacy row is not part of the chain.
    events = [legacy] + chained

    result = verify_chain(events)

    assert result.intact is True
    assert result.checked == 2
    assert result.legacy_unhashed == 1


async def test_service_verify_chain_end_to_end_through_chaining_repo() -> None:
    repo = FakeChainingRepository()
    service = AuditTrailService(event_repository=repo)
    for index in range(3):
        await service.record_event(
            engagement_id="eng-1",
            actor_type=ActorType.HUMAN,
            actor_id="user-1",
            action="finding.confirmed",
            subject_type="finding",
            subject_id=f"finding-{index}",
            before_state={"status": "draft"},
            after_state={"status": "confirmed"},
        )

    result = await service.verify_chain("eng-1")

    assert result.intact is True
    assert result.checked == 3
    assert result.legacy_unhashed == 0


async def test_service_verify_chain_is_scoped_per_engagement() -> None:
    repo = FakeChainingRepository()
    service = AuditTrailService(event_repository=repo)
    await service.record_event(
        engagement_id="eng-1",
        actor_type=ActorType.HUMAN,
        actor_id="user-1",
        action="finding.confirmed",
        subject_type="finding",
        subject_id="finding-1",
        before_state=None,
        after_state=None,
    )
    await service.record_event(
        engagement_id="eng-2",
        actor_type=ActorType.HUMAN,
        actor_id="user-1",
        action="finding.confirmed",
        subject_type="finding",
        subject_id="finding-2",
        before_state=None,
        after_state=None,
    )

    assert (await service.verify_chain("eng-1")).checked == 1
    assert (await service.verify_chain("eng-2")).checked == 1


async def test_retention_defaults_to_seven_years() -> None:
    service = AuditTrailService(
        event_repository=FakeChainingRepository(),
        retention_repository=FakeRetentionRepository(),
    )

    setting = await service.get_retention("eng-1")

    assert setting.retain_years == 7
    assert setting.is_default is True


async def test_retention_set_and_get_round_trips() -> None:
    service = AuditTrailService(
        event_repository=FakeChainingRepository(),
        retention_repository=FakeRetentionRepository(),
    )

    setting = await service.set_retention(
        engagement_id="eng-1", retain_years=5, updated_by="user-1"
    )

    assert setting.retain_years == 5
    assert setting.is_default is False
    assert setting.updated_by == "user-1"
    assert (await service.get_retention("eng-1")).retain_years == 5


async def test_retention_rejects_out_of_range_values() -> None:
    service = AuditTrailService(
        event_repository=FakeChainingRepository(),
        retention_repository=FakeRetentionRepository(),
    )
    for bad_value in (0, 11, -1):
        with pytest.raises(ValidationError):
            await service.set_retention(
                engagement_id="eng-1", retain_years=bad_value, updated_by="user-1"
            )


async def test_retention_without_repository_raises() -> None:
    service = AuditTrailService(event_repository=FakeChainingRepository())
    with pytest.raises(ValidationError):
        await service.set_retention(engagement_id="eng-1", retain_years=5, updated_by="user-1")


def test_verify_chain_accepts_a_retention_truncation_marker() -> None:
    # Three chained events; the retention job deletes the first two and
    # writes a marker naming the newest deleted entry's hash. The remaining
    # history (last event + marker) verifies intact, with one authorised
    # restart counted — the same gap with no marker is the broken case
    # `test_verify_chain_reports_removed_entry` already covers.
    events = _chained_events(count=3)
    deleted_head_hash = events[1].entry_hash
    assert deleted_head_hash is not None
    marker = _chain(
        _event(
            "marker-1",
            action="audit.retention_truncated",
            occurred_at=datetime(2026, 12, 3, 10, 5, tzinfo=UTC),
            after_state={
                "deleted_count": 2,
                "cutoff": "2019-12-03T10:00:00+00:00",
                "retain_years": 7,
                "deleted_head_hash": deleted_head_hash,
            },
        ),
        events[2].entry_hash or GENESIS_PREV_HASH,
    )
    remaining = [events[2], marker]

    result = verify_chain(remaining)

    assert result.intact is True
    assert result.checked == 2
    assert result.retention_truncated == 1


def test_verify_chain_rejects_a_marker_naming_the_wrong_hash() -> None:
    # A marker that names some other hash does not authorise this gap: the
    # removed entry still reports broken, so a forged or stale marker cannot
    # paper over a deletion.
    events = _chained_events(count=3)
    marker = _chain(
        _event(
            "marker-1",
            action="audit.retention_truncated",
            occurred_at=datetime(2026, 12, 3, 10, 5, tzinfo=UTC),
            after_state={"deleted_count": 2, "deleted_head_hash": "0" * 64},
        ),
        events[2].entry_hash or GENESIS_PREV_HASH,
    )

    result = verify_chain([events[2], marker])

    assert result.intact is False
    assert result.first_broken_event_id == "event-3"


class FakeMaintenanceRepository:
    """In-memory stand-in for the retention job's maintenance port, over
    the same event list the chaining repository writes — delete really
    removes rows, so the service test proves the enforcement flow end to
    end without a database."""

    def __init__(self, events: list[AuditEvent]) -> None:
        self._events = events

    async def list_engagement_ids(self) -> list[str]:
        return sorted({e.engagement_id for e in self._events})

    async def count_older_than(self, engagement_id: str, cutoff: datetime) -> int:
        return len(
            [e for e in self._events if e.engagement_id == engagement_id and e.occurred_at < cutoff]
        )

    async def latest_older_than(self, engagement_id: str, cutoff: datetime) -> AuditEvent | None:
        older = [
            e for e in self._events if e.engagement_id == engagement_id and e.occurred_at < cutoff
        ]
        return max(older, key=lambda e: (e.occurred_at, e.id)) if older else None

    async def latest_hashed_older_than(
        self, engagement_id: str, cutoff: datetime
    ) -> AuditEvent | None:
        older = [
            e
            for e in self._events
            if e.engagement_id == engagement_id
            and e.occurred_at < cutoff
            and e.entry_hash is not None
        ]
        return max(older, key=lambda e: (e.occurred_at, e.id)) if older else None

    async def list_older_than(self, engagement_id: str, cutoff: datetime) -> list[AuditEvent]:
        return sorted(
            [
                e
                for e in self._events
                if e.engagement_id == engagement_id and e.occurred_at < cutoff
            ],
            key=lambda e: (e.occurred_at, e.id),
        )

    async def delete_older_than(self, engagement_id: str, cutoff: datetime) -> int:
        before = len(self._events)
        self._events[:] = [
            e
            for e in self._events
            if not (e.engagement_id == engagement_id and e.occurred_at < cutoff)
        ]
        return before - len(self._events)


async def _seed_old_and_new_events(repo: FakeChainingRepository) -> None:
    old_base = datetime(2015, 6, 1, 10, 0, tzinfo=UTC)
    for index in range(2):
        await repo.create(
            _event(
                f"old-{index + 1}",
                occurred_at=old_base + timedelta(minutes=index),
            )
        )
    await repo.create(
        _event("recent-1", occurred_at=datetime.now(UTC)),
    )


async def test_enforce_retention_dry_run_counts_without_deleting() -> None:
    repo = FakeChainingRepository()
    await _seed_old_and_new_events(repo)
    service = AuditTrailService(
        event_repository=repo,
        retention_repository=FakeRetentionRepository(),
        maintenance_repository=FakeMaintenanceRepository(repo.events),
    )

    result = await service.enforce_retention(engagement_id="eng-1", dry_run=True)

    assert result.expired_count == 2
    assert result.deleted_count == 0
    assert result.truncated is False
    assert len(repo.events) == 3


async def test_enforce_retention_apply_deletes_and_marks_the_chain() -> None:
    repo = FakeChainingRepository()
    await _seed_old_and_new_events(repo)
    service = AuditTrailService(
        event_repository=repo,
        retention_repository=FakeRetentionRepository(),
        maintenance_repository=FakeMaintenanceRepository(repo.events),
    )

    result = await service.enforce_retention(engagement_id="eng-1", dry_run=False)

    assert result.expired_count == 2
    assert result.deleted_count == 2
    assert result.truncated is True
    assert result.retain_years == 7  # the default, no setting stored
    remaining = await service.list_events("eng-1")
    assert len(remaining) == 2  # the recent event + the truncation marker
    assert {e.action for e in remaining} == {
        "finding.confirmed",
        "audit.retention_truncated",
    }
    markers = [e for e in repo.events if e.action == "audit.retention_truncated"]
    assert len(markers) == 1
    assert markers[0].actor_type == ActorType.SYSTEM
    assert markers[0].after_state is not None
    assert markers[0].after_state["deleted_count"] == 2
    assert markers[0].after_state["deleted_head_hash"] is not None
    # The remaining history still verifies intact: the marker authorises
    # the restart into the deleted head hash.
    verification = await service.verify_chain("eng-1")
    assert verification.intact is True
    assert verification.retention_truncated == 1


async def test_enforce_retention_with_nothing_expired_writes_no_marker() -> None:
    repo = FakeChainingRepository()
    await repo.create(_event("recent-1", occurred_at=datetime.now(UTC)))
    service = AuditTrailService(
        event_repository=repo,
        retention_repository=FakeRetentionRepository(),
        maintenance_repository=FakeMaintenanceRepository(repo.events),
    )

    result = await service.enforce_retention(engagement_id="eng-1", dry_run=False)

    assert result.expired_count == 0
    assert result.deleted_count == 0
    assert result.truncated is False
    assert len(repo.events) == 1


async def test_enforce_retention_without_maintenance_repository_raises() -> None:
    service = AuditTrailService(
        event_repository=FakeChainingRepository(),
        retention_repository=FakeRetentionRepository(),
    )
    with pytest.raises(ValidationError):
        await service.enforce_retention(engagement_id="eng-1", dry_run=True)
