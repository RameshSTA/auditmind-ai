"""Queued ingestion: accept now (store + pending run), parse and chunk later in a worker."""

from __future__ import annotations

import pytest

from auditmind_api.ingestion.domain.entities import PipelineRunStatus
from auditmind_api.shared.errors import NotFoundError
from tests.unit.test_ingestion_service import FakeParserRouter
from tests.unit.test_pipeline_runs import FakePipelineRunRecorder, make_service


async def test_accept_stores_blob_and_returns_pending_run_without_parsing() -> None:
    recorder = FakePipelineRunRecorder()
    service, docs, chunks, blobs = make_service(recorder)
    document, run = await service.accept_document(
        engagement_id="eng-1",
        filename="notes.txt",
        content=b"hello",
        mime_type="text/plain",
        ingested_by="user-1",
    )
    assert run is not None
    assert run.status is PipelineRunStatus.PENDING
    assert recorder.runs[run.id].document_id == document.id
    assert not chunks.chunks  # nothing parsed yet
    assert blobs.stored  # the blob is already safe


async def test_accept_duplicate_queues_nothing() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, _, _ = make_service(recorder)
    first, _ = await service.accept_document(
        engagement_id="eng-1",
        filename="a.txt",
        content=b"same",
        mime_type="text/plain",
        ingested_by="u",
    )
    second, run = await service.accept_document(
        engagement_id="eng-1",
        filename="b.txt",
        content=b"same",
        mime_type="text/plain",
        ingested_by="u",
    )
    assert second.id == first.id
    assert run is None
    assert len(recorder.runs) == 1


async def test_worker_processes_pending_run_to_succeeded() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, chunks, _ = make_service(recorder)
    _, run = await service.accept_document(
        engagement_id="eng-1",
        filename="n.txt",
        content=b"raw",
        mime_type="text/plain",
        ingested_by="u",
    )
    assert run is not None
    done = await service.process_queued_document(run_id=run.id, engagement_id="eng-1")
    assert done.status is PipelineRunStatus.SUCCEEDED
    assert done.chunks_created == len(chunks.chunks) >= 1


async def test_redelivery_does_not_process_twice() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, chunks, _ = make_service(recorder)
    _, run = await service.accept_document(
        engagement_id="eng-1",
        filename="n.txt",
        content=b"raw",
        mime_type="text/plain",
        ingested_by="u",
    )
    assert run is not None
    await service.process_queued_document(run_id=run.id, engagement_id="eng-1")
    count = len(chunks.chunks)
    again = await service.process_queued_document(run_id=run.id, engagement_id="eng-1")
    assert again.status is PipelineRunStatus.SUCCEEDED
    assert len(chunks.chunks) == count


async def test_worker_failure_marks_run_failed_and_raises() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, _, _ = make_service(recorder, parser=FakeParserRouter(should_fail=True))
    _, run = await service.accept_document(
        engagement_id="eng-1",
        filename="b.pdf",
        content=b"x",
        mime_type="application/pdf",
        ingested_by="u",
    )
    assert run is not None
    with pytest.raises(ValueError, match="simulated parsing failure"):
        await service.process_queued_document(run_id=run.id, engagement_id="eng-1")
    assert recorder.runs[run.id].status is PipelineRunStatus.FAILED


async def test_run_from_another_engagement_is_not_found() -> None:
    recorder = FakePipelineRunRecorder()
    service, _, _, _ = make_service(recorder)
    _, run = await service.accept_document(
        engagement_id="eng-1",
        filename="n.txt",
        content=b"raw",
        mime_type="text/plain",
        ingested_by="u",
    )
    assert run is not None
    with pytest.raises(NotFoundError):
        await service.process_queued_document(run_id=run.id, engagement_id="eng-2")


async def test_failed_document_insert_removes_the_orphan_blob() -> None:
    recorder = FakePipelineRunRecorder()
    service, docs, _, blobs = make_service(recorder)

    async def boom(document: object) -> object:
        raise RuntimeError("db down")

    docs.create = boom  # type: ignore[method-assign,assignment]
    with pytest.raises(RuntimeError, match="db down"):
        await service.accept_document(
            engagement_id="eng-1",
            filename="n.txt",
            content=b"raw",
            mime_type="text/plain",
            ingested_by="u",
        )
    assert blobs.stored == {}
    assert not recorder.runs
