"""Read-side and pipeline-run admin methods (split from services.py)."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta

import structlog

from auditmind_api.ingestion.application.service_base import IngestionServiceBase
from auditmind_api.ingestion.domain.entities import (
    ArchiveMember,
    Chunk,
    Document,
    ExtractionRecord,
    ImageAsset,
    PipelineRun,
    PipelineRunStatus,
)
from auditmind_api.ingestion.domain.layout import (
    LayoutParse,
    ParseReviewItem,
    ReviewItemStatus,
    VisionReading,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

logger = structlog.get_logger(__name__)


class IngestionQueriesMixin(IngestionServiceBase):
    async def get_image_asset(self, document_id: str) -> ImageAsset:
        """Image provenance for one document — dimensions, format, EXIF,
        thumbnail/preview URIs, deskew and photo-of-document flags, OCR
        confidence. No asset recorded (not an image, or ingested before
        Wave A) 404s like a missing document."""
        asset = (
            await self._image_assets.get_for_document(document_id)
            if self._image_assets is not None
            else None
        )
        if asset is None:
            raise NotFoundError(f"No image asset for document {document_id}.")
        return asset

    async def get_image_preview(
        self, *, document_id: str, engagement_id: str, kind: str
    ) -> tuple[bytes, str]:
        """The thumbnail or preview PNG bytes for one image document.
        ``kind`` is ``thumbnail`` or ``preview`` — anything else is a
        validation error. A document from another engagement 404s."""
        if kind not in {"thumbnail", "preview"}:
            raise ValidationError("kind must be 'thumbnail' or 'preview'.")
        document = await self.get_document(document_id)
        if document.engagement_id != engagement_id:
            raise NotFoundError(f"Document {document_id} not found.")
        asset = await self.get_image_asset(document_id)
        uri = asset.thumbnail_uri if kind == "thumbnail" else asset.preview_uri
        if uri is None:
            raise NotFoundError(f"No {kind} recorded for document {document_id}.")
        return await self._storage.get(uri), "image/png"

    async def list_archive_members(self, parent_document_id: str) -> list[ArchiveMember]:
        """Every member of one uploaded ZIP archive, in archive order —
        including members that failed to ingest, with their reason. No
        repository wired means no members were ever recorded: an empty
        list, not an error."""
        if self._archive_members is None:
            return []
        return await self._archive_members.list_for_parent(parent_document_id)

    async def get_document(self, document_id: str) -> Document:
        document = await self._documents.get(document_id)
        if document is None:
            raise NotFoundError(f"Document {document_id} not found.")
        return document

    async def list_pipeline_runs(
        self, engagement_id: str, *, include_archived: bool = False
    ) -> list[PipelineRun]:
        """No recorder wired (e.g. a test constructing the service with four arguments) means
        no runs were ever persisted — an empty list, not an error. Archived runs are
        excluded by default: retention archives, never deletes, and the default list is
        the working history."""
        if self._pipeline_runs is None:
            return []
        runs = await self._pipeline_runs.list_for_engagement(engagement_id)
        if include_archived:
            return runs
        return [run for run in runs if not run.archived]

    async def get_pipeline_run(self, run_id: str) -> PipelineRun:
        run = await self._pipeline_runs.get(run_id) if self._pipeline_runs is not None else None
        if run is None:
            raise NotFoundError(f"Pipeline run {run_id} not found.")
        return run

    async def stream_pipeline_run_events(
        self,
        *,
        run_id: str,
        engagement_id: str,
        poll_interval_seconds: float = 1.0,
        max_polls: int = 60,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> AsyncIterator[dict[str, object]]:
        """Yields the run's state on every change, until it reaches a
        terminal status (``succeeded`` / ``failed``) or ``max_polls`` polls
        pass — the backend half of the pipeline-run SSE stream (the router
        formats each yielded dict as an SSE ``data:`` event).

        The first yield is always the run's current state, so a client that
        connects to an already-finished run still gets exactly one event and
        a clean close instead of an empty stream. A run from another
        engagement 404s here, exactly like ``get_pipeline_run`` through the
        router. ``sleep`` is injectable so tests drive the poll loop without
        waiting a second per poll.
        """
        run = await self.get_pipeline_run(run_id)
        if run.engagement_id != engagement_id:
            raise NotFoundError(f"Pipeline run {run_id} not found.")
        sleep_fn = sleep if sleep is not None else asyncio.sleep
        last_signature: tuple[object, ...] | None = None
        for _ in range(max_polls):
            run = await self.get_pipeline_run(run_id)
            signature = (
                run.status,
                run.stage,
                run.rows_in,
                run.rows_deduped,
                run.chunks_created,
                run.error,
                run.finished_at,
            )
            if signature != last_signature:
                last_signature = signature
                yield {
                    "id": run.id,
                    "engagement_id": run.engagement_id,
                    "document_id": run.document_id,
                    "status": run.status.value,
                    "stage": run.stage,
                    "rows_in": run.rows_in,
                    "rows_deduped": run.rows_deduped,
                    "chunks_created": run.chunks_created,
                    "error": run.error,
                    "started_at": run.started_at.isoformat(),
                    "finished_at": (run.finished_at.isoformat() if run.finished_at else None),
                    "archived": run.archived,
                }
            if run.status in (PipelineRunStatus.SUCCEEDED, PipelineRunStatus.FAILED):
                return
            await sleep_fn(poll_interval_seconds)

    async def apply_retention(self, *, engagement_id: str, retain_days: int) -> tuple[int, int]:
        """Archives pipeline runs older than ``retain_days``. Returns
        ``(newly_archived, still_visible)``.

        Archiving is deliberately not deletion: the run history is an audit record of
        what was ingested when. In-flight (``running``) runs are never archived, and a
        run already archived is left alone. ``retain_days`` must be at least 1 — a
        retention policy of zero days would archive the run of the upload that just
        happened.
        """
        if retain_days < 1:
            raise ValidationError("retain_days must be at least 1.")
        if self._pipeline_runs is None:
            return 0, 0
        cutoff = datetime.now(UTC) - timedelta(days=retain_days)
        runs = await self._pipeline_runs.list_for_engagement(engagement_id)
        newly_archived = 0
        still_visible = 0
        for run in runs:
            ended_at = run.finished_at or run.started_at
            if run.archived:
                continue
            if run.status == PipelineRunStatus.RUNNING or ended_at >= cutoff:
                still_visible += 1
                continue
            await self._pipeline_runs.update(dataclasses.replace(run, archived=True))
            newly_archived += 1
        return newly_archived, still_visible

    async def list_documents(self, engagement_id: str) -> list[Document]:
        return await self._documents.list_for_engagement(engagement_id)

    async def get_extraction(self, document_id: str) -> ExtractionRecord:
        """The recorded extraction outcome for one document — routing decision,
        verified flag, reconciliation failures. No recorder wired means no
        record was ever persisted, which 404s like a missing document."""
        record = (
            await self._extractions.get_for_document(document_id)
            if self._extractions is not None
            else None
        )
        if record is None:
            raise NotFoundError(f"No extraction record for document {document_id}.")
        return record

    async def list_chunks(self, document_id: str) -> list[Chunk]:
        return await self._chunks.list_for_document(document_id)

    # --- Wave 7: layout parse, vision readings, review queue ---

    async def get_layout_parse(self, document_id: str) -> LayoutParse:
        """The recorded layout-aware parse for one document — pages, blocks,
        tables with per-cell boxes + confidence, handwriting / chart-estimate
        rollups. No parser was wired at ingest time (or the parse failed
        before recording) means no record, which 404s like a missing
        document."""
        record = (
            await self._layout_parses.get_for_document(document_id)
            if self._layout_parses is not None
            else None
        )
        if record is None:
            raise NotFoundError(f"No layout parse for document {document_id}.")
        return record

    async def list_vision_readings(self, document_id: str) -> list[VisionReading]:
        """Every vision second-reader run recorded for one document, oldest
        first. No reader wired means no runs — an empty list, not an error:
        a document with no low-confidence pages legitimately has no
        readings either."""
        if self._vision_readings is None:
            return []
        return await self._vision_readings.list_for_document(document_id)

    async def list_review_queue(self, engagement_id: str) -> list[ParseReviewItem]:
        """The engagement's pending human review queue — every extracted
        value that may not auto-post, oldest first. No repository wired
        means no items were ever recorded: an empty list, not an error."""
        if self._review_items is None:
            return []
        return await self._review_items.list_pending_for_engagement(engagement_id)

    async def resolve_review_item(
        self,
        *,
        engagement_id: str,
        item_id: str,
        actor_id: str,
        resolution: str,
    ) -> ParseReviewItem:
        """Resolves one review-queue item with a human decision. The
        resolution is free text ("confirmed", "corrected to …") and is
        recorded with the resolver — resolving is a judgement, never an
        automatic accept. An item from another engagement, a missing item,
        an empty resolution, or an already-resolved item is refused: the
        first two 404 (no existence leak), the last two are validation
        errors."""
        if not resolution.strip():
            raise ValidationError("A resolution is required to resolve a review item.")
        if self._review_items is None:
            raise NotFoundError(f"Review item {item_id} not found.")
        item = await self._review_items.get(item_id)
        if item is None or item.engagement_id != engagement_id:
            raise NotFoundError(f"Review item {item_id} not found.")
        if item.status is not ReviewItemStatus.PENDING:
            raise ValidationError(f"Review item {item_id} is already resolved.")
        return await self._review_items.resolve(
            item=item, resolution=resolution.strip(), resolved_by=actor_id
        )
