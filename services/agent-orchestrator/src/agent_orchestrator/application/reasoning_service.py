"""Transparent reasoning — the summarised reasoning trace service.

Owns the ``agent.reasoning_traces`` lifecycle and context compaction.
Two invariants:

* A trace is a *summarised* record. This service never accepts raw
  model thinking: callers pass the structured fields (considered,
  ruled out with reasons, confidence, what would change the
  conclusion) and the entity validates them. There is no parameter
  for verbatim chain-of-thought.
* Thinking is capped twice: per step (the effort's token budget,
  enforced by the entity) and per run (``run_thinking_cap_tokens`` —
  recording a trace that would push a run past the cap raises
  ``ValidationError`` instead of silently spending past it).
"""

from __future__ import annotations

from typing import Any

from agent_orchestrator.domain.entities import ModelResponse, PromptMessage, RetrievedChunk
from agent_orchestrator.domain.ports import (
    CompactionEventRepository,
    LlmClient,
    ReasoningTraceRepository,
)
from agent_orchestrator.domain.reasoning import (
    DEFAULT_RUN_THINKING_CAP_TOKENS,
    EFFORT_THINKING_BUDGETS,
    CompactionEvent,
    ReasoningTrace,
    RuledOut,
    ThinkingEffort,
    escalate_or_abstain,
)
from agent_orchestrator.shared.errors import ValidationError

#: Steps compacted at once — a compaction summarises the run's steps
#: so far, it never drops the step trace itself (that stays durable).
_COMPACTION_SYSTEM_PROMPT = (
    "You are summarising a long audit investigation so it can continue "
    "in a smaller context. Summarise ONLY what the step records state: "
    "which specialists ran, what evidence they returned, which findings "
    "were drafted, and what is still open. Never add facts, never invent "
    "figures, and never state a conclusion the steps do not support. "
    "Keep it under 300 words."
)


class ReasoningService:
    """Record and read summarised reasoning traces; compact long runs."""

    def __init__(
        self,
        *,
        trace_repository: ReasoningTraceRepository | None = None,
        compaction_repository: CompactionEventRepository | None = None,
        llm_client: LlmClient | None = None,
        run_thinking_cap_tokens: int = DEFAULT_RUN_THINKING_CAP_TOKENS,
    ) -> None:
        self._traces = trace_repository
        self._compactions = compaction_repository
        self._llm = llm_client
        self._run_cap = run_thinking_cap_tokens

    def _require_traces(self) -> ReasoningTraceRepository:
        if self._traces is None:
            raise ValidationError(
                "Reasoning trace storage is not configured for this service instance."
            )
        return self._traces

    def resolve_effort(
        self, *, effort: ThinkingEffort, confidence: float
    ) -> tuple[ThinkingEffort | None, bool]:
        """Effort escalation on low confidence — see
        :func:`escalate_or_abstain`. Returns ``(effort_to_use, abstain)``:
        ``abstain=True`` means no conclusion may be drafted from this
        step at all."""
        return escalate_or_abstain(effort=effort, confidence=confidence)

    async def record_trace(
        self,
        *,
        engagement_id: str,
        step_name: str,
        effort: ThinkingEffort,
        model_alias: str,
        considered: list[str],
        ruled_out: list[RuledOut],
        confidence: float,
        what_would_change: str,
        summary: str,
        run_id: str | None = None,
        finding_id: str | None = None,
        thinking_tokens: int = 0,
    ) -> ReasoningTrace:
        """Records one summarised trace. Raises ``ValidationError`` when
        the trace would push the run past its thinking cap, or when the
        fields are invalid (the entity enforces the per-step cap, the
        confidence range, and that something was considered)."""
        repository = self._require_traces()
        if thinking_tokens > EFFORT_THINKING_BUDGETS[effort]:
            raise ValidationError(
                f"thinking_tokens {thinking_tokens} exceeds the "
                f"{effort.value} per-step cap {EFFORT_THINKING_BUDGETS[effort]}."
            )
        if run_id is not None and thinking_tokens:
            spent = await repository.total_thinking_tokens_for_run(run_id)
            if spent + thinking_tokens > self._run_cap:
                raise ValidationError(
                    f"Recording {thinking_tokens} thinking tokens would exceed the "
                    f"per-run cap of {self._run_cap} (already spent {spent}). "
                    "Compact the run or stop here."
                )
        _, abstain = escalate_or_abstain(effort=effort, confidence=confidence)
        return await repository.record(
            ReasoningTrace(
                id="",
                engagement_id=engagement_id,
                step_name=step_name,
                effort=effort,
                model_alias=model_alias,
                considered=tuple(considered),
                ruled_out=tuple(ruled_out),
                confidence=confidence,
                what_would_change=what_would_change,
                summary=summary,
                run_id=run_id,
                finding_id=finding_id,
                thinking_tokens=thinking_tokens,
                abstained=abstain,
            )
        )

    async def traces_for_finding(self, finding_id: str) -> list[ReasoningTrace]:
        """Every trace stored with a finding, oldest first — what the
        review UI renders as "How did Ray reason about this?"."""
        return await self._require_traces().list_for_finding(finding_id)

    async def traces_for_run(self, run_id: str) -> list[ReasoningTrace]:
        return await self._require_traces().list_for_run(run_id)

    async def get_trace(self, trace_id: str) -> ReasoningTrace | None:
        return await self._require_traces().get_by_id(trace_id)

    def build_finding_trace_fields(
        self,
        *,
        step_names: list[str],
        evidence: list[RetrievedChunk],
        evaluation_score: float | None,
        draft_summary: str,
    ) -> dict[str, Any]:
        """Derives the structured trace fields for a finding draft from
        the run's own records — the step names that ran, the evidence
        chunk ids cited, and the evaluation score as the confidence.
        Nothing here is invented: a field with no source is left empty
        or ``None``-derived, never filled with a plausible guess. The
        caller still supplies the ruled-out list and
        what-would-change — those are judgements, not derivations."""
        considered = [f"step: {name}" for name in step_names]
        considered.extend(f"evidence: {chunk.chunk_id}" for chunk in evidence)
        confidence = max(0.0, min(1.0, evaluation_score)) if evaluation_score is not None else 0.0
        return {
            "considered": considered,
            "confidence": confidence,
            "summary": draft_summary,
        }

    async def compact_run(
        self,
        *,
        engagement_id: str,
        run_id: str,
        steps: list[dict[str, Any]],
        tokens_before: int,
    ) -> CompactionEvent:
        """Summarise-and-continue for a long investigation: summarises
        the steps so far and records the compaction event. The step
        trace itself is never dropped — the compaction only replaces
        what the *next* steps carry forward.

        The summary is produced by the model (cheap tier) when an LLM
        client is wired, and by a deterministic structural summary
        otherwise — the deterministic path states exactly which steps
        ran and what they wrote, with no generated prose at all, so a
        compaction without a model can never invent a conclusion.
        """
        if self._compactions is None:
            raise ValidationError("Compaction storage is not configured for this service instance.")
        if not steps:
            raise ValidationError("A compaction needs at least one step to summarise.")
        if tokens_before < 0:
            raise ValidationError("tokens_before must not be negative.")
        summary = await self._summarise_steps(steps)
        tokens_after = max(1, len(summary) // 4)
        return await self._compactions.record(
            CompactionEvent(
                id="",
                engagement_id=engagement_id,
                run_id=run_id,
                steps_compacted=len(steps),
                tokens_before=tokens_before,
                tokens_after=tokens_after,
                summary=summary,
            )
        )

    async def _summarise_steps(self, steps: list[dict[str, Any]]) -> str:
        if self._llm is None:
            lines = []
            for step in steps:
                name = str(step.get("node_name", "unknown"))
                status = str(step.get("status", "unknown"))
                keys = step.get("output_keys") or []
                keys_text = ", ".join(str(k) for k in keys) if keys else "no outputs"
                lines.append(f"- {name} ({status}): wrote {keys_text}.")
            return (
                "Investigation so far (structural summary — no model was "
                "involved in this compaction):\n" + "\n".join(lines)
            )
        step_text = "\n".join(
            f"- {step.get('node_name', 'unknown')} "
            f"({step.get('status', 'unknown')}): "
            f"{', '.join(str(k) for k in step.get('output_keys') or []) or 'no outputs'}"
            for step in steps
        )
        response: ModelResponse = await self._llm.complete(
            messages=[
                PromptMessage(role="system", content=_COMPACTION_SYSTEM_PROMPT),
                PromptMessage(
                    role="user",
                    content=f"Steps so far:\n{step_text}\n\nSummarise them.",
                ),
            ],
            model="audit-cheap",
            max_tokens=1024,
            temperature=0.0,
        )
        return response.text.strip()

    async def list_compactions(self, run_id: str) -> list[CompactionEvent]:
        """Every compaction event for a run, oldest first."""
        if self._compactions is None:
            raise ValidationError("Compaction storage is not configured for this service instance.")
        return await self._compactions.list_for_run(run_id)
