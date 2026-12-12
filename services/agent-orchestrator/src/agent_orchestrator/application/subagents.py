"""Specialist subagents — explorer, reviewer, adjudicator.

Each subagent runs in its own context (its own message list, its own
Wave 1 router alias) and returns a summary to the orchestrator. The
orchestrator never sees the subagent's transcript — only the summary
and the verdict, which is what is stored.

Routing (research report B1 / Q1b — aliases, never hardcoded vendor
models):

* explorer → ``audit-cheap`` (Haiku 5.5): parallel exploration over
  the evidence the orchestrator hands it;
* reviewer → ``audit-primary`` (Sonnet 5.5): read-only — it receives
  a draft and evidence, calls no tools, and challenges what does not
  hold up;
* challenger → ``audit-long-doc`` (Gemini 3.1 Pro): the *second model*
  in a second-model challenge (Wave 8) — it receives the same draft and
  the same engine drivers as the reviewer, but from a different model,
  so a high-risk finding is cross-checked rather than self-reviewed;
* adjudicator → ``audit-escalation`` (Opus 5.5): only for high-risk
  findings or a reviewer disagreement — the service refuses an
  adjudication call without one of those reasons, so the most
  expensive tier cannot become the default. A challenger disagreement
  routes here with reason ``disagreement``.

The model is asked to answer in a fixed shape (``VERDICT:`` and
``CONFIDENCE:`` lines, then the summary). A response that does not
parse is recorded as ``ABSTAIN`` — an unparseable verdict is never
read as agreement.
"""

from __future__ import annotations

import re

from agent_orchestrator.domain.entities import ModelResponse, PromptMessage, RetrievedChunk
from agent_orchestrator.domain.ports import (
    LlmClient,
    ReasoningTraceRepository,
    SubagentActivityRepository,
)
from agent_orchestrator.domain.reasoning import (
    SUBAGENT_MODEL_ALIASES,
    ReasoningTrace,
    RuledOut,
    SubagentActivity,
    SubagentRole,
    SubagentVerdict,
    ThinkingEffort,
)
from agent_orchestrator.shared.errors import ValidationError

_VERDICT_RE = re.compile(r"^VERDICT:\s*(AGREE|CHALLENGE|ABSTAIN)\s*$", re.IGNORECASE)
_CONFIDENCE_RE = re.compile(r"^CONFIDENCE:\s*(0(?:\.\d+)?|1(?:\.0+)?)\s*$", re.IGNORECASE)

_SYSTEM_PROMPTS: dict[SubagentRole, str] = {
    SubagentRole.EXPLORER: (
        "You are an exploration subagent for an internal-audit AI. You are given a task and "
        "the evidence passages the orchestrator already retrieved. Explore them: pull out "
        "every fact that bears on the task, including facts that cut against the obvious "
        "reading. You have no tools — work only from the passages given. Answer in this "
        "exact shape:\n"
        "VERDICT: AGREE\n"
        "CONFIDENCE: 0.0-1.0\n"
        "Then a short summary of what you found, with the chunk ids that support each fact."
    ),
    SubagentRole.REVIEWER: (
        "You are a read-only reviewer subagent for an internal-audit AI. You are given a "
        "draft finding and the evidence passages behind it. Your job is to challenge it: "
        "check every claim against the passages, and say plainly where the draft overreaches, "
        "where a citation does not support the claim, and what evidence is missing. You have "
        "no tools and you change nothing — you return a verdict. Answer in this exact shape:\n"
        "VERDICT: AGREE or CHALLENGE or ABSTAIN\n"
        "CONFIDENCE: 0.0-1.0\n"
        "Then a short summary: what holds up, and — when you challenge — exactly what does not."
    ),
    SubagentRole.ADJUDICATOR: (
        "You are an adjudicator subagent for an internal-audit AI. You are given a draft "
        "finding, the reviewer's challenge, and the evidence passages. Decide: does the "
        "finding stand, stand with a change, or fall? You have no tools — decide only from "
        "the material given, and say what would change your decision. Answer in this exact shape:\n"
        "VERDICT: AGREE or CHALLENGE or ABSTAIN\n"
        "CONFIDENCE: 0.0-1.0\n"
        "Then a short summary of your decision and the reasons for it."
    ),
    SubagentRole.CHALLENGER: (
        "You are a second-model challenger subagent for an internal-audit AI. You are given "
        "a draft finding drafted by a *different* model, plus the engine-produced drivers "
        "behind it. Your job is to challenge it independently: check every claim against "
        "the drivers, and say plainly where the draft overreaches, where a driver does not "
        "support the claim, and what evidence is missing. You have no tools and you change "
        "nothing — you return a verdict. Answer in this exact shape:\n"
        "VERDICT: AGREE or CHALLENGE or ABSTAIN\n"
        "CONFIDENCE: 0.0-1.0\n"
        "Then a short summary: what holds up, and — when you challenge — exactly what does not."
    ),
}

#: The only reasons an adjudication may be requested — the expensive
#: tier is gated, not merely expensive.
ADJUDICATION_REASONS = ("high_risk", "disagreement")


def parse_subagent_response(text: str) -> tuple[SubagentVerdict, float | None, str]:
    """Parses a subagent's fixed-shape answer into
    ``(verdict, confidence, summary)``. A response with no parseable
    ``VERDICT:`` line is ``ABSTAIN`` — never assumed agreement — and a
    missing or out-of-range confidence is ``None``."""
    verdict = SubagentVerdict.ABSTAIN
    confidence: float | None = None
    summary_lines: list[str] = []
    for line in text.strip().splitlines():
        stripped = line.strip()
        verdict_match = _VERDICT_RE.match(stripped)
        if verdict_match:
            verdict = SubagentVerdict(verdict_match.group(1).lower())
            continue
        confidence_match = _CONFIDENCE_RE.match(stripped)
        if confidence_match:
            confidence = float(confidence_match.group(1))
            continue
        summary_lines.append(line)
    return verdict, confidence, "\n".join(summary_lines).strip()


class SubagentService:
    """Runs specialist subagents through the Wave 1 router aliases and
    records what each one returned."""

    def __init__(
        self,
        *,
        llm_client: LlmClient,
        activity_repository: SubagentActivityRepository | None = None,
        trace_repository: ReasoningTraceRepository | None = None,
        valid_aliases: frozenset[str] | None = None,
    ) -> None:
        self._llm = llm_client
        self._activities = activity_repository
        self._traces = trace_repository
        # When set, the role's alias must be one of the gateway's valid
        # aliases — a subagent can never be routed to an alias the
        # gateway cannot serve.
        self._valid_aliases = valid_aliases

    async def run_subagent(
        self,
        *,
        engagement_id: str,
        role: SubagentRole,
        task: str,
        evidence: list[RetrievedChunk] | None = None,
        run_id: str | None = None,
        finding_id: str | None = None,
        adjudication_reason: str | None = None,
    ) -> SubagentActivity:
        """Runs one subagent in its own context and records its activity
        (and a reasoning trace for the step). The reviewer receives the
        draft as its task; the adjudicator additionally requires
        ``adjudication_reason`` to be ``high_risk`` or ``disagreement``.
        """
        if role == SubagentRole.ADJUDICATOR and adjudication_reason not in (ADJUDICATION_REASONS):
            raise ValidationError(
                "Adjudication requires a reason: 'high_risk' or 'disagreement'. "
                "The escalation tier is gated, not a default."
            )
        model_alias = SUBAGENT_MODEL_ALIASES[role]
        if self._valid_aliases is not None and model_alias not in self._valid_aliases:
            raise ValidationError(f"Subagent alias {model_alias!r} is not a valid gateway alias.")
        passages = evidence or []
        evidence_text = "\n".join(f"[{chunk.chunk_id}] {chunk.text[:2000]}" for chunk in passages)
        user_content = task
        if evidence_text:
            user_content += f"\n\nEvidence passages:\n{evidence_text}"
        if role == SubagentRole.ADJUDICATOR and adjudication_reason is not None:
            user_content += f"\n\nAdjudication reason: {adjudication_reason}."
        response: ModelResponse = await self._llm.complete(
            messages=[
                PromptMessage(role="system", content=_SYSTEM_PROMPTS[role]),
                PromptMessage(role="user", content=user_content),
            ],
            model=model_alias,
            max_tokens=2048,
            temperature=0.0,
        )
        verdict, confidence, summary = parse_subagent_response(response.text)
        if not summary:
            summary = "(no summary returned)"
        challenge_notes = summary if verdict == SubagentVerdict.CHALLENGE else None
        activity = SubagentActivity(
            id="",
            engagement_id=engagement_id,
            role=role,
            model_alias=response.model,
            task=task,
            summary=summary,
            verdict=verdict,
            run_id=run_id,
            finding_id=finding_id,
            confidence=confidence,
            challenge_notes=challenge_notes,
        )
        if self._activities is not None:
            activity = await self._activities.record(activity)
        if self._traces is not None:
            # The subagent's summary becomes the step's reasoning trace:
            # its challenge (if any) is the ruled-out list. The trace
            # carries no transcript — the summary is the record.
            ruled_out: tuple[RuledOut, ...] = ()
            if verdict == SubagentVerdict.CHALLENGE and challenge_notes:
                ruled_out = (
                    RuledOut(
                        claim="the draft finding as written",
                        reason=challenge_notes,
                    ),
                )
            await self._traces.record(
                ReasoningTrace(
                    id="",
                    engagement_id=engagement_id,
                    step_name=f"subagent:{role.value}",
                    effort=ThinkingEffort.MEDIUM,
                    model_alias=response.model,
                    considered=(task,),
                    ruled_out=ruled_out,
                    confidence=confidence if confidence is not None else 0.0,
                    what_would_change=(
                        "New evidence supporting the challenged claim, or a "
                        "reviewer decision accepting the challenge."
                        if verdict == SubagentVerdict.CHALLENGE
                        else "Evidence contradicting the summary."
                    ),
                    summary=summary,
                    run_id=run_id,
                    finding_id=finding_id,
                    thinking_tokens=0,
                    abstained=verdict == SubagentVerdict.ABSTAIN,
                )
            )
        return activity

    async def activities_for_run(self, run_id: str) -> list[SubagentActivity]:
        """Every subagent step in a run, oldest first — the subagent
        activity view in the UI."""
        if self._activities is None:
            raise ValidationError(
                "Subagent activity storage is not configured for this service instance."
            )
        return await self._activities.list_for_run(run_id)

    async def activities_for_engagement(self, engagement_id: str) -> list[SubagentActivity]:
        if self._activities is None:
            raise ValidationError(
                "Subagent activity storage is not configured for this service instance."
            )
        return await self._activities.list_for_engagement(engagement_id)

    async def challenge_finding(
        self,
        *,
        engagement_id: str,
        finding_id: str,
        draft_text: str,
        drivers: list[str],
        severity: str,
        draft_model_alias: str,
        run_id: str | None = None,
    ) -> tuple[SubagentActivity, SubagentActivity | None]:
        """Second-model challenge for one high-risk finding (Wave 8, research
        report Q2g): the draft — written by ``draft_model_alias`` — is
        cross-checked by the challenger (``audit-long-doc``, a different
        model from the drafter), over the same engine-produced drivers. The
        challenge's verdict, confidence and reasoning summary are stored as
        the challenger's activity on the finding; a ``CHALLENGE`` verdict
        routes to the adjudicator (``audit-escalation``, reason
        ``disagreement``), whose activity is the second element of the
        returned pair (``None`` when the challenger agreed or abstained).

        Gated, like adjudication: only ``high`` / ``critical`` findings are
        challenged, and only with at least one engine driver — a challenge
        with no drivers to check against is not a challenge."""
        if severity.lower() not in ("high", "critical"):
            raise ValidationError(
                "Second-model challenge is for high-risk findings only: "
                "severity must be 'high' or 'critical'."
            )
        if not draft_text.strip():
            raise ValidationError("draft_text must not be empty.")
        if not drivers:
            raise ValidationError(
                "A challenge needs at least one engine-produced driver to "
                "check the draft against."
            )
        evidence = [
            RetrievedChunk(
                chunk_id=f"driver:{index}",
                document_id="",
                text=driver,
                rank=float(index),
            )
            for index, driver in enumerate(drivers)
        ]
        challenge_task = (
            f"Draft finding (drafted by {draft_model_alias}):\n{draft_text}\n\n"
            "Engine-produced drivers behind the draft — the only facts the "
            "draft may rest on:\n"
            + "\n".join(f"- {driver}" for driver in drivers)
            + "\n\nChallenge this draft independently: does each claim hold "
            "up against the drivers?"
        )
        challenge = await self.run_subagent(
            engagement_id=engagement_id,
            role=SubagentRole.CHALLENGER,
            task=challenge_task,
            evidence=evidence,
            run_id=run_id,
            finding_id=finding_id,
        )
        adjudication: SubagentActivity | None = None
        if challenge.verdict == SubagentVerdict.CHALLENGE:
            adjudication = await self.run_subagent(
                engagement_id=engagement_id,
                role=SubagentRole.ADJUDICATOR,
                task=(
                    "Draft finding:\n"
                    f"{draft_text}\n\n"
                    f"Second-model challenge ({challenge.model_alias}):\n"
                    f"{challenge.summary}"
                ),
                evidence=evidence,
                run_id=run_id,
                finding_id=finding_id,
                adjudication_reason="disagreement",
            )
        return challenge, adjudication

    async def challenges_for_finding(
        self, *, engagement_id: str, finding_id: str
    ) -> list[SubagentActivity]:
        """Every challenger and adjudicator step stored against one finding,
        oldest first — the challenge history the UI shows. An adjudicator
        step recorded for the finding outside a challenge (a standalone
        high-risk adjudication) appears here too: it is still a second
        opinion on the same finding, and hiding it would understate what
        was decided about it."""
        activities = await self.activities_for_engagement(engagement_id)
        return [
            a
            for a in activities
            if a.finding_id == finding_id
            and a.role in (SubagentRole.CHALLENGER, SubagentRole.ADJUDICATOR)
        ]
