"""Unit tests for the document contract (``ingestion/application/document_contract.py``)
and its wiring into ``IngestionService.ingest_document`` — pure functions plus
in-memory fakes, no database or filesystem involved."""

from __future__ import annotations

import pytest

from auditmind_api.ingestion.application.chunking import TextChunk, chunk_text
from auditmind_api.ingestion.application.document_contract import (
    DEFAULT_MAX_CHUNKS,
    DEFAULT_MAX_TEXT_CHARS,
    validate_document_text,
)
from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.entities import DocumentStatus, PipelineRunStatus
from tests.unit.test_ingestion_service import (
    FakeBlobStorage,
    FakeChunkRepository,
    FakeDocumentRepository,
    FakeParserRouter,
)
from tests.unit.test_pipeline_runs import FakePipelineRunRecorder


def test_empty_text_is_a_contract_failure() -> None:
    report = validate_document_text("")

    assert not report.passed
    assert report.text_length_chars == 0
    assert report.chunk_count == 0
    assert len(report.violations) == 1
    assert report.violations[0].field == "text"
    assert report.violations[0].code == "empty_text"
    assert "empty" in report.summary().lower()


def test_whitespace_only_text_is_a_contract_failure() -> None:
    report = validate_document_text("   \n\n\t  ")

    assert not report.passed
    assert len(report.violations) == 1
    assert report.violations[0].field == "text"
    assert report.violations[0].code == "whitespace_only_text"


def test_valid_text_passes_and_reports_chunk_count() -> None:
    report = validate_document_text("Paragraph one.\n\nParagraph two.")

    assert report.passed
    assert report.violations == ()
    assert report.text_length_chars == len("Paragraph one.\n\nParagraph two.")
    assert report.chunk_count >= 1
    assert "passed" in report.summary().lower()


def test_valid_text_carries_the_chunks_it_produced() -> None:
    text = "Paragraph one.\n\nParagraph two."
    report = validate_document_text(text)

    assert report.passed
    assert report.chunks == tuple(chunk_text(text))
    assert report.chunk_count == len(report.chunks) >= 1


def test_failed_text_carries_no_chunks() -> None:
    assert validate_document_text("").chunks == ()
    assert validate_document_text("   \n\n\t  ").chunks == ()
    assert validate_document_text("x" * 101, max_text_chars=100).chunks == ()


def test_oversized_text_fails_on_length() -> None:
    report = validate_document_text("x" * 101, max_text_chars=100)

    assert not report.passed
    assert report.violations[0].field == "text"
    assert report.violations[0].code == "text_too_long"
    assert report.chunk_count == 0  # never chunked — rejected before chunking


def test_text_at_exactly_the_length_bound_passes() -> None:
    report = validate_document_text("word " * 20, max_text_chars=100)

    assert report.passed


def test_too_many_chunks_fails_on_chunk_count() -> None:
    # One 800-word paragraph chunks into 3 chunks at the default 375-word target.
    report = validate_document_text("word " * 800, max_chunks=2)

    assert not report.passed
    assert report.violations[0].field == "chunks"
    assert report.violations[0].code == "too_many_chunks"
    assert report.chunk_count == 3


def test_default_bounds_are_positive() -> None:
    assert DEFAULT_MAX_TEXT_CHARS > 0
    assert DEFAULT_MAX_CHUNKS > 0


def test_non_positive_bounds_raise() -> None:
    with pytest.raises(ValueError, match="max_text_chars"):
        validate_document_text("text", max_text_chars=0)
    with pytest.raises(ValueError, match="max_chunks"):
        validate_document_text("text", max_chunks=0)


async def test_ingest_marks_document_failed_and_run_failed_on_empty_text() -> None:
    recorder = FakePipelineRunRecorder()
    document_repo = FakeDocumentRepository()
    chunk_repo = FakeChunkRepository()
    service = IngestionService(
        document_repo,
        chunk_repo,
        FakeBlobStorage(),
        FakeParserRouter(text_to_return=""),
        pipeline_run_recorder=recorder,
    )

    with pytest.raises(ValueError, match="Document contract failed"):
        await service.ingest_document(
            engagement_id="eng-1",
            filename="blank.txt",
            content=b"raw bytes",
            mime_type="text/plain",
            ingested_by="user-1",
        )

    documents = list(document_repo.documents.values())
    assert len(documents) == 1
    assert documents[0].status == DocumentStatus.FAILED
    assert len(chunk_repo.chunks) == 0  # nothing chunked or persisted
    assert len(recorder.runs) == 1
    run = next(iter(recorder.runs.values()))
    assert run.status == PipelineRunStatus.FAILED
    assert run.error is not None and "contract" in run.error.lower()
    assert run.finished_at is not None


async def test_ingest_marks_document_failed_on_whitespace_only_text() -> None:
    recorder = FakePipelineRunRecorder()
    document_repo = FakeDocumentRepository()
    chunk_repo = FakeChunkRepository()
    service = IngestionService(
        document_repo,
        chunk_repo,
        FakeBlobStorage(),
        FakeParserRouter(text_to_return="  \n\n "),
        pipeline_run_recorder=recorder,
    )

    with pytest.raises(ValueError, match="Document contract failed"):
        await service.ingest_document(
            engagement_id="eng-1",
            filename="blank.txt",
            content=b"raw bytes",
            mime_type="text/plain",
            ingested_by="user-1",
        )

    assert list(document_repo.documents.values())[0].status == DocumentStatus.FAILED
    assert len(chunk_repo.chunks) == 0


async def test_ingest_of_valid_document_is_unchanged_by_the_contract_check() -> None:
    recorder = FakePipelineRunRecorder()
    document_repo = FakeDocumentRepository()
    chunk_repo = FakeChunkRepository()
    service = IngestionService(
        document_repo,
        chunk_repo,
        FakeBlobStorage(),
        FakeParserRouter(text_to_return="Paragraph one.\n\nParagraph two."),
        pipeline_run_recorder=recorder,
    )

    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="notes.txt",
        content=b"raw bytes",
        mime_type="text/plain",
        ingested_by="user-1",
    )

    assert document.status == DocumentStatus.PARSED
    assert len(chunk_repo.chunks) >= 1
    run = next(iter(recorder.runs.values()))
    assert run.status == PipelineRunStatus.SUCCEEDED
    assert run.chunks_created == len(chunk_repo.chunks)


async def test_ingest_of_valid_document_chunks_the_text_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The contract check and the service used to chunk a valid document twice.
    Spying on the chunker proves the service now reuses the contract's chunks:
    one ``chunk_text`` call for the whole ingest, and the persisted chunks are
    exactly the ones that call produced."""
    import auditmind_api.ingestion.application.document_contract as contract_module

    calls: list[str] = []
    real_chunk_text = contract_module.chunk_text

    def counting_chunk_text(
        text: str,
        *,
        target_words: int = 375,
        min_words: int = 40,
        overlap_ratio: float = 0.12,
    ) -> list[TextChunk]:
        calls.append(text)
        return real_chunk_text(
            text,
            target_words=target_words,
            min_words=min_words,
            overlap_ratio=overlap_ratio,
        )

    monkeypatch.setattr(contract_module, "chunk_text", counting_chunk_text)

    chunk_repo = FakeChunkRepository()
    service = IngestionService(
        FakeDocumentRepository(),
        chunk_repo,
        FakeBlobStorage(),
        FakeParserRouter(text_to_return="Paragraph one.\n\nParagraph two."),
        pipeline_run_recorder=FakePipelineRunRecorder(),
    )

    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="notes.txt",
        content=b"raw bytes",
        mime_type="text/plain",
        ingested_by="user-1",
    )

    assert document.status == DocumentStatus.PARSED
    assert len(calls) == 1
    assert len(chunk_repo.chunks) == len(real_chunk_text("Paragraph one.\n\nParagraph two."))
    assert [c.text for c in chunk_repo.chunks] == [
        c.text for c in real_chunk_text("Paragraph one.\n\nParagraph two.")
    ]
