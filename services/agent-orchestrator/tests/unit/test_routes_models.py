"""HTTP tests for the model registry routes — no database, no network.

Every database- or identity-touching dependency is overridden with a fake (the same
dependency-override mechanism the prompt/eval route suites use): auth resolves to a fixed
Auditor, the registry service runs over the in-memory fake repository from
``tests/unit/test_model_registry.py``. What is real here is the HTTP surface itself — paths,
request/response shapes, status codes, and the 403 on a non-manager role.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from agent_orchestrator.application.model_registry_service import ModelRegistryService
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_gateway_model_ids,
    get_model_registry_service,
)
from agent_orchestrator.main import create_app
from agent_orchestrator.shared.auth import AuthenticatedUser, get_current_user
from tests.unit.test_model_registry import _PASSING_SCORES, FakeRegistryRepository


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    # One shared service instance per test (not a fresh repository per request) — otherwise a
    # version created by one request would be invisible to the next request's list call.
    service = ModelRegistryService(
        repository=FakeRegistryRepository(),
        valid_aliases=frozenset({"audit-primary", "audit-cheap"}),
    )
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        subject="entra-1", roles=frozenset({"Auditor"}), tenant_id="tenant-1"
    )
    app.dependency_overrides[get_current_db_user_id] = lambda: "user-1"
    app.dependency_overrides[get_model_registry_service] = lambda: service
    app.dependency_overrides[get_gateway_model_ids] = lambda: {
        "audit-primary": ["anthropic/claude-sonnet-5-5"],
        "audit-cheap": ["anthropic/claude-haiku-5-5"],
    }
    with TestClient(app) as test_client:
        yield test_client


def _create(client: TestClient, **overrides: object) -> dict[str, object]:
    body = {
        "alias": "audit-primary",
        "vendor_model_id": "anthropic/claude-sonnet-5-5",
        "provider": "anthropic",
    }
    body.update(overrides)
    created = client.post("/v1/models", json=body)
    assert created.status_code == 201, created.text
    data = created.json()
    assert isinstance(data, dict)
    return data


def test_create_lists_and_gets_a_version(client: TestClient) -> None:
    created = _create(client)
    assert created["status"] == "dev"
    assert created["alias_role"] == "challenger"
    assert created["traffic_share"] == 0
    assert created["gateway_match"] is True

    listed = client.get("/v1/models?alias=audit-primary")
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    fetched = client.get(f"/v1/models/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["vendor_model_id"] == "anthropic/claude-sonnet-5-5"


def test_gateway_mismatch_is_visible_not_hidden(client: TestClient) -> None:
    """A version whose pinned id is not a gateway deployment reports gateway_match False —
    registry/gateway drift is shown, never silently accepted."""
    created = _create(client, vendor_model_id="anthropic/claude-sonnet-9-9")
    assert created["gateway_match"] is False


def test_create_rejects_an_alias_the_gateway_does_not_define(client: TestClient) -> None:
    response = client.post(
        "/v1/models",
        json={
            "alias": "no-such-alias",
            "vendor_model_id": "x",
            "provider": "anthropic",
        },
    )
    assert response.status_code == 422


def test_promote_flow_requires_eval_then_succeeds(client: TestClient) -> None:
    created = _create(client)
    version_id = str(created["id"])

    refused = client.post(f"/v1/models/{version_id}/promote", json={})
    assert refused.status_code == 422

    recorded = client.post(
        f"/v1/models/{version_id}/eval",
        json={"eval_run_id": "eval-1", "eval_scores": _PASSING_SCORES},
    )
    assert recorded.status_code == 200
    assert recorded.json()["eval_run_id"] == "eval-1"

    promoted = client.post(f"/v1/models/{version_id}/promote", json={})
    assert promoted.status_code == 200
    assert promoted.json()["alias_role"] == "champion"
    assert promoted.json()["status"] == "prod"
    assert promoted.json()["approver"] == "user-1"


def test_traffic_share_and_resolve(client: TestClient) -> None:
    created = _create(client)
    version_id = str(created["id"])
    client.post(
        f"/v1/models/{version_id}/eval",
        json={"eval_run_id": "eval-1", "eval_scores": _PASSING_SCORES},
    )
    client.post(f"/v1/models/{version_id}/promote", json={})

    challenger = _create(client, vendor_model_id="anthropic/claude-opus-5-5")
    challenger_id = str(challenger["id"])
    client.post(
        f"/v1/models/{challenger_id}/eval",
        json={"eval_run_id": "eval-2", "eval_scores": _PASSING_SCORES},
    )
    staged = client.post(f"/v1/models/{challenger_id}/stage", json={})
    assert staged.status_code == 200
    assert staged.json()["status"] == "staging"
    shared = client.post(f"/v1/models/{challenger_id}/traffic", json={"traffic_share": 100})
    assert shared.status_code == 200
    assert shared.json()["traffic_share"] == 100

    resolved = client.get("/v1/models/audit-primary/resolve?traffic_key=engagement-1")
    assert resolved.status_code == 200
    assert resolved.json()["id"] == challenger_id


def test_rollback_restores_previous_champion(client: TestClient) -> None:
    first = _create(client)
    client.post(
        f"/v1/models/{first['id']}/eval",
        json={"eval_run_id": "eval-1", "eval_scores": _PASSING_SCORES},
    )
    client.post(f"/v1/models/{first['id']}/promote", json={})
    second = _create(client, vendor_model_id="anthropic/claude-opus-5-5")
    client.post(
        f"/v1/models/{second['id']}/eval",
        json={"eval_run_id": "eval-2", "eval_scores": _PASSING_SCORES},
    )
    client.post(f"/v1/models/{second['id']}/promote", json={})

    rolled_back = client.post(f"/v1/models/{second['id']}/rollback", json={})
    assert rolled_back.status_code == 200
    assert rolled_back.json()["id"] == first["id"]
    assert rolled_back.json()["alias_role"] == "champion"


def test_archive_refuses_the_production_champion(client: TestClient) -> None:
    created = _create(client)
    client.post(
        f"/v1/models/{created['id']}/eval",
        json={"eval_run_id": "eval-1", "eval_scores": _PASSING_SCORES},
    )
    client.post(f"/v1/models/{created['id']}/promote", json={})
    refused = client.post(f"/v1/models/{created['id']}/archive", json={})
    assert refused.status_code == 422


def test_non_manager_cannot_write_the_registry(client: TestClient) -> None:
    """A role without Auditor/ComplianceManager gets 403 on registry writes — the same
    governance gate as prompt-version writes."""
    app = client.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        subject="entra-2", roles=frozenset({"FraudAnalyst"}), tenant_id="tenant-1"
    )
    response = client.post(
        "/v1/models",
        json={
            "alias": "audit-primary",
            "vendor_model_id": "x",
            "provider": "anthropic",
        },
    )
    assert response.status_code == 403
