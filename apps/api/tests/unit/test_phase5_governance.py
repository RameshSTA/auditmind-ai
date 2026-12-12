"""Unit tests for Phase 5 — governance: engagement-membership management
(add/remove/access-review), report approvals (four-eyes, terminal decisions),
and audit-trail filtering. All against in-memory fakes, no database.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from auditmind_api.identity.application.services import IdentityService
from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    EngagementRosterEntry,
    User,
)
from auditmind_api.reporting.application.services import ReportingService
from auditmind_api.reporting.domain.entities import Report
from auditmind_api.shared.errors import AuthorizationError, NotFoundError, ValidationError

_ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
_OTHER = "22222222-2222-2222-2222-222222222222"
_ACTOR = "33333333-3333-3333-3333-333333333333"
_MEMBER = "44444444-4444-4444-4444-444444444444"
_AUTHOR = "55555555-5555-5555-5555-555555555555"
_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


class FakeAuditRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        self.events.append(dict(kwargs))


# ------------------------------------------------------------- identity fakes


class FakeUserRepository:
    def __init__(self, users: list[User] | None = None) -> None:
        self.users = users or []

    async def get_by_entra_object_id(self, entra_object_id: str) -> User | None:
        return next((u for u in self.users if u.entra_object_id == entra_object_id), None)

    async def get_by_email(self, email: str) -> User | None:
        return next((u for u in self.users if u.email.lower() == email.lower()), None)

    async def create(self, *, entra_object_id: str, display_name: str, email: str) -> User:
        user = User(
            id="99999999-9999-9999-9999-999999999999",
            entra_object_id=entra_object_id,
            display_name=display_name,
            email=email,
            created_at=_NOW,
        )
        self.users.append(user)
        return user


def _user(user_id: str, email: str) -> User:
    return User(
        id=user_id,
        entra_object_id=f"local:{user_id}",
        display_name=email.split("@")[0],
        email=email,
        created_at=_NOW,
    )


class FakeMembershipRepository:
    def __init__(self, memberships: list[EngagementMembership] | None = None) -> None:
        self.memberships: list[EngagementMembership] = memberships or []

    async def get_membership(
        self, *, user_id: str, engagement_id: str
    ) -> EngagementMembership | None:
        return next(
            (
                m
                for m in self.memberships
                if m.user_id == user_id and m.engagement_id == engagement_id
            ),
            None,
        )

    async def add_member(
        self, *, engagement_id: str, user_id: str, role: EngagementRole
    ) -> EngagementMembership:
        created = EngagementMembership(
            user_id=user_id, engagement_id=engagement_id, role=role, granted_at=_NOW
        )
        self.memberships.append(created)
        return created

    async def remove_member(self, *, engagement_id: str, user_id: str) -> None:
        self.memberships = [
            m
            for m in self.memberships
            if not (m.user_id == user_id and m.engagement_id == engagement_id)
        ]

    async def list_for_current_user(self) -> list[EngagementMembership]:
        return list(self.memberships)

    async def list_roster_for_engagement(self, engagement_id: str) -> list[EngagementRosterEntry]:
        return [
            EngagementRosterEntry(
                user_id=m.user_id,
                display_name=m.user_id[:8],
                email=f"{m.user_id[:8]}@example.com",
                role=m.role,
                granted_at=m.granted_at,
            )
            for m in self.memberships
            if m.engagement_id == engagement_id
        ]

    async def list_for_current_user_with_engagement_names(self):  # type: ignore[no-untyped-def]
        return []


def _membership(user_id: str, role: EngagementRole) -> EngagementMembership:
    return EngagementMembership(
        user_id=user_id,
        engagement_id=_ENGAGEMENT,
        role=role,
        granted_at=_NOW,
    )


def _make_identity_service(
    *,
    users: list[User] | None = None,
    memberships: list[EngagementMembership] | None = None,
    audit: FakeAuditRecorder | None = None,
) -> IdentityService:
    return IdentityService(
        user_repository=FakeUserRepository(users),
        membership_repository=FakeMembershipRepository(memberships),
        audit_recorder=audit,
    )


async def test_add_member_resolves_by_email_and_audits() -> None:
    audit = FakeAuditRecorder()
    service = _make_identity_service(
        users=[_user(_MEMBER, "member@example.com")],
        memberships=[_membership(_ACTOR, EngagementRole.COMPLIANCE_MANAGER)],
        audit=audit,
    )
    created = await service.add_engagement_member(
        engagement_id=_ENGAGEMENT,
        email="member@example.com",
        role=EngagementRole.AUDITOR,
        actor_id=_ACTOR,
    )
    assert created.user_id == _MEMBER and created.role == EngagementRole.AUDITOR
    assert audit.events[-1]["action"] == "identity.member_added"


async def test_add_member_rejects_unknown_email_and_existing_member() -> None:
    service = _make_identity_service(
        users=[_user(_MEMBER, "member@example.com")],
        memberships=[
            _membership(_ACTOR, EngagementRole.COMPLIANCE_MANAGER),
            _membership(_MEMBER, EngagementRole.AUDITOR),
        ],
    )
    with pytest.raises(NotFoundError, match="No user with email"):
        await service.add_engagement_member(
            engagement_id=_ENGAGEMENT,
            email="ghost@example.com",
            role=EngagementRole.AUDITOR,
            actor_id=_ACTOR,
        )
    with pytest.raises(ValidationError, match="already a member"):
        await service.add_engagement_member(
            engagement_id=_ENGAGEMENT,
            email="member@example.com",
            role=EngagementRole.CAE,
            actor_id=_ACTOR,
        )


async def test_add_member_admin_grant_needs_admin_actor() -> None:
    """FIX 2: a Compliance Manager / CAE may add members in any other role,
    but granting Admin is privilege escalation — only an actor who already
    holds Admin may grant it. An Admin actor granting Admin succeeds, and
    the grant is audited like any other."""
    audit = FakeAuditRecorder()
    service = _make_identity_service(
        users=[_user(_MEMBER, "member@example.com")],
        memberships=[_membership(_ACTOR, EngagementRole.COMPLIANCE_MANAGER)],
        audit=audit,
    )
    with pytest.raises(AuthorizationError, match="Only an existing Admin"):
        await service.add_engagement_member(
            engagement_id=_ENGAGEMENT,
            email="member@example.com",
            role=EngagementRole.ADMIN,
            actor_id=_ACTOR,
        )
    # No member was created and nothing was audited by the refused grant.
    assert audit.events == []

    admin_service = _make_identity_service(
        users=[_user(_MEMBER, "member@example.com")],
        memberships=[_membership(_ACTOR, EngagementRole.ADMIN)],
        audit=audit,
    )
    created = await admin_service.add_engagement_member(
        engagement_id=_ENGAGEMENT,
        email="member@example.com",
        role=EngagementRole.ADMIN,
        actor_id=_ACTOR,
    )
    assert created.role == EngagementRole.ADMIN
    assert audit.events[-1]["action"] == "identity.member_added"
    assert audit.events[-1]["after_state"] == {
        "email": "member@example.com",
        "role": "Admin",
    }


async def test_cm_insert_path_regression_rls_admin_function() -> None:
    """FIX 1 (service-level half): the broken
    ``current_user_is_engagement_admin`` RLS helper always returned false,
    so at the database a Compliance Manager could never add another member.
    The migration fixes the helper's role literals; this test pins the
    service-level path it blocked — a CM actor adding a member succeeds and
    is audited. No live-Postgres test ran here, so the SQL half is covered
    by ``test_migrations_rls_fixes.py`` instead."""
    audit = FakeAuditRecorder()
    service = _make_identity_service(
        users=[_user(_MEMBER, "member@example.com")],
        memberships=[_membership(_ACTOR, EngagementRole.COMPLIANCE_MANAGER)],
        audit=audit,
    )
    created = await service.add_engagement_member(
        engagement_id=_ENGAGEMENT,
        email="member@example.com",
        role=EngagementRole.CAE,
        actor_id=_ACTOR,
    )
    assert created.user_id == _MEMBER and created.role == EngagementRole.CAE
    assert audit.events[-1]["action"] == "identity.member_added"


async def test_remove_member_guardrails() -> None:
    audit = FakeAuditRecorder()
    service = _make_identity_service(
        memberships=[
            _membership(_ACTOR, EngagementRole.COMPLIANCE_MANAGER),
            _membership(_MEMBER, EngagementRole.AUDITOR),
        ],
        audit=audit,
    )
    with pytest.raises(ValidationError, match="cannot remove yourself"):
        await service.remove_engagement_member(
            engagement_id=_ENGAGEMENT, user_id=_ACTOR, actor_id=_ACTOR
        )
    with pytest.raises(NotFoundError, match="not a member"):
        await service.remove_engagement_member(
            engagement_id=_ENGAGEMENT,
            user_id="66666666-6666-6666-6666-666666666666",
            actor_id=_ACTOR,
        )
    await service.remove_engagement_member(
        engagement_id=_ENGAGEMENT, user_id=_MEMBER, actor_id=_ACTOR
    )
    assert audit.events[-1]["action"] == "identity.member_removed"
    # A roster with exactly one member cannot lose that member — the
    # engagement would be orphaned. (The actor need not be a member here:
    # the route checks the actor's own membership; the service checks the
    # roster size.)
    single_member_service = _make_identity_service(
        memberships=[_membership(_MEMBER, EngagementRole.AUDITOR)],
    )
    with pytest.raises(ValidationError, match="last member"):
        await single_member_service.remove_engagement_member(
            engagement_id=_ENGAGEMENT, user_id=_MEMBER, actor_id=_ACTOR
        )


async def test_access_review_requires_members_and_audits_each() -> None:
    audit = FakeAuditRecorder()
    service = _make_identity_service(
        memberships=[
            _membership(_ACTOR, EngagementRole.COMPLIANCE_MANAGER),
            _membership(_MEMBER, EngagementRole.AUDITOR),
        ],
        audit=audit,
    )
    with pytest.raises(ValidationError, match="at least one member"):
        await service.record_access_review(engagement_id=_ENGAGEMENT, user_ids=[], actor_id=_ACTOR)
    with pytest.raises(NotFoundError, match="not a member"):
        await service.record_access_review(
            engagement_id=_ENGAGEMENT,
            user_ids=["66666666-6666-6666-6666-666666666666"],
            actor_id=_ACTOR,
        )
    reviewed = await service.record_access_review(
        engagement_id=_ENGAGEMENT, user_ids=[_MEMBER], actor_id=_ACTOR
    )
    assert reviewed == [_MEMBER]
    assert audit.events[-1]["action"] == "identity.access_reviewed"


# ------------------------------------------------------------- reporting fakes


class _FakeFindingRepository:
    async def create(self, finding):  # type: ignore[no-untyped-def]
        raise NotImplementedError

    async def get(self, finding_id: str):  # type: ignore[no-untyped-def]
        return None

    async def list_for_engagement(self, engagement_id: str):  # type: ignore[no-untyped-def]
        return []

    async def list_confirmed_for_engagement(self, engagement_id: str):  # type: ignore[no-untyped-def]
        return []

    async def update_disposition(self, **kwargs):  # type: ignore[no-untyped-def]
        raise NotImplementedError


class _FakeEvidenceRepository:
    async def create(self, evidence):  # type: ignore[no-untyped-def]
        raise NotImplementedError

    async def list_for_finding(self, finding_id: str):  # type: ignore[no-untyped-def]
        return []


class _FakeReportRepository:
    def __init__(self, reports: list[Report] | None = None) -> None:
        self.reports: dict[str, Report] = {r.id: r for r in (reports or [])}

    async def create(self, report: Report) -> Report:
        self.reports[report.id] = report
        return report

    async def get(self, report_id: str) -> Report | None:
        return self.reports.get(report_id)

    async def list_for_engagement(self, engagement_id: str) -> list[Report]:
        return [r for r in self.reports.values() if r.engagement_id == engagement_id]

    async def next_version_for_engagement(self, engagement_id: str) -> int:
        return 1

    async def set_exported_uri(self, *, report_id: str, exported_uri: str) -> None:
        return None

    async def set_review(self, *, report_id: str, status: str, reviewed_by: str) -> Report | None:
        existing = self.reports.get(report_id)
        if existing is None:
            return None
        updated = Report(
            id=existing.id,
            engagement_id=existing.engagement_id,
            version=existing.version,
            generated_by=existing.generated_by,
            generated_at=existing.generated_at,
            finding_ids=existing.finding_ids,
            body_markdown=existing.body_markdown,
            exported_uri=existing.exported_uri,
            status=status,
            reviewed_by=reviewed_by,
            reviewed_at=_NOW,
        )
        self.reports[report_id] = updated
        return updated


class _FakeChunkLookup:
    async def get_engagement_id(self, chunk_id: str):  # type: ignore[no-untyped-def]
        return None


class _FakeReportFileStorage:
    async def put(self, **kwargs):  # type: ignore[no-untyped-def]
        return "uri"

    async def get(self, storage_uri: str):  # type: ignore[no-untyped-def]
        return b""


def _report(report_id: str, *, generated_by: str, engagement_id: str = _ENGAGEMENT) -> Report:
    return Report(
        id=report_id,
        engagement_id=engagement_id,
        version=1,
        generated_by=generated_by,
        generated_at=_NOW,
        finding_ids=(),
        body_markdown="# Report",
    )


def _make_reporting_service(
    reports: list[Report] | None = None, audit: FakeAuditRecorder | None = None
) -> ReportingService:
    return ReportingService(
        finding_repository=_FakeFindingRepository(),  # type: ignore[arg-type]
        evidence_repository=_FakeEvidenceRepository(),  # type: ignore[arg-type]
        report_repository=_FakeReportRepository(reports),  # type: ignore[arg-type]
        chunk_lookup=_FakeChunkLookup(),  # type: ignore[arg-type]
        audit_recorder=audit or FakeAuditRecorder(),  # type: ignore[arg-type]
        report_file_storage=_FakeReportFileStorage(),  # type: ignore[arg-type]
    )


async def test_approve_report_by_non_author() -> None:
    audit = FakeAuditRecorder()
    service = _make_reporting_service([_report("r1", generated_by=_AUTHOR)], audit=audit)
    approved = await service.review_report(
        report_id="r1", engagement_id=_ENGAGEMENT, reviewed_by=_ACTOR, approve=True
    )
    assert approved.status == "approved" and approved.reviewed_by == _ACTOR
    assert audit.events[-1]["action"] == "reporting.report_approved"


async def test_reject_report_and_terminal_decision() -> None:
    service = _make_reporting_service([_report("r1", generated_by=_AUTHOR)])
    rejected = await service.review_report(
        report_id="r1", engagement_id=_ENGAGEMENT, reviewed_by=_ACTOR, approve=False
    )
    assert rejected.status == "rejected"
    with pytest.raises(ValidationError, match="already rejected"):
        await service.review_report(
            report_id="r1", engagement_id=_ENGAGEMENT, reviewed_by=_ACTOR, approve=True
        )


async def test_four_eyes_author_cannot_review_own_report() -> None:
    service = _make_reporting_service([_report("r1", generated_by=_AUTHOR)])
    with pytest.raises(ValidationError, match="cannot approve or reject"):
        await service.review_report(
            report_id="r1", engagement_id=_ENGAGEMENT, reviewed_by=_AUTHOR, approve=True
        )


async def test_review_report_cross_engagement_is_not_found() -> None:
    service = _make_reporting_service([_report("r1", generated_by=_AUTHOR, engagement_id=_OTHER)])
    with pytest.raises(NotFoundError):
        await service.review_report(
            report_id="r1", engagement_id=_ENGAGEMENT, reviewed_by=_ACTOR, approve=True
        )
