"""The vision second reader (Wave 7) — re-reading low-confidence pages
through a vision model via the Wave 1 router aliases.

The reader is config-driven and makes **no live call** in this environment:
no API keys exist here, and no live call has been made against the
agent-orchestrator vision endpoint yet (served since Wave 8, but unverified
against a live model). What is implemented, completely:

* the routing decision (which pages get a second reading — the service
  asks only for pages below the vision threshold),
* the comparison (``application/layout.py: compare_readings`` — deterministic
  line diff, disagreements recorded verbatim),
* the labelling (every result is a *second reading*, never ground truth;
  ``llm_used`` is false unless a model actually answered),
* the fail-fast config behaviour: disabled → ``NOT_CONFIGURED``; enabled
  without a gateway URL → ``UNAVAILABLE`` naming the exact variable.

The gateway leg, when a deployment wires
``AUDITMIND_MULTIMODAL_VISION_GATEWAY_URL`` to an agent-orchestrator that
serves it, POSTs ``{gateway_url}/v1/vision/second-read`` with the page's
first-reading text, the page image (base64, when the parser rendered one),
and the Wave 1 alias (``audit-long-doc`` by default — Gemini 3.1 Pro,
the long-document / multimodal alias; ``audit-primary`` — Sonnet 5.5 —
as the fallback second reader), and expects ``{"second_text": ...,
"model_alias": ...}`` back. That endpoint is served since Wave 8
(``services/agent-orchestrator/.../application/vision_service.py``) behind
the caller's own bearer token, forwarded by the reader — but no live call
has been made yet (no provider keys exist here), so the contract remains
unverified against a live model. Until a live call succeeds, the reader
reports ``NOT_CONFIGURED`` (disabled or no gateway URL) or ``UNAVAILABLE``
(non-200 or unexpected payload) and the ingestion never fabricates a
reading: a failed second reading is recorded as unavailable, and the page
waits in the review queue instead.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime

import httpx

from auditmind_api.ingestion.application.layout import compare_readings
from auditmind_api.ingestion.domain.layout import (
    VISION_ALIAS_DEFAULT,
    VisionDisagreement,
    VisionReading,
    VisionReadingStatus,
)

#: The orchestrator endpoint the gateway leg calls. Served since Wave 8
#: (``POST /v1/vision/second-read`` in the agent orchestrator, behind the
#: caller's own bearer token + engagement membership) — the contract is now
#: implemented on both sides, but no live call has been made yet: no provider
#: keys exist in this environment. A deployment that serves it must accept the
#: documented request and return ``{"second_text": str, "model_alias": str}``.
_VISION_ENDPOINT_PATH = "/v1/vision/second-read"


class GatewayVisionSecondReader:
    """Config-driven vision second reader. ``enabled`` is the
    ``AUDITMIND_MULTIMODAL_VISION_ENABLED`` flag; ``gateway_url`` is
    ``AUDITMIND_MULTIMODAL_VISION_GATEWAY_URL`` (empty in this
    environment); ``model_alias`` is the Wave 1 alias to ask for
    (``audit-long-doc`` by default). ``http_client`` is injectable for
    tests (httpx ``MockTransport``), the Xero-connector pattern."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        model_alias: str = VISION_ALIAS_DEFAULT,
        gateway_url: str = "",
        http_client: httpx.AsyncClient | None = None,
        bearer_token: str | None = None,
    ) -> None:
        self._enabled = enabled
        self._model_alias = model_alias
        self._gateway_url = gateway_url.rstrip("/")
        self._http_client = http_client
        # The *caller's own* bearer <redacted>, forwarded so the orchestrator
        # endpoint can validate it exactly as it would for any other caller
        # (the HttpApiClient pattern, opposite direction). ``None`` means the
        # call goes out unauthenticated and the endpoint answers 401 — the
        # reader then reports UNAVAILABLE, never a fabricated reading.
        self._bearer_token = bearer_token

    def _reading(
        self,
        *,
        document_id: str,
        engagement_id: str,
        page_number: int,
        first_text: str,
        status: VisionReadingStatus,
        note: str,
        model_alias: str = "",
        llm_used: bool = False,
        second_text: str = "",
        disagreements: tuple[VisionDisagreement, ...] = (),
    ) -> VisionReading:
        return VisionReading(
            id=str(uuid.uuid4()),
            document_id=document_id,
            engagement_id=engagement_id,
            page_number=page_number,
            status=status,
            model_alias=model_alias,
            llm_used=llm_used,
            first_text=first_text,
            second_text=second_text,
            disagreements=disagreements,
            note=note,
            created_at=datetime.now(UTC),
        )

    async def read_second(
        self,
        *,
        document_id: str,
        engagement_id: str,
        page_number: int,
        first_text: str,
        page_image_png: bytes | None,
    ) -> VisionReading:
        if not self._enabled:
            return self._reading(
                document_id=document_id,
                engagement_id=engagement_id,
                page_number=page_number,
                first_text=first_text,
                status=VisionReadingStatus.NOT_CONFIGURED,
                note=(
                    "Vision second reader is disabled: set "
                    "AUDITMIND_MULTIMODAL_VISION_ENABLED=true and "
                    "AUDITMIND_MULTIMODAL_VISION_GATEWAY_URL to enable it. "
                    "No model was called; this is not a reading."
                ),
            )
        if not self._gateway_url:
            return self._reading(
                document_id=document_id,
                engagement_id=engagement_id,
                page_number=page_number,
                first_text=first_text,
                status=VisionReadingStatus.UNAVAILABLE,
                model_alias=self._model_alias,
                note=(
                    "Vision second reader is enabled but no gateway is wired: "
                    "set AUDITMIND_MULTIMODAL_VISION_GATEWAY_URL to the "
                    "agent-orchestrator vision endpoint. No model was called; "
                    "this is not a reading."
                ),
            )
        client = self._http_client or httpx.AsyncClient(timeout=120.0)
        payload = {
            "document_id": document_id,
            "engagement_id": engagement_id,
            "page_number": page_number,
            "first_text": first_text,
            "page_image_base64": (
                base64.b64encode(page_image_png).decode("ascii")
                if page_image_png is not None
                else None
            ),
            "model_alias": self._model_alias,
        }
        try:
            response = await client.post(
                f"{self._gateway_url}{_VISION_ENDPOINT_PATH}",
                json=payload,
                headers=(
                    {"Authorization": f"Bearer {self._bearer_token}"}
                    if self._bearer_token is not None
                    else None
                ),
            )
        except httpx.HTTPError as exc:
            return self._reading(
                document_id=document_id,
                engagement_id=engagement_id,
                page_number=page_number,
                first_text=first_text,
                status=VisionReadingStatus.UNAVAILABLE,
                model_alias=self._model_alias,
                note=f"Vision gateway could not be reached (transport): {exc}",
            )
        if response.status_code != 200:
            return self._reading(
                document_id=document_id,
                engagement_id=engagement_id,
                page_number=page_number,
                first_text=first_text,
                status=VisionReadingStatus.UNAVAILABLE,
                model_alias=self._model_alias,
                note=(
                    "Vision gateway answered HTTP "
                    f"{response.status_code} — the second reading did not run. "
                    "No model output is recorded here."
                ),
            )
        try:
            data = response.json()
            second_text = str(data["second_text"])
            serving_alias = str(data.get("model_alias") or self._model_alias)
        except (ValueError, KeyError, TypeError):
            return self._reading(
                document_id=document_id,
                engagement_id=engagement_id,
                page_number=page_number,
                first_text=first_text,
                status=VisionReadingStatus.UNAVAILABLE,
                model_alias=self._model_alias,
                note=(
                    "Vision gateway answered with an unexpected response "
                    "(expected {'second_text': ..., 'model_alias': ...}). "
                    "No model output is recorded here."
                ),
            )
        disagreements = compare_readings(first_text, second_text, page_number=page_number)
        return self._reading(
            document_id=document_id,
            engagement_id=engagement_id,
            page_number=page_number,
            first_text=first_text,
            status=(
                VisionReadingStatus.DISAGREEMENT if disagreements else VisionReadingStatus.AGREEMENT
            ),
            model_alias=serving_alias,
            llm_used=True,
            second_text=second_text,
            disagreements=disagreements,
            note=(
                "Vision second reading via the Wave 1 router alias "
                f"{serving_alias}. A second reading, not ground truth — "
                f"{len(disagreements)} disagreement(s) with the first reading."
            ),
        )
