"""HTTP tests for the vision second-read endpoint — no database, no network, no model.

What is real here is the HTTP surface: the Wave 7 contract shape
(``{"second_text", "model_alias"}``), auth + engagement membership, the
503s for a disabled reader and an unconfigured provider, and the 422s for a
request with no page image. The model call itself runs against the same fake
gateway the service unit tests use.
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_orchestrator.application.vision_service import VisionSecondReadService
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_kill_switch_repository,
    get_usage_service,
    get_vision_service,
)
from agent_orchestrator.main import create_app
from agent_orchestrator.shared.auth import AuthenticatedUser, get_current_user
from agent_orchestrator.shared.database import get_db_session
from tests.unit.test_vision_second_read import _IMAGE_B64, _VisionFakeLlmClient

_BODY: dict[str, Any] = {
    "document_id": "d1",
    "engagement_id": "e1",
    "page_number": 1,
    "first_text": "first reading",
    "page_image_base64": _IMAGE_B64,
}


class _FakeScalarResult:
    def __init__(self, value: str | None) -> None:
        self._value = value

    def scalar_one_or_none(self) -> str | None:
        return self._value


class _FakeSession:
    """Membership check only, returning the Auditor role for every engagement."""

    async def execute(self, statement: object, params: object = None) -> _FakeScalarResult:
        return _FakeScalarResult("Auditor")


async def _fake_db_session() -> AsyncIterator[_FakeSession]:
    yield _FakeSession()


class _FakeKillSwitch:
    def __init__(self, *, active: bool = False) -> None:
        self._active = active

    async def is_active(self) -> bool:
        return self._active


class _StubUsageService:
    async def flush(self, ledger: object, **kwargs: object) -> int:
        return 0


def _vision_service(*, enabled: bool = True) -> VisionSecondReadService:
    return VisionSecondReadService(
        llm_client=_VisionFakeLlmClient(  # type: ignore[arg-type]
            outcomes={"audit-long-doc": "second transcription"}
        ),
        enabled=enabled,
        valid_aliases=frozenset({"audit-long-doc", "audit-primary"}),
    )


def _make_client(
    *,
    with_auth: bool = True,
    vision_service: VisionSecondReadService | None = None,
    kill_switch_active: bool = False,
) -> TestClient:
    app = create_app()
    if with_auth:
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            subject="entra-1", roles=frozenset({"Auditor"}), tenant_id="tenant-1"
        )
        app.dependency_overrides[get_current_db_user_id] = lambda: "user-1"
    app.dependency_overrides[get_db_session] = _fake_db_session
    app.dependency_overrides[get_vision_service] = (
        lambda: vision_service if vision_service is not None else _vision_service()
    )
    app.dependency_overrides[get_kill_switch_repository] = lambda: _FakeKillSwitch(
        active=kill_switch_active
    )
    app.dependency_overrides[get_usage_service] = lambda: _StubUsageService()
    return TestClient(app)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with _make_client() as test_client:
        yield test_client


def test_second_read_returns_the_contract_shape(client: TestClient) -> None:
    response = client.post("/v1/vision/second-read", json=_BODY)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "second_text": "second transcription",
        "model_alias": "audit-long-doc",
    }


def test_second_read_requires_auth() -> None:
    with _make_client(with_auth=False) as unauthenticated:
        response = unauthenticated.post("/v1/vision/second-read", json=_BODY)
    assert response.status_code == 401, response.text


def test_second_read_rejects_a_request_with_no_page_image(
    client: TestClient,
) -> None:
    body = dict(_BODY)
    body["page_image_base64"] = None
    response = client.post("/v1/vision/second-read", json=body)
    assert response.status_code == 422, response.text
    assert "page_image_base64 is required" in response.text


def test_second_read_rejects_an_invalid_alias(client: TestClient) -> None:
    body = dict(_BODY)
    body["model_alias"] = "audit-nope"
    response = client.post("/v1/vision/second-read", json=body)
    assert response.status_code == 422, response.text


def test_disabled_reader_serves_503_not_a_reading() -> None:
    with _make_client(vision_service=_vision_service(enabled=False)) as disabled:
        response = disabled.post("/v1/vision/second-read", json=_BODY)
    assert response.status_code == 503, response.text
    assert response.json()["type"].endswith("/vision-not-configured")


def test_kill_switch_halts_the_reading() -> None:
    with _make_client(kill_switch_active=True) as halted:
        response = halted.post("/v1/vision/second-read", json=_BODY)
    assert response.status_code == 503, response.text
    assert "kill-switch" in response.text


def test_second_read_accepts_any_valid_base64_image(client: TestClient) -> None:
    body = dict(_BODY)
    body["page_image_base64"] = base64.b64encode(b"another-page").decode("ascii")
    response = client.post("/v1/vision/second-read", json=body)
    assert response.status_code == 200, response.text
