"""The queue-backed path for embedding jobs: backend switch, enqueue payload, worker handler."""

from __future__ import annotations

import importlib.util
import sys
from types import ModuleType
from typing import Any

import pytest

# The retrieval dependencies import the BGE-M3 generator, which imports sentence_transformers
# (torch). Stub it only when the package is absent, same as the other retrieval tests.
if (
    "sentence_transformers" not in sys.modules
    and importlib.util.find_spec("sentence_transformers") is None
):
    _stub = ModuleType("sentence_transformers")

    class _StubSentenceTransformer:
        pass

    _stub.SentenceTransformer = _StubSentenceTransformer  # type: ignore[attr-defined]
    sys.modules["sentence_transformers"] = _stub

import auditmind_api.retrieval.interface.dependencies as deps  # noqa: E402
import auditmind_api.shared.jobs as jobs_module  # noqa: E402
from auditmind_api.shared.jobs import InMemoryJobQueue, Job, PermanentJobError
from auditmind_api.shared.settings import get_settings  # noqa: E402


def _job(payload: dict[str, Any]) -> Job:
    return Job("j1", "embedding", payload, 1, 3)


def test_default_backend_runs_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUDITMIND_JOB_BACKEND", raising=False)
    get_settings.cache_clear()
    assert deps.get_embedding_job_background_runner() is deps.run_embedding_job_in_background


def test_queue_backend_uses_the_enqueuing_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUDITMIND_JOB_BACKEND", "queue")
    get_settings.cache_clear()
    try:
        assert deps.get_embedding_job_background_runner() is deps.enqueue_embedding_job
    finally:
        monkeypatch.delenv("AUDITMIND_JOB_BACKEND")
        get_settings.cache_clear()


async def test_enqueue_records_the_payload_and_dedupes(monkeypatch: pytest.MonkeyPatch) -> None:
    queue = InMemoryJobQueue()
    monkeypatch.setattr(jobs_module, "get_job_queue", lambda: queue)
    kwargs = {"job_id": "e1", "engagement_id": "eng", "document_id": "doc", "user_id": "u"}
    await deps.enqueue_embedding_job(**kwargs)
    await deps.enqueue_embedding_job(**kwargs)  # retry click while still queued
    rows = list(queue.rows.values())
    assert len(rows) == 1 and rows[0].queue == deps.EMBEDDING_QUEUE
    assert rows[0].payload == kwargs


async def test_handler_runs_the_embedding_job(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    async def fake_run(**kwargs: str) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(deps, "run_embedding_job_in_background", fake_run)
    payload = {"job_id": "e1", "engagement_id": "eng", "document_id": "doc", "user_id": "u"}
    await deps.handle_embedding_queue_job(_job(payload))
    assert seen == payload


async def test_handler_treats_a_bad_payload_as_permanent() -> None:
    with pytest.raises(PermanentJobError):
        await deps.handle_embedding_queue_job(_job({"job_id": "e1"}))
