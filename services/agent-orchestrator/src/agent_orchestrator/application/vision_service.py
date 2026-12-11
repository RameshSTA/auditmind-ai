"""The vision second reader (Wave 8) — the agent-orchestrator side of the
Wave 7 gateway contract.

The ingestion service's ``GatewayVisionSecondReader`` POSTs one low-confidence
page here (first-reading text + base64 page image + the Wave 1 alias to ask
for) and expects ``{"second_text": ..., "model_alias": ...}`` back. This
service is that endpoint's application layer:

* config-driven, no-fake behaviour — disabled (``AGENT_VISION_ENABLED`` is
  false) raises ``VisionNotConfiguredError`` (503, ``vision-not-configured``);
  a provider with no key raises ``LlmProviderNotConfiguredError`` (503) naming
  the exact env var. Nothing is ever returned that a model did not produce.
* router aliases, never hardcoded vendor models — ``audit-long-doc`` (Gemini
  3.1 Pro, the long-document / multimodal alias) first, ``audit-primary``
  (Sonnet 5.5 vision) as the fallback second reader, the same order the
  Wave 7 reader asks for. A fallback serve is labelled on the returned
  reading (``fallback_used``), never hidden.
* the image is required — a vision second read without a page image is not
  a vision read, so a request with no (or undecodable, or oversized) image
  is rejected with ``ValidationError`` and the page stays in the review
  queue instead of receiving a text-only "reading" dressed up as vision.
* the model is asked to *transcribe* what the page image shows, nothing
  more — no summary, no interpretation, no additions. The comparison with
  the first reading (agreement / disagreement) stays where Wave 7 put it:
  the ingestion service's deterministic ``compare_readings``.
* audit logging is a structured log line (engagement, document, page, the
  alias that actually answered, fallback or not) plus the usage ledger the
  route flushes — the page image and the transcriptions themselves are never
  logged. The durable record of the reading is the ingestion service's
  append-only ``vision_readings`` row.

No live call has been made here: no provider keys exist in this environment.
A live second reading (and the disagreement path in the UI) is still a Mac
item — see docs/multimodal-parsing-wave7.md.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass

from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.domain.ports import LlmClient
from agent_orchestrator.shared.errors import (
    LlmProviderNotConfiguredError,
    ValidationError,
    VisionNotConfiguredError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)

#: The Wave 1 aliases for the vision leg, in the order the Wave 7 reader
#: asks for them: long-document / multimodal first, primary as fallback.
VISION_ALIAS_DEFAULT = "audit-long-doc"
VISION_ALIAS_FALLBACK = "audit-primary"

#: Hard caps, so one oversized page cannot exhaust the gateway call.
VISION_MAX_IMAGE_BYTES = 10 * 1024 * 1024
VISION_MAX_FIRST_TEXT_CHARS = 20_000

_VISION_SYSTEM_PROMPT = (
    "You are a vision second reader for an internal-audit AI. You are shown "
    "one scanned document page as an image, plus the first reading's text "
    "transcription of that page. Transcribe what the page image actually "
    "shows, as plain text, line by line. Do not summarise, do not interpret, "
    "do not add anything the page does not show. Trust the image, not the "
    "first reading, where they differ. If the image is unreadable, say "
    "exactly that and nothing else."
)


@dataclass(frozen=True)
class VisionSecondReading:
    """What one vision model actually returned for one page."""

    second_text: str
    model_alias: str
    requested_alias: str
    fallback_used: bool


class VisionSecondReadService:
    """Serves the Wave 7 vision contract through the Wave 1 router aliases."""

    def __init__(
        self,
        *,
        llm_client: LlmClient,
        enabled: bool = False,
        valid_aliases: frozenset[str] | None = None,
    ) -> None:
        self._llm = llm_client
        self._enabled = enabled
        # When set, a caller-supplied alias must be one of the gateway's
        # valid aliases — a vision read can never be routed to an alias the
        # gateway cannot serve.
        self._valid_aliases = valid_aliases

    async def second_read(
        self,
        *,
        engagement_id: str,
        document_id: str,
        page_number: int,
        first_text: str,
        page_image_base64: str | None,
        model_alias: str | None = None,
        residency: str | None = None,
    ) -> VisionSecondReading:
        """Re-reads one page through a vision model and returns its
        transcription. Disabled → ``VisionNotConfiguredError``; no usable
        provider on either alias → ``LlmProviderNotConfiguredError``."""
        if not self._enabled:
            raise VisionNotConfiguredError(
                "Vision second reader is disabled: set AGENT_VISION_ENABLED=true "
                "to enable it. No model was called; this is not a reading."
            )
        if page_number < 1:
            raise ValidationError("page_number must be at least 1.")
        if not first_text.strip():
            raise ValidationError("first_text must not be empty.")
        if len(first_text) > VISION_MAX_FIRST_TEXT_CHARS:
            raise ValidationError(
                "first_text exceeds the " f"{VISION_MAX_FIRST_TEXT_CHARS}-character limit."
            )
        if page_image_base64 is None or not page_image_base64.strip():
            raise ValidationError(
                "page_image_base64 is required: a vision second read without "
                "a page image is not a vision read."
            )
        try:
            image_bytes = base64.b64decode(page_image_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValidationError("page_image_base64 is not valid base64.") from exc
        if len(image_bytes) > VISION_MAX_IMAGE_BYTES:
            raise ValidationError(
                "page_image_base64 exceeds the "
                f"{VISION_MAX_IMAGE_BYTES // (1024 * 1024)}MB limit."
            )
        if len(image_bytes) == 0:
            raise ValidationError("page_image_base64 decodes to an empty image.")

        requested = model_alias or VISION_ALIAS_DEFAULT
        if self._valid_aliases is not None and requested not in self._valid_aliases:
            raise ValidationError(f"Model alias {requested!r} is not a valid gateway alias.")
        aliases = [requested]
        if VISION_ALIAS_FALLBACK not in aliases:
            aliases.append(VISION_ALIAS_FALLBACK)

        user_content = (
            "First reading (for comparison only — trust the image, not this "
            f"text):\n{first_text}\n\nTranscribe the page image now."
        )
        last_error: LlmProviderNotConfiguredError | None = None
        first_error: LlmProviderNotConfiguredError | None = None
        for alias in aliases:
            try:
                response: ModelResponse = await self._llm.complete(
                    messages=[
                        PromptMessage(role="system", content=_VISION_SYSTEM_PROMPT),
                        PromptMessage(role="user", content=user_content),
                    ],
                    model=alias,
                    max_tokens=4096,
                    temperature=0.0,
                    residency=residency,
                    image_base64=page_image_base64,
                )
            except LlmProviderNotConfiguredError as exc:
                if first_error is None:
                    first_error = exc
                last_error = exc
                continue
            reading = VisionSecondReading(
                second_text=response.text,
                model_alias=response.model,
                requested_alias=requested,
                fallback_used=response.model != requested,
            )
            logger.info(
                "vision_second_read_completed",
                engagement_id=engagement_id,
                document_id=document_id,
                page_number=page_number,
                model_alias=reading.model_alias,
                requested_alias=requested,
                fallback_used=reading.fallback_used,
            )
            return reading
        raise LlmProviderNotConfiguredError(
            "Vision second reader has no configured provider on either alias "
            f"({requested!r} or {VISION_ALIAS_FALLBACK!r}): "
            f"{first_error.detail if first_error is not None else 'unknown'}"
            + (
                f" / {last_error.detail}"
                if last_error is not None
                and first_error is not None
                and last_error is not first_error
                else ""
            )
        )
