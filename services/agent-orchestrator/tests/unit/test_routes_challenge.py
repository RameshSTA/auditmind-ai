"""HTTP tests for the second-model challenge endpoints — no database, no network, no model.

What is real here is the HTTP surface: the 201 challenge response (challenge
+ adjudication + the explicit routed flag), the GET challenge history, the
422 for a non-high-risk finding, and the kill-switch halt. The model calls
run against the scripted fake from the service unit tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_orchestrator.application.subagents import SubagentService
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_kill_switch_repository,
    get_subagent_service,
    get_usage_service,
)
from agent_orchestrator.main import create_app
from agent_orchestrator.shared.auth import AuthenticatedUser, get_current_user
from agent_orchestrator.shared.database import get_db_session
from tests.unit.test_finding_challenge import (
    _ADJUDICATE_AGREE,
    _AGREE,
    _CHALLENGE,
    _ScriptedLlmClient,
)
from tests.unit.test_routes_vision import _fake_db_session, _FakeKillSwitch
from tests.unit.test_wave5_routes import _RecordingUsageService
from tests.unit.test_wave5_subagents import FakeActivityRepository, FakeTraceRepository

ENGAGEMENT = "e1"
FINDING = "f1"

_BODY: dict[str, Any] = {
    "draft_text": "Duplicate payment of $2,321.70 to Meridian Supplies.",
    "drivers": ["amount $2,321.70 is 5.9× the vendor median"],
    "severity": "high",
    "draft_model_alias": "audit-primary",
}


def _service(*, replies: dict[str, str]) -> SubagentService:
    return SubagentService(
        llm_client=_ScriptedLlmClient(replies=replies),  # type: ignore[arg-type]
        activity_repository=FakeActivityRepository(),
        trace_repository=FakeTraceRepository(),
        valid_aliases=frozenset({"audit-primary", "audit-long-doc", "audit-escalation"}),
    )


_USAGE_SERVICE = _RecordingUsageService()


def _make_client(
    *,
    replies: dict[str, str] | None = None,
    kill_switch_active: bool = False,
) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        subject="entra-1", roles=frozenset({"Auditor"}), tenant_id="tenant-1"
    )
    app.dependency_overrides[get_current_db_user_id] = lambda: "user-1"
    app.dependency_overrides[get_db_session] = _fake_db_session
    service = _service(replies=replies if replies is not None else {"audit-long-doc": _AGREE})
    app.dependency_overrides[get_subagent_service] = lambda: service
    app.dependency_overrides[get_kill_switch_repository] = lambda: _FakeKillSwitch(
        active=kill_switch_active
    )
    app.dependency_overrides[get_usage_service] = lambda: _USAGE_SERVICE
    return TestClient(app)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with _make_client() as test_client:
        yield test_client


def test_agreeing_challenge_returns_201_with_no_adjudication(
    client: TestClient,
) -> None:
    response = client.post(f"/v1/engagements/{ENGAGEMENT}/findings/{FINDING}/challenge", json=_BODY)
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["challenge"]["role"] == "challenger"
    assert data["challenge"]["model_alias"] == "audit-long-doc"
    assert data["challenge"]["verdict"] == "agree"
    assert data["adjudication"] is None
    assert data["routed_to_adjudicator"] is False


def test_disagreement_routes_and_is_listed(client: TestClient) -> None:
    with _make_client(
        replies={"audit-long-doc": _CHALLENGE, "audit-escalation": _ADJUDICATE_AGREE}
    ) as disagreeing:
        response = disagreeing.post(
            f"/v1/engagements/{ENGAGEMENT}/findings/{FINDING}/challenge",
            json=_BODY,
        )
        assert response.status_code == 201, response.text
        data = response.json()
        assert data["challenge"]["verdict"] == "challenge"
        assert data["adjudication"]["role"] == "adjudicator"
        assert data["routed_to_adjudicator"] is True

        listed = disagreeing.get(f"/v1/engagements/{ENGAGEMENT}/findings/{FINDING}/challenges")
        assert listed.status_code == 200
        roles = [row["role"] for row in listed.json()]
        assert roles == ["challenger", "adjudicator"]


def test_medium_severity_challenge_is_rejected(client: TestClient) -> None:
    body = dict(_BODY)
    body["severity"] = "medium"
    response = client.post(f"/v1/engagements/{ENGAGEMENT}/findings/{FINDING}/challenge", json=body)
    assert response.status_code == 422, response.text


def test_kill_switch_halts_the_challenge() -> None:
    with _make_client(kill_switch_active=True) as halted:
        response = halted.post(
            f"/v1/engagements/{ENGAGEMENT}/findings/{FINDING}/challenge",
            json=_BODY,
        )
    assert response.status_code == 503, response.text


def test_challenge_route_flushes_the_request_usage_ledger(
    client: TestClient,
) -> None:
    _USAGE_SERVICE.flushes.clear()
    response = client.post(f"/v1/engagements/{ENGAGEMENT}/findings/{FINDING}/challenge", json=_BODY)
    assert response.status_code == 201, response.text
    assert len(_USAGE_SERVICE.flushes) == 1
    assert _USAGE_SERVICE.flushes[0]["engagement_id"] == ENGAGEMENT
    assert _USAGE_SERVICE.flushes[0]["user_id"] == "user-1"
