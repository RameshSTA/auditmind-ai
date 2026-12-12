"""Unit tests for the Wave 7 ingestion-service wiring — layout parse,
vision second reading, source snippets, and the review queue — against
in-memory fakes, no database or filesystem involved."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from auditmind_api.ingestion.application.layout import compare_readings
from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.entities import (
    Chunk,
    Document,
    DocumentStatus,
)
from auditmind_api.ingestion.domain.layout import (
    BoundingBox,
    LayoutBlock,
    LayoutPage,
    LayoutSource,
    ParsedDocument,
    ParserBackend,
    ParseReviewItem,
    ReviewItemReason,
    ReviewItemStatus,
    VisionDisagreement,
    VisionReading,
    VisionReadingStatus,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

INVOICE_TEXT = (
    "MERIDIAN LOGISTICS INC.\n"
    "Invoice Number: INV-10456\n"
    "Invoice Date: October 12, 2026\n"
    "Total Due: $2,321.70\n"
)


class FakeDocumentRepository:
    def __init__(self) -> None:
        self.documents: dict[str, Document] = {}

    async def get_by_hash(self, *, engagement_id: str, sha256_hash: str) -> Document | None:
        for doc in self.documents.values():
            if doc.engagement_id == engagement_id and doc.sha256_hash == sha256_hash:
                return doc
        return None

    async def create(self, document: Document) -> Document:
        self.documents[document.id] = document
        return document

    async def update_status(self, *, document_id: str, status: DocumentStatus) -> None:
        existing = self.documents[document_id]
        self.documents[document_id] = replace(existing, status=status)

    async def get(self, document_id: str) -> Document | None:
        return self.documents.get(document_id)

    async def list_for_engagement(self, engagement_id: str) -> list[Document]:
        return [d for d in self.documents.values() if d.engagement_id == engagement_id]


class FakeChunkRepository:
    def __init__(self) -> None:
        self.chunks: list[Chunk] = []

    async def bulk_create(self, chunks: list[Chunk]) -> None:
        self.chunks.extend(chunks)

    async def list_for_document(self, document_id: str) -> list[Chunk]:
        return [c for c in self.chunks if c.document_id == document_id]


class FakeBlobStorage:
    def __init__(self) -> None:
        self.stored: dict[str, bytes] = {}

    async def put(
        self, *, engagement_id: str, document_id: str, filename: str, content: bytes
    ) -> str:
        uri = f"{engagement_id}/{document_id}__{filename}"
        self.stored[uri] = content
        return uri

    async def get(self, storage_uri: str) -> bytes:
        return self.stored[storage_uri]


class FakeParserRouter:
    def __init__(self, text_to_return: str = "extracted text") -> None:
        self.text_to_return = text_to_return

    def parse(self, *, mime_type: str, content: bytes) -> str:
        return self.text_to_return


def _page(text: str, *, page_number: int, mean_confidence: float) -> LayoutPage:
    blocks: list[LayoutBlock] = []
    offset = 0
    for line in text.splitlines():
        blocks.append(
            LayoutBlock(
                kind="text",
                text=line,
                bbox=BoundingBox(page_number=page_number, x0=0.05, y0=0.03, x1=0.95, y1=0.12),
                confidence=mean_confidence,
                char_start=offset,
                char_end=offset + len(line),
            )
        )
        offset += len(line) + 1
    return LayoutPage(
        page_number=page_number,
        source=LayoutSource.NATIVE_TEXT,
        text=text,
        blocks=tuple(blocks),
        tables=(),
        mean_confidence=mean_confidence,
    )


def _parsed() -> ParsedDocument:
    pages = (
        _page(INVOICE_TEXT, page_number=1, mean_confidence=0.99),
        _page("Scanned line one\nScanned line two", page_number=2, mean_confidence=0.60),
    )
    return ParsedDocument(
        backend=ParserBackend.LOCAL,
        pages=pages,
        text="\n\n".join(p.text for p in pages),
        overall_confidence=0.80,
    )


class FakeLayoutParser:
    backend = ParserBackend.LOCAL

    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.calls: list[str] = []

    def parse_layout(self, *, mime_type: str, content: bytes) -> ParsedDocument:
        self.calls.append(mime_type)
        if self.should_fail:
            raise ValueError("simulated layout failure")
        return _parsed()

    def render_page_image(self, *, content: bytes, page_number: int) -> bytes | None:
        return b"fake-png-bytes"


class FakeVisionReader:
    def __init__(self, *, disagree_on_page_2: bool = True) -> None:
        self.disagree_on_page_2 = disagree_on_page_2
        self.calls: list[int] = []

    async def read_second(
        self,
        *,
        document_id: str,
        engagement_id: str,
        page_number: int,
        first_text: str,
        page_image_png: bytes | None,
    ) -> VisionReading:
        self.calls.append(page_number)
        disagreements: tuple[VisionDisagreement, ...] = ()
        if page_number == 2 and self.disagree_on_page_2:
            disagreements = compare_readings(
                first_text, "Scanned line one\nScanned line TWO", page_number=2
            )
        return VisionReading(
            id=str(uuid.uuid4()),
            document_id=document_id,
            engagement_id=engagement_id,
            page_number=page_number,
            status=(
                VisionReadingStatus.DISAGREEMENT if disagreements else VisionReadingStatus.AGREEMENT
            ),
            model_alias="audit-long-doc",
            llm_used=True,
            first_text=first_text,
            second_text=("Scanned line one\nScanned line TWO" if disagreements else first_text),
            disagreements=disagreements,
            note="Second reading, not ground truth.",
            created_at=datetime.now(UTC),
        )


class FakeLayoutParseRepository:
    def __init__(self) -> None:
        self.records: dict[str, object] = {}

    async def upsert(self, record: object) -> object:
        from auditmind_api.ingestion.domain.layout import LayoutParse

        assert isinstance(record, LayoutParse)
        self.records[record.document_id] = record
        return record

    async def get_for_document(self, document_id: str) -> object | None:
        return self.records.get(document_id)


class FakeVisionReadingRepository:
    def __init__(self) -> None:
        self.readings: list[VisionReading] = []

    async def create(self, reading: VisionReading) -> VisionReading:
        self.readings.append(reading)
        return reading

    async def list_for_document(self, document_id: str) -> list[VisionReading]:
        return [r for r in self.readings if r.document_id == document_id]


class FakeReviewItemRepository:
    def __init__(self) -> None:
        self.items: dict[str, ParseReviewItem] = {}

    async def create(self, item: ParseReviewItem) -> ParseReviewItem:
        self.items[item.id] = item
        return item

    async def list_pending_for_engagement(self, engagement_id: str) -> list[ParseReviewItem]:
        return [
            item
            for item in self.items.values()
            if item.engagement_id == engagement_id and item.status is ReviewItemStatus.PENDING
        ]

    async def get(self, item_id: str) -> ParseReviewItem | None:
        return self.items.get(item_id)

    async def resolve(
        self, *, item: ParseReviewItem, resolution: str, resolved_by: str
    ) -> ParseReviewItem:
        resolved = replace(
            item,
            status=ReviewItemStatus.RESOLVED,
            resolution=resolution,
            resolved_by=resolved_by,
            resolved_at=datetime.now(UTC),
        )
        self.items[item.id] = resolved
        return resolved


class FakeExtractionRepository:
    def __init__(self) -> None:
        self.records: dict[str, object] = {}

    async def upsert(self, record: object) -> object:
        from auditmind_api.ingestion.domain.entities import ExtractionRecord

        assert isinstance(record, ExtractionRecord)
        self.records[record.document_id] = record
        return record

    async def get_for_document(self, document_id: str) -> object | None:
        return self.records.get(document_id)


def _service(
    *,
    layout_parser: FakeLayoutParser | None = None,
    vision_reader: FakeVisionReader | None = None,
) -> tuple[
    IngestionService,
    FakeLayoutParseRepository,
    FakeVisionReadingRepository,
    FakeReviewItemRepository,
    FakeExtractionRepository,
]:
    layout_parses = FakeLayoutParseRepository()
    vision_readings = FakeVisionReadingRepository()
    review_items = FakeReviewItemRepository()
    extractions = FakeExtractionRepository()
    service = IngestionService(
        FakeDocumentRepository(),
        FakeChunkRepository(),
        FakeBlobStorage(),
        FakeParserRouter(text_to_return=INVOICE_TEXT),
        extraction_repository=extractions,
        layout_parser=layout_parser,
        vision_reader=vision_reader,
        layout_parse_repository=layout_parses,
        vision_reading_repository=vision_readings,
        review_item_repository=review_items,
        vision_threshold=0.80,
    )
    return service, layout_parses, vision_readings, review_items, extractions


async def _ingest(service: IngestionService) -> object:
    return await service.ingest_document(
        engagement_id="eng-1",
        filename="invoice.pdf",
        content=b"%PDF-fake",
        mime_type="application/pdf",
        ingested_by="user-1",
    )


async def test_ingest_runs_layout_parse_and_attaches_snippets() -> None:
    service, layout_parses, _, review_items, extractions = _service(
        layout_parser=FakeLayoutParser(), vision_reader=FakeVisionReader()
    )
    document = await _ingest(service)

    assert document.status == DocumentStatus.PARSED
    record = await service.get_layout_parse(document.id)
    assert record.backend is ParserBackend.LOCAL
    assert len(record.parsed.pages) == 2
    extraction = await service.get_extraction(document.id)
    sources = extraction.field_sources
    assert sources["invoice_number"]["text"] == "Invoice Number: INV-10456"
    assert sources["invoice_number"]["page_number"] == 1
    assert sources["invoice_number"]["bbox"]["x0"] == pytest.approx(0.05)
    assert sources["total"]["text"] == "Total Due: $2,321.70"
    assert extractions.records[document.id] is extraction


async def test_vision_reader_runs_only_for_low_confidence_pages() -> None:
    reader = FakeVisionReader()
    service, _, vision_readings, review_items, _ = _service(
        layout_parser=FakeLayoutParser(), vision_reader=reader
    )
    document = await _ingest(service)

    # Page 1 (0.99) is above the 0.80 threshold; page 2 (0.60) is not.
    assert reader.calls == [2]
    readings = await service.list_vision_readings(document.id)
    assert len(readings) == 1
    assert readings[0].status is VisionReadingStatus.DISAGREEMENT
    assert readings[0].llm_used is True
    # The disagreement lands in the review queue alongside the
    # low-confidence vendor field (0.90 → review).
    queue = await service.list_review_queue("eng-1")
    reasons = {item.reason for item in queue}
    assert ReviewItemReason.VISION_DISAGREEMENT in reasons
    assert ReviewItemReason.LOW_CONFIDENCE in reasons


async def test_ingest_without_layout_parser_behaves_as_before() -> None:
    service, layout_parses, _, _, extractions = _service()
    document = await _ingest(service)

    assert document.status == DocumentStatus.PARSED
    with pytest.raises(NotFoundError, match="No layout parse"):
        await service.get_layout_parse(document.id)
    assert await service.list_vision_readings(document.id) == []
    assert await service.list_review_queue("eng-1") == []
    # Extraction still runs — with no snippets, not fabricated ones.
    extraction = await service.get_extraction(document.id)
    assert extraction.field_sources == {}


async def test_layout_failure_never_fails_the_upload() -> None:
    service, layout_parses, _, _, _ = _service(layout_parser=FakeLayoutParser(should_fail=True))
    document = await _ingest(service)

    assert document.status == DocumentStatus.PARSED
    record = await service.get_layout_parse(document.id)
    assert record.error == "simulated layout failure"
    assert record.parsed.pages == ()


async def test_review_items_are_not_duplicated_on_a_second_derivation() -> None:
    service, _, _, review_items, _ = _service(
        layout_parser=FakeLayoutParser(), vision_reader=FakeVisionReader()
    )
    document = await _ingest(service)
    first_count = len(await service.list_review_queue("eng-1"))
    assert first_count > 0
    # A pipeline re-run derives the same items again — the service skips
    # items that already sit pending for the document.
    parsed = _parsed()
    from auditmind_api.ingestion.application.extraction import extract_invoice_fields

    await service._create_review_items(
        document_id=document.id,
        engagement_id="eng-1",
        parsed=parsed,
        extraction=extract_invoice_fields(INVOICE_TEXT),
        readings=(),
    )
    assert len(await service.list_review_queue("eng-1")) == first_count


async def test_resolve_review_item_happy_path_and_guards() -> None:
    service, _, _, _, _ = _service(
        layout_parser=FakeLayoutParser(), vision_reader=FakeVisionReader()
    )
    await _ingest(service)
    queue = await service.list_review_queue("eng-1")
    item = queue[0]

    resolved = await service.resolve_review_item(
        engagement_id="eng-1",
        item_id=item.id,
        actor_id="user-1",
        resolution="Confirmed against the bank statement.",
    )
    assert resolved.status is ReviewItemStatus.RESOLVED
    assert resolved.resolution == "Confirmed against the bank statement."
    assert resolved.resolved_by == "user-1"
    assert item.id not in {i.id for i in await service.list_review_queue("eng-1")}

    with pytest.raises(ValidationError, match="already resolved"):
        await service.resolve_review_item(
            engagement_id="eng-1",
            item_id=item.id,
            actor_id="user-1",
            resolution="Again.",
        )
    with pytest.raises(NotFoundError, match="not found"):
        await service.resolve_review_item(
            engagement_id="eng-other",
            item_id=item.id,
            actor_id="user-1",
            resolution="Wrong engagement.",
        )
    other = (await service.list_review_queue("eng-1"))[0]
    with pytest.raises(ValidationError, match="resolution is required"):
        await service.resolve_review_item(
            engagement_id="eng-1",
            item_id=other.id,
            actor_id="user-1",
            resolution="   ",
        )


async def test_get_layout_parse_404s_without_a_record() -> None:
    service, _, _, _, _ = _service()
    with pytest.raises(NotFoundError, match="No layout parse"):
        await service.get_layout_parse("missing-doc")
