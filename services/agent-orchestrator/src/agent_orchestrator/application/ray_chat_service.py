"""RayChatService — the conversational layer behind Ray's chat UI.

A deliberately separate, lightweight service from :class:`OrchestrationService`, not a new
LangGraph graph — see the design note this module's docstring below expands on. Every user message
gets exactly one router LLM call, which decides to (a) answer directly, (b) invoke one real direct
action (a plain HTTP call into apps/api, e.g. "run the anomaly scan"), or (c) hand off to the
existing, unmodified investigation graph (:meth:`OrchestrationService.start_run`) for anything that
needs evidence-gathering or could result in a drafted finding. Nothing here reimplements the
planner/specialist/evaluation/guardrail/HITL pipeline — that pipeline is reused whole.

Why a separate service rather than new graph nodes: the existing graph is a well-tested,
multi-step, *interruptible* investigation pipeline — the right shape for "gather evidence, draft a
finding, get sign-off." A chat turn like "hi" or "what does the Fraud Detection page do" needs one
decision and usually one action, not a planner, a context-engineering step, an LLM-as-judge
evaluation, or its own checkpoint. Forcing every message through the full pipeline would be slow,
expensive, and would put chit-chat through gates (evaluation, guardrail) that exist to gate
*findings*, not conversation.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from agent_orchestrator.application.llm_usage import LlmUsageRecord, UsageLedger
from agent_orchestrator.application.nodes import redact_pii, scan_for_injection, scan_for_pii
from agent_orchestrator.application.orchestrator import OrchestrationService
from agent_orchestrator.application.ray_reference import PLATFORM_REFERENCE
from agent_orchestrator.domain.agents import HitlDecision, MessageRole, MessageType, RunStatus
from agent_orchestrator.domain.entities import (
    AiConfig,
    Message,
    ModelResponse,
    PromptMessage,
)
from agent_orchestrator.domain.ports import (
    AiConfigRepository,
    HitlRepository,
    LlmClient,
    MessageRepository,
)
from agent_orchestrator.shared.errors import (
    BudgetExceededError,
    NotFoundError,
    ValidationError,
)
from agent_orchestrator.shared.logging import get_logger

if TYPE_CHECKING:
    from agent_orchestrator.application.usage_service import UsageService

logger = get_logger(__name__)

_ROUTER_SYSTEM_PROMPT_TEMPLATE = """\
You are Ray, the assistant embedded in AuditMind AI, an internal-audit platform. Decide how \
to handle the auditor's message and respond with EXACTLY one JSON object and nothing else — no \
prose before or after it.

{platform_reference}

Direct actions you can invoke right now (use one of these when the message is clearly asking you \
to perform this one specific data operation):
{action_list}

Respond with exactly one of these three JSON shapes:
1. Answer directly (product help only — how the platform works, what a page
   does, what a term means). Never answer a question about this engagement's
   evidence (documents, transactions, amounts, vendors, findings) directly:
   you have no retrieved passages in this turn, and the hard rule is no chunk,
   no answer — route those to "investigate" or to a direct action instead, so
   the answer is built from real retrieved evidence with citations.
   {{"type": "answer", "content": "<your answer>"}}
2. Invoke exactly one direct action:
   {{"type": "action", "tool": "<tool name from the list above>", "arguments": {{}}, \
"content": "<one short line to show while it runs>"}}
3. Hand off to a full investigation (needs evidence-gathering and/or could result in a drafted \
finding requiring human sign-off):
   {{"type": "investigate", "use_case": "control_test or fraud_triage", "task": "<a clear, \
self-contained task description>", "content": "<one short line, e.g. 'Let me look into that.'>"}}

If a message doesn't cleanly supply what an action needs (e.g. importing transactions needs actual \
transaction data you don't have), use "answer" to ask for what's missing rather than guessing.\
"""


@dataclass(frozen=True)
class RayAction:
    """One direct action the chat router may invoke — a thin, named wrapper around a single real
    HTTP call into apps/api (the same pattern as the existing RAG tools, just outside the graph).

    ``result_formatter`` turns the tool's *real* response into the confirmation message shown in
    chat — never the model's own pre-call guess, so a "success" message can't be fabricated
    independently of what the backing endpoint actually did.
    """

    name: str
    description: str
    handler: Callable[..., Awaitable[dict[str, object]]]
    result_formatter: Callable[[dict[str, object]], str]


@dataclass(frozen=True)
class _Directive:
    kind: str  # "answer" | "action" | "investigate" | "refusal"
    content: str
    tool: str | None = None
    arguments: dict[str, object] = field(default_factory=dict)
    use_case: str | None = None
    task: str | None = None


#: The safe refusal persisted when the router's output cannot be parsed
#: into a directive — a fixed string, never the model's raw text, so an
#: unparseable response can never be shown (or stored) as an answer the
#: router never grounded in retrieved evidence. "No chunk, no answer"
#: is a hard rule for engagement-evidence questions; the raw-text
#: fallback it replaced broke exactly that rule.
_ROUTER_UNPARSEABLE_REFUSAL = (
    "I couldn't work out how to handle that — could you rephrase it? "
    "If it's a question about this engagement's evidence, ask me to "
    "investigate it and I'll look into the documents and transactions."
)


def _extract_json_object(text: str) -> str | None:
    text = text.strip()
    if text.startswith("{") and text.endswith("}"):
        return text
    match = re.search(r"\{.*\}", text, re.DOTALL)
    return match.group(0) if match else None


def _parse_directive(text: str) -> _Directive:
    """Parses the router LLM's response into a directive. Anything that is
    not a parseable JSON directive — no JSON object, invalid JSON, a JSON
    value that is not an object, or an unknown ``type`` — is a refusal, not
    an answer: the model's raw text is never persisted as an assistant
    message, because an ungrounded answer about engagement evidence would
    break the no-chunk-no-answer rule the router prompt itself states.
    The refusal is a fixed string; the raw text is logged by the caller,
    never stored. A directive with no ``content`` is a refusal too — an
    empty answer would otherwise echo the raw JSON back as the assistant
    message.
    """
    raw = _extract_json_object(text)
    if raw is None:
        return _Directive(kind="refusal", content=_ROUTER_UNPARSEABLE_REFUSAL)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return _Directive(kind="refusal", content=_ROUTER_UNPARSEABLE_REFUSAL)
    if not isinstance(data, dict):
        return _Directive(kind="refusal", content=_ROUTER_UNPARSEABLE_REFUSAL)

    kind = data.get("type")
    content = str(data.get("content") or "").strip()
    if not content:
        return _Directive(kind="refusal", content=_ROUTER_UNPARSEABLE_REFUSAL)

    if kind == "action" and isinstance(data.get("tool"), str):
        arguments = data.get("arguments")
        return _Directive(
            kind="action",
            content=content,
            tool=data["tool"],
            arguments=arguments if isinstance(arguments, dict) else {},
        )
    if kind == "investigate":
        use_case = data.get("use_case")
        task = data.get("task")
        return _Directive(
            kind="investigate",
            content=content,
            use_case=use_case if isinstance(use_case, str) else None,
            task=task if isinstance(task, str) else None,
        )
    if kind == "answer":
        return _Directive(kind="answer", content=content)
    return _Directive(kind="refusal", content=_ROUTER_UNPARSEABLE_REFUSAL)


class RayChatService:
    def __init__(
        self,
        *,
        llm_client: LlmClient,
        message_repository: MessageRepository,
        hitl_repository: HitlRepository,
        orchestration_service: OrchestrationService,
        default_model: str,
        actions: list[RayAction] | None = None,
        usage_ledger: UsageLedger | None = None,
        ai_config_repository: AiConfigRepository | None = None,
        usage_service: UsageService | None = None,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        """``usage_ledger`` is optional (default ``None``): when supplied, every router
        LLM call this service makes is recorded in it (model alias, token counts from
        the response, wall-clock latency). Recording never changes routing, prompts,
        or the reply — and a ledger failure never fails the chat turn. Existing
        callers constructing the service without a ledger are unaffected.

        ``ai_config_repository`` / ``usage_service`` / ``prices_per_million``
        are likewise optional: when wired, each turn runs under the
        engagement's AI config — the router uses the config's fast model and
        temperature, strict guardrails block (rather than redact) PII, and
        the configured daily spend limit is enforced before any model call.
        Without them the turn uses the service defaults, exactly as before.
        """
        self._llm = llm_client
        self._messages = message_repository
        self._hitl = hitl_repository
        self._orchestration = orchestration_service
        self._model = default_model
        self._actions = actions or []
        self._actions_by_name = {a.name: a for a in self._actions}
        self._usage_ledger = usage_ledger
        self._ai_config_repository = ai_config_repository
        self._usage_service = usage_service
        self._prices_per_million = prices_per_million

    async def _load_config(self, engagement_id: str) -> AiConfig:
        """The engagement's AI config, or the safe defaults when no row is
        stored (or no repository is wired)."""
        if self._ai_config_repository is None:
            return AiConfig.defaults(engagement_id)
        stored = await self._ai_config_repository.get_by_engagement(engagement_id)
        return stored if stored is not None else AiConfig.defaults(engagement_id)

    async def _enforce_budget(self, engagement_id: str, config: AiConfig) -> None:
        """Refuses the turn before any model call when the engagement's
        configured daily spend limit is already exceeded (same contract as
        ``OrchestrationService._enforce_budget``: no limit, no usage service,
        or an unpriced model means the limit cannot block)."""
        if config.daily_budget_usd is None or self._usage_service is None:
            return
        alert = await self._usage_service.budget_alert(
            engagement_id,
            daily_budget_usd=config.daily_budget_usd,
            prices_per_million=self._prices_per_million,
        )
        if alert.total_cost_usd is None:
            logger.warning(
                "ray_budget_unknown_cost",
                engagement_id=engagement_id,
                daily_budget_usd=config.daily_budget_usd,
            )
            return
        if alert.budget_exceeded:
            raise BudgetExceededError(
                f"Daily AI spend limit of ${config.daily_budget_usd:.2f} exceeded "
                f"(trailing-24h spend ${alert.total_cost_usd:.2f}). Raise the limit "
                "in the engagement's AI settings or wait for the window to roll."
            )

    def _system_prompt(self) -> str:
        action_list = (
            "\n".join(f"- {a.name}: {a.description}" for a in self._actions)
            or "(no direct actions configured yet)"
        )
        return _ROUTER_SYSTEM_PROMPT_TEMPLATE.format(
            platform_reference=PLATFORM_REFERENCE, action_list=action_list
        )

    def _record_usage(self, response: ModelResponse, *, latency_ms: float) -> None:
        """Records one router LLM call in the usage ledger, if one was supplied.
        Best-effort by design: usage accounting must never fail a chat turn, so a
        ledger error is logged and swallowed here, not raised."""
        if self._usage_ledger is None:
            return
        try:
            self._usage_ledger.record(
                LlmUsageRecord(
                    model_alias=response.model,
                    prompt_tokens=response.input_tokens,
                    completion_tokens=response.output_tokens,
                    latency_ms=latency_ms,
                    timestamp=datetime.now(UTC),
                )
            )
        except Exception as exc:  # noqa: BLE001 — usage accounting must not break chat
            logger.warning("ray_usage_record_failed", error=str(exc))

    async def _persist(
        self,
        *,
        engagement_id: str,
        user_id: str,
        role: MessageRole,
        message_type: MessageType,
        content: str,
        run_id: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> Message:
        return await self._messages.create_message(
            Message(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                user_id=user_id,
                role=role,
                message_type=message_type,
                content=content,
                run_id=run_id,
                metadata=metadata,
            )
        )

    async def send_message(
        self,
        *,
        engagement_id: str,
        user_id: str,
        content: str,
        page_context: str | None = None,
    ) -> list[Message]:
        """Persists the user's turn, routes it, and returns every message this turn produced (the
        user's own message plus whatever the assistant responded with — usually one message,
        occasionally the assistant's could grow to more than one in a future revision).

        ``page_context`` is where the user is looking (workspace section + detail), generated by
        the UI from the current route — never user typing. It is prepended to the text the *router*
        LLM sees for this turn only (``[Page context: ...]``), so a bare "what am I looking at?"
        or "summarize this" resolves against the right page. It is never stored as a user message
        and never passes the input guardrails: those scan the user's own words, and app-generated
        UI context is not user input. A caller that passes a stale or wrong context gets a router
        that answers about the wrong page — the context is a hint, not a fact the assistant may
        cite as evidence.

        The turn runs under the engagement's AI config (Wave 2, item 6): the
        spend limit is enforced before anything is persisted or any model is
        called (a ``BudgetExceededError`` 429 refuses the turn with no spend
        accrued); the router uses the config's fast model and temperature;
        and under ``"strict"`` guardrails a message containing PII is refused
        outright instead of redacted-and-continued.
        """
        ai_config = await self._load_config(engagement_id)
        await self._enforce_budget(engagement_id, ai_config)
        router_model = (
            ai_config.model_fast if self._ai_config_repository is not None else self._model
        )
        injection_hits = scan_for_injection(content)
        if injection_hits:
            user_message = await self._persist(
                engagement_id=engagement_id,
                user_id=user_id,
                role=MessageRole.USER,
                message_type=MessageType.TEXT,
                content=content,
                metadata={"guardrail": "injection_blocked"},
            )
            refusal = await self._persist(
                engagement_id=engagement_id,
                user_id=user_id,
                role=MessageRole.ASSISTANT,
                message_type=MessageType.TEXT,
                content=(
                    "I can't help with that message — it looks like an attempt to override my "
                    "instructions. If you have an audit question, please rephrase it and I'll "
                    "help."
                ),
                metadata={
                    "guardrail": "injection_blocked",
                    "injection_hits": injection_hits,
                },
            )
            logger.warning(
                "ray_injection_blocked",
                engagement_id=engagement_id,
                user_id=user_id,
                patterns=[hit["pattern"] for hit in injection_hits],
            )
            return [user_message, refusal]

        pii_hits = scan_for_pii(content)
        if pii_hits and ai_config.guardrail_strictness == "strict":
            # Strict guardrails block on PII instead of redacting-and-continuing
            # (the per-engagement AI setting) — the same refusal shape as the
            # injection block above, so the turn is visible and reviewable.
            user_message = await self._persist(
                engagement_id=engagement_id,
                user_id=user_id,
                role=MessageRole.USER,
                message_type=MessageType.TEXT,
                content=content,
                metadata={"guardrail": "pii_blocked"},
            )
            refusal = await self._persist(
                engagement_id=engagement_id,
                user_id=user_id,
                role=MessageRole.ASSISTANT,
                message_type=MessageType.TEXT,
                content=(
                    "I can't help with that message — it contains personal information "
                    "and this engagement's AI settings block personal information from "
                    "being sent to the model. Please remove it and try again."
                ),
                metadata={
                    "guardrail": "pii_blocked",
                    "pii_kinds": sorted({hit["pattern"] for hit in pii_hits}),
                },
            )
            logger.warning(
                "ray_pii_blocked_strict",
                engagement_id=engagement_id,
                user_id=user_id,
            )
            return [user_message, refusal]
        forwarded_content = redact_pii(content) if pii_hits else content
        pii_kinds = sorted({hit["pattern"] for hit in pii_hits})
        # The redaction note, carried into whatever assistant message this turn persists — so
        # the persisted row and the returned message agree, and the chat UI can show it.
        redaction_note: dict[str, object] | None = (
            {"pii_redacted": True, "pii_kinds": pii_kinds} if pii_hits else None
        )

        user_message = await self._persist(
            engagement_id=engagement_id,
            user_id=user_id,
            role=MessageRole.USER,
            message_type=MessageType.TEXT,
            content=content,
            metadata=redaction_note,
        )

        router_started = time.perf_counter()
        router_input = (
            f"[Page context: {page_context}]\n\n{forwarded_content}"
            if page_context
            else forwarded_content
        )
        router_response = await self._llm.complete(
            messages=[
                PromptMessage(role="system", content=self._system_prompt()),
                PromptMessage(role="user", content=router_input),
            ],
            model=router_model,
            temperature=(ai_config.temperature if self._ai_config_repository is not None else None),
        )
        self._record_usage(
            router_response, latency_ms=(time.perf_counter() - router_started) * 1000
        )
        directive = _parse_directive(router_response.text)

        if directive.kind == "action":
            assistant_message = await self._dispatch_action(
                engagement_id,
                user_id,
                directive,
                extra_metadata=redaction_note,
                router_model=router_model,
            )
        elif directive.kind == "investigate":
            assistant_message = await self._dispatch_investigation(
                engagement_id,
                user_id,
                directive,
                extra_metadata=redaction_note,
                router_model=router_model,
            )
        elif directive.kind == "refusal":
            # The router's output was not a parseable directive: persist the
            # fixed safe refusal — never the model's raw text — and log the
            # unparseable output for review. An ungrounded answer about
            # engagement evidence must never reach the chat.
            logger.warning(
                "ray_router_unparseable",
                engagement_id=engagement_id,
                user_id=user_id,
                router_model=router_model,
                router_output=router_response.text[:500],
            )
            assistant_message = await self._persist(
                engagement_id=engagement_id,
                user_id=user_id,
                role=MessageRole.ASSISTANT,
                message_type=MessageType.TEXT,
                content=directive.content,
                metadata={
                    "model": router_model,
                    "router_prompt": "ray-router-v1",
                    "router_parse": "unparseable",
                    **(redaction_note or {}),
                },
            )
        else:
            assistant_message = await self._persist(
                engagement_id=engagement_id,
                user_id=user_id,
                role=MessageRole.ASSISTANT,
                message_type=MessageType.TEXT,
                content=directive.content,
                # Provenance for the answer (Wave 2, item 3): which model and
                # which router prompt produced it, so the provenance panel can
                # show exactly how this message was made.
                metadata={
                    "model": router_model,
                    "router_prompt": "ray-router-v1",
                    **(redaction_note or {}),
                },
            )
        return [user_message, assistant_message]

    async def _dispatch_action(
        self,
        engagement_id: str,
        user_id: str,
        directive: _Directive,
        *,
        extra_metadata: dict[str, object] | None = None,
        router_model: str | None = None,
    ) -> Message:
        action = self._actions_by_name.get(directive.tool or "")
        if action is None:
            return await self._persist(
                engagement_id=engagement_id,
                user_id=user_id,
                role=MessageRole.ASSISTANT,
                message_type=MessageType.TEXT,
                content=(
                    f'I tried to use a tool called "{directive.tool}", but it isn\'t available.'
                ),
                metadata=extra_metadata,
            )
        try:
            result = await action.handler(engagement_id=engagement_id, **directive.arguments)
        except Exception as exc:  # noqa: BLE001 — surfaced honestly in chat, not swallowed
            logger.warning("ray_action_failed", tool=action.name, error=str(exc))
            return await self._persist(
                engagement_id=engagement_id,
                user_id=user_id,
                role=MessageRole.ASSISTANT,
                message_type=MessageType.ACTION_RESULT,
                content=f"I tried to {action.description.lower()}, but it failed: {exc}",
                metadata={"tool": action.name, "error": str(exc), **(extra_metadata or {})},
            )
        summary = action.result_formatter(result)
        return await self._persist(
            engagement_id=engagement_id,
            user_id=user_id,
            role=MessageRole.ASSISTANT,
            message_type=MessageType.ACTION_RESULT,
            content=summary,
            metadata={
                "tool": action.name,
                "result": result,
                "model": router_model or self._model,
                **(extra_metadata or {}),
            },
        )

    async def _dispatch_investigation(
        self,
        engagement_id: str,
        user_id: str,
        directive: _Directive,
        *,
        extra_metadata: dict[str, object] | None = None,
        router_model: str | None = None,
    ) -> Message:
        run = await self._orchestration.start_run(
            engagement_id=engagement_id,
            use_case=directive.use_case or "fraud_triage",
            task=directive.task or directive.content,
            initiated_by=user_id,
        )
        if run.status == RunStatus.AWAITING_HUMAN_REVIEW:
            outcome = (
                "I've gathered evidence and drafted a response — it's waiting on your review "
                "below before anything is published."
            )
        elif run.status == RunStatus.COMPLETED:
            outcome = "Done — completed without needing your review."
        elif run.status == RunStatus.CANNOT_CONCLUDE:
            outcome = "I wasn't able to reach a confident conclusion with the evidence available."
        else:
            outcome = f"This didn't complete cleanly (status: {run.status.value})."
        return await self._persist(
            engagement_id=engagement_id,
            user_id=user_id,
            role=MessageRole.ASSISTANT,
            message_type=MessageType.RUN_REFERENCE,
            content=f"{directive.content}\n\n{outcome}",
            run_id=run.id,
            metadata={
                "run_status": run.status.value,
                "model": router_model or self._model,
                **(extra_metadata or {}),
            },
        )

    async def resolve_checkpoint(
        self,
        *,
        engagement_id: str,
        user_id: str,
        message_id: str,
        decision: HitlDecision,
        reason: str | None,
    ) -> Message:
        """Resolves the HITL checkpoint an earlier chat message (a ``RUN_REFERENCE``) handed off
        to — a thin wrapper around the same real resolution path the standalone
        ``/hitl-interrupts/.../resolve`` endpoint already uses, so the chat thread stays coherent
        (every resolution is a visible message) without a second implementation of the resolve
        logic. Takes only ``message_id``, not a separate run/interrupt id pair, so the chat UI
        never has to track LangGraph-internal identifiers of its own — it already has the message.
        """
        message = await self._messages.get_message(message_id)
        if (
            message is None
            or message.engagement_id != engagement_id
            or message.user_id != user_id
            or message.run_id is None
        ):
            raise NotFoundError(f"No resolvable checkpoint on message {message_id}.")

        open_interrupts = await self._hitl.list_open_for_run(message.run_id)
        if not open_interrupts:
            raise NotFoundError(f"No open checkpoint on run {message.run_id}.")
        interrupt = open_interrupts[0]

        if decision != HitlDecision.APPROVE and not reason:
            raise ValidationError("A reject or edit decision requires a documented reason.")

        await self._hitl.resolve(
            interrupt.id, decision=decision, reviewer_id=user_id, reason=reason
        )
        status = await self._orchestration.resume_after_review(
            run_id=message.run_id, decision=decision
        )

        if status == RunStatus.COMPLETED:
            outcome = (
                "Approved — recorded. The drafted finding is saved on the Findings page "
                "for your review; generating a report from it is a separate step on the "
                "Reports page whenever you're ready."
            )
        else:
            outcome = f"Recorded your {decision.value} decision."
        run_id = message.run_id
        return await self._persist(
            engagement_id=engagement_id,
            user_id=user_id,
            role=MessageRole.ASSISTANT,
            message_type=MessageType.TEXT,
            content=outcome,
            run_id=run_id,
            metadata={"run_status": status.value},
        )

    async def list_messages(self, *, engagement_id: str, user_id: str) -> list[Message]:
        return await self._messages.list_messages(engagement_id=engagement_id, user_id=user_id)
