"""Supported evidence formats for Wave A ingestion (application layer).

Kept here — not in infrastructure — so the application service can decide
"is this an image / a ZIP / a supported format" without importing any
parser, and so the HTTP layer can report the supported list. The
infrastructure parsers implement these formats; this module only names
them. ``mime_for_filename`` is the fallback when an upload arrives with a
generic ``application/octet-stream`` content type: the extension is the
only signal left, and guessing from it is better than rejecting a real
invoice — the parser still validates the bytes and fails loudly when
they do not match the claimed format.
"""

from __future__ import annotations

#: Image formats accepted as first-class evidence (Wave A).
IMAGE_MIME_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/tiff",
        "image/bmp",
    }
)

#: Archive formats expanded into their members (Wave A).
ARCHIVE_MIME_TYPES = frozenset(
    {
        "application/zip",
        "application/x-zip-compressed",
    }
)

#: Every mime type the unified ingestion path accepts (PDF + plain text
#: predate Wave A; the rest are new here).
SUPPORTED_MIME_TYPES = frozenset(
    {
        "application/pdf",
        "text/plain",
        "text/markdown",
        "text/html",
        "text/csv",
        "message/rfc822",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
    | IMAGE_MIME_TYPES
    | ARCHIVE_MIME_TYPES
)

#: Extension → mime type, used only when the upload's content type is
#: generic or missing.
_EXTENSION_MIME_TYPES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".html": "text/html",
    ".htm": "text/html",
    ".csv": "text/csv",
    ".eml": "message/rfc822",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".tiff": "image/tiff",
    ".tif": "image/tiff",
    ".bmp": "image/bmp",
    ".zip": "application/zip",
}


def mime_for_filename(filename: str) -> str | None:
    """Best-effort mime type from a filename's extension, or ``None``
    when the extension is unknown."""
    lowered = filename.lower()
    for extension, mime_type in _EXTENSION_MIME_TYPES.items():
        if lowered.endswith(extension):
            return mime_type
    return None


def resolve_mime_type(*, filename: str, content_type: str | None) -> str:
    """The mime type ingestion uses for one upload: the declared content
    type when it names a supported format, otherwise the extension
    fallback, otherwise the declared type unchanged (so an unsupported
    type still fails loudly downstream with its real name, never as a
    guessed one)."""
    declared = (content_type or "").strip().lower()
    if declared in SUPPORTED_MIME_TYPES:
        return declared
    by_extension = mime_for_filename(filename)
    if by_extension is not None:
        return by_extension
    return declared or "application/octet-stream"


def is_image_mime_type(mime_type: str) -> bool:
    return mime_type in IMAGE_MIME_TYPES


def is_archive_mime_type(mime_type: str) -> bool:
    return mime_type in ARCHIVE_MIME_TYPES
