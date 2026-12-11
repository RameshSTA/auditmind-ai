"""Unit tests for the Wave 7 vision second reader — config-driven behaviour
and the gateway leg through httpx MockTransport. No keys, no network."""

from __future__ import annotations

import httpx

from auditmind_api.ingestion.domain.layout import VisionReadingStatus
from auditmind_api.ingestion.infrastructure.vision_reader import (
    GatewayVisionSecondReader,
)


async def _read(reader: GatewayVisionSecondReader) -> object:
    return await reader.read_second(
        document_id="doc-1",
        engagement_id="eng-1",
        page_number=2,
        first_text="Total Due: $2,321.70",
        page_image_png=b"\x89PNG fake",
    )


class TestGatewayVisionSecondReader:
    async def test_disabled_reader_reports_not_configured(self) -> None:
        reading = await _read(GatewayVisionSecondReader(enabled=False))
        assert reading.status is VisionReadingStatus.NOT_CONFIGURED
        assert reading.llm_used is False
        assert reading.second_text == ""
        assert "AUDITMIND_MULTIMODAL_VISION_ENABLED" in reading.note

    async def test_enabled_without_gateway_reports_unavailable(self) -> None:
        reading = await _read(GatewayVisionSecondReader(enabled=True, gateway_url=""))
        assert reading.status is VisionReadingStatus.UNAVAILABLE
        assert reading.llm_used is False
        assert "AUDITMIND_MULTIMODAL_VISION_GATEWAY_URL" in reading.note

    async def test_agreeing_second_reading_is_agreement(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/vision/second-read"
            return httpx.Response(
                200,
                json={
                    "second_text": "Total Due: $2,321.70",
                    "model_alias": "audit-long-doc",
                },
            )

        reader = GatewayVisionSecondReader(
            enabled=True,
            gateway_url="https://gateway.example",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        reading = await _read(reader)
        assert reading.status is VisionReadingStatus.AGREEMENT
        assert reading.llm_used is True
        assert reading.model_alias == "audit-long-doc"
        assert reading.disagreements == ()

    async def test_differing_second_reading_is_disagreement(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "second_text": "Total Due: $2,321.17",
                    "model_alias": "audit-long-doc",
                },
            )

        reader = GatewayVisionSecondReader(
            enabled=True,
            gateway_url="https://gateway.example",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        reading = await _read(reader)
        assert reading.status is VisionReadingStatus.DISAGREEMENT
        assert len(reading.disagreements) == 1
        assert "$2,321.70" in reading.disagreements[0].first_value
        assert "$2,321.17" in reading.disagreements[0].second_value

    async def test_gateway_error_is_unavailable_not_a_reading(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"detail": "orchestrator down"})

        reader = GatewayVisionSecondReader(
            enabled=True,
            gateway_url="https://gateway.example",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        reading = await _read(reader)
        assert reading.status is VisionReadingStatus.UNAVAILABLE
        assert reading.llm_used is False
        assert reading.second_text == ""

    async def test_unexpected_gateway_response_is_unavailable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"surprise": True})

        reader = GatewayVisionSecondReader(
            enabled=True,
            gateway_url="https://gateway.example",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        reading = await _read(reader)
        assert reading.status is VisionReadingStatus.UNAVAILABLE
        assert reading.llm_used is False

    async def test_caller_bearer_token_is_forwarded_to_the_gateway(self) -> None:
        """The reader forwards the *caller's own* token (Wave 8) so the
        orchestrator endpoint can validate it — and sends no Authorization
        header at all when it has no token to forward."""

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("authorization") == "Bearer caller-token"
            return httpx.Response(
                200,
                json={"second_text": "Total Due: $2,321.70", "model_alias": "audit-long-doc"},
            )

        reader = GatewayVisionSecondReader(
            enabled=True,
            gateway_url="https://gateway.example",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            bearer_token="caller-token",
        )
        reading = await _read(reader)
        assert reading.status is VisionReadingStatus.AGREEMENT

    async def test_no_token_means_no_authorization_header(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "authorization" not in request.headers
            return httpx.Response(
                200,
                json={"second_text": "Total Due: $2,321.70", "model_alias": "audit-long-doc"},
            )

        reader = GatewayVisionSecondReader(
            enabled=True,
            gateway_url="https://gateway.example",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        reading = await _read(reader)
        assert reading.status is VisionReadingStatus.AGREEMENT
