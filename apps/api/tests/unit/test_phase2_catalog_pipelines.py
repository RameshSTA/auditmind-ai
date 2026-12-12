"""Unit tests for Phase 2 — catalog service, pipeline re-run + retention, and the
embedding-job queue + retry. All against in-memory fakes, no database."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from auditmind_api.catalog.application.services import CatalogService
from auditmind_api.catalog.domain.entities import (
    DatasetColumn,
    DatasetMetadata,
    LineageEdge,
    LineageGraph,
    LineageNode,
)
from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.entities import (
    Document,
    DocumentStatus,
    PipelineRun,
    PipelineRunStatus,
)
from auditmind_api.retrieval.application.services import RetrievalService
from auditmind_api.retrieval.domain.entities import (
    ChunkText,
    EmbeddingJob,
    EmbeddingJobStatus,
    SearchResult,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError
from tests.unit.test_ingestion_service import (
    FakeBlobStorage,
    FakeChunkRepository,
    FakeDocumentRepository,
    FakeParserRouter,
)
from tests.unit.test_pipeline_runs import FakePipelineRunRecorder

_ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
_OTHER_ENGAGEMENT = "22222222-2222-2222-2222-222222222222"
_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------- catalog fakes


class FakeCatalogSource:
    def __init__(self) -> None:
        self.counts = {"documents": 2, "transactions": 0, "findings": 1}

    async def dataset_row_count(self, *, engagement_id: str, dataset_key: str) -> int:
        return self.counts[dataset_key]

    async def get_columns(
        self, *, engagement_id: str, dataset_key: str
    ) -> list[DatasetColumn] | None:
        if dataset_key not in self.counts:
            return None
        return [DatasetColumn("id", "uuid", "Row id")]

    async def sample_rows(
        self, *, engagement_id: str, dataset_key: str, limit: int
    ) -> list[dict[str, object]]:
        return [{"id": "row-1"}] if self.counts[dataset_key] else []

    async def status_breakdown(self, *, engagement_id: str, dataset_key: str) -> dict[str, int]:
        return {"parsed": self.counts[dataset_key]} if self.counts[dataset_key] else {}

    async def lineage(
        self, *, engagement_id: str, node_type: str | None, node_id: str | None
    ) -> LineageGraph:
        return LineageGraph(
            nodes=[LineageNode("documents", "dataset", "Documents", 2)],
            edges=[LineageEdge("documents", "chunks", "chunked into", 2)],
        )


class FakeMetadataRepository:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], DatasetMetadata] = {}

    async def get(self, *, engagement_id: str, dataset_key: str) -> DatasetMetadata | None:
        return self.rows.get((engagement_id, dataset_key))

    async def list_for_engagement(self, engagement_id: str) -> list[DatasetMetadata]:
        return [m for (eid, _), m in self.rows.items() if eid == engagement_id]

    async def upsert(self, metadata: DatasetMetadata) -> DatasetMetadata:
        self.rows[(metadata.engagement_id, metadata.dataset_key)] = metadata
        return metadata


def make_catalog_service() -> tuple[CatalogService, FakeMetadataRepository]:
    metadata = FakeMetadataRepository()
    return CatalogService(FakeCatalogSource(), metadata), metadata


async def test_catalog_list_merges_live_counts_with_curation() -> None:
    service, metadata = make_catalog_service()
    metadata.rows[(_ENGAGEMENT, "documents")] = DatasetMetadata(
        id="m1",
        engagement_id=_ENGAGEMENT,
        dataset_key="documents",
        owner="Ramesh",
        description="Evidence",
        tags=["q4"],
    )
    datasets = await service.list_datasets(_ENGAGEMENT)
    assert [d.key for d in datasets] == ["documents", "transactions", "findings"]
    documents = datasets[0]
    assert documents.row_count == 2
    assert documents.owner == "Ramesh"
    assert documents.tags == ["q4"]
    assert datasets[1].row_count == 0
    assert datasets[1].owner is None


async def test_catalog_get_unknown_dataset_404s() -> None:
    service, _ = make_catalog_service()
    with pytest.raises(NotFoundError):
        await service.get_dataset(engagement_id=_ENGAGEMENT, dataset_key="nope")


async def test_catalog_get_dataset_returns_schema_sample_and_breakdown() -> None:
    service, _ = make_catalog_service()
    detail = await service.get_dataset(engagement_id=_ENGAGEMENT, dataset_key="documents")
    assert detail.dataset.row_count == 2
    assert detail.columns[0].name == "id"
    assert detail.sample_rows == [{"id": "row-1"}]
    assert detail.status_breakdown == {"parsed": 2}


async def test_catalog_update_metadata_upserts_and_keeps_omitted_fields() -> None:
    service, _ = make_catalog_service()
    saved = await service.update_metadata(
        engagement_id=_ENGAGEMENT,
        dataset_key="findings",
        owner="Ramesh",
        description=None,
        tags=["final"],
    )
    assert saved.owner == "Ramesh"
    assert saved.tags == ["final"]
    # A second update that only sets the description keeps owner and tags.
    saved = await service.update_metadata(
        engagement_id=_ENGAGEMENT,
        dataset_key="findings",
        owner=None,
        description="Quarterly findings",
        tags=None,
    )
    assert saved.owner == "Ramesh"
    assert saved.description == "Quarterly findings"
    assert saved.tags == ["final"]


async def test_catalog_update_unknown_dataset_404s() -> None:
    service, _ = make_catalog_service()
    with pytest.raises(NotFoundError):
        await service.update_metadata(
            engagement_id=_ENGAGEMENT,
            dataset_key="nope",
            owner="Ramesh",
            description=None,
            tags=None,
        )


async def test_catalog_lineage_rejects_unknown_node_type() -> None:
    service, _ = make_catalog_service()
    with pytest.raises(NotFoundError):
        await service.lineage(engagement_id=_ENGAGEMENT, node_type="chunk", node_id="x")


# ------------------------------------------------------- pipeline rerun + retention


def _failed_document() -> Document:
    return Document(
        id=str(uuid.uuid4()),
        engagement_id=_ENGAGEMENT,
        source_connector="manual_upload",
        original_filename="scan.pdf",
        storage_uri="uri-1",
        sha256_hash="abc",
        mime_type="application/pdf",
        status=DocumentStatus.FAILED,
        ingested_at=_NOW,
        ingested_by="user-1",
    )


def _run(
    *,
    run_id: str,
    status: PipelineRunStatus,
    document_id: str | None = None,
    finished_at: datetime | None = None,
    archived: bool = False,
    engagement_id: str = _ENGAGEMENT,
) -> PipelineRun:
    return PipelineRun(
        id=run_id,
        engagement_id=engagement_id,
        document_id=document_id,
        status=status,
        stage="chunked" if status == PipelineRunStatus.SUCCEEDED else "received",
        rows_in=1,
        rows_deduped=0,
        chunks_created=0,
        started_at=_NOW - timedelta(days=40),
        finished_at=finished_at,
        archived=archived,
    )


def _ingestion_service(
    parser: FakeParserRouter,
) -> tuple[
    IngestionService,
    FakePipelineRunRecorder,
    FakeDocumentRepository,
    FakeChunkRepository,
    FakeBlobStorage,
]:
    documents = FakeDocumentRepository()
    chunks = FakeChunkRepository()
    blob = FakeBlobStorage()
    recorder = FakePipelineRunRecorder()
    service = IngestionService(documents, chunks, blob, parser, pipeline_run_recorder=recorder)
    return service, recorder, documents, chunks, blob


async def test_rerun_of_failed_run_reprocesses_from_stored_blob() -> None:
    # 400 words chunk into exactly 2 chunks (target 375 words per chunk).
    long_text = ("word " * 400).strip()
    parser = FakeParserRouter(text_to_return=long_text, should_fail=True)
    service, recorder, documents, chunks, blob = _ingestion_service(parser)
    # First attempt fails at parse time, leaving a failed run + failed document.
    with pytest.raises(ValueError, match="simulated parsing failure"):
        await service.ingest_document(
            engagement_id=_ENGAGEMENT,
            filename="scan.pdf",
            content=b"%PDF-1.4 fake",
            mime_type="application/pdf",
            ingested_by="user-1",
        )
    failed_run = next(iter(recorder.runs.values()))
    assert failed_run.status == PipelineRunStatus.FAILED
    document = next(iter(documents.documents.values()))
    assert document.status == DocumentStatus.FAILED
    blob.stored[document.storage_uri] = b"%PDF-1.4 fake"

    # Parser fixed: the re-run succeeds through the same parse + chunk step.
    parser.should_fail = False
    new_run, was_rerun = await service.rerun_pipeline_run(
        run_id=failed_run.id, engagement_id=_ENGAGEMENT
    )
    assert was_rerun is True
    assert new_run.id != failed_run.id
    assert new_run.status == PipelineRunStatus.SUCCEEDED
    assert new_run.chunks_created == 2
    assert documents.documents[document.id].status == DocumentStatus.PARSED
    assert len(chunks.chunks) == 2


async def test_rerun_of_succeeded_or_running_run_is_a_noop() -> None:
    parser = FakeParserRouter(text_to_return="Paragraph one.\n\nParagraph two.")
    service, recorder, _, _, _ = _ingestion_service(parser)
    document = await service.ingest_document(
        engagement_id=_ENGAGEMENT,
        filename="a.txt",
        content=b"hello",
        mime_type="text/plain",
        ingested_by="user-1",
    )
    succeeded_run = next(iter(recorder.runs.values()))
    assert succeeded_run.status == PipelineRunStatus.SUCCEEDED
    assert succeeded_run.document_id == document.id
    run, was_rerun = await service.rerun_pipeline_run(
        run_id=succeeded_run.id, engagement_id=_ENGAGEMENT
    )
    assert was_rerun is False
    assert run.id == succeeded_run.id
    assert len(recorder.runs) == 1  # no duplicate run created

    running = _run(run_id="running-1", status=PipelineRunStatus.RUNNING)
    recorder.runs[running.id] = running
    run, was_rerun = await service.rerun_pipeline_run(run_id="running-1", engagement_id=_ENGAGEMENT)
    assert was_rerun is False
    assert run.id == "running-1"


async def test_rerun_of_other_engagement_run_404s() -> None:
    parser = FakeParserRouter()
    service, recorder, _, _, _ = _ingestion_service(parser)
    other = _run(
        run_id="other-1",
        status=PipelineRunStatus.FAILED,
        engagement_id=_OTHER_ENGAGEMENT,
    )
    recorder.runs[other.id] = other
    with pytest.raises(NotFoundError):
        await service.rerun_pipeline_run(run_id="other-1", engagement_id=_ENGAGEMENT)


async def test_retention_archives_old_finished_runs_only() -> None:
    parser = FakeParserRouter()
    service, recorder, _, _, _ = _ingestion_service(parser)
    old_finished = _run(
        run_id="old-1",
        status=PipelineRunStatus.SUCCEEDED,
        finished_at=_NOW - timedelta(days=40),
    )
    old_running = _run(run_id="old-2", status=PipelineRunStatus.RUNNING)
    recent = _run(
        run_id="recent-1",
        status=PipelineRunStatus.SUCCEEDED,
        finished_at=datetime.now(UTC) - timedelta(days=2),
    )
    already_archived = _run(
        run_id="arch-1",
        status=PipelineRunStatus.SUCCEEDED,
        finished_at=_NOW - timedelta(days=40),
        archived=True,
    )
    for run in (old_finished, old_running, recent, already_archived):
        recorder.runs[run.id] = run
    newly_archived, still_visible = await service.apply_retention(
        engagement_id=_ENGAGEMENT, retain_days=30
    )
    assert newly_archived == 1
    assert still_visible == 2  # the running run and the recent run
    assert recorder.runs["old-1"].archived is True
    assert recorder.runs["old-2"].archived is False


async def test_retention_rejects_zero_days() -> None:
    parser = FakeParserRouter()
    service, _, _, _, _ = _ingestion_service(parser)
    with pytest.raises(ValidationError):
        await service.apply_retention(engagement_id=_ENGAGEMENT, retain_days=0)


async def test_list_pipeline_runs_hides_archived_by_default() -> None:
    parser = FakeParserRouter()
    service, recorder, _, _, _ = _ingestion_service(parser)
    recorder.runs["a"] = _run(run_id="a", status=PipelineRunStatus.SUCCEEDED, archived=True)
    recorder.runs["b"] = _run(run_id="b", status=PipelineRunStatus.SUCCEEDED, archived=False)
    assert [r.id for r in await service.list_pipeline_runs(_ENGAGEMENT)] == ["b"]
    assert {r.id for r in await service.list_pipeline_runs(_ENGAGEMENT, include_archived=True)} == {
        "a",
        "b",
    }


# ------------------------------------------------------- embedding queue + retry


class FakeJobRepository:
    def __init__(self) -> None:
        self.jobs: dict[str, EmbeddingJob] = {}

    async def create(self, job: EmbeddingJob) -> EmbeddingJob:
        self.jobs[job.id] = job
        return job

    async def update(self, job: EmbeddingJob) -> EmbeddingJob:
        self.jobs[job.id] = job
        return job

    async def get(self, job_id: str) -> EmbeddingJob | None:
        return self.jobs.get(job_id)

    async def list_for_document(self, document_id: str) -> list[EmbeddingJob]:
        return [j for j in self.jobs.values() if j.document_id == document_id]

    async def list_for_engagement(self, engagement_id: str) -> list[EmbeddingJob]:
        return [j for j in self.jobs.values() if j.engagement_id == engagement_id]


class _NullIndex:
    async def search(
        self, *, engagement_id: str, query: str, limit: int = 20
    ) -> list[SearchResult]:
        return []


class _NullTextSource:
    async def list_chunk_texts(self, *, document_id: str) -> list[ChunkText]:
        return []


class _NullEmbedder:
    model_id = "fake"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _NullVectorIndex:
    async def upsert_embeddings(
        self,
        *,
        engagement_id: str,
        model_id: str,
        embeddings: list[tuple[str, list[float]]],
    ) -> int:
        return 0


def _retrieval_service(repo: FakeJobRepository) -> RetrievalService:
    return RetrievalService(
        _NullIndex(), _NullTextSource(), _NullEmbedder(), _NullVectorIndex(), repo
    )


async def test_embedding_queue_lists_engagement_jobs() -> None:
    repo = FakeJobRepository()
    repo.jobs["j1"] = EmbeddingJob(
        id="j1", engagement_id=_ENGAGEMENT, document_id="d1", status=EmbeddingJobStatus.FAILED
    )
    repo.jobs["j2"] = EmbeddingJob(
        id="j2",
        engagement_id=_OTHER_ENGAGEMENT,
        document_id="d2",
        status=EmbeddingJobStatus.PENDING,
    )
    service = _retrieval_service(repo)
    jobs = await service.list_embedding_jobs_for_engagement(engagement_id=_ENGAGEMENT)
    assert [j.id for j in jobs] == ["j1"]


async def test_retry_failed_job_sets_backoff_and_clears_error() -> None:
    repo = FakeJobRepository()
    repo.jobs["j1"] = EmbeddingJob(
        id="j1",
        engagement_id=_ENGAGEMENT,
        document_id="d1",
        status=EmbeddingJobStatus.FAILED,
        error="model exploded",
        retry_count=1,
    )
    service = _retrieval_service(repo)
    before = datetime.now(UTC)
    retried = await service.retry_embedding_job(job_id="j1", engagement_id=_ENGAGEMENT)
    assert retried.status == EmbeddingJobStatus.PENDING
    assert retried.retry_count == 2
    assert retried.error is None
    assert retried.next_attempt_at is not None
    # 2^2 = 4 minutes of backoff (capped at 60).
    delta = retried.next_attempt_at - before
    assert timedelta(minutes=3) < delta < timedelta(minutes=5)


async def test_retry_non_failed_job_is_a_400() -> None:
    repo = FakeJobRepository()
    repo.jobs["j1"] = EmbeddingJob(
        id="j1",
        engagement_id=_ENGAGEMENT,
        document_id="d1",
        status=EmbeddingJobStatus.SUCCEEDED,
    )
    service = _retrieval_service(repo)
    with pytest.raises(ValidationError, match="Only a failed embedding job"):
        await service.retry_embedding_job(job_id="j1", engagement_id=_ENGAGEMENT)


async def test_retry_other_engagement_job_404s() -> None:
    repo = FakeJobRepository()
    repo.jobs["j1"] = EmbeddingJob(
        id="j1",
        engagement_id=_OTHER_ENGAGEMENT,
        document_id="d1",
        status=EmbeddingJobStatus.FAILED,
    )
    service = _retrieval_service(repo)
    with pytest.raises(NotFoundError):
        await service.retry_embedding_job(job_id="j1", engagement_id=_ENGAGEMENT)
