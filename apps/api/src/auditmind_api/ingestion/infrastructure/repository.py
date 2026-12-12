"""Postgres-backed implementations of the ingestion repository ports."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.ingestion.domain.entities import (
    ArchiveMember,
    Chunk,
    Document,
    DocumentStatus,
    ExtractionRecord,
    ExtractionRouting,
    ImageAsset,
    PipelineRun,
    PipelineRunStatus,
)
from auditmind_api.ingestion.domain.layout import (
    LayoutParse,
    ParsedDocument,
    ParserBackend,
    ParseReviewItem,
    ReviewItemReason,
    ReviewItemStatus,
    SourceSnippet,
    VisionDisagreement,
    VisionReading,
    VisionReadingStatus,
)
from auditmind_api.ingestion.infrastructure.models import (
    ArchiveMemberModel,
    ChunkModel,
    DocumentModel,
    ExtractionModel,
    ImageAssetModel,
    LayoutParseModel,
    ParseReviewItemModel,
    PipelineRunModel,
    VisionReadingModel,
)


def _to_pipeline_run_entity(model: PipelineRunModel) -> PipelineRun:
    return PipelineRun(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        status=PipelineRunStatus(model.status),
        stage=model.stage,
        rows_in=model.rows_in,
        rows_deduped=model.rows_deduped,
        chunks_created=model.chunks_created,
        started_at=model.started_at,
        document_id=str(model.document_id) if model.document_id else None,
        error=model.error,
        finished_at=model.finished_at,
        archived=bool(model.archived),
    )


class PostgresPipelineRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, run: PipelineRun) -> PipelineRun:
        model = PipelineRunModel(
            id=uuid.UUID(run.id),
            engagement_id=uuid.UUID(run.engagement_id),
            document_id=uuid.UUID(run.document_id) if run.document_id else None,
            status=run.status.value,
            stage=run.stage,
            rows_in=run.rows_in,
            rows_deduped=run.rows_deduped,
            chunks_created=run.chunks_created,
            error=run.error,
            started_at=run.started_at,
            finished_at=run.finished_at,
            archived=run.archived,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_pipeline_run_entity(model)

    async def update(self, run: PipelineRun) -> PipelineRun:
        result = await self._session.execute(
            select(PipelineRunModel).where(PipelineRunModel.id == run.id)
        )
        model = result.scalar_one()
        model.document_id = uuid.UUID(run.document_id) if run.document_id else None
        model.status = run.status.value
        model.stage = run.stage
        model.rows_in = run.rows_in
        model.rows_deduped = run.rows_deduped
        model.chunks_created = run.chunks_created
        model.error = run.error
        model.finished_at = run.finished_at
        model.archived = run.archived
        await self._session.flush()
        await self._session.refresh(model)
        return _to_pipeline_run_entity(model)

    async def get(self, run_id: str) -> PipelineRun | None:
        result = await self._session.execute(
            select(PipelineRunModel).where(PipelineRunModel.id == run_id)
        )
        model = result.scalars().first()
        return _to_pipeline_run_entity(model) if model else None

    async def list_for_engagement(self, engagement_id: str) -> list[PipelineRun]:
        result = await self._session.execute(
            select(PipelineRunModel)
            .where(PipelineRunModel.engagement_id == engagement_id)
            .order_by(PipelineRunModel.started_at.desc(), PipelineRunModel.id.desc())
        )
        return [_to_pipeline_run_entity(m) for m in result.scalars().all()]


def _to_document_entity(model: DocumentModel) -> Document:
    return Document(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        source_connector=model.source_connector,
        original_filename=model.original_filename,
        storage_uri=model.storage_uri,
        sha256_hash=model.sha256_hash,
        mime_type=model.mime_type,
        status=DocumentStatus(model.status),
        ingested_at=model.ingested_at,
        ingested_by=str(model.ingested_by),
        duplicate_of=str(model.duplicate_of) if model.duplicate_of else None,
    )


def _to_chunk_entity(model: ChunkModel) -> Chunk:
    return Chunk(
        id=str(model.id),
        document_id=str(model.document_id),
        engagement_id=str(model.engagement_id),
        chunk_index=model.chunk_index,
        text=model.text,
        char_start=model.char_start,
        char_end=model.char_end,
        created_at=model.created_at,
        unit_type=model.unit_type,
        unit_ref=model.unit_ref,
        page_number=model.page_number,
        line_start=model.line_start,
        line_end=model.line_end,
    )


class PostgresDocumentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_hash(self, *, engagement_id: str, sha256_hash: str) -> Document | None:
        result = await self._session.execute(
            select(DocumentModel).where(
                DocumentModel.engagement_id == engagement_id,
                DocumentModel.sha256_hash == sha256_hash,
            )
        )
        model = result.scalars().first()
        return _to_document_entity(model) if model else None

    async def create(self, document: Document) -> Document:
        model = DocumentModel(
            id=document.id,
            engagement_id=document.engagement_id,
            source_connector=document.source_connector,
            original_filename=document.original_filename,
            storage_uri=document.storage_uri,
            sha256_hash=document.sha256_hash,
            mime_type=document.mime_type,
            status=document.status.value,
            ingested_by=document.ingested_by,
            duplicate_of=document.duplicate_of,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_document_entity(model)

    async def update_status(self, *, document_id: str, status: DocumentStatus) -> None:
        result = await self._session.execute(
            select(DocumentModel).where(DocumentModel.id == document_id)
        )
        model = result.scalar_one()
        model.status = status.value
        await self._session.flush()

    async def get(self, document_id: str) -> Document | None:
        result = await self._session.execute(
            select(DocumentModel).where(DocumentModel.id == document_id)
        )
        model = result.scalars().first()
        return _to_document_entity(model) if model else None

    async def list_for_engagement(self, engagement_id: str) -> list[Document]:
        result = await self._session.execute(
            select(DocumentModel).where(DocumentModel.engagement_id == engagement_id)
        )
        return [_to_document_entity(m) for m in result.scalars().all()]


class PostgresChunkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def bulk_create(self, chunks: list[Chunk]) -> None:
        models = [
            ChunkModel(
                id=c.id,
                document_id=c.document_id,
                engagement_id=c.engagement_id,
                chunk_index=c.chunk_index,
                text=c.text,
                char_start=c.char_start,
                char_end=c.char_end,
                unit_type=c.unit_type,
                unit_ref=c.unit_ref,
                page_number=c.page_number,
                line_start=c.line_start,
                line_end=c.line_end,
            )
            for c in chunks
        ]
        self._session.add_all(models)
        await self._session.flush()

    async def list_for_document(self, document_id: str) -> list[Chunk]:
        result = await self._session.execute(
            select(ChunkModel)
            .where(ChunkModel.document_id == document_id)
            .order_by(ChunkModel.chunk_index)
        )
        return [_to_chunk_entity(m) for m in result.scalars().all()]


def _to_extraction_entity(model: ExtractionModel) -> ExtractionRecord:
    return ExtractionRecord(
        id=str(model.id),
        document_id=str(model.document_id),
        engagement_id=str(model.engagement_id),
        document_type=model.document_type,
        routing=ExtractionRouting(model.routing),
        verified=bool(model.verified),
        reconciliation_passed=bool(model.reconciliation_passed),
        reconciliation_failures=tuple(str(f) for f in (model.reconciliation_failures or [])),
        fields=dict(model.fields or {}),
        field_confidences={k: float(v) for k, v in (model.field_confidences or {}).items()},
        created_at=model.created_at,
        line_items=tuple(dict(item) for item in (model.line_items or [])),
        routing_reasons=tuple(str(r) for r in (model.routing_reasons or [])),
        field_sources={str(k): dict(v) for k, v in (model.field_sources or {}).items()},
    )


class PostgresExtractionRepository:
    """Upsert-by-document: a re-run replaces the routing decision (``merge`` on
    the model's primary key, which the service sets deterministically from the
    document id — see ``IngestionService._record_extraction``)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert(self, record: ExtractionRecord) -> ExtractionRecord:
        model = ExtractionModel(
            id=uuid.UUID(record.id),
            document_id=uuid.UUID(record.document_id),
            engagement_id=uuid.UUID(record.engagement_id),
            document_type=record.document_type,
            routing=record.routing.value,
            verified=record.verified,
            reconciliation_passed=record.reconciliation_passed,
            reconciliation_failures=list(record.reconciliation_failures),
            fields=dict(record.fields),
            field_confidences=dict(record.field_confidences),
            line_items=[dict(item) for item in record.line_items],
            routing_reasons=list(record.routing_reasons),
            field_sources={k: dict(v) for k, v in record.field_sources.items()},
            created_at=record.created_at,
        )
        merged = await self._session.merge(model)
        await self._session.flush()
        await self._session.refresh(merged)
        return _to_extraction_entity(merged)

    async def get_for_document(self, document_id: str) -> ExtractionRecord | None:
        result = await self._session.execute(
            select(ExtractionModel).where(ExtractionModel.document_id == document_id)
        )
        model = result.scalars().first()
        return _to_extraction_entity(model) if model else None


def _to_layout_parse_entity(model: LayoutParseModel) -> LayoutParse:
    return LayoutParse(
        id=str(model.id),
        document_id=str(model.document_id),
        engagement_id=str(model.engagement_id),
        backend=ParserBackend(model.backend),
        overall_confidence=float(model.overall_confidence),
        has_handwriting=bool(model.has_handwriting),
        chart_estimate_count=int(model.chart_estimate_count),
        vision_threshold=float(model.vision_threshold),
        parsed=ParsedDocument.from_dict(dict(model.layout_json or {})),
        created_at=model.created_at,
        error=model.error,
    )


def _to_vision_reading_entity(model: VisionReadingModel) -> VisionReading:
    return VisionReading(
        id=str(model.id),
        document_id=str(model.document_id),
        engagement_id=str(model.engagement_id),
        page_number=int(model.page_number),
        status=VisionReadingStatus(model.status),
        model_alias=model.model_alias,
        llm_used=bool(model.llm_used),
        first_text=model.first_text,
        second_text=model.second_text,
        disagreements=tuple(
            VisionDisagreement(
                field_or_region=str(d.get("field_or_region", "")),
                first_value=str(d.get("first_value", "")),
                second_value=str(d.get("second_value", "")),
                note=str(d.get("note", "")),
            )
            for d in (model.disagreements or [])
            if isinstance(d, dict)
        ),
        note=model.note,
        created_at=model.created_at,
    )


def _to_review_item_entity(model: ParseReviewItemModel) -> ParseReviewItem:
    return ParseReviewItem(
        id=str(model.id),
        document_id=str(model.document_id),
        engagement_id=str(model.engagement_id),
        item_kind=model.item_kind,
        field_name=model.field_name,
        reason=ReviewItemReason(model.reason),
        confidence=float(model.confidence),
        snippet=(SourceSnippet.from_dict(dict(model.snippet_json)) if model.snippet_json else None),
        status=ReviewItemStatus(model.status),
        resolution=model.resolution,
        resolved_by=str(model.resolved_by) if model.resolved_by else None,
        created_at=model.created_at,
        resolved_at=model.resolved_at,
    )


class PostgresLayoutParseRepository:
    """Upsert-by-document, like extraction records: a re-parse replaces
    the parse on file (``merge`` on the model's primary key)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert(self, record: LayoutParse) -> LayoutParse:
        model = LayoutParseModel(
            id=uuid.UUID(record.id),
            document_id=uuid.UUID(record.document_id),
            engagement_id=uuid.UUID(record.engagement_id),
            backend=record.backend.value,
            overall_confidence=record.overall_confidence,
            has_handwriting=record.has_handwriting,
            chart_estimate_count=record.chart_estimate_count,
            vision_threshold=record.vision_threshold,
            layout_json=record.parsed.to_dict(),
            error=record.error,
            created_at=record.created_at,
        )
        merged = await self._session.merge(model)
        await self._session.flush()
        await self._session.refresh(merged)
        return _to_layout_parse_entity(merged)

    async def get_for_document(self, document_id: str) -> LayoutParse | None:
        result = await self._session.execute(
            select(LayoutParseModel).where(LayoutParseModel.document_id == document_id)
        )
        model = result.scalars().first()
        return _to_layout_parse_entity(model) if model else None


class PostgresVisionReadingRepository:
    """Append-only: every second-reader run is a new row."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, reading: VisionReading) -> VisionReading:
        model = VisionReadingModel(
            id=uuid.UUID(reading.id),
            document_id=uuid.UUID(reading.document_id),
            engagement_id=uuid.UUID(reading.engagement_id),
            page_number=reading.page_number,
            status=reading.status.value,
            model_alias=reading.model_alias,
            llm_used=reading.llm_used,
            first_text=reading.first_text,
            second_text=reading.second_text,
            disagreements=[
                {
                    "field_or_region": d.field_or_region,
                    "first_value": d.first_value,
                    "second_value": d.second_value,
                    "note": d.note,
                }
                for d in reading.disagreements
            ],
            note=reading.note,
            created_at=reading.created_at,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_vision_reading_entity(model)

    async def list_for_document(self, document_id: str) -> list[VisionReading]:
        result = await self._session.execute(
            select(VisionReadingModel)
            .where(VisionReadingModel.document_id == document_id)
            .order_by(VisionReadingModel.created_at.asc(), VisionReadingModel.id.asc())
        )
        return [_to_vision_reading_entity(m) for m in result.scalars().all()]


class PostgresParseReviewItemRepository:
    """Review queue: create at parse time, list pending per engagement,
    resolve with a human decision. Items are never deleted."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, item: ParseReviewItem) -> ParseReviewItem:
        model = ParseReviewItemModel(
            id=uuid.UUID(item.id),
            document_id=uuid.UUID(item.document_id),
            engagement_id=uuid.UUID(item.engagement_id),
            item_kind=item.item_kind,
            field_name=item.field_name,
            reason=item.reason.value,
            confidence=item.confidence,
            snippet_json=item.snippet.to_dict() if item.snippet else None,
            status=item.status.value,
            resolution=item.resolution,
            resolved_by=uuid.UUID(item.resolved_by) if item.resolved_by else None,
            created_at=item.created_at,
            resolved_at=item.resolved_at,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_review_item_entity(model)

    async def list_pending_for_engagement(self, engagement_id: str) -> list[ParseReviewItem]:
        result = await self._session.execute(
            select(ParseReviewItemModel)
            .where(ParseReviewItemModel.engagement_id == engagement_id)
            .where(ParseReviewItemModel.status == ReviewItemStatus.PENDING.value)
            .order_by(ParseReviewItemModel.created_at.asc(), ParseReviewItemModel.id.asc())
        )
        return [_to_review_item_entity(m) for m in result.scalars().all()]

    async def get(self, item_id: str) -> ParseReviewItem | None:
        result = await self._session.execute(
            select(ParseReviewItemModel).where(ParseReviewItemModel.id == item_id)
        )
        model = result.scalars().first()
        return _to_review_item_entity(model) if model else None

    async def resolve(
        self, *, item: ParseReviewItem, resolution: str, resolved_by: str
    ) -> ParseReviewItem:
        result = await self._session.execute(
            select(ParseReviewItemModel).where(ParseReviewItemModel.id == item.id)
        )
        model = result.scalar_one()
        model.status = ReviewItemStatus.RESOLVED.value
        model.resolution = resolution
        model.resolved_by = uuid.UUID(resolved_by)
        model.resolved_at = datetime.now(UTC)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_review_item_entity(model)


def _to_image_asset_entity(model: ImageAssetModel) -> ImageAsset:
    return ImageAsset(
        id=str(model.id),
        document_id=str(model.document_id),
        engagement_id=str(model.engagement_id),
        width=int(model.width),
        height=int(model.height),
        image_format=model.image_format,
        exif_json=dict(model.exif_json or {}),
        thumbnail_uri=model.thumbnail_uri,
        preview_uri=model.preview_uri,
        deskew_applied=bool(model.deskew_applied),
        photo_of_document=bool(model.photo_of_document),
        ocr_mean_confidence=(
            float(model.ocr_mean_confidence) if model.ocr_mean_confidence is not None else None
        ),
        created_at=model.created_at,
    )


def _to_archive_member_entity(model: ArchiveMemberModel) -> ArchiveMember:
    return ArchiveMember(
        id=str(model.id),
        parent_document_id=str(model.parent_document_id),
        engagement_id=str(model.engagement_id),
        member_filename=model.member_filename,
        member_mime_type=model.member_mime_type,
        member_sha256=model.member_sha256,
        child_document_id=str(model.child_document_id) if model.child_document_id else None,
        status=model.status,
        error=model.error,
        created_at=model.created_at,
    )


class PostgresImageAssetRepository:
    """Upsert-by-document, like extraction records."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert(self, asset: ImageAsset) -> ImageAsset:
        model = ImageAssetModel(
            id=uuid.UUID(asset.id),
            document_id=uuid.UUID(asset.document_id),
            engagement_id=uuid.UUID(asset.engagement_id),
            width=asset.width,
            height=asset.height,
            image_format=asset.image_format,
            exif_json=dict(asset.exif_json),
            thumbnail_uri=asset.thumbnail_uri,
            preview_uri=asset.preview_uri,
            deskew_applied=asset.deskew_applied,
            photo_of_document=asset.photo_of_document,
            ocr_mean_confidence=asset.ocr_mean_confidence,
            created_at=asset.created_at,
        )
        merged = await self._session.merge(model)
        await self._session.flush()
        await self._session.refresh(merged)
        return _to_image_asset_entity(merged)

    async def get_for_document(self, document_id: str) -> ImageAsset | None:
        result = await self._session.execute(
            select(ImageAssetModel).where(ImageAssetModel.document_id == document_id)
        )
        model = result.scalars().first()
        return _to_image_asset_entity(model) if model else None


class PostgresArchiveMemberRepository:
    """Append-only: every ZIP member is a new row."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, member: ArchiveMember) -> ArchiveMember:
        model = ArchiveMemberModel(
            id=uuid.UUID(member.id),
            parent_document_id=uuid.UUID(member.parent_document_id),
            engagement_id=uuid.UUID(member.engagement_id),
            member_filename=member.member_filename,
            member_mime_type=member.member_mime_type,
            member_sha256=member.member_sha256,
            child_document_id=(
                uuid.UUID(member.child_document_id) if member.child_document_id else None
            ),
            status=member.status,
            error=member.error,
            created_at=member.created_at,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_archive_member_entity(model)

    async def list_for_parent(self, parent_document_id: str) -> list[ArchiveMember]:
        result = await self._session.execute(
            select(ArchiveMemberModel)
            .where(ArchiveMemberModel.parent_document_id == parent_document_id)
            .order_by(ArchiveMemberModel.created_at.asc(), ArchiveMemberModel.id.asc())
        )
        return [_to_archive_member_entity(m) for m in result.scalars().all()]
