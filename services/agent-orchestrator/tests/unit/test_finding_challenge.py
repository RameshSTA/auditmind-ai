"""Unit tests for the Wave 8 second-model challenge — no database, no HTTP, no real model.

The properties under test: the challenger is a *different* model from the
drafter (``audit-long-doc``, not ``audit-primary``); agreement stores one
activity and routes nowhere; disagreement routes to the adjudicator with
reason ``disagreement``; only high/critical findings may be challenged; an
unparseable challenge abstains and never routes.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.application.subagents import SubagentService
from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.domain.reasoning import SubagentRole, SubagentVerdict
from agent_orchestrator.shared.errors import ValidationError
from tests.unit.test_wave5_subagents import FakeActivityRepository, FakeTraceRepository

ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
FINDING = "33333333-3333-3333-3333-333333333333"

_AGREE = "VERDICT: AGREE\nCONFIDENCE: 0.8\nThe drivers support every claim."
_CHALLENGE = (
    "VERDICT: CHALLENGE\nCONFIDENCE: 0.4\n"
    "The duplicate driver does not support the amount claimed."
)
_ADJUDICATE_AGREE = (
    "VERDICT: AGREE\nCONFIDENCE: 0.7\nThe finding stands: the challenge is answered."
)


class _ScriptedLlmClient:
    """One scripted reply per model alias — the challenge must reach a
    *different* model from the drafter, so the script is keyed by alias."""

    def __init__(self, *, replies: dict[str, str]) -> None:
        self._replies = replies
        self.models_called: list[str] = []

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
        self.models_called.append(model)
        return ModelResponse(
            text=self._replies[model],
            model=model,
            input_tokens=10,
            output_tokens=5,
            requested_model=model,
            fallback_used=False,
        )


def _service(client: _ScriptedLlmClient, activities: FakeActivityRepository) -> SubagentService:
    return SubagentService(
        llm_client=client,  # type: ignore[arg-type]
        activity_repository=activities,
        trace_repository=FakeTraceRepository(),
        valid_aliases=frozenset({"audit-primary", "audit-long-doc", "audit-escalation"}),
    )


async def _challenge(
    service: SubagentService, *, severity: str = "high"
) -> tuple[object, object | None]:
    return await service.challenge_finding(
        engagement_id=ENGAGEMENT,
        finding_id=FINDING,
        draft_text="Duplicate payment of $2,321.70 to Meridian Supplies.",
        drivers=["amount $2,321.70 is 5.9× the vendor median"],
        severity=severity,
        draft_model_alias="audit-primary",
    )


async def test_agreeing_challenge_uses_a_different_model_and_routes_nowhere() -> None:
    client = _ScriptedLlmClient(replies={"audit-long-doc": _AGREE})
    activities = FakeActivityRepository()
    service = _service(client, activities)

    challenge, adjudication = await _challenge(service)

    assert challenge.verdict == SubagentVerdict.AGREE
    assert challenge.role == SubagentRole.CHALLENGER
    assert challenge.model_alias == "audit-long-doc"
    assert challenge.model_alias != "audit-primary"
    assert challenge.finding_id == FINDING
    assert adjudication is None
    assert client.models_called == ["audit-long-doc"]
    assert len(activities.activities) == 1


async def test_disagreement_routes_to_the_adjudicator() -> None:
    client = _ScriptedLlmClient(
        replies={"audit-long-doc": _CHALLENGE, "audit-escalation": _ADJUDICATE_AGREE}
    )
    activities = FakeActivityRepository()
    service = _service(client, activities)

    challenge, adjudication = await _challenge(service)

    assert challenge.verdict == SubagentVerdict.CHALLENGE
    assert adjudication is not None
    assert adjudication.role == SubagentRole.ADJUDICATOR
    assert adjudication.model_alias == "audit-escalation"
    assert client.models_called == ["audit-long-doc", "audit-escalation"]
    assert len(activities.activities) == 2


async def test_medium_severity_is_refused_before_any_model_call() -> None:
    client = _ScriptedLlmClient(replies={"audit-long-doc": _AGREE})
    service = _service(client, FakeActivityRepository())
    with pytest.raises(ValidationError, match="high-risk findings only"):
        await _challenge(service, severity="medium")
    assert client.models_called == []


async def test_challenge_without_drivers_is_refused() -> None:
    client = _ScriptedLlmClient(replies={"audit-long-doc": _AGREE})
    service = _service(client, FakeActivityRepository())
    with pytest.raises(ValidationError, match="at least one engine-produced driver"):
        await service.challenge_finding(
            engagement_id=ENGAGEMENT,
            finding_id=FINDING,
            draft_text="A finding.",
            drivers=[],
            severity="critical",
            draft_model_alias="audit-primary",
        )
    assert client.models_called == []


async def test_unparseable_challenge_abstains_and_never_adjudicates() -> None:
    client = _ScriptedLlmClient(replies={"audit-long-doc": "I am not sure about this one."})
    activities = FakeActivityRepository()
    service = _service(client, activities)
    challenge, adjudication = await _challenge(service)
    assert challenge.verdict == SubagentVerdict.ABSTAIN
    assert adjudication is None
    assert client.models_called == ["audit-long-doc"]


async def test_challenges_for_finding_lists_only_that_findings_steps() -> None:
    client = _ScriptedLlmClient(
        replies={
            "audit-long-doc": _CHALLENGE,
            "audit-escalation": _ADJUDICATE_AGREE,
            "audit-primary": _AGREE,
        }
    )
    activities = FakeActivityRepository()
    service = _service(client, activities)
    await _challenge(service)
    await service.run_subagent(
        engagement_id=ENGAGEMENT,
        role=SubagentRole.REVIEWER,
        task="Review an unrelated draft.",
        finding_id="other-finding",
    )

    steps = await service.challenges_for_finding(engagement_id=ENGAGEMENT, finding_id=FINDING)
    assert [s.role for s in steps] == [
        SubagentRole.CHALLENGER,
        SubagentRole.ADJUDICATOR,
    ]
    assert all(s.finding_id == FINDING for s in steps)
