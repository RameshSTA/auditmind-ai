"""Application service orchestrating document ingestion.

No SQL, no HTTP, no filesystem-specific code here — only coordination of the ports, which is
what makes this layer testable against fakes, the same pattern
``identity.application.services.IdentityService`` established.
"""

from __future__ import annotations

import dataclasses
import hashlib
import uuid
from datetime import UTC, datetime

from auditmind_api.ingestion.application.document_contract import validate_document_text
from auditmind_api.ingestion.domain.entities import (
    Chunk,
    Document,
    DocumentStatus,
    PipelineRun,
    PipelineRunStatus,
)
from auditmind_api.ingestion.domain.ports import (
    BlobStorage,
    ChunkRepository,
    DocumentRepository,
    ParserRouter,
    PipelineRunRecorder,
)
from auditmind_api.shared.errors import NotFoundError


class IngestionService:
    def __init__(
        self,
        document_repository: DocumentRepository,
        chunk_repository: ChunkRepository,
        blob_storage: BlobStorage,
        parser_router: ParserRouter,
        pipeline_run_recorder: PipelineRunRecorder | None = None,
    ) -> None:
        """``pipeline_run_recorder`` is optional (default ``None``) for backward compatibility:
        existing callers constructing the service with the original four arguments keep
        working, and ingestion proceeds with no recording at all — the run is simply not
        persisted. The FastAPI dependency wires the real Postgres recorder, so in production
        every upload is recorded."""
        self._documents = document_repository
        self._chunks = chunk_repository
        self._storage = blob_storage
        self._parser = parser_router
        self._pipeline_runs = pipeline_run_recorder

    async def _create_run(self, run: PipelineRun) -> None:
        """Best-effort recording: a pipeline-run write must never block or fail the upload it
        audits — if the recorder is absent or its write raises, ingestion proceeds and the run
        is simply not persisted (the document itself is still the source of truth)."""
        if self._pipeline_runs is None:
            return
        try:
            await self._pipeline_runs.create(run)
        except Exception:
            return

    async def _update_run(self, run: PipelineRun) -> None:
        if self._pipeline_runs is None:
            return
        try:
            await self._pipeline_runs.update(run)
        except Exception:
            return

    async def ingest_document(
        self,
        *,
        engagement_id: str,
        filename: str,
        content: bytes,
        mime_type: str,
        ingested_by: str,
    ) -> Document:
        """Ingests one uploaded document: dedup check, store, parse, chunk, persist.

        An exact duplicate (same engagement, same content hash) never re-triggers parsing,
        chunking, or storage — caught at the cheapest possible point, before any of the
        comparatively expensive downstream work. The caller receives the original document back,
        not an error, since re-uploading the same file twice is a normal user action, not a
        mistake to reject.

        When a pipeline-run recorder is wired, every call records one run: created at the
        start (``running`` / ``received``), advanced to ``stored`` once the document row
        exists, then to ``chunked`` + ``succeeded`` with the chunk count — or to ``failed``
        with the error when parsing (or storage) fails. A duplicate return records a
        ``succeeded`` run with ``rows_deduped == 1`` and stage ``duplicate``.
        """
        sha256_hash = hashlib.sha256(content).hexdigest()

        run = PipelineRun(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            status=PipelineRunStatus.RUNNING,
            stage="received",
            rows_in=1,
            rows_deduped=0,
            chunks_created=0,
            started_at=datetime.now(UTC),
        )
        await self._create_run(run)

        try:
            existing = await self._documents.get_by_hash(
                engagement_id=engagement_id, sha256_hash=sha256_hash
            )
            if existing is not None:
                run = dataclasses.replace(
                    run,
                    document_id=existing.id,
                    status=PipelineRunStatus.SUCCEEDED,
                    stage="duplicate",
                    rows_deduped=1,
                    finished_at=datetime.now(UTC),
                )
                await self._update_run(run)
                return existing

            document_id = str(uuid.uuid4())
            storage_uri = await self._storage.put(
                engagement_id=engagement_id,
                document_id=document_id,
                filename=filename,
                content=content,
            )

            document = Document(
                id=document_id,
                engagement_id=engagement_id,
                source_connector="manual_upload",
                original_filename=filename,
                storage_uri=storage_uri,
                sha256_hash=sha256_hash,
                mime_type=mime_type,
                status=DocumentStatus.RECEIVED,
                ingested_at=datetime.now(UTC),
                ingested_by=ingested_by,
            )
            document = await self._documents.create(document)
            run = dataclasses.replace(run, document_id=document.id, stage="stored")
            await self._update_run(run)

            # A parsing failure (unsupported type, malformed/scanned PDF) is recorded on the
            # document itself (status=failed) rather than raised past this point — the upload
            # has already succeeded and been stored; the caller should see a document in a
            # "failed" state to retry or investigate, not a 500 for a problem in one file
            # among possibly many uploaded in the same session.
            try:
                extracted_text = self._parser.parse(mime_type=mime_type, content=content)
                # Contract check, before any chunk is persisted: an empty, whitespace-only,
                # oversized, or over-chunked extraction is a failed document, not a silently
                # empty index — same failure pattern as a parse error below (document FAILED,
                # run failed, raise). Valid documents are unaffected: chunking, dedupe, and
                # storage behave exactly as before.
                contract = validate_document_text(extracted_text)
                if not contract.passed:
                    raise ValueError(contract.summary())
                # Reuse the chunks the contract check already produced with the real
                # chunker — a valid document used to be chunked twice (once inside
                # the contract check, once here). ``contract.chunks`` is exactly
                # what would have been persisted.
                text_chunks = contract.chunks
                chunks = [
                    Chunk(
                        id=str(uuid.uuid4()),
                        document_id=document.id,
                        engagement_id=engagement_id,
                        chunk_index=index,
                        text=text_chunk.text,
                        char_start=text_chunk.char_start,
                        char_end=text_chunk.char_end,
                        created_at=datetime.now(UTC),
                    )
                    for index, text_chunk in enumerate(text_chunks)
                ]
                await self._chunks.bulk_create(chunks)
                await self._documents.update_status(
                    document_id=document.id, status=DocumentStatus.PARSED
                )
                document = dataclasses.replace(document, status=DocumentStatus.PARSED)
                run = dataclasses.replace(
                    run,
                    status=PipelineRunStatus.SUCCEEDED,
                    stage="chunked",
                    chunks_created=len(chunks),
                    finished_at=datetime.now(UTC),
                )
                await self._update_run(run)
            except Exception as exc:
                await self._documents.update_status(
                    document_id=document.id, status=DocumentStatus.FAILED
                )
                run = dataclasses.replace(
                    run,
                    status=PipelineRunStatus.FAILED,
                    error=str(exc),
                    finished_at=datetime.now(UTC),
                )
                await self._update_run(run)
                raise

            return document
        except Exception as exc:
            # A failure before the document row existed (storage error, dedup lookup error) —
            # or a parsing failure already marked failed above (skipped: the run is already
            # terminal). The run is the audit record of the attempt either way.
            if run.status == PipelineRunStatus.RUNNING:
                run = dataclasses.replace(
                    run,
                    status=PipelineRunStatus.FAILED,
                    error=str(exc),
                    finished_at=datetime.now(UTC),
                )
                await self._update_run(run)
            raise

    async def get_document(self, document_id: str) -> Document:
        document = await self._documents.get(document_id)
        if document is None:
            raise NotFoundError(f"Document {document_id} not found.")
        return document

    async def list_pipeline_runs(self, engagement_id: str) -> list[PipelineRun]:
        """No recorder wired (e.g. a test constructing the service with four arguments) means
        no runs were ever persisted — an empty list, not an error."""
        if self._pipeline_runs is None:
            return []
        return await self._pipeline_runs.list_for_engagement(engagement_id)

    async def get_pipeline_run(self, run_id: str) -> PipelineRun:
        run = await self._pipeline_runs.get(run_id) if self._pipeline_runs is not None else None
        if run is None:
            raise NotFoundError(f"Pipeline run {run_id} not found.")
        return run

    async def list_documents(self, engagement_id: str) -> list[Document]:
        return await self._documents.list_for_engagement(engagement_id)

    async def list_chunks(self, document_id: str) -> list[Chunk]:
        return await self._chunks.list_for_document(document_id)
