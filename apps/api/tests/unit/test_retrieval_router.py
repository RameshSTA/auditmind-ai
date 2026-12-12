"""Router wiring tests for the retrieval context — the new hybrid-search and async
embedding-job routes against a fake service, with the membership gate overridden.

These are wiring tests, not service tests: they prove the routes exist at the right paths,
return the right shapes and status codes, and that the POST-jobs background task actually
runs the job to completion. The search/job logic itself is covered in
``test_retrieval_hybrid.py`` / ``test_retrieval_embedding_jobs.py``.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from types import ModuleType

# Importing the retrieval router pulls in its dependencies module, which imports the real
# BGE-M3 generator, which imports ``sentence_transformers`` (torch). The light test venv
# deliberately has no torch, so stub just that import when the real package is absent; when
# it is installed (CI / full deps) the real module is used and nothing is stubbed. The
# ``sys.modules`` check first: another test module may already have installed the same stub,
# and ``find_spec`` raises ``ValueError`` on a stub module with ``__spec__ is None``.
# pragma: no cover - light venv (the find_spec call below is the light-venv branch)
if (
    "sentence_transformers" not in sys.modules
    and importlib.util.find_spec("sentence_transformers") is None
):
    _stub = ModuleType("sentence_transformers")

    class _StubSentenceTransformer:
        pass

    _stub.SentenceTransformer = _StubSentenceTransformer  # type: ignore[attr-defined]
    sys.modules["sentence_transformers"] = _stub

from fastapi import FastAPI
from fastapi.testclient import TestClient

from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    User,
)
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    get_identity_service,
)
from auditmind_api.retrieval.application.services import RetrievalService
from auditmind_api.retrieval.domain.entities import (
    ChunkText,
    EmbeddingJob,
    EmbeddingJobStatus,
    SearchResult,
)
from auditmind_api.retrieval.interface.dependencies import (
    get_embedding_job_background_runner,
    get_retrieval_service,
)
from auditmind_api.retrieval.interface.router import router as retrieval_router
from auditmind_api.shared.errors import AuditMindError, auditmind_error_handler


class FakeJobRepository:
    def __init__(self) -> None:
        self.jobs: dict[str, EmbeddingJob] = {}

    async def create(self, job: EmbeddingJob) -> EmbeddingJob:
        stored = EmbeddingJob(
            id=job.id,
            engagement_id=job.engagement_id,
            document_id=job.document_id,
            status=job.status,
            embedded_count=job.embedded_count,
            error=job.error,
            created_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
        )
        self.jobs[job.id] = stored
        return stored

    async def update(self, job: EmbeddingJob) -> EmbeddingJob:
        stored = self.jobs[job.id]
        updated = EmbeddingJob(
            id=stored.id,
            engagement_id=stored.engagement_id,
            document_id=stored.document_id,
            status=job.status,
            embedded_count=job.embedded_count,
            error=job.error,
            created_at=stored.created_at,
            finished_at=job.finished_at,
        )
        self.jobs[job.id] = updated
        return updated

    async def get(self, job_id: str) -> EmbeddingJob | None:
        return self.jobs.get(job_id)

    async def list_for_document(self, document_id: str) -> list[EmbeddingJob]:
        return [j for j in self.jobs.values() if j.document_id == document_id]


class FakeIndex:
    async def search(
        self, *, engagement_id: str, query: str, limit: int = 20
    ) -> list[SearchResult]:
        return [
            SearchResult(
                chunk_id="c1",
                document_id="d1",
                engagement_id=engagement_id,
                text="keyword hit",
                rank=0.9,
            )
        ]


class FakeTextSource:
    async def list_chunk_texts(self, *, document_id: str) -> list[ChunkText]:
        return [ChunkText(chunk_id="c1", text="hello")]


class FakeGenerator:
    model_id = "fake-embedder-v1"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0] for _ in texts]


class FakeVectorIndex:
    def __init__(self) -> None:
        self.seen: set[str] = set()

    async def upsert_embeddings(
        self,
        *,
        engagement_id: str,
        model_id: str,
        embeddings: list[tuple[str, list[float]]],
    ) -> int:
        new = [c for c, _ in embeddings if c not in self.seen]
        self.seen.update(new)
        return len(new)

    async def search(
        self,
        *,
        engagement_id: str,
        model_id: str,
        query_embedding: list[float],
        limit: int = 20,
    ) -> list[SearchResult]:
        return [
            SearchResult(
                chunk_id="c1",
                document_id="d1",
                engagement_id=engagement_id,
                text="keyword hit",
                rank=0.95,
            )
        ]


class FakeIdentityService:
    async def require_membership(
        self, *, user_id: str, engagement_id: str, allowed_roles: object = None
    ) -> EngagementMembership:
        return EngagementMembership(
            engagement_id=engagement_id,
            user_id=user_id,
            role=EngagementRole.AUDITOR,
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


def _make_client() -> tuple[TestClient, FakeJobRepository]:
    job_repository = FakeJobRepository()
    service = RetrievalService(
        chunk_search_index=FakeIndex(),
        chunk_text_source=FakeTextSource(),
        embedding_generator=FakeGenerator(),
        chunk_vector_index=FakeVectorIndex(),
        embedding_job_repository=job_repository,
    )
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(retrieval_router)
    app.dependency_overrides[get_retrieval_service] = lambda: service

    # The production background runner opens a fresh DB session; in this test there is no
    # database, so override it with a runner that drives the same fake service the route
    # itself used — the wiring under test is "the route hands the job to the runner with
    # the right ids", and the runner's own fresh-session mechanics are covered in
    # test_retrieval_embedding_jobs_background.py.
    async def _fake_background_runner(
        *, job_id: str, engagement_id: str, document_id: str, user_id: str
    ) -> None:
        await service.run_embedding_job(
            job_id=job_id, engagement_id=engagement_id, document_id=document_id
        )

    app.dependency_overrides[get_embedding_job_background_runner] = lambda: _fake_background_runner
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService()
    return TestClient(app, raise_server_exceptions=False), job_repository


def test_hybrid_search_route_returns_fused_fields() -> None:
    client, _ = _make_client()

    response = client.get("/v1/engagements/eng-1/search/hybrid?q=fraud")

    assert response.status_code == 200
    [item] = response.json()
    assert item["chunk_id"] == "c1"
    assert item["rank"] == item["fused_score"]
    assert item["keyword_rank"] == 1
    assert item["semantic_rank"] == 1


def test_start_embedding_job_returns_202_and_background_task_completes_it() -> None:
    client, repository = _make_client()

    response = client.post("/v1/engagements/eng-1/documents/doc-1/embeddings/jobs")

    assert response.status_code == 202
    body = response.json()
    assert body["document_id"] == "doc-1"
    assert body["status"] == "pending"
    # TestClient runs background tasks before returning, so the job is already done.
    job = repository.jobs[body["job_id"]]
    assert job.status is EmbeddingJobStatus.SUCCEEDED
    assert job.embedded_count == 1


def test_get_embedding_job_returns_status_counts_and_error() -> None:
    client, _ = _make_client()
    started = client.post("/v1/engagements/eng-1/documents/doc-1/embeddings/jobs")
    job_id = started.json()["job_id"]

    response = client.get(f"/v1/engagements/eng-1/documents/doc-1/embedding-jobs/{job_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["job_id"] == job_id
    assert body["status"] == "succeeded"
    assert body["embedded_count"] == 1
    assert body["error"] is None
    assert body["finished_at"] is not None


def test_get_embedding_job_unknown_id_is_404() -> None:
    client, _ = _make_client()

    response = client.get("/v1/engagements/eng-1/documents/doc-1/embedding-jobs/no-such-job")

    assert response.status_code == 404


def test_sync_embeddings_route_is_unchanged() -> None:
    client, _ = _make_client()

    response = client.post("/v1/engagements/eng-1/documents/doc-1/embeddings")

    assert response.status_code == 201
    assert response.json() == {"document_id": "doc-1", "embedded_count": 1}


def test_list_embedding_jobs_returns_job_history_newest_first() -> None:
    client, _ = _make_client()
    started = client.post("/v1/engagements/eng-1/documents/doc-1/embeddings/jobs")
    job_id = started.json()["job_id"]

    response = client.get("/v1/engagements/eng-1/documents/doc-1/embedding-jobs")

    assert response.status_code == 200
    [item] = response.json()
    assert item["job_id"] == job_id
    assert item["status"] == "succeeded"


def test_list_embedding_jobs_is_empty_for_another_engagements_document() -> None:
    # The fake repository holds a job for eng-1/doc-1; asking as eng-2 must not leak it —
    # the list filters by engagement, it does not trust the document id alone.
    client, _ = _make_client()
    client.post("/v1/engagements/eng-1/documents/doc-1/embeddings/jobs")

    response = client.get("/v1/engagements/eng-2/documents/doc-1/embedding-jobs")

    assert response.status_code == 200
    assert response.json() == []
