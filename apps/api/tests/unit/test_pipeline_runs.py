"""Unit tests for pipeline-run persistence — IngestionService records one run per upload
against the ``PipelineRunRecorder`` port, using in-memory fakes (no database)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.entities import (
    Chunk,
    DocumentStatus,
    PipelineRun,
    PipelineRunStatus,
)
from auditmind_api.shared.errors import NotFoundError
from tests.unit.test_ingestion_service import (
    FakeBlobStorage,
    FakeChunkRepository,
    FakeDocumentRepository,
    FakeParserRouter,
)


class FakePipelineRunRecorder:
    def __init__(self) -> None:
        self.runs: dict[str, PipelineRun] = {}

    async def create(self, run: PipelineRun) -> PipelineRun:
        self.runs[run.id] = run
        return run

    async def update(self, run: PipelineRun) -> PipelineRun:
        assert run.id in self.runs, "update called for a run that was never created"
        self.runs[run.id] = run
        return run

    async def get(self, run_id: str) -> PipelineRun | None:
        return self.runs.get(run_id)

    async def list_for_engagement(self, engagement_id: str) -> list[PipelineRun]:
        return [r for r in self.runs.values() if r.engagement_id == engagement_id]


def make_service(
    recorder: FakePipelineRunRecorder | None = None,
    parser: FakeParserRouter | None = None,
) -> tuple[IngestionService, FakeDocumentRepository, FakeChunkRepository, FakeBlobStorage]:
    document_repo = FakeDocumentRepository()
    chunk_repo = FakeChunkRepository()
    blob_storage = FakeBlobStorage()
    service = IngestionService(
        document_repo,
        chunk_repo,
        blob_storage,
        parser or FakeParserRouter(text_to_return="Paragraph one.\n\nParagraph two."),
        pipeline_run_recorder=recorder,
    )
    return service, document_repo, chunk_repo, blob_storage


async def test_successful_ingest_records_a_succeeded_run() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, chunk_repo, _ = make_service(recorder)

    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="notes.txt",
        content=b"raw bytes",
        mime_type="text/plain",
        ingested_by="user-1",
    )

    assert len(recorder.runs) == 1
    run = next(iter(recorder.runs.values()))
    assert run.engagement_id == "eng-1"
    assert run.document_id == document.id
    assert run.status == PipelineRunStatus.SUCCEEDED
    assert run.stage == "chunked"
    assert run.rows_in == 1
    assert run.rows_deduped == 0
    assert run.chunks_created == len(chunk_repo.chunks) >= 1
    assert run.error is None
    assert run.finished_at is not None
    assert run.started_at <= run.finished_at


async def test_duplicate_ingest_records_a_deduped_succeeded_run() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, _, _ = make_service(recorder)

    first = await service.ingest_document(
        engagement_id="eng-1",
        filename="a.txt",
        content=b"identical content",
        mime_type="text/plain",
        ingested_by="user-1",
    )
    second = await service.ingest_document(
        engagement_id="eng-1",
        filename="a-renamed.txt",
        content=b"identical content",
        mime_type="text/plain",
        ingested_by="user-2",
    )

    assert first.id == second.id
    assert len(recorder.runs) == 2
    runs = sorted(recorder.runs.values(), key=lambda r: r.started_at)
    duplicate_run = runs[1]
    assert duplicate_run.document_id == first.id
    assert duplicate_run.status == PipelineRunStatus.SUCCEEDED
    assert duplicate_run.stage == "duplicate"
    assert duplicate_run.rows_in == 1
    assert duplicate_run.rows_deduped == 1
    assert duplicate_run.chunks_created == 0
    assert duplicate_run.finished_at is not None


async def test_failed_parse_records_a_failed_run_with_the_error() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, _, _ = make_service(recorder, parser=FakeParserRouter(should_fail=True))

    with pytest.raises(ValueError, match="simulated parsing failure"):
        await service.ingest_document(
            engagement_id="eng-1",
            filename="bad.pdf",
            content=b"broken",
            mime_type="application/pdf",
            ingested_by="user-1",
        )

    assert len(recorder.runs) == 1
    run = next(iter(recorder.runs.values()))
    assert run.status == PipelineRunStatus.FAILED
    assert run.stage == "stored"  # last completed stage — parsing never completed
    assert run.chunks_created == 0
    assert run.error == "simulated parsing failure"
    assert run.finished_at is not None
    assert run.document_id is not None


async def test_ingest_without_a_recorder_still_works_and_lists_no_runs() -> None:
    # Backward compatibility: the original four-argument construction records nothing
    # and changes nothing about the upload itself.
    service, _, _, _ = make_service(None)

    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="a.txt",
        content=b"a",
        mime_type="text/plain",
        ingested_by="u",
    )

    assert document.status == DocumentStatus.PARSED
    assert await service.list_pipeline_runs("eng-1") == []
    with pytest.raises(NotFoundError):
        await service.get_pipeline_run(str(uuid.uuid4()))


async def test_list_and_get_pipeline_runs_are_scoped_to_the_engagement() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, _, _ = make_service(recorder)
    await service.ingest_document(
        engagement_id="eng-1",
        filename="a.txt",
        content=b"a",
        mime_type="text/plain",
        ingested_by="u",
    )
    await service.ingest_document(
        engagement_id="eng-2",
        filename="b.txt",
        content=b"b",
        mime_type="text/plain",
        ingested_by="u",
    )

    runs = await service.list_pipeline_runs("eng-1")

    assert len(runs) == 1
    assert runs[0].engagement_id == "eng-1"
    assert await service.get_pipeline_run(runs[0].id) == runs[0]
    with pytest.raises(NotFoundError):
        await service.get_pipeline_run(str(uuid.uuid4()))


async def test_lineage_inputs_document_chunks_in_index_order() -> None:
    """The lineage endpoint's inputs: the document (hash + status) and its chunks ordered
    by chunk_index. The router only assembles these two service calls."""
    recorder = FakePipelineRunRecorder()
    service, _, chunk_repo, _ = make_service(
        recorder, parser=FakeParserRouter(text_to_return="One two three four five six.")
    )
    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="a.txt",
        content=b"a",
        mime_type="text/plain",
        ingested_by="u",
    )
    # An out-of-order chunk from another document must never leak into this lineage.
    chunk_repo.chunks.append(
        Chunk(
            id=str(uuid.uuid4()),
            document_id="some-other-document",
            engagement_id="eng-1",
            chunk_index=0,
            text="unrelated",
            char_start=0,
            char_end=9,
            created_at=datetime.now(UTC),
        )
    )

    found = await service.get_document(document.id)
    chunks = await service.list_chunks(document.id)

    assert found.sha256_hash == document.sha256_hash
    assert found.status == DocumentStatus.PARSED
    assert [c.chunk_index for c in chunks] == sorted(c.chunk_index for c in chunks)
    assert all(c.document_id == document.id for c in chunks)
    with pytest.raises(NotFoundError):
        await service.get_document(str(uuid.uuid4()))
