"""Image processing for Wave A — Pillow only, no new system dependency.

Probes an image (dimensions, format, EXIF), normalises it to PNG for OCR
(EXIF orientation applied, best-effort deskew via Tesseract's orientation
detection), and renders thumbnail + preview derivatives. Every function
fails loudly on bytes that are not a readable image
(``DocumentParsingError``) — an unreadable image is a failed document,
never a silently empty one. Deskew is best-effort by design: when
orientation detection is unavailable the image is used as-is and
``deskew_applied`` is ``False`` — the pipeline says so, rather than
claiming a correction it did not make.
"""

from __future__ import annotations

from io import BytesIO
from typing import Any

from PIL import ExifTags, Image, ImageOps

from auditmind_api.ingestion.application.exceptions import DocumentParsingError

#: Thumbnail (list / queue) and preview (viewer) long-edge sizes.
THUMBNAIL_MAX_EDGE = 320
PREVIEW_MAX_EDGE = 1280

#: Pillow format names for the accepted image mime types.
_MIME_FORMATS = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
    "image/tiff": "TIFF",
    "image/bmp": "BMP",
}


def _safe_exif_value(value: Any) -> str | None:
    """One EXIF value as a short string, or ``None`` when it cannot be
    represented safely (binary blobs, huge values)."""
    if isinstance(value, bytes):
        try:
            text = value.decode("utf-8", "ignore").strip()
        except Exception:
            return None
        return text[:200] if text else None
    if isinstance(value, int | float | str):
        return str(value)[:200]
    if isinstance(value, tuple):
        parts = [_safe_exif_value(part) for part in value[:4]]
        joined = ", ".join(part for part in parts if part is not None)
        return joined[:200] if joined else None
    return None


def extract_exif(image: Image.Image) -> dict[str, Any]:
    """EXIF / metadata as a JSON-safe dict. Missing EXIF is an empty dict
    — a photo without metadata is still a photo, and an empty dict says
    "no metadata present", never a fabricated camera."""
    exif: dict[str, Any] = {}
    try:
        raw = image.getexif()
    except Exception:
        return exif
    if not raw:
        return exif
    for tag_id, value in raw.items():
        name = ExifTags.TAGS.get(tag_id, str(tag_id))
        text = _safe_exif_value(value)
        if text is not None:
            exif[name] = text
        if len(exif) >= 50:
            break
    return exif


def probe_image(content: bytes) -> tuple[int, int, str, dict[str, Any]]:
    """Returns ``(width, height, format, exif)`` for image bytes. Raises
    ``DocumentParsingError`` when the bytes are not a readable image."""
    try:
        with Image.open(BytesIO(content)) as image:
            image.load()
            width, height = image.size
            image_format = (image.format or "PNG").upper()
            exif = extract_exif(image)
    except DocumentParsingError:
        raise
    except Exception as exc:
        raise DocumentParsingError(f"Image could not be read: {exc}") from exc
    if width <= 0 or height <= 0:
        raise DocumentParsingError("Image has no usable dimensions.")
    return width, height, image_format, exif


def _deskew_angle(image: Image.Image) -> float:
    """Best-effort rotation needed to deskew, from Tesseract's
    orientation detection (0 when unavailable or when the page is
    already upright). Never raises — deskew is an enhancement, and a
    failed detection must not fail the upload."""
    try:
        import pytesseract

        osd = pytesseract.image_to_osd(image)
        rotate = float(osd.get("Rotate", 0))
        return rotate if 0 <= rotate < 360 else 0.0
    except Exception:
        return 0.0


def normalise_image(content: bytes) -> tuple[bytes, bool, dict[str, Any]]:
    """Normalises image bytes to PNG for OCR/layout: EXIF orientation
    applied, best-effort deskew, converted to PNG. Returns
    ``(png_bytes, deskew_applied, exif)``. ``deskew_applied`` is ``True``
    only when a rotation was actually applied."""
    try:
        with Image.open(BytesIO(content)) as image:
            image.load()
            exif = extract_exif(image)
            oriented = ImageOps.exif_transpose(image)
            if oriented is None:
                oriented = image
            angle = _deskew_angle(oriented)
            deskew_applied = False
            if angle:
                # OSD reports the rotation that corrects the page; only
                # apply it when it is a real rotation (a 1-degree wobble
                # is noise, not a skew worth resampling for).
                if angle >= 1.0:
                    oriented = oriented.rotate(-angle, expand=True)
                    deskew_applied = True
            buffer = BytesIO()
            oriented.convert("RGB").save(buffer, format="PNG")
            return buffer.getvalue(), deskew_applied, exif
    except DocumentParsingError:
        raise
    except Exception as exc:
        raise DocumentParsingError(f"Image could not be read: {exc}") from exc


def _resize_png(png_bytes: bytes, max_edge: int) -> bytes:
    """Resizes PNG bytes so the long edge is at most ``max_edge`` (no
    upscale), keeping aspect ratio. Returns PNG bytes."""
    with Image.open(BytesIO(png_bytes)) as image:
        image.load()
        width, height = image.size
        scale = min(1.0, max_edge / max(width, height))
        if scale >= 1.0:
            buffer = BytesIO()
            image.convert("RGB").save(buffer, format="PNG")
            return buffer.getvalue()
        resized = image.resize(
            (max(1, int(width * scale)), max(1, int(height * scale))),
            Image.Resampling.LANCZOS,
        )
        buffer = BytesIO()
        resized.convert("RGB").save(buffer, format="PNG")
        return buffer.getvalue()


def make_thumbnail(png_bytes: bytes) -> bytes:
    return _resize_png(png_bytes, THUMBNAIL_MAX_EDGE)


def make_preview(png_bytes: bytes) -> bytes:
    return _resize_png(png_bytes, PREVIEW_MAX_EDGE)


def mime_format(mime_type: str) -> str | None:
    return _MIME_FORMATS.get(mime_type)


class PillowImageInspector:
    """The ``ImageInspector`` port's Pillow implementation — the only
    class in this module the application layer depends on (through the
    port, never directly)."""

    def probe(self, content: bytes) -> tuple[int, int, str, dict[str, Any]]:
        return probe_image(content)

    def normalise_png(self, content: bytes) -> tuple[bytes, bool, dict[str, Any]]:
        return normalise_image(content)

    def thumbnail_png(self, png_bytes: bytes) -> bytes:
        return make_thumbnail(png_bytes)

    def preview_png(self, png_bytes: bytes) -> bytes:
        return make_preview(png_bytes)
