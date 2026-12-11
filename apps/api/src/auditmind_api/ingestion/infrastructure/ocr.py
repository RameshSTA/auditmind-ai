"""Tesseract OCR adapter — the ``OcrTextExtractor`` port's one implementation.

Renders nothing itself: the PDF parser renders a page to PNG (pypdfium2)
and hands the bytes here. Tesseract runs as a subprocess (via pytesseract's
thin wrapper); the binary is a deployment dependency — the Docker image
installs ``tesseract-ocr`` — and its absence is a loud, named failure
(``OcrUnavailableError``), never a silent empty result.
"""

from __future__ import annotations

import shutil

import pytesseract
from PIL import Image

from auditmind_api.ingestion.application.exceptions import OcrUnavailableError


class TesseractOcrExtractor:
    """OCR via the system ``tesseract`` binary. ``tesseract_cmd`` may be
    given explicitly (tests point it at a fake); otherwise it is resolved
    from ``PATH`` on first use — deliberately lazy, so constructing the
    parser router never fails in a deployment without tesseract; the failure
    surfaces only when a scanned page actually needs OCR, as
    ``OcrUnavailableError``."""

    def __init__(self, *, tesseract_cmd: str | None = None) -> None:
        self._tesseract_cmd = tesseract_cmd

    def extract_text(self, image_png: bytes) -> str:
        tesseract_cmd = self._tesseract_cmd or shutil.which("tesseract")
        if tesseract_cmd is None:
            raise OcrUnavailableError(
                "Tesseract is not installed in this deployment — scanned PDFs "
                "cannot be read. Install the `tesseract-ocr` system package."
            )
        try:
            from io import BytesIO

            image = Image.open(BytesIO(image_png))
            # pytesseract takes the binary path as a module attribute, not a
            # per-call argument — set it (it is process-global, and this
            # adapter owns the only pytesseract use in the codebase).
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
            text: str = pytesseract.image_to_string(image)
            return text.strip()
        except OcrUnavailableError:
            raise
        except Exception as exc:
            raise OcrUnavailableError(f"Tesseract failed to run on this page image: {exc}") from exc
