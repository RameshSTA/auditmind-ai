"""Unit tests for the background embedding-job runner's session mechanics.

The runner's whole job is to *not* reuse the request's session (which is closed once the
202 is sent): it must open a fresh session, re-bind the RLS user context, run the job
through a service built on that fresh session, and commit the outcome — including the
``failed`` status when the job itself errors. These tests drive that with fakes by
monkeypatching the dependencies module's own factory/builder names, so no database and
no embedding model are involved.
"""

from __future__ import annotations

import importlib.util
import sys
from types import ModuleType
from typing import Any

import pytest

# Importing the retrieval dependencies module pulls in the real BGE-M3 generator, which
# imports ``sentence_transformers`` (torch). The light test venv deliberately has no
# torch, so stub just that import when the real package is absent; when it is installed
# (CI / full deps) the real module is used and nothing is stubbed. Same prologue as
# test_retrieval_router.py.
# pragma: no cover - light venv (the find_spec call below is the light-venv branch)
if "sentence_transformers" not in sys.modules and importlib.util.find_spec(
    "sentence_transformers"
) is None:
    _stub = ModuleType("sentence_transformers")

    class _StubSentenceTransformer:
        pass

    _stub.SentenceTransformer = _StubSentenceTransformer  # type: ignore[attr-defined]
    sys.modules["sentence_transformers"] = _stub

from auditmind_api.retrieval.interface import dependencies as dependencies_module


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0
        self.closed = False

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.closed = True

    async def commit(self) -> None:
        self.commits += 1


class FakeSessionFactory:
    def __init__(self, session: FakeSession) -> None:
        self.session = session
        self.opened = 0

    def __call__(self) -> FakeSession:
        self.opened += 1
        return self.session


class FakeService:
    def __init__(self, *, fail_with: Exception | None = None) -> None:
        self.fail_with = fail_with
        self.ran: list[dict[str, str]] = []

    async def run_embedding_job(
        self, *, job_id: str, engagement_id: str, document_id: str
    ) -> None:
        self.ran.append(
            {"job_id": job_id, "engagement_id": engagement_id, "document_id": document_id}
        )
        if self.fail_with is not None:
            raise self.fail_with


@pytest.fixture
def _patched_runner(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    session = FakeSession()
    factory = FakeSessionFactory(session)
    service = FakeService()
    rls_calls: list[str] = []

    async def _fake_set_rls(session_arg: Any, *, user_id: str) -> None:
        rls_calls.append(user_id)

    monkeypatch.setattr(dependencies_module, "get_session_factory", lambda: factory)
    monkeypatch.setattr(dependencies_module, "set_rls_user_context", _fake_set_rls)
    monkeypatch.setattr(
        dependencies_module, "build_retrieval_service", lambda s, g: service
    )
    monkeypatch.setattr(dependencies_module, "get_embedding_generator", lambda: object())
    return {
        "session": session,
        "factory": factory,
        "service": service,
        "rls_calls": rls_calls,
    }


async def test_runner_uses_a_fresh_session_with_the_callers_rls_context(
    _patched_runner: dict[str, Any],
) -> None:
    await dependencies_module.run_embedding_job_in_background(
        job_id="job-1",
        engagement_id="eng-1",
        document_id="doc-1",
        user_id="user-9",
    )

    assert _patched_runner["factory"].opened == 1
    assert _patched_runner["rls_calls"] == ["user-9"]
    assert _patched_runner["service"].ran == [
        {"job_id": "job-1", "engagement_id": "eng-1", "document_id": "doc-1"}
    ]
    assert _patched_runner["session"].commits == 1
    assert _patched_runner["session"].closed is True


async def test_runner_commits_and_swallows_a_failed_job(
    _patched_runner: dict[str, Any],
) -> None:
    """A job that fails mid-run must not raise out of the background task (which would only
    add a server traceback for a failure the job row already records) — and the session
    must still be committed, otherwise the FAILED status the service recorded is rolled
    back and the job looks merely "pending" forever."""
    _patched_runner["service"].fail_with = RuntimeError("embedding model failed")

    # Must not raise.
    await dependencies_module.run_embedding_job_in_background(
        job_id="job-1",
        engagement_id="eng-1",
        document_id="doc-1",
        user_id="user-9",
    )

    assert _patched_runner["service"].ran != []
    assert _patched_runner["session"].commits == 1


async def test_runner_binds_the_rls_context_of_the_user_who_started_the_job(
    _patched_runner: dict[str, Any],
) -> None:
    await dependencies_module.run_embedding_job_in_background(
        job_id="job-1",
        engagement_id="eng-1",
        document_id="doc-1",
        user_id="a-different-user",
    )

    assert _patched_runner["rls_calls"] == ["a-different-user"]
