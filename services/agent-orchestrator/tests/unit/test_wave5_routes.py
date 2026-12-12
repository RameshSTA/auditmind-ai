"""HTTP tests for the Wave 5 routes — no database, no network.

Every database- or identity-touching dependency is overridden with a
fake (the same dependency-override mechanism the prompt/eval/guardrail
route tests use): auth resolves to a fixed Auditor, the Wave 5
services run over the in-memory fake repositories from their
unit-test modules, and the engagement-membership check sees a fake
session returning the Auditor role. What is real here is the HTTP
surface itself — paths, request/response shapes, status codes, and
the 403 on a non-manager role.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi.testclient import TestClient

from agent_orchestrator.application.constitution import ConstitutionService
from agent_orchestrator.application.hooks import HookRunner
from agent_orchestrator.application.reasoning_service import ReasoningService
from agent_orchestrator.application.skills_service import SkillPackService
from agent_orchestrator.application.subagents import SubagentService
from agent_orchestrator.domain.agents import RunStatus
from agent_orchestrator.domain.entities import AgentRun
from agent_orchestrator.interface.dependencies import (
    get_constitution_service,
    get_current_db_user_id,
    get_hook_runner,
    get_reasoning_service,
    get_run_repository,
    get_skill_pack_service,
    get_subagent_service,
    get_usage_service,
    require_experimental_features,
)
from agent_orchestrator.main import create_app
from agent_orchestrator.shared.auth import AuthenticatedUser, get_current_user
from agent_orchestrator.shared.database import get_db_session
from tests.conftest import FakeLlmClient
from tests.unit.test_wave5_reasoning import (
    FakeCompactionRepository,
    FakeTraceRepository,
)
from tests.unit.test_wave5_skills_hooks_constitution import (
    FakeConstitutionRepository,
    FakeSkillInvocationRepository,
    FakeSkillPackRepository,
)

ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
RUN = "22222222-2222-2222-2222-222222222222"


class _FakeScalarResult:
    def __init__(self, value: str | None) -> None:
        self._value = value

    def scalar_one_or_none(self) -> str | None:
        return self._value


class _FakeSession:
    """Minimal stand-in for the session ``require_engagement_member`` queries."""

    async def execute(self, statement: object, params: object = None) -> _FakeScalarResult:
        return _FakeScalarResult("Auditor")


async def _fake_db_session() -> AsyncIterator[_FakeSession]:
    yield _FakeSession()


class _FakeRunRepository:
    async def create_run(self, run: AgentRun) -> AgentRun:
        return run

    async def get_run(self, run_id: str) -> AgentRun | None:
        if run_id != RUN:
            return None
        return AgentRun(
            id=RUN,
            engagement_id=ENGAGEMENT,
            use_case="control_test",
            status=RunStatus.AWAITING_HUMAN_REVIEW,
            initiated_by="user-1",
            task="Investigate",
        )

    async def set_status(self, run_id: str, status: RunStatus) -> None:
        return None

    async def list_runs(self, engagement_id: str) -> list[AgentRun]:
        return []


class _RecordingUsageService:
    """A usage service that records every flush instead of persisting it —
    the compact/subagent routes flush the request ledger, and these tests
    assert the flush happens (with the right engagement and user) rather
    than that any row was written."""

    def __init__(self) -> None:
        self.flushes: list[dict[str, object]] = []

    async def flush(self, ledger: object, **kwargs: object) -> int:
        from agent_orchestrator.domain.usage import UsageLedger

        records = ledger.records if isinstance(ledger, UsageLedger) else ()
        self.flushes.append(
            {
                "engagement_id": kwargs.get("engagement_id"),
                "user_id": kwargs.get("user_id"),
                "records": len(records),
            }
        )
        return len(records)


_USAGE_SERVICE = _RecordingUsageService()


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    reasoning = ReasoningService(
        trace_repository=FakeTraceRepository(),
        compaction_repository=FakeCompactionRepository(),
    )
    # One shared service instance per test (not a fresh repository per
    # request) — otherwise a version created by one request would be
    # invisible to the next request's promote call.
    skill_service = SkillPackService(
        repository=FakeSkillPackRepository(),
        invocation_repository=FakeSkillInvocationRepository(),
    )
    constitution_service = ConstitutionService(repository=FakeConstitutionRepository())
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        subject="entra-1", roles=frozenset({"Auditor"}), tenant_id="tenant-1"
    )
    app.dependency_overrides[get_current_db_user_id] = lambda: "user-1"
    # These routes are hidden by default; this file tests them, so switch the flag on.
    app.dependency_overrides[require_experimental_features] = lambda: None
    app.dependency_overrides[get_db_session] = _fake_db_session
    app.dependency_overrides[get_reasoning_service] = lambda: reasoning
    app.dependency_overrides[get_run_repository] = lambda: _FakeRunRepository()
    app.dependency_overrides[get_subagent_service] = lambda: SubagentService(
        llm_client=FakeLlmClient(
            responses=["VERDICT: AGREE\nCONFIDENCE: 0.9\nExplored: one invoice found."]
        )
    )
    app.dependency_overrides[get_skill_pack_service] = lambda: skill_service
    app.dependency_overrides[get_hook_runner] = lambda: HookRunner()
    app.dependency_overrides[get_constitution_service] = lambda: constitution_service
    app.dependency_overrides[get_usage_service] = lambda: _USAGE_SERVICE
    with TestClient(app) as test_client:
        yield test_client


def _trace_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "step_name": "retrieval",
        "effort": "medium",
        "model_alias": "audit-primary",
        "considered": ["step: retrieval"],
        "ruled_out": [{"claim": "duplicate", "reason": "amounts differ"}],
        "confidence": 0.8,
        "what_would_change": "A second matching invoice.",
        "summary": "The payment matches one invoice only.",
    }
    body.update(overrides)
    return body


def test_record_trace_returns_201_with_structured_fields(client: TestClient) -> None:
    response = client.post(f"/v1/engagements/{ENGAGEMENT}/reasoning/traces", json=_trace_body())
    assert response.status_code == 201
    body = response.json()
    assert body["step_name"] == "retrieval"
    assert body["effort"] == "medium"
    assert body["confidence"] == 0.8
    assert body["abstained"] is False
    assert body["ruled_out"] == [{"claim": "duplicate", "reason": "amounts differ"}]


def test_record_trace_rejects_unknown_effort(client: TestClient) -> None:
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/reasoning/traces",
        json=_trace_body(effort="extreme"),
    )
    assert response.status_code == 422


def test_finding_reasoning_lists_recorded_traces(client: TestClient) -> None:
    finding = "33333333-3333-3333-3333-333333333333"
    empty = client.get(f"/v1/engagements/{ENGAGEMENT}/findings/{finding}/reasoning")
    assert empty.status_code == 200
    assert empty.json() == []
    created = client.post(
        f"/v1/engagements/{ENGAGEMENT}/reasoning/traces",
        json=_trace_body(finding_id=finding),
    )
    assert created.status_code == 201
    listed = client.get(f"/v1/engagements/{ENGAGEMENT}/findings/{finding}/reasoning")
    assert listed.status_code == 200
    assert [t["id"] for t in listed.json()] == [created.json()["id"]]


def test_run_reasoning_404s_for_unknown_run(client: TestClient) -> None:
    response = client.get(
        f"/v1/engagements/{ENGAGEMENT}/agent-runs/00000000-0000-0000-0000-000000000000/reasoning"
    )
    assert response.status_code == 404


def test_compact_run_records_event(client: TestClient) -> None:
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/agent-runs/{RUN}/compact",
        json={
            "steps": [
                {"node_name": "planner", "status": "succeeded", "output_keys": ["plan"]},
                {
                    "node_name": "retrieval",
                    "status": "succeeded",
                    "output_keys": ["evidence"],
                },
            ],
            "tokens_before": 10_000,
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["steps_compacted"] == 2
    assert body["tokens_after"] < body["tokens_before"]
    listed = client.get(f"/v1/engagements/{ENGAGEMENT}/agent-runs/{RUN}/compactions")
    assert listed.status_code == 200
    assert len(listed.json()) == 1


def test_run_explorer_subagent(client: TestClient) -> None:
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/agent-runs/{RUN}/subagents",
        json={
            "role": "explorer",
            "task": "Explore duplicate payments.",
            "evidence": [
                {
                    "chunk_id": "c1",
                    "document_id": "d1",
                    "text": "Invoice INV-10456 for $2,321.70.",
                    "rank": 0.01,
                }
            ],
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["role"] == "explorer"
    assert body["model_alias"] == "audit-cheap"
    assert body["verdict"] == "agree"


def test_adjudicator_subagent_requires_reason(client: TestClient) -> None:
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/agent-runs/{RUN}/subagents",
        json={"role": "adjudicator", "task": "Decide."},
    )
    assert response.status_code == 422


def test_compact_route_flushes_the_request_usage_ledger(client: TestClient) -> None:
    _USAGE_SERVICE.flushes.clear()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/agent-runs/{RUN}/compact",
        json={
            "steps": [
                {"node_name": "planner", "status": "succeeded", "output_keys": ["plan"]},
            ],
            "tokens_before": 10_000,
        },
    )
    assert response.status_code == 201
    assert len(_USAGE_SERVICE.flushes) == 1
    assert _USAGE_SERVICE.flushes[0]["engagement_id"] == ENGAGEMENT
    assert _USAGE_SERVICE.flushes[0]["user_id"] == "user-1"


def test_run_subagent_route_flushes_the_request_usage_ledger(client: TestClient) -> None:
    _USAGE_SERVICE.flushes.clear()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/agent-runs/{RUN}/subagents",
        json={
            "role": "explorer",
            "task": "Explore duplicate payments.",
            "evidence": [
                {
                    "chunk_id": "c1",
                    "document_id": "d1",
                    "text": "Invoice INV-10456 for $2,321.70.",
                    "rank": 0.01,
                }
            ],
        },
    )
    assert response.status_code == 201
    assert len(_USAGE_SERVICE.flushes) == 1
    assert _USAGE_SERVICE.flushes[0]["engagement_id"] == ENGAGEMENT
    assert _USAGE_SERVICE.flushes[0]["user_id"] == "user-1"


def test_skills_library_lists_seeded_packs(client: TestClient) -> None:
    response = client.get("/v1/skills")
    assert response.status_code == 200
    names = {pack["name"] for pack in response.json()}
    assert {
        "journal-entry-testing",
        "revenue-recognition",
        "vendor-payments",
    } <= names


def test_get_skill_returns_seeded_version_one(client: TestClient) -> None:
    response = client.get("/v1/skills/journal-entry-testing")
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 1
    assert body["status"] == "active"
    assert body["steps"]
    assert body["expected_evidence"]


def test_skill_create_and_promote_flow(client: TestClient) -> None:
    create = client.post(
        "/v1/skills",
        json={
            "name": "cash-testing",
            "title": "Cash testing",
            "description": "A new pack.",
            "steps": [{"title": "Count cash", "instruction": "Count it.", "checks": []}],
            "expected_evidence": ["Bank statements"],
        },
    )
    assert create.status_code == 201
    assert create.json()["status"] == "draft"
    pack_id = create.json()["id"]
    promote = client.post(f"/v1/skills/{pack_id}/promote")
    assert promote.status_code == 200
    assert promote.json()["status"] == "active"


def test_skill_invoke_records_version(client: TestClient) -> None:
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/agent-runs/{RUN}/skills/vendor-payments/invoke"
    )
    assert response.status_code == 201
    body = response.json()
    assert body["skill"]["name"] == "vendor-payments"
    assert body["skill"]["version"] == 1
    assert body["invocation"]["skill_version"] == 1
    listed = client.get(f"/v1/engagements/{ENGAGEMENT}/agent-runs/{RUN}/skills")
    assert listed.status_code == 200
    assert len(listed.json()) == 1


def test_hooks_test_blocks_uncited_draft(client: TestClient) -> None:
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/hooks/test",
        json={
            "draft_text": "The vendor is fraudulent and must be reported.",
            "passages": [],
            "action_kind": "draft",
            "confidence": 0.9,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["blocked"] is True
    hooks = {result["hook"]: result for result in body["results"]}
    assert hooks["citation_check"]["passed"] is False


def test_hooks_test_passes_cited_draft(client: TestClient) -> None:
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT}/hooks/test",
        json={
            "draft_text": (
                "Invoice INV-10456 for $2,321.70 from Meridian Supplies "
                "was paid twice [chunk:c1]."
            ),
            "passages": [
                {
                    "chunk_id": "c1",
                    "document_id": "d1",
                    "text": (
                        "Invoice INV-10456 for $2,321.70 from Meridian " "Supplies was paid twice."
                    ),
                    "rank": 0.01,
                }
            ],
            "action_kind": "draft",
            "confidence": 0.9,
        },
    )
    assert response.status_code == 200
    assert response.json()["blocked"] is False


def test_constitution_returns_version_one_fallback(client: TestClient) -> None:
    response = client.get("/v1/constitution")
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 1
    assert "Ground every claim" in body["content"]
    assert "Never fabricate a citation" in body["content"]
    assert body["principles"]


def test_constitution_create_and_promote_flow(client: TestClient) -> None:
    create = client.post(
        "/v1/constitution",
        json={
            "title": "Audit Constitution",
            "content": "Revised principles.",
            "principles": ["Ground every claim"],
        },
    )
    assert create.status_code == 201
    assert create.json()["status"] == "draft"
    version_id = create.json()["id"]
    promote = client.post(f"/v1/constitution/{version_id}/promote")
    assert promote.status_code == 200
    assert promote.json()["status"] == "active"
    active = client.get("/v1/constitution")
    assert active.json()["content"] == "Revised principles."


def test_constitution_write_forbidden_for_non_manager() -> None:
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        subject="entra-1", roles=frozenset({"Viewer"}), tenant_id="tenant-1"
    )
    app.dependency_overrides[get_current_db_user_id] = lambda: "user-1"
    app.dependency_overrides[get_db_session] = _fake_db_session
    app.dependency_overrides[get_constitution_service] = lambda: ConstitutionService(
        repository=FakeConstitutionRepository()
    )
    with TestClient(app) as viewer_client:
        response = viewer_client.post(
            "/v1/constitution",
            json={
                "title": "Audit Constitution",
                "content": "Revised principles.",
                "principles": ["Ground every claim"],
            },
        )
        assert response.status_code == 403
        read = viewer_client.get("/v1/constitution")
        assert read.status_code == 200
