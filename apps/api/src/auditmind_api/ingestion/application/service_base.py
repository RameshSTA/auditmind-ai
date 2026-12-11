"""Shared state for the ingestion service and its mixins (split from services.py)."""

from __future__ import annotations

import structlog

from auditmind_api.ingestion.domain.entities import (
    PipelineRun,
)
from auditmind_api.ingestion.domain.layout import (
    VISION_THRESHOLD_DEFAULT,
)
from auditmind_api.ingestion.domain.ports import (
    ArchiveMemberRepository,
    BlobStorage,
    ChunkRepository,
    DocumentRepository,
    ExtractionRepository,
    ImageAssetRepository,
    ImageInspector,
    LayoutParser,
    LayoutParseRepository,
    ParseReviewItemRepository,
    ParserRouter,
    PipelineRunRecorder,
    VisionReadingRepository,
    VisionSecondReader,
)

logger = structlog.get_logger(__name__)


class IngestionServiceBase:
    def __init__(
        self,
        document_repository: DocumentRepository,
        chunk_repository: ChunkRepository,
        blob_storage: BlobStorage,
        parser_router: ParserRouter,
        pipeline_run_recorder: PipelineRunRecorder | None = None,
        extraction_repository: ExtractionRepository | None = None,
        layout_parser: LayoutParser | None = None,
        vision_reader: VisionSecondReader | None = None,
        layout_parse_repository: LayoutParseRepository | None = None,
        vision_reading_repository: VisionReadingRepository | None = None,
        review_item_repository: ParseReviewItemRepository | None = None,
        vision_threshold: float = VISION_THRESHOLD_DEFAULT,
        image_inspector: ImageInspector | None = None,
        image_asset_repository: ImageAssetRepository | None = None,
        archive_member_repository: ArchiveMemberRepository | None = None,
    ) -> None:
        """``pipeline_run_recorder`` is optional (default ``None``) for backward compatibility:
        existing callers constructing the service with the original four arguments keep
        working, and ingestion proceeds with no recording at all — the run is simply not
        persisted. The FastAPI dependency wires the real Postgres recorder, so in production
        every upload is recorded. ``extraction_repository`` follows the same pattern: without
        it, invoice extraction still runs in-memory (routing/reconciliation are computed)
        but the decision is not persisted — the FastAPI dependency wires the real Postgres
        repository, so in production every invoice upload leaves an extraction record.

        The Wave 7 arguments follow the same optional pattern: without a
        ``layout_parser`` no layout parse runs and ingestion behaves exactly
        as before (plain-text parse + chunking only). With one, every upload
        also gets a layout-aware parse, low-confidence pages get a vision
        second reading (when a reader is wired), extracted fields get their
        source snippet, and review items land in the human queue. A layout
        failure never fails the upload it enhances — it is recorded on the
        layout parse row and ingestion proceeds on the plain-text parse."""
        self._documents = document_repository
        self._chunks = chunk_repository
        self._storage = blob_storage
        self._parser = parser_router
        self._pipeline_runs = pipeline_run_recorder
        self._extractions = extraction_repository
        self._layout_parser = layout_parser
        self._vision_reader = vision_reader
        self._layout_parses = layout_parse_repository
        self._vision_readings = vision_reading_repository
        self._review_items = review_item_repository
        self._vision_threshold = vision_threshold
        self._image_inspector = image_inspector
        self._image_assets = image_asset_repository
        self._archive_members = archive_member_repository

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
