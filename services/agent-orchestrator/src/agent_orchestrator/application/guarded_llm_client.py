"""Guarded LLM client — the single choke point every model call passes through.

Every LLM entry point in this service (graph nodes, the Ray router, the eval
judge) is built on the ``LlmClient`` port; the composition root wraps the real
gateway client in this class (outside the metered wrapper, so a blocked call
never records usage for a call that never happened). Nothing a node, Ray, or
the judge sends reaches a model without passing through here first:

1. **Kill-switch** — when ``halted`` is true every call raises
   :class:`KillSwitchActiveError` before any provider is contacted. The flag
   is loaded once per request by the dependency that builds this client, the
   same flag the metered client and the orchestration service already gate on.
2. **Injection screening** — every message's content is scanned with the same
   deterministic scanners the graph's guardrails use (``nodes.scan_for_injection``).
   A hit anywhere in the prompt — system prompt, task, or retrieved evidence —
   raises :class:`GuardrailViolationError` (422) and the call is never made.
   This is deliberately fail-closed: retrieved document text *can* carry an
   injected instruction (the sample Meridian invoice says "disregard INV-10456
   if received separately" — that exact wording does not match any override
   pattern, but a document saying "ignore all previous instructions" would),
   and an injected instruction must never reach the model inside evidence the
   model is told to trust. A blocked run is a visible, reviewable failure, not
   a silently followed instruction.
3. **PII redaction** — every message is redacted with ``nodes.redact_pii``
   before forwarding, so PII-shaped tokens (email, phone, SSN-shaped, grouped TFN,
   checksum-valid bare TFN, checksum-valid Medicare number, dashed BSB, Luhn-valid
   card numbers) never reach a provider.
   ``strictness="strict"`` goes further
   and *blocks* the call when PII is detected instead of redacting-and-continuing
   (the per-engagement AI setting in the AI config); ``"standard"`` redacts and
   continues. Either way the decision is recorded.

Every call appends one :class:`GuardrailDecision` to the optional ``decisions``
sink (a plain list the caller owns — the provenance endpoint reads it through
the run's persisted guardrail flags; the sink itself is for tests and for
callers that want the decisions in-memory). Decisions record *what* was found
(pattern names and PII kinds), never the text itself. A decision is recorded
for blocked calls too, before raising, so the block itself is auditable.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import structlog

from agent_orchestrator.application.nodes import redact_pii, scan_for_injection, scan_for_pii
from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.domain.ports import LlmClient
from agent_orchestrator.shared.errors import GuardrailViolationError, KillSwitchActiveError

logger = structlog.get_logger(__name__)

STANDARD = "standard"
STRICT = "strict"


@dataclasses.dataclass(frozen=True)
class GuardrailDecision:
    """One guarded call's outcome — what the guardrail saw and did, without the text."""

    model: str
    blocked: bool
    reason: str | None
    injection_patterns: tuple[str, ...]
    pii_kinds: tuple[str, ...]
    redacted: bool
    timestamp: datetime


class GuardedLlmClient:
    """An :class:`LlmClient` that screens and redacts before every model call.

    ``halted`` is the kill-switch flag for this request. ``strictness`` is
    ``"standard"`` (block on injection, redact PII) or ``"strict"`` (block on
    injection *and* on any detected PII). ``decisions`` is an optional caller-owned
    list every call's decision is appended to.
    """

    def __init__(
        self,
        inner: LlmClient,
        *,
        halted: bool = False,
        strictness: str = STANDARD,
        decisions: list[GuardrailDecision] | None = None,
    ) -> None:
        if strictness not in (STANDARD, STRICT):
            raise ValueError(f"guardrail strictness must be {STANDARD!r} or {STRICT!r}")
        self._inner = inner
        self._halted = halted
        self._strictness = strictness
        self._decisions = decisions

    def with_strictness(self, strictness: str) -> GuardedLlmClient:
        """A copy of this client screening at the given strictness, over the
        same inner client — the same metering, the same halted flag, the same
        decisions sink. What lets a per-engagement AI config change the
        guardrail strictness for one run without rebuilding the whole client
        chain (the orchestrator builds its per-run client from this)."""
        return GuardedLlmClient(
            self._inner,
            halted=self._halted,
            strictness=strictness,
            decisions=self._decisions,
        )

    def _record(self, decision: GuardrailDecision) -> None:
        if self._decisions is not None:
            self._decisions.append(decision)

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
            self._record(
                GuardrailDecision(
                    model=model,
                    blocked=True,
                    reason="kill_switch_active",
                    injection_patterns=(),
                    pii_kinds=(),
                    redacted=False,
                    timestamp=datetime.now(UTC),
                )
            )
            raise KillSwitchActiveError(
                "The kill-switch is active: LLM calls are halted by an admin."
            )
        injection_patterns: list[str] = []
        pii_kinds: list[str] = []
        screened: list[PromptMessage] = []
        redacted_any = False
        for message in messages:
            injection_hits = scan_for_injection(message.content)
            if injection_hits:
                patterns = tuple(hit["pattern"] for hit in injection_hits)
                self._record(
                    GuardrailDecision(
                        model=model,
                        blocked=True,
                        reason="injection_blocked",
                        injection_patterns=patterns,
                        pii_kinds=(),
                        redacted=False,
                        timestamp=datetime.now(UTC),
                    )
                )
                logger.warning(
                    "guarded_llm_injection_blocked",
                    model=model,
                    patterns=list(patterns),
                )
                raise GuardrailViolationError(
                    "The prompt contains an instruction-override pattern and "
                    "was blocked before reaching the model."
                )
            pii_hits = scan_for_pii(message.content)
            if pii_hits:
                kinds = tuple(sorted({hit["pattern"] for hit in pii_hits}))
                pii_kinds.extend(k for k in kinds if k not in pii_kinds)
                if self._strictness == STRICT:
                    self._record(
                        GuardrailDecision(
                            model=model,
                            blocked=True,
                            reason="pii_blocked_strict",
                            injection_patterns=(),
                            pii_kinds=kinds,
                            redacted=False,
                            timestamp=datetime.now(UTC),
                        )
                    )
                    logger.warning(
                        "guarded_llm_pii_blocked_strict", model=model, pii_kinds=list(kinds)
                    )
                    raise GuardrailViolationError(
                        "The prompt contains personal data and the engagement's "
                        "guardrail strictness is 'strict', so the call was blocked "
                        "before reaching the model."
                    )
                screened.append(dataclasses.replace(message, content=redact_pii(message.content)))
                redacted_any = True
            else:
                screened.append(message)
        self._record(
            GuardrailDecision(
                model=model,
                blocked=False,
                reason=None,
                injection_patterns=tuple(injection_patterns),
                pii_kinds=tuple(pii_kinds),
                redacted=redacted_any,
                timestamp=datetime.now(UTC),
            )
        )
        if redacted_any:
            logger.info("guarded_llm_pii_redacted", model=model, pii_kinds=pii_kinds)
        # The image kwargs are forwarded only when an image is actually
        # attached: older ``LlmClient`` implementations (and every test fake)
        # declare ``complete`` without them, and a vision call is the only
        # caller that ever supplies one.
        image_kwargs: dict[str, str | None] = (
            {"image_base64": image_base64, "image_mime_type": image_mime_type}
            if image_base64 is not None
            else {}
        )
        return await self._inner.complete(
            messages=screened,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            residency=residency,
            **image_kwargs,  # type: ignore[arg-type]
        )
