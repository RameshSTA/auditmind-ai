"""``AUDITMIND_SELF_SIGNUP_ENABLED=false`` closes public registration with a 403 before any
account work happens (a private deployment must not let anyone who finds the URL join)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from auditmind_api.identity.interface.dependencies import get_identity_service
from auditmind_api.identity.interface.router import router
from auditmind_api.shared.errors import (
    AuditMindError,
    auditmind_error_handler,
    unhandled_exception_handler,
)
from auditmind_api.shared.settings import Settings, get_settings


class _ExplodingService:
    """Any call proves registration work started — it must not, when signup is closed."""

    async def register(self, **_: Any) -> Any:
        raise AssertionError("register() must not be reached when signup is disabled")


def _client(*, enabled: bool) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, unhandled_exception_handler)
    app.include_router(router)
    app.dependency_overrides[get_settings] = lambda: Settings(self_signup_enabled=enabled)
    app.dependency_overrides[get_identity_service] = lambda: _ExplodingService()
    return TestClient(app, raise_server_exceptions=False)


_BODY = {
    "email": "someone@example.com",
    "password": "correct-horse-battery-9",
    "display_name": "Someone",
    "role": "Auditor",
}


def test_register_is_forbidden_when_self_signup_is_disabled() -> None:
    response = _client(enabled=False).post("/v1/auth/register", json=_BODY)

    assert response.status_code == 403
    assert "disabled" in response.json()["detail"]


def test_register_reaches_the_service_when_self_signup_is_enabled() -> None:
    response = _client(enabled=True).post("/v1/auth/register", json=_BODY)

    # The exploding stub fires => the gate let the request through to the account logic.
    assert response.status_code == 500
