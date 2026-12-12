"""Application service orchestrating document ingestion.

No SQL, no HTTP, no filesystem-specific code here — only coordination of the ports, which is
what makes this layer testable against fakes, the same pattern
``identity.application.services.IdentityService`` established.
"""

from __future__ import annotations

import dataclasses
import hashlib
import uuid
import zipfile
from datetime import UTC, datetime
from io import BytesIO
from typing import Any

import structlog

from auditmind_api.ingestion.application.chunking import annotate_chunks
from auditmind_api.ingestion.application.document_contract import validate_document_text
from auditmind_api.ingestion.application.exceptions import DocumentParsingError
from auditmind_api.ingestion.application.extraction import (
    InvoiceExtraction,
    extract_invoice_fields,
    is_invoice_text,
    reconcile_invoice,
    route_extraction,
    to_extraction_record,
)
from auditmind_api.ingestion.application.formats import (
    is_archive_mime_type,
    is_image_mime_type,
    resolve_mime_type,
)
from auditmind_api.ingestion.application.layout import (
    attach_field_sources,
    derive_review_items,
    low_confidence_pages,
)
from auditmind_api.ingestion.application.service_base import IngestionServiceBase
from auditmind_api.ingestion.application.service_queries import IngestionQueriesMixin
from auditmind_api.ingestion.domain.entities import (
    ArchiveMember,
    Chunk,
    Document,
    DocumentStatus,
    ImageAsset,
    PipelineRun,
    PipelineRunStatus,
)
from auditmind_api.ingestion.domain.layout import (
    BoundingBox,
    LayoutParse,
    ParsedDocument,
    ParseReviewItem,
    ReviewItemReason,
    ReviewItemStatus,
    SourceSnippet,
    VisionReading,
)
from auditmind_api.shared.errors import NotFoundError
from auditmind_api.shared.saga import Saga, SagaFailed

logger = structlog.get_logger(__name__)

#: ZIP expansion limits (Wave A): an archive with more members, or a
#: member larger than this, is refused loudly rather than expanded
#: unboundedly — a ZIP bomb must not fill the evidence store.
MAX_ARCHIVE_MEMBERS = 100
MAX_ARCHIVE_MEMBER_BYTES = 25 * 1024 * 1024


class IngestionService(IngestionQueriesMixin, IngestionServiceBase):
    async def _run_layout_pipeline(
        self,
        *,
        document: Document,
        content: bytes,
        engagement_id: str,
    ) -> tuple[ParsedDocument | None, tuple[VisionReading, ...]]:
        """Runs the Wave 7 layout pipeline for one document: layout-aware
        parse, then a vision second reading for every page below the vision
        threshold. Returns the parsed document (``None`` when no layout
        parser is wired, or the parse failed) and the readings that ran.
        Review items are derived by the caller once extraction has run, so
        field-level items carry their source snippets. A failure here never
        raises: the plain-text parse already succeeded, so the upload
        proceeds and the failure is recorded on the layout parse row (when
        a repository is wired) instead of failing the upload it enhances."""
        if self._layout_parser is None:
            return None, ()
        try:
            parsed = self._layout_parser.parse_layout(mime_type=document.mime_type, content=content)
        except Exception as exc:
            await self._record_layout_parse(
                document=document,
                engagement_id=engagement_id,
                parsed=ParsedDocument(
                    backend=self._layout_parser.backend,
                    pages=(),
                    text="",
                    overall_confidence=0.0,
                    error=str(exc),
                ),
            )
            return None, ()
        await self._record_layout_parse(
            document=document, engagement_id=engagement_id, parsed=parsed
        )
        readings: list[VisionReading] = []
        if self._vision_reader is not None:
            for page in low_confidence_pages(parsed, threshold=self._vision_threshold):
                try:
                    image = self._layout_parser.render_page_image(
                        content=content, page_number=page.page_number
                    )
                except Exception:
                    image = None
                try:
                    reading = await self._vision_reader.read_second(
                        document_id=document.id,
                        engagement_id=engagement_id,
                        page_number=page.page_number,
                        first_text=page.text,
                        page_image_png=image,
                    )
                except Exception:
                    logger.debug("vision_read_failed", page=page.page_number, exc_info=True)
                    continue
                readings.append(reading)
                if self._vision_readings is not None:
                    try:
                        await self._vision_readings.create(reading)
                    except Exception:
                        logger.debug("vision_reading_persist_failed", exc_info=True)
        return parsed, tuple(readings)

    async def _record_layout_parse(
        self,
        *,
        document: Document,
        engagement_id: str,
        parsed: ParsedDocument,
    ) -> None:
        """Best-effort layout-parse persistence: a repository failure must
        never fail an otherwise good upload (the parse is derived data,
        recomputable from the stored blob)."""
        if self._layout_parses is None:
            return
        try:
            await self._layout_parses.upsert(
                LayoutParse(
                    id=str(uuid.uuid4()),
                    document_id=document.id,
                    engagement_id=engagement_id,
                    backend=parsed.backend,
                    overall_confidence=parsed.overall_confidence,
                    has_handwriting=parsed.has_handwriting,
                    chart_estimate_count=parsed.chart_estimate_count,
                    vision_threshold=self._vision_threshold,
                    parsed=parsed,
                    created_at=datetime.now(UTC),
                    error=parsed.error,
                )
            )
        except Exception:
            return

    async def _create_review_items(
        self,
        *,
        document_id: str,
        engagement_id: str,
        parsed: ParsedDocument,
        extraction: InvoiceExtraction | None,
        readings: tuple[VisionReading, ...] = (),
    ) -> None:
        """Persists the derived review queue for one document, skipping
        items that already sit pending for the same document (a pipeline
        re-run must not duplicate the queue). Best-effort like every other
        derived-data write in this service."""
        if self._review_items is None:
            return
        try:
            items = derive_review_items(
                document_id=document_id,
                engagement_id=engagement_id,
                parsed=parsed,
                extraction=extraction,
                readings=readings,
            )
            existing = await self._review_items.list_pending_for_engagement(engagement_id)
            seen = {
                (item.document_id, item.item_kind, item.field_name, item.reason.value)
                for item in existing
            }
            for item in items:
                key = (
                    item.document_id,
                    item.item_kind,
                    item.field_name,
                    item.reason.value,
                )
                if key in seen:
                    continue
                seen.add(key)
                await self._review_items.create(item)
        except Exception:
            return

    async def _record_image_asset(
        self,
        *,
        document: Document,
        content: bytes,
        engagement_id: str,
        parsed: ParsedDocument | None,
    ) -> None:
        """Records image provenance for one image document (Wave A):
        dimensions, format, EXIF, thumbnail + preview derivatives in blob
        storage, deskew flag, and whether the image is a photo of a paper
        document. Best-effort like every other derived-data write: a
        failure here must never fail an otherwise good upload.

        ``photo_of_document`` is a heuristic, and is recorded as one: a
        camera EXIF make/model, a deskew actually applied, or OCR
        confidence below 0.95 (a flatbed scan of a clean page OCRs near
        1.0; a hand-held photo rarely does). It routes the image through
        the same photo-of-document pipeline either way — the flag only
        labels it for the reviewer."""
        if self._image_inspector is None or self._image_assets is None:
            return
        try:
            width, height, image_format, exif = self._image_inspector.probe(content)
            png_bytes, deskew_applied, _exif = self._image_inspector.normalise_png(content)
            thumbnail_uri = await self._storage.put(
                engagement_id=engagement_id,
                document_id=document.id,
                filename=f"thumb-{document.id}.png",
                content=self._image_inspector.thumbnail_png(png_bytes),
            )
            preview_uri = await self._storage.put(
                engagement_id=engagement_id,
                document_id=document.id,
                filename=f"preview-{document.id}.png",
                content=self._image_inspector.preview_png(png_bytes),
            )
            ocr_confidence = parsed.overall_confidence if parsed is not None else None
            photo_of_document = (
                bool(exif.get("Make") or exif.get("Model"))
                or deskew_applied
                or (ocr_confidence is not None and ocr_confidence < 0.95)
            )
            await self._image_assets.upsert(
                ImageAsset(
                    id=str(uuid.uuid4()),
                    document_id=document.id,
                    engagement_id=engagement_id,
                    width=width,
                    height=height,
                    image_format=image_format,
                    exif_json={str(k): str(v) for k, v in exif.items()},
                    thumbnail_uri=thumbnail_uri,
                    preview_uri=preview_uri,
                    deskew_applied=deskew_applied,
                    photo_of_document=photo_of_document,
                    ocr_mean_confidence=ocr_confidence,
                    created_at=datetime.now(UTC),
                )
            )
        except Exception:
            return

    async def _create_image_review_item(
        self,
        *,
        document_id: str,
        engagement_id: str,
        parsed: ParsedDocument,
    ) -> None:
        """A low-confidence image page goes to the human review queue as
        its own item — a photographed invoice whose OCR is uncertain must
        not auto-post, even when no invoice field was extracted from it.
        Skips when the page already has a pending low-confidence item."""
        if self._review_items is None:
            return
        if parsed.overall_confidence >= self._vision_threshold:
            return
        try:
            existing = await self._review_items.list_pending_for_engagement(engagement_id)
            if any(
                item.document_id == document_id
                and item.item_kind == "page"
                and item.reason is ReviewItemReason.LOW_CONFIDENCE
                for item in existing
            ):
                return
            page = parsed.pages[0] if parsed.pages else None
            await self._review_items.create(
                ParseReviewItem(
                    id=str(uuid.uuid4()),
                    document_id=document_id,
                    engagement_id=engagement_id,
                    item_kind="page",
                    field_name="page 1",
                    reason=ReviewItemReason.LOW_CONFIDENCE,
                    confidence=parsed.overall_confidence,
                    snippet=SourceSnippet(
                        page_number=1,
                        bbox=BoundingBox.full_page(1),
                        text=(page.text[:500] if page is not None else ""),
                        block_kind="text",
                    ),
                    status=ReviewItemStatus.PENDING,
                    created_at=datetime.now(UTC),
                )
            )
        except Exception:
            return

    async def _parse_and_chunk(
        self,
        *,
        run: PipelineRun,
        document: Document,
        content: bytes,
        engagement_id: str,
    ) -> tuple[Document, PipelineRun]:
        """Parses one document's bytes and persists its chunks, advancing the run.

        A parsing failure (unsupported type, malformed/scanned PDF) is recorded on the
        document itself (status=failed) rather than raised past this point — the upload
        has already succeeded and been stored; the caller should see a document in a
        "failed" state to retry or investigate, not a 500 for a problem in one file
        among possibly many uploaded in the same session. The failure is still raised
        so the caller knows the attempt failed; the run and document already carry it.
        """
        try:
            extracted_text = self._parser.parse(mime_type=document.mime_type, content=content)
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
            # what would have been persisted. Audit-unit provenance (Wave 2,
            # item 1) is annotated from the same offsets, so every persisted
            # chunk records its unit, page and line span.
            text_chunks = annotate_chunks(extracted_text, contract.chunks)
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
                    unit_type=text_chunk.unit_type,
                    unit_ref=text_chunk.unit_ref,
                    page_number=text_chunk.page_number,
                    line_start=text_chunk.line_start,
                    line_end=text_chunk.line_end,
                )
                for index, text_chunk in enumerate(text_chunks)
            ]
            await self._chunks.bulk_create(chunks)
            await self._documents.update_status(
                document_id=document.id, status=DocumentStatus.PARSED
            )
            document = dataclasses.replace(document, status=DocumentStatus.PARSED)
            # Invoice hardening (Phase 1, item 1): invoice-like text gets its
            # fields extracted, confidence-routed, and arithmetically
            # reconciled — the routing decision is recorded on the document's
            # extraction record. A recorder failure must never fail an otherwise
            # good upload (the extraction is derived data, recomputable from
            # the stored blob), so recording is best-effort like pipeline runs.
            # No vendor master data is wired at this layer, so the vendor
            # check is recorded as skipped; the EEA harness passes the
            # engagement's vendor list explicitly.
            #
            # Wave 7 runs first (layout parse + vision second reading), so
            # the extraction record carries each field's source snippet
            # (page + bounding box) and the review queue is derived with
            # the extraction attached. The layout step never fails the
            # upload: when it returns no parse, extraction proceeds exactly
            # as before, with no snippets.
            parsed, readings = await self._run_layout_pipeline(
                document=document, content=content, engagement_id=engagement_id
            )
            extraction: InvoiceExtraction | None = None
            if is_invoice_text(extracted_text):
                try:
                    extraction = extract_invoice_fields(extracted_text)
                    routing = route_extraction(extraction)
                    reconciliation = reconcile_invoice(extraction)
                    record = to_extraction_record(
                        document_id=document.id,
                        engagement_id=engagement_id,
                        extraction=extraction,
                        routing=routing,
                        reconciliation=reconciliation,
                        field_sources=(
                            attach_field_sources(extraction, parsed) if parsed is not None else {}
                        ),
                    )
                    if self._extractions is not None:
                        await self._extractions.upsert(record)
                except Exception:
                    logger.debug("extraction_record_failed", exc_info=True)
            if parsed is not None:
                await self._create_review_items(
                    document_id=document.id,
                    engagement_id=engagement_id,
                    parsed=parsed,
                    extraction=extraction,
                    readings=readings,
                )
                if is_image_mime_type(document.mime_type):
                    await self._create_image_review_item(
                        document_id=document.id,
                        engagement_id=engagement_id,
                        parsed=parsed,
                    )
            if is_image_mime_type(document.mime_type):
                await self._record_image_asset(
                    document=document,
                    content=content,
                    engagement_id=engagement_id,
                    parsed=parsed,
                )
            run = dataclasses.replace(
                run,
                status=PipelineRunStatus.SUCCEEDED,
                stage="chunked",
                chunks_created=len(chunks),
                finished_at=datetime.now(UTC),
            )
            await self._update_run(run)
            return document, run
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

        The declared content type is resolved first (``formats.resolve_mime_type``):
        a generic ``application/octet-stream`` upload falls back to its filename
        extension, so a real invoice is not rejected for a missing content type.
        A ZIP archive is expanded into its members (``_ingest_archive``) instead
        of being parsed as one document.
        """
        mime_type = resolve_mime_type(filename=filename, content_type=mime_type)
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

            if is_archive_mime_type(mime_type):
                document, run = await self._ingest_archive(
                    run=run,
                    document=document,
                    content=content,
                    engagement_id=engagement_id,
                    ingested_by=ingested_by,
                )
                return document

            # Parse + chunk is shared with ``rerun_pipeline_run``: a failed run is
            # re-processed from the stored blob through exactly this same step.
            document, run = await self._parse_and_chunk(
                run=run,
                document=document,
                content=content,
                engagement_id=engagement_id,
            )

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

    async def accept_document(
        self,
        *,
        engagement_id: str,
        filename: str,
        content: bytes,
        mime_type: str,
        ingested_by: str,
    ) -> tuple[Document, PipelineRun | None]:
        """Queue-mode first half of :meth:`ingest_document`: dedup, store the blob, create the
        document row and a ``pending`` run, then return at once. A worker finishes the job with
        :meth:`process_queued_document`. A duplicate returns ``(existing, None)`` and queues
        nothing."""
        mime_type = resolve_mime_type(filename=filename, content_type=mime_type)
        sha256_hash = hashlib.sha256(content).hexdigest()
        existing = await self._documents.get_by_hash(
            engagement_id=engagement_id, sha256_hash=sha256_hash
        )
        if existing is not None:
            return existing, None
        document_id = str(uuid.uuid4())

        # Three writes across two systems (blob store, database). If a later one fails, the
        # blob must not be left behind as an orphan, so the saga deletes it.
        async def store_blob(ctx: dict[str, Any]) -> None:
            ctx["storage_uri"] = await self._storage.put(
                engagement_id=engagement_id,
                document_id=document_id,
                filename=filename,
                content=content,
            )

        async def delete_blob(ctx: dict[str, Any]) -> None:
            await self._storage.delete(ctx["storage_uri"])

        async def create_document(ctx: dict[str, Any]) -> None:
            ctx["document"] = await self._documents.create(
                Document(
                    id=document_id,
                    engagement_id=engagement_id,
                    source_connector="manual_upload",
                    original_filename=filename,
                    storage_uri=ctx["storage_uri"],
                    sha256_hash=sha256_hash,
                    mime_type=mime_type,
                    status=DocumentStatus.RECEIVED,
                    ingested_at=datetime.now(UTC),
                    ingested_by=ingested_by,
                )
            )

        async def create_run(ctx: dict[str, Any]) -> None:
            run = PipelineRun(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                document_id=document_id,
                status=PipelineRunStatus.PENDING,
                stage="queued",
                rows_in=1,
                rows_deduped=0,
                chunks_created=0,
                started_at=datetime.now(UTC),
            )
            ctx["run"] = await self._pipeline_runs.create(run) if self._pipeline_runs else run

        try:
            ctx = await (
                Saga()
                .step("store_blob", store_blob, delete_blob)
                .step("create_document", create_document)
                .step("create_run", create_run)
                .run()
            )
        except SagaFailed as failed:
            raise failed.cause from failed
        return ctx["document"], ctx["run"]

    async def process_queued_document(self, *, run_id: str, engagement_id: str) -> PipelineRun:
        """Worker half of :meth:`accept_document`. Safe to deliver twice: only a ``pending``
        run is processed; anything else is returned unchanged."""
        if self._pipeline_runs is None:
            raise NotFoundError(f"Pipeline run {run_id} not found.")
        run = await self._pipeline_runs.get(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"Pipeline run {run_id} not found.")
        if run.status != PipelineRunStatus.PENDING or run.document_id is None:
            return run
        document = await self._documents.get(run.document_id)
        if document is None:
            raise NotFoundError(f"Pipeline run {run_id} has no document.")
        run = dataclasses.replace(run, status=PipelineRunStatus.RUNNING, stage="stored")
        await self._update_run(run)
        try:
            content = await self._storage.get(document.storage_uri)
            if is_archive_mime_type(document.mime_type):
                _, run = await self._ingest_archive(
                    run=run,
                    document=document,
                    content=content,
                    engagement_id=engagement_id,
                    ingested_by=document.ingested_by,
                )
            else:
                _, run = await self._parse_and_chunk(
                    run=run, document=document, content=content, engagement_id=engagement_id
                )
        except Exception as exc:
            if run.status == PipelineRunStatus.RUNNING:
                run = dataclasses.replace(
                    run,
                    status=PipelineRunStatus.FAILED,
                    error=str(exc),
                    finished_at=datetime.now(UTC),
                )
                await self._update_run(run)
            raise
        return run

    async def _record_archive_member(
        self,
        *,
        parent_document_id: str,
        engagement_id: str,
        member_filename: str,
        member_mime_type: str,
        member_sha256: str,
        child_document_id: str | None,
        status: str,
        error: str | None,
    ) -> None:
        """Best-effort archive-member recording (no repository wired in a
        bare test construction means the expansion simply is not
        persisted)."""
        if self._archive_members is None:
            return
        try:
            await self._archive_members.create(
                ArchiveMember(
                    id=str(uuid.uuid4()),
                    parent_document_id=parent_document_id,
                    engagement_id=engagement_id,
                    member_filename=member_filename,
                    member_mime_type=member_mime_type,
                    member_sha256=member_sha256,
                    child_document_id=child_document_id,
                    status=status,
                    error=error,
                    created_at=datetime.now(UTC),
                )
            )
        except Exception:
            return

    async def _ingest_archive(
        self,
        *,
        run: PipelineRun,
        document: Document,
        content: bytes,
        engagement_id: str,
        ingested_by: str,
    ) -> tuple[Document, PipelineRun]:
        """Expands a ZIP archive: every member is ingested through the
        same unified path (``ingest_document`` — dedup, parse, chunk,
        layout, extraction) with its own provenance hash, and recorded
        as an archive member. Nested archives are not expanded (recorded
        as failed, with the reason). Unsupported members are recorded as
        failed, never silently dropped. A member that fails to parse
        fails only itself — the archive succeeds when at least one member
        ingested; an archive with no ingestible member fails as a whole,
        loudly, with the member errors named."""
        try:
            archive = zipfile.ZipFile(BytesIO(content))
        except zipfile.BadZipFile as exc:
            raise DocumentParsingError(f"ZIP archive could not be read: {exc}") from exc
        members = [
            info
            for info in archive.infolist()
            if not info.is_dir() and not info.filename.startswith("__MACOSX/")
        ]
        if len(members) > MAX_ARCHIVE_MEMBERS:
            raise DocumentParsingError(
                f"ZIP archive has {len(members)} members — at most "
                f"{MAX_ARCHIVE_MEMBERS} are accepted."
            )
        if not members:
            raise DocumentParsingError("ZIP archive contains no files to ingest.")
        ingested = 0
        failed: list[str] = []
        for info in members:
            member_name = info.filename
            try:
                member_bytes = archive.read(info.filename)
            except Exception as exc:
                failed.append(f"{member_name}: could not be read ({exc})")
                await self._record_archive_member(
                    parent_document_id=document.id,
                    engagement_id=engagement_id,
                    member_filename=member_name,
                    member_mime_type="application/octet-stream",
                    member_sha256=hashlib.sha256(b"").hexdigest(),
                    child_document_id=None,
                    status="failed",
                    error=f"Could not be read from the archive: {exc}",
                )
                continue
            if len(member_bytes) > MAX_ARCHIVE_MEMBER_BYTES:
                await self._record_archive_member(
                    parent_document_id=document.id,
                    engagement_id=engagement_id,
                    member_filename=member_name,
                    member_mime_type=resolve_mime_type(filename=member_name, content_type=None),
                    member_sha256=hashlib.sha256(member_bytes).hexdigest(),
                    child_document_id=None,
                    status="failed",
                    error=(
                        f"Member is {len(member_bytes)} bytes — at most "
                        f"{MAX_ARCHIVE_MEMBER_BYTES} are accepted."
                    ),
                )
                failed.append(f"{member_name}: too large")
                continue
            member_mime = resolve_mime_type(filename=member_name, content_type=None)
            if is_archive_mime_type(member_mime):
                await self._record_archive_member(
                    parent_document_id=document.id,
                    engagement_id=engagement_id,
                    member_filename=member_name,
                    member_mime_type=member_mime,
                    member_sha256=hashlib.sha256(member_bytes).hexdigest(),
                    child_document_id=None,
                    status="failed",
                    error="Nested archives are not expanded — upload it directly.",
                )
                failed.append(f"{member_name}: nested archive, not expanded")
                continue
            try:
                existing = await self._documents.get_by_hash(
                    engagement_id=engagement_id,
                    sha256_hash=hashlib.sha256(member_bytes).hexdigest(),
                )
                child = await self.ingest_document(
                    engagement_id=engagement_id,
                    filename=member_name,
                    content=member_bytes,
                    mime_type=member_mime,
                    ingested_by=ingested_by,
                )
            except Exception as exc:
                await self._record_archive_member(
                    parent_document_id=document.id,
                    engagement_id=engagement_id,
                    member_filename=member_name,
                    member_mime_type=member_mime,
                    member_sha256=hashlib.sha256(member_bytes).hexdigest(),
                    child_document_id=None,
                    status="failed",
                    error=str(exc),
                )
                failed.append(f"{member_name}: {exc}")
                continue
            ingested += 1
            await self._record_archive_member(
                parent_document_id=document.id,
                engagement_id=engagement_id,
                member_filename=member_name,
                member_mime_type=member_mime,
                member_sha256=hashlib.sha256(member_bytes).hexdigest(),
                child_document_id=child.id,
                status="duplicate" if existing is not None else "ingested",
                error=None,
            )
        if ingested == 0:
            error = "No member of this ZIP archive could be ingested: " + "; ".join(failed)
            await self._documents.update_status(
                document_id=document.id, status=DocumentStatus.FAILED
            )
            run = dataclasses.replace(
                run,
                status=PipelineRunStatus.FAILED,
                error=error,
                finished_at=datetime.now(UTC),
            )
            await self._update_run(run)
            raise DocumentParsingError(error)
        await self._documents.update_status(document_id=document.id, status=DocumentStatus.PARSED)
        document = dataclasses.replace(document, status=DocumentStatus.PARSED)
        run = dataclasses.replace(
            run,
            status=PipelineRunStatus.SUCCEEDED,
            stage="expanded",
            chunks_created=ingested,
            finished_at=datetime.now(UTC),
        )
        await self._update_run(run)
        return document, run

    async def rerun_pipeline_run(
        self, *, run_id: str, engagement_id: str
    ) -> tuple[PipelineRun, bool]:
        """Re-runs one pipeline run, idempotently.

        A ``succeeded`` run is returned unchanged (``False``) — re-processing it would
        duplicate chunks for no reason; a ``running`` run is likewise returned as-is,
        because it is already in flight. Only a ``failed`` run creates a new run row
        (``True``) and re-processes the document from its stored blob through the same
        parse + chunk step the original upload used. A run from another engagement, or
        a failed run whose document no longer exists, 404s.
        """
        if self._pipeline_runs is None:
            raise NotFoundError(f"Pipeline run {run_id} not found.")
        run = await self._pipeline_runs.get(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"Pipeline run {run_id} not found.")
        if run.status in (PipelineRunStatus.SUCCEEDED, PipelineRunStatus.RUNNING):
            return run, False
        if run.document_id is None:
            raise NotFoundError(f"Pipeline run {run_id} has no document to re-run.")
        document = await self._documents.get(run.document_id)
        if document is None:
            raise NotFoundError(f"Pipeline run {run_id} has no document to re-run.")
        new_run = PipelineRun(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            document_id=document.id,
            status=PipelineRunStatus.RUNNING,
            stage="received",
            rows_in=1,
            rows_deduped=0,
            chunks_created=0,
            started_at=datetime.now(UTC),
        )
        new_run = await self._pipeline_runs.create(new_run)
        try:
            content = await self._storage.get(document.storage_uri)
        except Exception as exc:
            await self._update_run(
                dataclasses.replace(
                    new_run,
                    status=PipelineRunStatus.FAILED,
                    error=str(exc),
                    finished_at=datetime.now(UTC),
                )
            )
            raise
        _, new_run = await self._parse_and_chunk(
            run=new_run,
            document=document,
            content=content,
            engagement_id=engagement_id,
        )
        return new_run, True
