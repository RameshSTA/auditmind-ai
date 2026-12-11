"""HTTP tests for the per-model eval reporting endpoint — no database, no network.

The eval-run service runs over the in-memory fake repository from
``tests/unit/test_eval_runs.py``, seeded with runs under two model aliases. What is real here
is the HTTP surface: the by-model aggregation the A/B comparison UI reads.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi.testclient import TestClient

from agent_orchestrator.application.eval_service import EvalRunService
from agent_orchestrator.domain.entities import EvalRun
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_eval_run_service,
)
from agent_orchestrator.main import create_app
from agent_orchestrator.shared.auth import AuthenticatedUser, get_current_user
from agent_orchestrator.shared.database import get_db_session
from tests.unit.test_eval_runs import FakeEvalRunRepository


class _FakeScalarResult:
    def __init__(self, value: str | None) -> None:
        self._value = value

    def scalar_one_or_none(self) -> str | None:
        return self._value


class _FakeSession:
    """Minimal stand-in for the session ``require_engagement_member`` queries — membership
    check only, returning the Auditor role for every engagement."""

    async def execute(self, statement: object, params: object = None) -> _FakeScalarResult:
        return _FakeScalarResult("Auditor")


async def _fake_db_session() -> AsyncIterator[_FakeSession]:
    yield _FakeSession()


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    repository = FakeEvalRunRepository()
    # Two measured runs under audit-primary, one under audit-cheap — the A/B comparison.
    asyncio.run(
        repository.create(
            EvalRun(
                id="",
                engagement_id="e1",
                status="completed",
                case_count=8,
                pass_count=8,
                aggregate={
                    "citation_precision": 0.9,
                    "citation_recall": 0.8,
                    "abstention_rate": 1.0,
                    "cost_per_task_usd": 0.01,
                    "latency_p50_ms": 100.0,
                    "latency_p95_ms": 200.0,
                },
                model_alias="audit-primary",
            )
        )
    )
    asyncio.run(
        repository.create(
            EvalRun(
                id="",
                engagement_id="e1",
                status="completed",
                case_count=8,
                pass_count=6,
                aggregate={
                    "citation_precision": 0.7,
                    "citation_recall": 0.6,
                    "abstention_rate": 0.5,
                    "cost_per_task_usd": 0.001,
                    "latency_p50_ms": 50.0,
                    "latency_p95_ms": 90.0,
                },
                model_alias="audit-cheap",
            )
        )
    )
    service = EvalRunService(repository=repository)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        subject="entra-1", roles=frozenset({"Auditor"}), tenant_id="tenant-1"
    )
    app.dependency_overrides[get_current_db_user_id] = lambda: "user-1"
    app.dependency_overrides[get_db_session] = _fake_db_session
    app.dependency_overrides[get_eval_run_service] = lambda: service
    with TestClient(app) as test_client:
        yield test_client


def test_by_model_reports_per_model_rows(client: TestClient) -> None:
    response = client.get("/v1/engagements/e1/evals/by-model")
    assert response.status_code == 200
    rows = response.json()
    assert [row["model_alias"] for row in rows] == ["audit-cheap", "audit-primary"]
    primary = rows[1]
    assert primary["pass_rate"] == 1.0
    assert primary["citation_precision"] == 0.9
    assert primary["abstention_rate"] == 1.0
    assert primary["mean_cost_per_task_usd"] == 0.01
    cheap = rows[0]
    assert cheap["pass_rate"] == 0.75
    assert cheap["mean_cost_per_task_usd"] == 0.001
