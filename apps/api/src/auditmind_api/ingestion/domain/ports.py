"""Repository and adapter ports for the Ingestion context.

The application layer depends on these interfaces; infrastructure provides the only
implementations. No SQLAlchemy, no filesystem, no parsing-library import belongs here.
"""

from __future__ import annotations

from typing import Protocol

from auditmind_api.ingestion.domain.entities import (
    ArchiveMember,
    Chunk,
    Document,
    DocumentStatus,
    ExtractionRecord,
    ImageAsset,
    PipelineRun,
)
from auditmind_api.ingestion.domain.layout import (
    LayoutParse,
    ParsedDocument,
    ParserBackend,
    ParseReviewItem,
    VisionReading,
)


class ExtractionRepository(Protocol):
    """Persistence for extraction records — one per document, upserted by
    ``document_id`` so a re-run replaces the routing decision rather than
    accumulating stale ones. The record is the audit trail of the routing
    decision; there is deliberately no delete path."""

    async def upsert(self, record: ExtractionRecord) -> ExtractionRecord: ...

    async def get_for_document(self, document_id: str) -> ExtractionRecord | None: ...


class PipelineRunRecorder(Protocol):
    """Persistence for ingestion pipeline runs — the audit record of every upload.

    ``create``/``update`` are separate because a run is created before its document exists
    (``document_id`` is null at creation) and updated as stages complete; ``update`` takes
    the whole run so the service can advance status/stage/counts in one call.
    """

    async def create(self, run: PipelineRun) -> PipelineRun: ...

    async def update(self, run: PipelineRun) -> PipelineRun: ...

    async def get(self, run_id: str) -> PipelineRun | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[PipelineRun]: ...


class BlobStorage(Protocol):
    async def put(
        self, *, engagement_id: str, document_id: str, filename: str, content: bytes
    ) -> str:
        """Stores raw bytes and returns a storage URI the ``Document`` row persists.

        This port is what makes swapping the local filesystem adapter for a real Azure Blob
        Storage adapter a change to one infrastructure file, never to application logic.
        """
        ...

    async def get(self, storage_uri: str) -> bytes: ...

    async def delete(self, storage_uri: str) -> None:
        """Removes a blob; missing is not an error. Used only to undo a half-finished upload."""
        ...


class ParserRouter(Protocol):
    """What the application layer depends on: "parse this content, given its mime type."

    The per-format parser protocol (``can_parse`` / ``parse(content)``) that a concrete router
    composes several of is an infrastructure-internal detail (``infrastructure/parsers.py``) —
    the application layer never needs to know a router is composed of swappable per-format
    parsers at all, only that it can hand over bytes and a mime type and get text back.
    """

    def parse(self, *, mime_type: str, content: bytes) -> str:
        """Returns extracted plain text. Raises ``DocumentParsingError`` or
        ``UnsupportedMimeTypeError`` on failure."""
        ...


class OcrTextExtractor(Protocol):
    """What the PDF parser depends on for scanned, image-only pages: OCR one
    page image (PNG bytes) into plain text. A separate port (not part of the
    parser itself) so the Tesseract adapter is swappable — Azure Document
    Intelligence or Docling later — and so tests substitute a fake without
    needing the binary."""

    def extract_text(self, image_png: bytes) -> str:
        """Returns the OCR'd text (possibly empty). Raises
        ``OcrUnavailableError`` when the OCR backend is not installed or
        cannot run — a deployment problem, not a document problem."""
        ...


class LayoutParser(Protocol):
    """Wave 7 — layout-aware parsing: "parse these bytes, given their mime
    type, preserving reading order, tables, and per-cell bounding boxes +
    confidence." The application layer depends only on this port; the
    shipped local parser and every vendor backend behind it are
    infrastructure. ``backend`` names which backend this instance is, so
    the parse record and the UI can say so honestly.

    ``render_page_image`` is optional (default ``None``): when a backend
    can render a page to PNG it does, so the vision second reader can be
    handed the page image; a backend that cannot render returns ``None``
    and the reader is told the image was unavailable rather than being
    handed a fabricated one."""

    @property
    def backend(self) -> ParserBackend: ...

    def parse_layout(self, *, mime_type: str, content: bytes) -> ParsedDocument:
        """Returns the layout-aware parse. Raises ``DocumentParsingError``
        or ``UnsupportedMimeTypeError`` on failure — the same failure
        contract as the plain-text ``ParserRouter``."""
        ...

    def render_page_image(self, *, content: bytes, page_number: int) -> bytes | None:
        """Renders one page (1-based) to PNG bytes for the vision second
        reader, or ``None`` when this backend cannot render pages."""
        return None


class VisionSecondReader(Protocol):
    """Wave 7 — the vision second reader: re-read one low-confidence page
    through a vision model via the Wave 1 router aliases (``audit-long-doc``
    by default, ``audit-primary`` as fallback), compare the two readings,
    and record disagreements. The result is labelled a second reading,
    never ground truth. No API keys exist in this environment, so the
    shipped implementation is config-driven and returns
    ``NOT_CONFIGURED`` until a deployment wires a gateway (see
    ``infrastructure/vision_reader.py``) — the port is what lets that
    wiring happen without touching application logic."""

    async def read_second(
        self,
        *,
        document_id: str,
        engagement_id: str,
        page_number: int,
        first_text: str,
        page_image_png: bytes | None,
    ) -> VisionReading: ...


class LayoutParseRepository(Protocol):
    """Persistence for layout parses — one per document, upserted by
    ``document_id`` like extraction records, so the latest parse is always
    the one on file. There is deliberately no delete path."""

    async def upsert(self, record: LayoutParse) -> LayoutParse: ...

    async def get_for_document(self, document_id: str) -> LayoutParse | None: ...


class VisionReadingRepository(Protocol):
    """Persistence for vision second-reader runs — append-only: every run
    is a measurement, never edited. A page re-read twice has two rows."""

    async def create(self, reading: VisionReading) -> VisionReading: ...

    async def list_for_document(self, document_id: str) -> list[VisionReading]: ...


class ParseReviewItemRepository(Protocol):
    """Persistence for the human review queue. Items are created by the
    ingestion service at parse time; resolving one is a human decision
    recorded with the resolver. Items are never deleted — a resolved item
    stays on file as the record of the decision."""

    async def create(self, item: ParseReviewItem) -> ParseReviewItem: ...

    async def list_pending_for_engagement(self, engagement_id: str) -> list[ParseReviewItem]: ...

    async def get(self, item_id: str) -> ParseReviewItem | None: ...

    async def resolve(
        self, *, item: ParseReviewItem, resolution: str, resolved_by: str
    ) -> ParseReviewItem: ...


class ImageInspector(Protocol):
    """What the application layer needs from image processing (Wave A):
    probe an image, normalise it to PNG for OCR, and render thumbnail +
    preview derivatives. The application layer never imports Pillow —
    the shipped adapter lives in ``infrastructure/image_processing.py``
    and tests substitute a fake."""

    def probe(self, content: bytes) -> tuple[int, int, str, dict[str, object]]:
        """Returns ``(width, height, format, exif)``. Raises
        ``DocumentParsingError`` when the bytes are not a readable image."""
        ...

    def normalise_png(self, content: bytes) -> tuple[bytes, bool, dict[str, object]]:
        """Normalises image bytes to PNG (EXIF orientation + best-effort
        deskew). Returns ``(png_bytes, deskew_applied, exif)``."""
        ...

    def thumbnail_png(self, png_bytes: bytes) -> bytes: ...

    def preview_png(self, png_bytes: bytes) -> bytes: ...


class ImageAssetRepository(Protocol):
    """Persistence for image assets — one per image document, upserted by
    ``document_id`` like extraction records, so the latest image
    provenance is always the one on file. No delete path."""

    async def upsert(self, asset: ImageAsset) -> ImageAsset: ...

    async def get_for_document(self, document_id: str) -> ImageAsset | None: ...


class ArchiveMemberRepository(Protocol):
    """Persistence for ZIP archive members — append-only: every member of
    every uploaded archive is a row, including members that failed to
    ingest (status ``failed`` with the reason)."""

    async def create(self, member: ArchiveMember) -> ArchiveMember: ...

    async def list_for_parent(self, parent_document_id: str) -> list[ArchiveMember]: ...


class DocumentRepository(Protocol):
    async def get_by_hash(self, *, engagement_id: str, sha256_hash: str) -> Document | None: ...

    async def create(self, document: Document) -> Document: ...

    async def update_status(self, *, document_id: str, status: DocumentStatus) -> None: ...

    async def get(self, document_id: str) -> Document | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[Document]:
        """Relies on the Row-Level Security context already bound on the session — no
        ``engagement_id`` filter is applied in the query itself beyond what the caller passes,
        matching the identity context's convention of trusting the database's own isolation
        guarantee wherever RLS covers the table."""
        ...


class ChunkRepository(Protocol):
    async def bulk_create(self, chunks: list[Chunk]) -> None: ...

    async def list_for_document(self, document_id: str) -> list[Chunk]: ...
