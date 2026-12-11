"""Wave A unit tests — IngestionService: image assets, photo review,
ZIP expansion, and the unified format path. In-memory fakes, no database
or filesystem; OCR is faked (no tesseract binary in this environment)."""

from __future__ import annotations

import io
import zipfile

import pytest
from PIL import Image

from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.entities import (
    ArchiveMember,
    Chunk,
    Document,
    DocumentStatus,
    ImageAsset,
)
from auditmind_api.ingestion.domain.layout import (
    LayoutPage,
    LayoutSource,
    ParsedDocument,
    ParserBackend,
    ParseReviewItem,
    ReviewItemReason,
    ReviewItemStatus,
)
from auditmind_api.ingestion.infrastructure.parsers import default_parser_router
from auditmind_api.shared.errors import NotFoundError, ValidationError


def _png_bytes(*, width: int = 200, height: int = 100) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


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
        self.documents[document_id] = Document(
            id=existing.id,
            engagement_id=existing.engagement_id,
            source_connector=existing.source_connector,
            original_filename=existing.original_filename,
            storage_uri=existing.storage_uri,
            sha256_hash=existing.sha256_hash,
            mime_type=existing.mime_type,
            status=status,
            ingested_at=existing.ingested_at,
            ingested_by=existing.ingested_by,
            duplicate_of=existing.duplicate_of,
        )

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
    """Plain-text parser for service tests, plus a fake OCR leg for images."""

    def __init__(self, text: str = "Invoice INV-10456 total 2321.70") -> None:
        self.text = text

    def parse(self, *, mime_type: str, content: bytes) -> str:
        return self.text


class FakeLayoutParser:
    def __init__(self, overall_confidence: float = 0.9) -> None:
        self.overall_confidence = overall_confidence

    @property
    def backend(self) -> ParserBackend:
        return ParserBackend.LOCAL

    def parse_layout(self, *, mime_type: str, content: bytes) -> ParsedDocument:
        page = LayoutPage(
            page_number=1,
            source=LayoutSource.OCR,
            text="Invoice INV-10456 total 2321.70",
            mean_confidence=self.overall_confidence,
        )
        return ParsedDocument(
            backend=ParserBackend.LOCAL,
            pages=(page,),
            text=page.text,
            overall_confidence=self.overall_confidence,
        )

    def render_page_image(self, *, content: bytes, page_number: int) -> bytes | None:
        return content if page_number == 1 else None


class FakeImageInspector:
    def __init__(self, exif: dict[str, object] | None = None) -> None:
        self.exif: dict[str, object] = exif or {}

    def probe(self, content: bytes) -> tuple[int, int, str, dict[str, object]]:
        return 200, 100, "PNG", dict(self.exif)

    def normalise_png(self, content: bytes) -> tuple[bytes, bool, dict[str, object]]:
        return content, False, dict(self.exif)

    def thumbnail_png(self, png_bytes: bytes) -> bytes:
        return b"thumbnail"

    def preview_png(self, png_bytes: bytes) -> bytes:
        return b"preview"


class FakeImageAssetRepository:
    def __init__(self) -> None:
        self.assets: dict[str, ImageAsset] = {}

    async def upsert(self, asset: ImageAsset) -> ImageAsset:
        self.assets[asset.document_id] = asset
        return asset

    async def get_for_document(self, document_id: str) -> ImageAsset | None:
        return self.assets.get(document_id)


class FakeArchiveMemberRepository:
    def __init__(self) -> None:
        self.members: list[ArchiveMember] = []

    async def create(self, member: ArchiveMember) -> ArchiveMember:
        self.members.append(member)
        return member

    async def list_for_parent(self, parent_document_id: str) -> list[ArchiveMember]:
        return [m for m in self.members if m.parent_document_id == parent_document_id]


class FakeReviewItemRepository:
    def __init__(self) -> None:
        self.items: list[ParseReviewItem] = []

    async def create(self, item: ParseReviewItem) -> ParseReviewItem:
        self.items.append(item)
        return item

    async def list_pending_for_engagement(self, engagement_id: str) -> list[ParseReviewItem]:
        return [
            i
            for i in self.items
            if i.engagement_id == engagement_id and i.status is ReviewItemStatus.PENDING
        ]

    async def get(self, item_id: str) -> ParseReviewItem | None:
        return next((i for i in self.items if i.id == item_id), None)

    async def resolve(
        self, *, item: ParseReviewItem, resolution: str, resolved_by: str
    ) -> ParseReviewItem:
        return item


def _service(
    *,
    layout_confidence: float = 0.9,
    exif: dict[str, object] | None = None,
    parser: object | None = None,
) -> tuple[
    IngestionService,
    FakeImageAssetRepository,
    FakeArchiveMemberRepository,
    FakeReviewItemRepository,
    FakeBlobStorage,
]:
    assets = FakeImageAssetRepository()
    members = FakeArchiveMemberRepository()
    reviews = FakeReviewItemRepository()
    storage = FakeBlobStorage()
    service = IngestionService(
        FakeDocumentRepository(),
        FakeChunkRepository(),
        storage,
        parser if parser is not None else FakeParserRouter(),  # type: ignore[arg-type]
        layout_parser=FakeLayoutParser(layout_confidence),  # type: ignore[arg-type]
        review_item_repository=reviews,  # type: ignore[arg-type]
        image_inspector=FakeImageInspector(exif),
        image_asset_repository=assets,  # type: ignore[arg-type]
        archive_member_repository=members,  # type: ignore[arg-type]
    )
    return service, assets, members, reviews, storage


async def test_image_ingest_records_asset_with_provenance() -> None:
    service, assets, _members, _reviews, storage = _service(exif={"Make": "Phone", "Model": "X1"})
    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="invoice-photo.png",
        content=_png_bytes(),
        mime_type="image/png",
        ingested_by="user-1",
    )
    assert document.status == DocumentStatus.PARSED
    asset = await service.get_image_asset(document.id)
    assert (asset.width, asset.height) == (200, 100)
    assert asset.image_format == "PNG"
    assert asset.exif_json["Make"] == "Phone"
    assert asset.photo_of_document is True
    assert asset.ocr_mean_confidence == pytest.approx(0.9)
    assert asset.thumbnail_uri is not None and asset.preview_uri is not None
    # Thumbnail + preview derivatives are stored blobs, retrievable.
    content, media_type = await service.get_image_preview(
        document_id=document.id, engagement_id="eng-1", kind="thumbnail"
    )
    assert content == b"thumbnail" and media_type == "image/png"
    assert len(storage.stored) == 3  # original + thumbnail + preview


async def test_image_preview_refuses_wrong_kind_and_other_engagement() -> None:
    service, _assets, _members, _reviews, _storage = _service()
    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="scan.png",
        content=_png_bytes(),
        mime_type="image/png",
        ingested_by="user-1",
    )
    with pytest.raises(ValidationError):
        await service.get_image_preview(document_id=document.id, engagement_id="eng-1", kind="full")
    with pytest.raises(NotFoundError):
        await service.get_image_preview(
            document_id=document.id, engagement_id="eng-2", kind="preview"
        )


async def test_low_confidence_image_goes_to_review_queue() -> None:
    service, _assets, _members, reviews, _storage = _service(layout_confidence=0.5)
    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="blurry-photo.jpg",
        content=_png_bytes(),
        mime_type="image/jpeg",
        ingested_by="user-1",
    )
    assert document.status == DocumentStatus.PARSED
    items = await service.list_review_queue("eng-1")
    assert any(
        item.reason is ReviewItemReason.LOW_CONFIDENCE and item.item_kind == "page"
        for item in items
    )
    assert reviews.items[0].confidence == pytest.approx(0.5)


async def test_high_confidence_image_has_no_low_confidence_review_item() -> None:
    service, _assets, _members, _reviews, _storage = _service(layout_confidence=0.95)
    await service.ingest_document(
        engagement_id="eng-1",
        filename="clean-scan.png",
        content=_png_bytes(),
        mime_type="image/png",
        ingested_by="user-1",
    )
    assert await service.list_review_queue("eng-1") == []


async def test_zip_expands_members_each_with_own_provenance() -> None:
    service, _assets, members, _reviews, _storage = _service(parser=default_parser_router())
    parent = await service.ingest_document(
        engagement_id="eng-1",
        filename="bundle.zip",
        content=_zip_bytes(
            {
                "invoice.txt": b"Invoice INV-1 total 100",
                "notes.md": b"# Notes\nplain text",
            }
        ),
        mime_type="application/zip",
        ingested_by="user-1",
    )
    assert parent.status == DocumentStatus.PARSED
    recorded = await service.list_archive_members(parent.id)
    assert [m.member_filename for m in recorded] == ["invoice.txt", "notes.md"]
    assert all(m.status == "ingested" for m in recorded)
    assert all(m.child_document_id for m in recorded)
    assert members.members[0].member_sha256 != members.members[1].member_sha256


async def test_zip_records_unsupported_member_as_failed_not_silent() -> None:
    service, _assets, _members, _reviews, _storage = _service(parser=default_parser_router())
    parent = await service.ingest_document(
        engagement_id="eng-1",
        filename="mixed.zip",
        content=_zip_bytes(
            {
                "good.txt": b"Invoice INV-2 total 50",
                "run.exe": b"MZ binary",
                "nested.zip": _zip_bytes({"inner.txt": b"inner"}),
            }
        ),
        mime_type="application/zip",
        ingested_by="user-1",
    )
    assert parent.status == DocumentStatus.PARSED
    recorded = await service.list_archive_members(parent.id)
    by_name = {m.member_filename: m for m in recorded}
    assert by_name["good.txt"].status == "ingested"
    assert by_name["run.exe"].status == "failed"
    assert "No parser available" in (by_name["run.exe"].error or "")
    assert by_name["nested.zip"].status == "failed"
    assert "Nested archives" in (by_name["nested.zip"].error or "")


async def test_zip_with_no_ingestible_member_fails_loudly() -> None:
    service, _assets, _members, _reviews, _storage = _service(parser=default_parser_router())
    with pytest.raises(Exception, match="No member of this ZIP archive could be ingested"):
        await service.ingest_document(
            engagement_id="eng-1",
            filename="bad.zip",
            content=_zip_bytes({"run.exe": b"MZ binary"}),
            mime_type="application/zip",
            ingested_by="user-1",
        )


async def test_zip_duplicate_member_is_recorded_as_duplicate() -> None:
    service, _assets, _members, _reviews, _storage = _service(parser=default_parser_router())
    first = await service.ingest_document(
        engagement_id="eng-1",
        filename="bundle.zip",
        content=_zip_bytes({"a.txt": b"same content"}),
        mime_type="application/zip",
        ingested_by="user-1",
    )
    second = await service.ingest_document(
        engagement_id="eng-1",
        filename="bundle2.zip",
        # Same "a.txt" content (so it dedups), plus a different member so
        # the archive bytes — and therefore the archive's own hash — differ.
        content=_zip_bytes({"a.txt": b"same content", "b.txt": b"other content"}),
        mime_type="application/zip",
        ingested_by="user-1",
    )
    assert second.status == DocumentStatus.PARSED
    assert second.id != first.id
    recorded = await service.list_archive_members(second.id)
    by_name = {m.member_filename: m for m in recorded}
    assert by_name["a.txt"].status == "duplicate"
    assert by_name["a.txt"].child_document_id is not None
    assert by_name["b.txt"].status == "ingested"
    assert first.id != second.id


async def test_docx_ingests_through_unified_path_with_real_parser() -> None:
    service, _assets, _members, _reviews, _storage = _service(parser=default_parser_router())
    body = "".join(
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in ["Invoice INV-9", "Total $42"]
    )
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body>' + body + "</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="invoice.docx",
        content=buffer.getvalue(),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ingested_by="user-1",
    )
    assert document.status == DocumentStatus.PARSED


async def test_unsupported_mime_type_fails_loudly_and_marks_failed() -> None:
    service, _assets, _members, _reviews, _storage = _service(parser=default_parser_router())
    with pytest.raises(Exception, match="No parser available"):
        await service.ingest_document(
            engagement_id="eng-1",
            filename="run.exe",
            content=b"MZ binary",
            mime_type="application/x-executable",
            ingested_by="user-1",
        )


async def test_octet_stream_upload_resolves_from_extension() -> None:
    service, _assets, _members, _reviews, _storage = _service(parser=default_parser_router())
    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="notes.txt",
        content=b"plain text notes",
        mime_type="application/octet-stream",
        ingested_by="user-1",
    )
    assert document.status == DocumentStatus.PARSED
    assert document.mime_type == "text/plain"


async def test_get_image_asset_404s_for_non_image_document() -> None:
    service, _assets, _members, _reviews, _storage = _service()
    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="notes.txt",
        content=b"plain text",
        mime_type="text/plain",
        ingested_by="user-1",
    )
    with pytest.raises(NotFoundError):
        await service.get_image_asset(document.id)


async def test_image_asset_without_inspector_is_not_recorded_but_upload_succeeds() -> None:
    service = IngestionService(
        FakeDocumentRepository(),
        FakeChunkRepository(),
        FakeBlobStorage(),
        FakeParserRouter(),
        layout_parser=FakeLayoutParser(0.9),  # type: ignore[arg-type]
    )
    document = await service.ingest_document(
        engagement_id="eng-1",
        filename="scan.png",
        content=_png_bytes(),
        mime_type="image/png",
        ingested_by="user-1",
    )
    assert document.status == DocumentStatus.PARSED
    with pytest.raises(NotFoundError):
        await service.get_image_asset(document.id)
