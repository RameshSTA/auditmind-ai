"""Metered LLM client — the recording point for graph node calls.

Wraps any :class:`LlmClient` (the real LiteLLM gateway adapter in
production, a fake in tests) and records every completed call into the
shared request-scoped :class:`UsageLedger`: model alias, token counts from
the response, wall-clock latency. It changes nothing about the call itself
— same messages, same model, same response — and a ledger failure never
fails the call (the record is best-effort, logged and swallowed, exactly
like ``RayChatService._record_usage``).

This is the "recording point is the client wrapper, not every node" the
roadmap's step 6 calls for: nodes keep calling ``complete()`` exactly as
before, and the wrapper is the one place that knows usage exists. The
Ray router path does not go through this wrapper (it calls the client
directly and records in ``RayChatService``), so the two paths share the
ledger but not the code — each records where it already owns the call.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import structlog

from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.domain.ports import LlmClient
from agent_orchestrator.domain.usage import LlmUsageRecord, UsageLedger
from agent_orchestrator.shared.errors import KillSwitchActiveError

logger = structlog.get_logger(__name__)


class MeteredLlmClient:
    """An :class:`LlmClient` that records usage into a shared ledger.

    ``halted`` is the kill-switch flag for this request (loaded once by the
    dependency that builds this client): when True every call raises
    :class:`KillSwitchActiveError` before any provider is contacted, so a
    halted run cannot make LLM calls even if a route forgot its own gate.
    """

    def __init__(self, inner: LlmClient, ledger: UsageLedger, *, halted: bool = False) -> None:
        self._inner = inner
        self._ledger = ledger
        self._halted = halted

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
        if self._halted:
            raise KillSwitchActiveError(
                "The kill-switch is active: LLM calls are halted by an admin."
            )
        started = time.perf_counter()
        # The image kwargs are forwarded only when an image is actually
        # attached: older ``LlmClient`` implementations (and every test fake)
        # declare ``complete`` without them, and a vision call is the only
        # caller that ever supplies one.
        image_kwargs: dict[str, str | None] = (
            {"image_base64": image_base64, "image_mime_type": image_mime_type}
            if image_base64 is not None
            else {}
        )
        response = await self._inner.complete(
            messages=messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            residency=residency,
            **image_kwargs,  # type: ignore[arg-type]
        )
        latency_ms = (time.perf_counter() - started) * 1000
        try:
            self._ledger.record(
                LlmUsageRecord(
                    model_alias=response.model,
                    prompt_tokens=response.input_tokens,
                    completion_tokens=response.output_tokens,
                    latency_ms=latency_ms,
                    timestamp=datetime.now(UTC),
                    fallback_used=response.fallback_used,
                    fallback_model=(response.requested_model if response.fallback_used else None),
                )
            )
        except Exception as exc:  # noqa: BLE001 — usage accounting must not break the call
            logger.warning("metered_llm_usage_record_failed", error=str(exc))
        return response
