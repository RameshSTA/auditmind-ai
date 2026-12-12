"""Router wiring tests for the agent-run bridge endpoint
(``POST /v1/engagements/{id}/audit-events/agent-run``).

Proves the route exists at the right path, records exactly one fixed
``agent.run_completed`` event (actor ``agent``, subject ``agent_run``) via
the real ``AuditTrailService`` over a fake repository, and rejects a
non-terminal status instead of recording it. The orchestrator side of the
bridge (when the call fires, best-effort behaviour) is covered in the
agent service's ``test_orchestrator.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

from auditmind_api.audit_trail.application.services import AuditTrailService
from auditmind_api.audit_trail.domain.entities import AuditEvent
from auditmind_api.audit_trail.interface.dependencies import get_audit_trail_service
from auditmind_api.audit_trail.interface.router import router as audit_trail_router
from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    User,
)
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    get_identity_service,
)
from auditmind_api.shared.errors import (
    AuditMindError,
    AuthorizationError,
    auditmind_error_handler,
)


class FakeAuditEventRepository:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def create(self, event: AuditEvent) -> AuditEvent:
        self.events.append(event)
        return event

    async def list_for_engagement(
        self,
        engagement_id: str,
        *,
        action: str | None = None,
        actor_id: str | None = None,
        subject_type: str | None = None,
        limit: int = 200,
    ) -> list[AuditEvent]:
        return [e for e in self.events if e.engagement_id == engagement_id][:limit]

    async def list_for_verification(self, engagement_id: str) -> list[AuditEvent]:
        return [e for e in self.events if e.engagement_id == engagement_id]


class FakeIdentityService:
    def __init__(self, role: EngagementRole = EngagementRole.AUDITOR) -> None:
        self._role = role

    async def require_membership(
        self, *, user_id: str, engagement_id: str, allowed_roles: object = None
    ) -> EngagementMembership:
        # Enforce the role gate like the real service: a CAE (or any role
        # outside the run-starting roles) may not record a run outcome.
        if allowed_roles is not None and self._role not in allowed_roles:
            raise AuthorizationError("Role may not record agent-run outcomes.")
        return EngagementMembership(
            engagement_id=engagement_id,
            user_id=user_id,
            role=self._role,
            granted_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
        )


async def _fake_db_user() -> User:
    return User(
        id="user-1",
        entra_object_id="entra-1",
        display_name="Test User",
        email="test@example.com",
        created_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
    )


def _make_client(
    role: EngagementRole = EngagementRole.AUDITOR,
) -> tuple[TestClient, FakeAuditEventRepository]:
    repository = FakeAuditEventRepository()
    service = AuditTrailService(event_repository=repository)
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(audit_trail_router)
    app.dependency_overrides[get_audit_trail_service] = lambda: service
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService(role)
    return TestClient(app, raise_server_exceptions=False), repository


def test_agent_run_completed_records_one_fixed_event() -> None:
    client, repository = _make_client()

    response = client.post(
        "/v1/engagements/eng-1/audit-events/agent-run",
        json={"run_id": "run-1", "use_case": "fraud_triage", "status": "completed"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["action"] == "agent.run_completed"
    assert body["actor_type"] == "agent"
    assert body["actor_id"] == "run-1"
    assert body["subject_type"] == "agent_run"
    assert body["subject_id"] == "run-1"
    assert body["after_state"] == {
        "run_id": "run-1",
        "use_case": "fraud_triage",
        "status": "completed",
        "initiated_by": "user-1",
    }
    assert len(repository.events) == 1


def test_agent_run_completed_rejects_cae_caller() -> None:
    # A CAE cannot start a run, so a CAE may not record a run outcome either —
    # the bridge forwards the run initiator's token, and the initiator is
    # always Auditor / Fraud Analyst / Compliance Manager.
    client, repository = _make_client(role=EngagementRole.CAE)

    response = client.post(
        "/v1/engagements/eng-1/audit-events/agent-run",
        json={"run_id": "run-1", "use_case": "fraud_triage", "status": "completed"},
    )

    assert response.status_code == 403
    assert repository.events == []


def test_agent_run_completed_accepts_each_terminal_status() -> None:
    client, repository = _make_client()

    for status in ("cannot_conclude", "halted", "failed"):
        response = client.post(
            "/v1/engagements/eng-1/audit-events/agent-run",
            json={"run_id": f"run-{status}", "use_case": "control_test", "status": status},
        )
        assert response.status_code == 201, status

    assert len(repository.events) == 3


def test_agent_run_killed_records_run_killed_action() -> None:
    client, repository = _make_client()

    response = client.post(
        "/v1/engagements/eng-1/audit-events/agent-run",
        json={"run_id": "run-killed", "use_case": "fraud_triage", "status": "killed"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["action"] == "agent.run_killed"
    assert body["after_state"] == {
        "run_id": "run-killed",
        "use_case": "fraud_triage",
        "status": "killed",
        "initiated_by": "user-1",
    }
    assert len(repository.events) == 1


def test_agent_run_completed_rejects_non_terminal_status() -> None:
    client, repository = _make_client()

    response = client.post(
        "/v1/engagements/eng-1/audit-events/agent-run",
        json={
            "run_id": "run-1",
            "use_case": "fraud_triage",
            "status": "awaiting_human_review",
        },
    )

    assert response.status_code == 422
    assert repository.events == []
