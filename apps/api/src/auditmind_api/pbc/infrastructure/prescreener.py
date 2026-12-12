"""The shipped prescreen classifier: deterministic heuristics over text
extracted from the file.

No LLM is called here — this runs when no agent-gateway URL is configured
(the case in this environment: no API keys, no Docker). It extracts text
with pypdf for PDFs and plain decoding for text/CSV, counts pages, and hands
the text to the pure ``domain/prescreen.py`` classifier. The result is
labelled ``llm_used: false`` with model alias ``audit-cheap`` so the UI and
the audit trail never present a heuristic verdict as an LLM verdict.

The LLM leg is the same port (``PrescreenClassifier``): when
``AUDITMIND_PBC_AGENT_GATEWAY_URL`` is set, the deployment wires an
LLM-backed implementation that calls the Wave 1 ``audit-cheap`` alias
through the agent-orchestrator gateway — see docs/pbc-portal-wave3.md.
"""

from __future__ import annotations

import io

from pypdf import PdfReader

from auditmind_api.pbc.domain.entities import PRESCREEN_MODEL_ALIAS
from auditmind_api.pbc.domain.ports import (
    PrescreenClassifierResult,
    PrescreenInput,
)
from auditmind_api.pbc.domain.prescreen import classify_heuristic


def extract_text(*, content: bytes, mime_type: str) -> tuple[str, int]:
    """Best-effort text + page count for prescreening. Returns ``("", 0)``
    when nothing readable comes out — the classifier then reports the file
    as unreadable instead of guessing."""
    if mime_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(content))
            pages = [(page.extract_text() or "") for page in reader.pages]
            return "\n".join(pages), len(reader.pages)
        except Exception:
            return "", 0
    try:
        return content.decode("utf-8", errors="ignore"), 0
    except Exception:
        return "", 0


class HeuristicPrescreenClassifier:
    """Deterministic prescreen — no model call, no network, no cost."""

    async def classify(self, *, input: PrescreenInput) -> PrescreenClassifierResult:
        text, page_count = extract_text(content=input.content, mime_type=input.mime_type)
        result = classify_heuristic(
            filename=input.filename,
            text=text,
            page_count=page_count,
            document_type_expected=input.document_type_expected,
            expected_fields=input.expected_fields,
        )
        return PrescreenClassifierResult(
            verdict=result.verdict,
            confidence=result.confidence,
            model_alias=PRESCREEN_MODEL_ALIAS,
            llm_used=False,
            extracted_fields=[
                {
                    "field": field.field,
                    "value": field.value,
                    "source_snippet": field.source_snippet,
                    "confidence": field.confidence,
                }
                for field in result.extracted_fields
            ],
            gaps=list(result.gaps),
            reasoning=result.reasoning + " (heuristic prescreen — no LLM gateway configured)",
        )
