"""Unit tests for the vision second reader (Wave 8) — no database, no network, no model.

The service is exercised against a fake ``LlmClient`` that accepts the vision
image kwarg and scripts per-alias behaviour, so the whole config-driven,
no-fake boundary is verified here: disabled → 503, unconfigured provider on
both aliases → 503 naming the missing keys, fallback to ``audit-primary``
when ``audit-long-doc`` has no key, and rejection (never a text-only
"reading") when the page image is missing, undecodable, or oversized.
"""

from __future__ import annotations

import base64

import pytest

from agent_orchestrator.application.vision_service import (
    VISION_ALIAS_DEFAULT,
    VISION_ALIAS_FALLBACK,
    VisionSecondReadService,
)
from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.shared.errors import (
    LlmProviderNotConfiguredError,
    ValidationError,
    VisionNotConfiguredError,
)

_IMAGE_B64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-page-image").decode("ascii")


class _VisionFakeLlmClient:
    """A fake gateway that scripts one outcome per alias and records whether
    the page image actually reached the call (a vision read that never sends
    the image is a text re-read wearing a vision label)."""

    def __init__(self, *, outcomes: dict[str, str | Exception]) -> None:
        self._outcomes = outcomes
        self.calls: list[dict[str, object]] = []

    async def complete(
        self,
        *,
        messages: list[PromptMessage],
        model: str,
        max_tokens: int = 1024,
        temperature: float | None = None,
        residency: str | None = None,
        image_base64: str | None = None,
        image_mime_type: str = "image/png",
    ) -> ModelResponse:
        self.calls.append(
            {
                "model": model,
                "messages": messages,
                "image_base64": image_base64,
                "image_mime_type": image_mime_type,
            }
        )
        outcome = self._outcomes[model]
        if isinstance(outcome, Exception):
            raise outcome
        return ModelResponse(
            text=outcome,
            model=model,
            input_tokens=10,
            output_tokens=5,
            requested_model=model,
            fallback_used=False,
        )


def _service(client: _VisionFakeLlmClient, *, enabled: bool = True) -> VisionSecondReadService:
    return VisionSecondReadService(
        llm_client=client,  # type: ignore[arg-type]
        enabled=enabled,
        valid_aliases=frozenset({VISION_ALIAS_DEFAULT, VISION_ALIAS_FALLBACK}),
    )


async def test_disabled_reader_fails_closed_without_calling_a_model() -> None:
    client = _VisionFakeLlmClient(outcomes={VISION_ALIAS_DEFAULT: "text"})
    service = _service(client, enabled=False)
    with pytest.raises(VisionNotConfiguredError, match="AGENT_VISION_ENABLED"):
        await service.second_read(
            engagement_id="e1",
            document_id="d1",
            page_number=1,
            first_text="first reading",
            page_image_base64=_IMAGE_B64,
        )
    assert client.calls == []


async def test_primary_alias_answers_and_image_reaches_the_model() -> None:
    client = _VisionFakeLlmClient(outcomes={VISION_ALIAS_DEFAULT: "second transcription"})
    service = _service(client)
    reading = await service.second_read(
        engagement_id="e1",
        document_id="d1",
        page_number=2,
        first_text="first reading",
        page_image_base64=_IMAGE_B64,
    )
    assert reading.second_text == "second transcription"
    assert reading.model_alias == VISION_ALIAS_DEFAULT
    assert reading.requested_alias == VISION_ALIAS_DEFAULT
    assert reading.fallback_used is False
    assert len(client.calls) == 1
    assert client.calls[0]["image_base64"] == _IMAGE_B64
    assert client.calls[0]["image_mime_type"] == "image/png"


async def test_unconfigured_long_doc_falls_back_to_primary_and_labels_it() -> None:
    client = _VisionFakeLlmClient(
        outcomes={
            VISION_ALIAS_DEFAULT: LlmProviderNotConfiguredError("No GEMINI_API_KEY is configured."),
            VISION_ALIAS_FALLBACK: "fallback transcription",
        }
    )
    service = _service(client)
    reading = await service.second_read(
        engagement_id="e1",
        document_id="d1",
        page_number=1,
        first_text="first reading",
        page_image_base64=_IMAGE_B64,
    )
    assert reading.second_text == "fallback transcription"
    assert reading.model_alias == VISION_ALIAS_FALLBACK
    assert reading.fallback_used is True
    assert [c["model"] for c in client.calls] == [
        VISION_ALIAS_DEFAULT,
        VISION_ALIAS_FALLBACK,
    ]


async def test_both_aliases_unconfigured_is_a_503_not_a_reading() -> None:
    client = _VisionFakeLlmClient(
        outcomes={
            VISION_ALIAS_DEFAULT: LlmProviderNotConfiguredError("No GEMINI_API_KEY is configured."),
            VISION_ALIAS_FALLBACK: LlmProviderNotConfiguredError(
                "No ANTHROPIC_API_KEY is configured."
            ),
        }
    )
    service = _service(client)
    with pytest.raises(LlmProviderNotConfiguredError) as exc_info:
        await service.second_read(
            engagement_id="e1",
            document_id="d1",
            page_number=1,
            first_text="first reading",
            page_image_base64=_IMAGE_B64,
        )
    assert "GEMINI_API_KEY" in str(exc_info.value)
    assert "ANTHROPIC_API_KEY" in str(exc_info.value)


async def test_missing_page_image_is_rejected_never_a_text_only_reading() -> None:
    client = _VisionFakeLlmClient(outcomes={VISION_ALIAS_DEFAULT: "text"})
    service = _service(client)
    with pytest.raises(ValidationError, match="page_image_base64 is required"):
        await service.second_read(
            engagement_id="e1",
            document_id="d1",
            page_number=1,
            first_text="first reading",
            page_image_base64=None,
        )
    assert client.calls == []


async def test_undecodable_and_oversized_images_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _VisionFakeLlmClient(outcomes={VISION_ALIAS_DEFAULT: "text"})
    service = _service(client)
    with pytest.raises(ValidationError, match="not valid base64"):
        await service.second_read(
            engagement_id="e1",
            document_id="d1",
            page_number=1,
            first_text="first reading",
            page_image_base64="!!!not-base64!!!",
        )
    monkeypatch.setattr("agent_orchestrator.application.vision_service.VISION_MAX_IMAGE_BYTES", 10)
    big = base64.b64encode(b"x" * 11).decode("ascii")
    with pytest.raises(ValidationError, match="exceeds"):
        await service.second_read(
            engagement_id="e1",
            document_id="d1",
            page_number=1,
            first_text="first reading",
            page_image_base64=big,
        )
    assert client.calls == []


async def test_unknown_alias_and_bad_page_are_rejected() -> None:
    client = _VisionFakeLlmClient(outcomes={VISION_ALIAS_DEFAULT: "text"})
    service = _service(client)
    with pytest.raises(ValidationError, match="not a valid gateway alias"):
        await service.second_read(
            engagement_id="e1",
            document_id="d1",
            page_number=1,
            first_text="first reading",
            page_image_base64=_IMAGE_B64,
            model_alias="audit-nope",
        )
    with pytest.raises(ValidationError, match="page_number"):
        await service.second_read(
            engagement_id="e1",
            document_id="d1",
            page_number=0,
            first_text="first reading",
            page_image_base64=_IMAGE_B64,
        )
    with pytest.raises(ValidationError, match="first_text must not be empty"):
        await service.second_read(
            engagement_id="e1",
            document_id="d1",
            page_number=1,
            first_text="   ",
            page_image_base64=_IMAGE_B64,
        )
    assert client.calls == []
