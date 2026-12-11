"""The budget-guarded LLM client — the hard cap at the model-call boundary.

Wraps any :class:`LlmClient` and, before each call, asks the
:class:`BudgetGuard` whether the engagement's trailing-24h spend is already over its daily
budget. Over budget (or unpriceable, when ``allow_unpriced`` is False) the call is refused
with :class:`BudgetExceededError` *before* any provider is contacted — no token is spent
after the cap is hit. Under budget the call proceeds unchanged.

This is the graph's enforcement point: ``OrchestrationService`` builds its node client
through this wrapper when the engagement's AI config sets a daily budget, so a long
investigation cannot silently run past the budget mid-run — the next node call refuses and
the run ends on the error. The Ray router path keeps its turn-start check (it is a single
call per turn); the standing-eval route checks once before the run starts.
"""

from __future__ import annotations

from agent_orchestrator.application.budget_guard import BudgetGuard
from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.domain.ports import LlmClient


class BudgetGuardedLlmClient:
    """An :class:`LlmClient` that refuses calls once the engagement's daily budget is hit."""

    def __init__(
        self,
        inner: LlmClient,
        guard: BudgetGuard,
        *,
        engagement_id: str,
        daily_budget_usd: float,
        allow_unpriced: bool = False,
    ) -> None:
        self._inner = inner
        self._guard = guard
        self._engagement_id = engagement_id
        self._daily_budget_usd = daily_budget_usd
        self._allow_unpriced = allow_unpriced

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
        await self._guard.check(
            self._engagement_id,
            daily_budget_usd=self._daily_budget_usd,
            allow_unpriced=self._allow_unpriced,
        )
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
            messages=messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            residency=residency,
            **image_kwargs,  # type: ignore[arg-type]
        )
