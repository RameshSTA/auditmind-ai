"""Deterministic hooks — the Claude Code hooks pattern, as blocking,
non-LLM guardrails.

A hook is algorithmic, never a model judgement: it fires regardless of
model output, and a failure *blocks* the action it guards. Three
hooks, each with one enforcement point:

* ``pii_scan`` — before any text is sent to a model (``pre_llm_use``)
  and before any write (``pre_write``): the text must contain no
  detectable personal identifiers. The detail lists hit *kinds*
  (``tfn``, ``medicare``, ``card``) — never the values.
* ``citation_check`` — before a draft is used or written
  (``pre_write``): every sentence of the draft must cite a span that
  exists in the passages it was built from, and every cited span must
  support the sentence. Unknown citation ids and uncited sentences
  both fail.
* ``no_posting`` — before any write (``pre_write``): an action whose
  kind is a posting (``post`` / ``publish`` / ``send_external`` /
  ``write``) requires human approval; without it the action is
  refused outright. Drafts and reads are not postings and pass.

A fourth check, ``constitution``, runs the constitution's
judge-side rules deterministically: citation accuracy below the
threshold, or confidence below the abstain threshold without an
abstention, fails.

Every outcome — pass or block — is recorded as a ``HookEvent`` when a
repository is wired, so the trail shows the guardrail fired, not just
the blocks.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent_orchestrator.application.citation_verifier import verify_citations
from agent_orchestrator.application.nodes import scan_for_pii
from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.domain.ports import HookEventRepository
from agent_orchestrator.domain.reasoning import (
    ABSTAIN_CONFIDENCE_THRESHOLD,
    HookEvent,
    HookName,
)

#: The minimum citation accuracy a draft must reach before it may be
#: used or written. Below this, the draft goes back for rework — the
#: number is the same bar the standing evaluation publishes.
MIN_CITATION_ACCURACY = 0.8

#: Action kinds that count as a posting — they leave the system or
#: change a source record, so they need a human approval. Everything
#: else (``draft``, ``read``, ``query``) is not a posting.
POSTING_ACTION_KINDS = ("post", "publish", "send_external", "write")


@dataclass(frozen=True)
class HookResult:
    """One hook's outcome: whether the guarded action may proceed."""

    hook: HookName
    action: str
    passed: bool
    detail: str


def pii_hook(text: str, *, action: str) -> HookResult:
    """Fails when ``text`` contains a detectable personal identifier.
    The detail names hit kinds only — never the values."""
    hits = scan_for_pii(text)
    if hits:
        kinds = sorted({str(hit.get("kind", "pii")) for hit in hits})
        return HookResult(
            hook=HookName.PII_SCAN,
            action=action,
            passed=False,
            detail=f"PII detected ({', '.join(kinds)}); redact before use.",
        )
    return HookResult(
        hook=HookName.PII_SCAN,
        action=action,
        passed=True,
        detail="No personal identifiers detected.",
    )


def citation_hook(
    draft_text: str,
    passages: list[RetrievedChunk] | tuple[RetrievedChunk, ...],
    *,
    action: str,
) -> HookResult:
    """Fails when any sentence of the draft is uncited, unsupported, or
    cites a chunk that does not exist — or when the cited sentences'
    accuracy is below :data:`MIN_CITATION_ACCURACY`."""
    if not draft_text.strip():
        return HookResult(
            hook=HookName.CITATION_CHECK,
            action=action,
            passed=False,
            detail="Draft is empty; nothing to verify.",
        )
    verification = verify_citations(draft_text, passages)
    if verification.uncited_count:
        return HookResult(
            hook=HookName.CITATION_CHECK,
            action=action,
            passed=False,
            detail=(
                f"{verification.uncited_count} sentence(s) have no citation; "
                "every claim must cite a span."
            ),
        )
    if verification.unsupported_count:
        return HookResult(
            hook=HookName.CITATION_CHECK,
            action=action,
            passed=False,
            detail=(
                f"{verification.unsupported_count} cited sentence(s) are not "
                "supported by their cited span (or cite an unknown chunk)."
            ),
        )
    if verification.citation_accuracy < MIN_CITATION_ACCURACY:
        return HookResult(
            hook=HookName.CITATION_CHECK,
            action=action,
            passed=False,
            detail=(
                f"Citation accuracy {verification.citation_accuracy:.2f} is below "
                f"the {MIN_CITATION_ACCURACY:.2f} minimum."
            ),
        )
    return HookResult(
        hook=HookName.CITATION_CHECK,
        action=action,
        passed=True,
        detail=(
            f"All {verification.supported_count} cited sentence(s) supported "
            f"(accuracy {verification.citation_accuracy:.2f})."
        ),
    )


def no_posting_hook(*, action_kind: str, approved: bool, action: str) -> HookResult:
    """Fails when a posting action has no human approval. Drafts and
    reads are not postings and always pass."""
    if action_kind in POSTING_ACTION_KINDS and not approved:
        return HookResult(
            hook=HookName.NO_POSTING,
            action=action,
            passed=False,
            detail=(
                f"Action kind {action_kind!r} is a posting and has no human "
                "approval. Nothing may be posted without approval."
            ),
        )
    return HookResult(
        hook=HookName.NO_POSTING,
        action=action,
        passed=True,
        detail=("Approved posting." if action_kind in POSTING_ACTION_KINDS else "Not a posting."),
    )


def constitution_hook(
    *,
    draft_text: str,
    passages: list[RetrievedChunk] | tuple[RetrievedChunk, ...],
    confidence: float,
    action: str,
) -> HookResult:
    """The constitution's judge-side rules, checked
    deterministically: a draft whose confidence is below the abstain
    threshold must abstain (not be drafted at all), and its citation
    accuracy must meet the minimum. Either failure blocks the draft."""
    if confidence < ABSTAIN_CONFIDENCE_THRESHOLD:
        return HookResult(
            hook=HookName.CONSTITUTION,
            action=action,
            passed=False,
            detail=(
                f"Confidence {confidence:.2f} is below the abstain threshold "
                f"{ABSTAIN_CONFIDENCE_THRESHOLD:.2f}: the constitution requires "
                "abstention, not a drafted finding."
            ),
        )
    citation = citation_hook(draft_text, passages, action=action)
    if not citation.passed:
        return HookResult(
            hook=HookName.CONSTITUTION,
            action=action,
            passed=False,
            detail=f"Constitution: {citation.detail}",
        )
    return HookResult(
        hook=HookName.CONSTITUTION,
        action=action,
        passed=True,
        detail="Constitution checks passed: grounded, confident enough to draft.",
    )


class HookRunner:
    """Runs the deterministic hooks at their enforcement points and
    records every outcome."""

    def __init__(self, *, repository: HookEventRepository | None = None) -> None:
        self._repository = repository

    async def _record(self, *, engagement_id: str, run_id: str | None, result: HookResult) -> None:
        if self._repository is None:
            return
        await self._repository.record(
            HookEvent(
                id="",
                engagement_id=engagement_id,
                hook=result.hook,
                action=result.action,
                passed=result.passed,
                detail=result.detail,
                run_id=run_id,
            )
        )

    async def check_pre_llm_use(
        self, *, engagement_id: str, text: str, run_id: str | None = None
    ) -> list[HookResult]:
        """Before an LLM call's input is sent: the text must be free of
        detectable PII. Returns the results (a failure means: redact
        first, then call again)."""
        results = [pii_hook(text, action="pre_llm_use")]
        for result in results:
            await self._record(engagement_id=engagement_id, run_id=run_id, result=result)
        return results

    async def check_pre_write(
        self,
        *,
        engagement_id: str,
        draft_text: str,
        passages: list[RetrievedChunk] | tuple[RetrievedChunk, ...],
        action_kind: str = "draft",
        approved: bool = False,
        confidence: float = 1.0,
        run_id: str | None = None,
    ) -> list[HookResult]:
        """Before an LLM call's output is used or written: PII scan,
        citation check, no-posting rule, and the constitution check.
        A failure in any hook blocks the write."""
        results = [
            pii_hook(draft_text, action="pre_write"),
            citation_hook(draft_text, passages, action="pre_write"),
            no_posting_hook(action_kind=action_kind, approved=approved, action="pre_write"),
            constitution_hook(
                draft_text=draft_text,
                passages=passages,
                confidence=confidence,
                action="pre_write",
            ),
        ]
        for result in results:
            await self._record(engagement_id=engagement_id, run_id=run_id, result=result)
        return results

    @staticmethod
    def blocked(results: list[HookResult]) -> bool:
        """True when any hook failed — the guarded action must not proceed."""
        return any(not result.passed for result in results)

    async def events_for_engagement(self, engagement_id: str) -> list[HookEvent]:
        """Every hook outcome for the engagement, newest first."""
        if self._repository is None:
            return []
        return await self._repository.list_for_engagement(engagement_id)
