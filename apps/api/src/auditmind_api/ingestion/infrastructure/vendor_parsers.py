"""Swappable layout-parser vendor backends (Wave 7) + the backend factory.

The parser port (``domain.ports.LayoutParser``) is what the application
layer depends on; this module is where backends are chosen and built. The
shipped default is ``local`` (``layout_parsers.LocalLayoutParser``) — the
only backend that works with what is already installed. Every other
backend is config-driven and fails fast naming exactly what it needs;
nothing here ever pretends a vendor read a document it did not.

Backends and what enables them (full matrix in
``docs/multimodal-parsing-wave7.md``):

* ``local`` — always available. Native PDF text + Tesseract OCR layout.
* ``docling`` — open-source, runs locally. Needs the ``docling`` package
  (``pip install docling``); the adapter is **unverified against a live
  Docling install** (no Docling here) and says so.
* ``llamaparse`` — needs ``AUDITMIND_LLAMAPARSE_API_KEY``. Real HTTP
  client (upload → poll → JSON result, httpx with injectable transport,
  the Xero-connector pattern); **unverified against the live vendor API**
  — the response mapping is guarded and raises naming the mismatch, and
  live proof with a key is a Mac item.
* ``landingai`` / ``textract`` / ``document_ai`` — registered so the
  factory and the status endpoint know them, but their live clients are
  **not implemented in this build**: calling one raises
  ``DocumentParsingError`` saying so, with the exact credentials/setup the
  client needs. This is the same honesty pattern as Xero token
  persistence ("not implemented in this phase") — a named gap, never a
  silent local fallback (a caller that asked for a vendor must not get
  the local parser's output relabelled as the vendor's).
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from auditmind_api.ingestion.application.exceptions import (
    DocumentParsingError,
    ParserNotConfiguredError,
)
from auditmind_api.ingestion.domain.layout import (
    BoundingBox,
    HandwritingStatus,
    LayoutBlock,
    LayoutCell,
    LayoutPage,
    LayoutSource,
    LayoutTable,
    ParsedDocument,
    ParserBackend,
)
from auditmind_api.ingestion.domain.ports import LayoutParser
from auditmind_api.ingestion.infrastructure.layout_parsers import LocalLayoutParser
from auditmind_api.shared.settings import Settings

#: LlamaParse Cloud API (api.cloud.llamaindex.ai). The upload → poll →
#: result flow follows the vendor's documented job API; the *response
#: mapping* is unverified against a live call — see the module docstring.
_LLAMAPARSE_BASE_URL = "https://api.cloud.llamaindex.ai"
_LLAMAPARSE_POLL_INTERVAL_SECONDS = 2.0
_LLAMAPARSE_MAX_POLLS = 30

#: Markdown tables carry no coordinates, so cell boxes are estimated bands
#: (equal column splits across the page width, equal row splits down the
#: table's band) — documented here and in the engineering doc, never
#: presented as measured glyph boxes.
_MARKDOWN_TABLE_CONFIDENCE = 0.90


def markdown_tables_to_layout(markdown: str, *, page_number: int) -> list[LayoutTable]:
    """Extracts GitHub-style markdown tables (``| a | b |`` + separator
    row) into ``LayoutTable`` values. The header row is row 0; a table
    with no body rows is skipped. Cell boxes are estimated bands (see the
    module docstring) — the structure is real, the coordinates are not
    measured, and the table confidence (0.90) says so."""
    tables: list[LayoutTable] = []
    lines = markdown.splitlines()
    index = 0
    while index < len(lines):
        if not _is_markdown_table_row(lines[index]):
            index += 1
            continue
        header_cells = _split_markdown_row(lines[index])
        if index + 1 >= len(lines) or not _is_markdown_separator(lines[index + 1]):
            index += 1
            continue
        body_start = index + 2
        body_end = body_start
        while body_end < len(lines) and _is_markdown_table_row(lines[body_end]):
            body_end += 1
        body_rows = [_split_markdown_row(lines[i]) for i in range(body_start, body_end)]
        if not body_rows:
            index = body_end
            continue
        col_count = max(len(header_cells), max(len(r) for r in body_rows))
        row_count = len(body_rows) + 1
        rows: list[tuple[LayoutCell, ...]] = []
        for row_index in range(row_count):
            cells: list[LayoutCell] = []
            raw = header_cells if row_index == 0 else body_rows[row_index - 1]
            for col_index in range(col_count):
                text = raw[col_index] if col_index < len(raw) else ""
                cells.append(
                    LayoutCell(
                        row=row_index,
                        col=col_index,
                        text=text,
                        bbox=BoundingBox(
                            page_number=page_number,
                            x0=col_index / col_count,
                            y0=row_index / row_count,
                            x1=(col_index + 1) / col_count,
                            y1=(row_index + 1) / row_count,
                        ),
                        confidence=_MARKDOWN_TABLE_CONFIDENCE,
                        is_empty=not text.strip(),
                    )
                )
            rows.append(tuple(cells))
        tables.append(
            LayoutTable(
                bbox=BoundingBox.full_page(page_number),
                rows=tuple(rows),
                confidence=_MARKDOWN_TABLE_CONFIDENCE,
                header_rows=1,
            )
        )
        index = body_end
    return tables


def _is_markdown_table_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|") and "|" in stripped[1:-1]


def _is_markdown_separator(line: str) -> bool:
    stripped = line.strip()
    if not _is_markdown_table_row(stripped):
        return False
    cells = _split_markdown_row(stripped)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def _split_markdown_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _markdown_to_page(markdown: str, *, page_number: int, source: LayoutSource) -> LayoutPage:
    tables = markdown_tables_to_layout(markdown, page_number=page_number)
    text_lines = [line for line in markdown.splitlines() if line.strip()]
    text = "\n".join(text_lines)
    blocks: list[LayoutBlock] = []
    char_offset = 0
    total = max(len(text_lines), 1)
    for line_index, line in enumerate(text_lines):
        stripped = line.strip()
        blocks.append(
            LayoutBlock(
                kind="table" if _is_markdown_table_row(line) else "text",
                text=stripped,
                bbox=BoundingBox(
                    page_number=page_number,
                    x0=0.0,
                    y0=line_index / total,
                    x1=1.0,
                    y1=(line_index + 1) / total,
                ),
                confidence=_MARKDOWN_TABLE_CONFIDENCE,
                char_start=char_offset,
                char_end=char_offset + len(stripped),
            )
        )
        char_offset += len(stripped) + 1
    confidences = [block.confidence for block in blocks]
    return LayoutPage(
        page_number=page_number,
        source=source,
        text=text,
        blocks=tuple(blocks),
        tables=tuple(tables),
        mean_confidence=sum(confidences) / len(confidences) if confidences else 1.0,
        handwriting=HandwritingStatus.UNSUPPORTED,
    )


class LlamaParseLayoutParser:
    """LlamaParse (layout-aware, tables/charts/equations/handwriting,
    LLM-ready Markdown) via the Cloud API. Real HTTP client with
    injectable transport; **unverified against the live vendor API** —
    the job flow (upload → poll → JSON result) follows the vendor's
    documented API, but no key exists here, so no live call has ever run
    and the mapping raises ``DocumentParsingError`` naming the mismatch
    when a response does not match the expected shape."""

    def __init__(
        self,
        api_key: str,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not api_key.strip():
            raise ParserNotConfiguredError(
                "LlamaParse is not configured: set AUDITMIND_LLAMAPARSE_API_KEY "
                "to a LlamaCloud API key (https://cloud.llamaindex.ai — create "
                "a key, then set the variable). The local parser remains the "
                "default until then."
            )
        self._api_key = api_key
        self._http_client = http_client

    @property
    def backend(self) -> ParserBackend:
        return ParserBackend.LLAMAPARSE

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in {"application/pdf", "text/plain"}

    def parse_layout(self, *, mime_type: str, content: bytes) -> ParsedDocument:
        """Upload → poll → JSON result. Synchronous polling with a bounded
        wait (30 × 2s); a job that never finishes is a parse failure, not
        an infinite wait."""
        client = self._http_client or httpx.Client(timeout=60.0)
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            upload = client.post(
                f"{_LLAMAPARSE_BASE_URL}/api/parsing/upload",
                headers=headers,
                files={"file": ("document", content, mime_type)},
                data={"language": "en"},
            )
        except httpx.HTTPError as exc:
            raise DocumentParsingError(f"LlamaParse upload failed (transport): {exc}") from exc
        if upload.status_code != 200:
            raise DocumentParsingError(f"LlamaParse upload failed: HTTP {upload.status_code}.")
        try:
            job_id = str(upload.json()["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise DocumentParsingError(
                "LlamaParse upload returned an unexpected response (no job id)."
            ) from exc
        status = "PENDING"
        for _ in range(_LLAMAPARSE_MAX_POLLS):
            try:
                job = client.get(
                    f"{_LLAMAPARSE_BASE_URL}/api/parsing/job/{job_id}",
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                raise DocumentParsingError(
                    f"LlamaParse job poll failed (transport): {exc}"
                ) from exc
            if job.status_code != 200:
                raise DocumentParsingError(f"LlamaParse job poll failed: HTTP {job.status_code}.")
            try:
                status = str(job.json()["status"])
            except (ValueError, KeyError, TypeError) as exc:
                raise DocumentParsingError(
                    "LlamaParse job poll returned an unexpected response."
                ) from exc
            if status in ("SUCCESS", "ERROR", "CANCELLED"):
                break
            time.sleep(_LLAMAPARSE_POLL_INTERVAL_SECONDS)
        if status != "SUCCESS":
            raise DocumentParsingError(
                f"LlamaParse job {job_id} did not succeed (status {status})."
            )
        try:
            result = client.get(
                f"{_LLAMAPARSE_BASE_URL}/api/parsing/job/{job_id}/result/json",
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise DocumentParsingError(
                f"LlamaParse result fetch failed (transport): {exc}"
            ) from exc
        if result.status_code != 200:
            raise DocumentParsingError(
                f"LlamaParse result fetch failed: HTTP {result.status_code}."
            )
        try:
            payload = result.json()
        except ValueError as exc:
            raise DocumentParsingError("LlamaParse result was not valid JSON.") from exc
        return _llamaparse_payload_to_parsed(payload)

    def render_page_image(self, *, content: bytes, page_number: int) -> bytes | None:
        return None


def _llamaparse_payload_to_parsed(payload: Any) -> ParsedDocument:
    """Maps a LlamaParse JSON result to ``ParsedDocument``. Expected shape:
    ``{"pages": [{"page": 1, "md": "..."}]}``; a single ``{"md": ...}``
    document is also accepted. Anything else raises naming the mismatch
    — a vendor response that does not match the documented shape is a
    parse failure, never a guessed parse."""
    pages_data: list[dict[str, Any]] = []
    if isinstance(payload, dict) and isinstance(payload.get("pages"), list):
        pages_data = [p for p in payload["pages"] if isinstance(p, dict)]
    elif isinstance(payload, dict) and isinstance(payload.get("md"), str):
        pages_data = [{"page": 1, "md": payload["md"]}]
    if not pages_data:
        raise DocumentParsingError(
            "LlamaParse result did not contain any pages (expected "
            "'pages': [{'page': n, 'md': ...}] or {'md': ...})."
        )
    pages: list[LayoutPage] = []
    for page_data in pages_data:
        markdown = page_data.get("md")
        if not isinstance(markdown, str):
            raise DocumentParsingError(
                "LlamaParse result page did not contain markdown text ('md')."
            )
        page_number = int(page_data.get("page", len(pages) + 1))
        page = _markdown_to_page(markdown, page_number=page_number, source=LayoutSource.NATIVE_TEXT)
        # Vendor-reported handwriting, when present, is honoured: a page
        # the vendor flags as handwritten is flagged here too.
        handwriting = page_data.get("handwriting")
        if handwriting is True:
            pages.append(
                LayoutPage(
                    page_number=page.page_number,
                    source=page.source,
                    text=page.text,
                    blocks=page.blocks,
                    tables=page.tables,
                    mean_confidence=page.mean_confidence,
                    handwriting=HandwritingStatus.CONFIRMED,
                )
            )
        else:
            pages.append(page)
    text = "\n\n".join(page.text for page in pages)
    confidences = [page.mean_confidence for page in pages if page.blocks]
    return ParsedDocument(
        backend=ParserBackend.LLAMAPARSE,
        pages=tuple(pages),
        text=text,
        overall_confidence=sum(confidences) / len(confidences) if confidences else 1.0,
        has_handwriting=any(page.handwriting is HandwritingStatus.CONFIRMED for page in pages),
    )


class DoclingLayoutParser:
    """Docling (open-source, local) via the ``docling`` package. Needs the
    package installed; the adapter is **unverified against a live Docling
    install** (no Docling here) and converts through Docling's Markdown
    export, so tables come from markdown (estimated cell bands — see
    ``markdown_tables_to_layout``) rather than measured glyph boxes."""

    def __init__(self) -> None:
        try:
            import docling  # noqa: F401
        except ImportError as exc:
            raise ParserNotConfiguredError(
                "Docling is not installed: install it in the deployment "
                "image (`pip install docling`) and select backend 'docling'. "
                "The local parser remains the default until then."
            ) from exc

    @property
    def backend(self) -> ParserBackend:
        return ParserBackend.DOCLING

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in {"application/pdf", "text/plain"}

    def parse_layout(self, *, mime_type: str, content: bytes) -> ParsedDocument:
        try:
            import tempfile
            from pathlib import Path

            from docling.document_converter import DocumentConverter
        except ImportError as exc:
            raise ParserNotConfiguredError(
                "Docling is not installed: install it in the deployment "
                "image (`pip install docling`)."
            ) from exc
        suffix = ".pdf" if mime_type == "application/pdf" else ".txt"
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(content)
                tmp_path = Path(tmp.name)
            try:
                result = DocumentConverter().convert(str(tmp_path))
                markdown = result.document.export_to_markdown()
            finally:
                tmp_path.unlink(missing_ok=True)
        except ParserNotConfiguredError:
            raise
        except Exception as exc:
            raise DocumentParsingError(f"Docling could not parse this document: {exc}") from exc
        pages = [
            _markdown_to_page(part, page_number=index + 1, source=LayoutSource.NATIVE_TEXT)
            for index, part in enumerate(markdown.split("\f"))
            if part.strip()
        ]
        if not pages:
            raise DocumentParsingError("Docling returned no readable content.")
        text = "\n\n".join(page.text for page in pages)
        confidences = [page.mean_confidence for page in pages if page.blocks]
        return ParsedDocument(
            backend=ParserBackend.DOCLING,
            pages=tuple(pages),
            text=text,
            overall_confidence=sum(confidences) / len(confidences) if confidences else 1.0,
        )

    def render_page_image(self, *, content: bytes, page_number: int) -> bytes | None:
        return None


class _UnimplementedVendorParser:
    """A registered backend whose live client is not implemented in this
    build. Calling it is a named gap, never a silent local fallback: a
    caller that asked for a vendor must not get the local parser's output
    relabelled as the vendor's. The error carries the exact setup the
    client needs when it is built."""

    def __init__(self, backend: ParserBackend, setup: str) -> None:
        self._backend = backend
        self._setup = setup

    @property
    def backend(self) -> ParserBackend:
        return self._backend

    def can_parse(self, mime_type: str) -> bool:
        return mime_type in {"application/pdf", "text/plain"}

    def parse_layout(self, *, mime_type: str, content: bytes) -> ParsedDocument:
        raise DocumentParsingError(
            f"Parser backend '{self._backend.value}' is registered but its "
            f"live client is not implemented in this build. {self._setup} "
            "The local parser remains the default until then."
        )

    def render_page_image(self, *, content: bytes, page_number: int) -> bytes | None:
        return None


#: Exact setup each unimplemented vendor backend needs when its client is
#: built — shown by the status endpoint and the error above, and documented
#: in full in docs/multimodal-parsing-wave7.md.
_VENDOR_SETUP: dict[ParserBackend, str] = {
    ParserBackend.LANDINGAI: (
        "To enable: set AUDITMIND_LANDINGAI_API_KEY to a LandingAI API key "
        "(https://va.landing.ai — Agentic Document Extraction), then build "
        "the client against the agentic-document-analysis endpoint, which "
        "reports handwriting, checkmarks, and charts as queryable tables "
        "with per-word bounding boxes."
    ),
    ParserBackend.TEXTRACT: (
        "To enable: configure AWS credentials with textract:AnalyzeDocument "
        "permission (AUDITMIND_AWS_ACCESS_KEY_ID / "
        "AUDITMIND_AWS_SECRET_ACCESS_KEY, region ap-southeast-2), then build "
        "the client around AnalyzeDocument FORMS + TABLES + handwriting "
        "detection."
    ),
    ParserBackend.DOCUMENT_AI: (
        "To enable: configure a Google Cloud service account with a "
        "Document AI processor (AUDITMIND_DOCUMENT_AI_PROCESSOR_ID, "
        "AUDITMIND_GOOGLE_APPLICATION_CREDENTIALS), then build the client "
        "around the processor's form-parser / layout-parser output."
    ),
}


def layout_parser_for_backend(
    backend: ParserBackend,
    *,
    llamaparse_api_key: str = "",
    landingai_api_key: str = "",
    http_client: httpx.Client | None = None,
) -> LayoutParser:
    """Builds the parser for one backend. Raises
    ``ParserNotConfiguredError`` when the backend needs configuration it
    does not have — at wiring time, so a misconfigured deployment fails
    fast instead of failing on the first upload."""
    if backend is ParserBackend.LOCAL:
        return LocalLayoutParser()
    if backend is ParserBackend.DOCLING:
        return DoclingLayoutParser()
    if backend is ParserBackend.LLAMAPARSE:
        return LlamaParseLayoutParser(llamaparse_api_key, http_client=http_client)
    if backend in _VENDOR_SETUP:
        return _UnimplementedVendorParser(backend, _VENDOR_SETUP[backend])
    raise ParserNotConfiguredError(f"Unknown parser backend '{backend.value}'.")


def default_layout_parser(settings: Settings) -> LayoutParser:
    """The deployment's configured parser backend (``AUDITMIND_MULTIMODAL_
    PARSER_BACKEND``, default ``local``). An unknown backend name fails
    fast naming the value — a typo in deployment config must not silently
    fall back to another parser."""
    try:
        backend = ParserBackend(settings.multimodal_parser_backend.strip().lower())
    except ValueError as exc:
        raise ParserNotConfiguredError(
            f"Unknown parser backend '{settings.multimodal_parser_backend}': "
            f"choose one of {', '.join(b.value for b in ParserBackend)}."
        ) from exc
    return layout_parser_for_backend(
        backend,
        llamaparse_api_key=settings.llamaparse_api_key,
        landingai_api_key=settings.landingai_api_key,
    )


def parser_backend_status(settings: Settings) -> list[dict[str, object]]:
    """One status row per backend for the status endpoint: which backend is
    active, which are configured, and exactly what each missing one needs.
    Nothing here performs a live call — it reports configuration only."""
    active = settings.multimodal_parser_backend.strip().lower()
    rows: list[dict[str, object]] = [
        {
            "backend": ParserBackend.LOCAL.value,
            "active": active == ParserBackend.LOCAL.value,
            "configured": True,
            "detail": (
                "Shipped default: native PDF text layer + Tesseract OCR "
                "layout. No handwriting detection, no chart reading."
            ),
        },
        {
            "backend": ParserBackend.DOCLING.value,
            "active": active == ParserBackend.DOCLING.value,
            "configured": False,
            "detail": (
                "Open-source, local. Needs the docling package installed "
                "(`pip install docling`). Unverified against a live install."
            ),
        },
        {
            "backend": ParserBackend.LLAMAPARSE.value,
            "active": active == ParserBackend.LLAMAPARSE.value,
            "configured": bool(settings.llamaparse_api_key.strip()),
            "detail": (
                "Needs AUDITMIND_LLAMAPARSE_API_KEY (LlamaCloud). "
                "Client unverified against the live vendor API."
            ),
        },
        {
            "backend": ParserBackend.LANDINGAI.value,
            "active": active == ParserBackend.LANDINGAI.value,
            "configured": bool(settings.landingai_api_key.strip()),
            "detail": (
                "Live client not implemented in this build. "
                + _VENDOR_SETUP[ParserBackend.LANDINGAI]
            ),
        },
        {
            "backend": ParserBackend.TEXTRACT.value,
            "active": active == ParserBackend.TEXTRACT.value,
            "configured": False,
            "detail": (
                "Live client not implemented in this build. "
                + _VENDOR_SETUP[ParserBackend.TEXTRACT]
            ),
        },
        {
            "backend": ParserBackend.DOCUMENT_AI.value,
            "active": active == ParserBackend.DOCUMENT_AI.value,
            "configured": False,
            "detail": (
                "Live client not implemented in this build. "
                + _VENDOR_SETUP[ParserBackend.DOCUMENT_AI]
            ),
        },
    ]
    return rows
