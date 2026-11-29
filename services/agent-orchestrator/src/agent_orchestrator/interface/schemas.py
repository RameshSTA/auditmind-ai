"""Request/response bodies for this service's routes — the only Pydantic models in this codebase
used for JSON payloads rather than the RFC 7807 error envelope, kept in the interface layer
alongside every other FastAPI-facing concern, the same convention ``apps/api`` uses."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from agent_orchestrator.domain.agents import (
    AgentRole,
    HitlDecision,
    MessageRole,
    MessageType,
    PromptVersionStatus,
    RunStatus,
)
from agent_orchestrator.domain.entities import (
    AgentRun,
    ApprovalRateEstimate,
    EvalRun,
    EvaluationMetrics,
    HitlInterrupt,
    Message,
    PromptVersion,
    UseCaseOutcomeCounts,
)


class StartRunRequest(BaseModel):
    use_case: str = Field(min_length=1, description='e.g. "control_test", "fraud_triage".')
    task: str = Field(min_length=1, description="The natural-language task for the Planner.")


class ResolveHitlRequest(BaseModel):
    decision: HitlDecision
    reason: str | None = Field(
        default=None,
        description="Required for a reject/edit decision — the documented rationale that becomes "
        "the durable record of why a run's draft was not published.",
    )


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, description="The auditor's chat message to AI Copilot.")


class ResolveCheckpointRequest(BaseModel):
    decision: HitlDecision
    reason: str | None = Field(
        default=None,
        description="Required for a reject/edit decision, same as the standalone HITL resolve "
        "endpoint this wraps.",
    )


class RunResponse(BaseModel):
    id: str
    engagement_id: str
    use_case: str
    status: RunStatus
    initiated_by: str
    task: str
    created_at: datetime | None

    @classmethod
    def from_entity(cls, run: AgentRun) -> RunResponse:
        return cls(
            id=run.id,
            engagement_id=run.engagement_id,
            use_case=run.use_case,
            status=run.status,
            initiated_by=run.initiated_by,
            task=run.task,
            created_at=run.created_at,
        )


class HitlInterruptResponse(BaseModel):
    id: str
    run_id: str
    engagement_id: str
    step_name: str
    decision: HitlDecision | None
    reviewer_id: str | None
    reason: str | None
    created_at: datetime | None
    resolved_at: datetime | None

    @classmethod
    def from_entity(cls, interrupt: HitlInterrupt) -> HitlInterruptResponse:
        return cls(
            id=interrupt.id,
            run_id=interrupt.run_id,
            engagement_id=interrupt.engagement_id,
            step_name=interrupt.step_name,
            decision=interrupt.decision,
            reviewer_id=interrupt.reviewer_id,
            reason=interrupt.reason,
            created_at=interrupt.created_at,
            resolved_at=interrupt.resolved_at,
        )


class UseCaseOutcomeCountsResponse(BaseModel):
    use_case: str
    status_counts: dict[str, int]

    @classmethod
    def from_entity(cls, counts: UseCaseOutcomeCounts) -> UseCaseOutcomeCountsResponse:
        return cls(use_case=counts.use_case, status_counts=counts.status_counts)


class ApprovalRateEstimateResponse(BaseModel):
    point_estimate: float
    ci_low: float
    ci_high: float
    sample_size: int

    @classmethod
    def from_entity(cls, estimate: ApprovalRateEstimate) -> ApprovalRateEstimateResponse:
        return cls(
            point_estimate=estimate.point_estimate,
            ci_low=estimate.ci_low,
            ci_high=estimate.ci_high,
            sample_size=estimate.sample_size,
        )


class MessageResponse(BaseModel):
    id: str
    engagement_id: str
    user_id: str
    role: MessageRole
    message_type: MessageType
    content: str
    run_id: str | None
    metadata: dict[str, object] | None
    created_at: datetime | None

    @classmethod
    def from_entity(cls, message: Message) -> MessageResponse:
        return cls(
            id=message.id,
            engagement_id=message.engagement_id,
            user_id=message.user_id,
            role=message.role,
            message_type=message.message_type,
            content=message.content,
            run_id=message.run_id,
            metadata=message.metadata,
            created_at=message.created_at,
        )


class EvaluationMetricsResponse(BaseModel):
    total_runs: int
    run_status_counts: dict[str, int]
    use_case_breakdown: list[UseCaseOutcomeCountsResponse]
    total_interrupts: int
    open_interrupts: int
    resolved_interrupts: int
    decision_counts: dict[str, int]
    recent_reject_edit_reasons: list[HitlInterruptResponse]
    approval_rate: ApprovalRateEstimateResponse | None

    @classmethod
    def from_entity(cls, metrics: EvaluationMetrics) -> EvaluationMetricsResponse:
        return cls(
            total_runs=metrics.total_runs,
            run_status_counts=metrics.run_status_counts,
            use_case_breakdown=[
                UseCaseOutcomeCountsResponse.from_entity(c) for c in metrics.use_case_breakdown
            ],
            total_interrupts=metrics.total_interrupts,
            open_interrupts=metrics.open_interrupts,
            resolved_interrupts=metrics.resolved_interrupts,
            decision_counts=metrics.decision_counts,
            recent_reject_edit_reasons=[
                HitlInterruptResponse.from_entity(i) for i in metrics.recent_reject_edit_reasons
            ],
            approval_rate=(
                ApprovalRateEstimateResponse.from_entity(metrics.approval_rate)
                if metrics.approval_rate
                else None
            ),
        )


class CreatePromptRequest(BaseModel):
    role: AgentRole
    content: str = Field(min_length=1, description="The full system prompt text.")
    model_alias: str = Field(
        default="primary-model",
        description="LiteLLM model alias this prompt version is written for.",
    )


class PromptVersionResponse(BaseModel):
    id: str
    role: AgentRole
    version: int
    content: str
    model_alias: str
    status: PromptVersionStatus
    created_by: str | None
    created_at: datetime | None
    promoted_at: datetime | None

    @classmethod
    def from_entity(cls, version: PromptVersion) -> PromptVersionResponse:
        return cls(
            id=version.id,
            role=version.role,
            version=version.version,
            content=version.content,
            model_alias=version.model_alias,
            status=version.status,
            created_by=version.created_by,
            created_at=version.created_at,
            promoted_at=version.promoted_at,
        )


class EvalCasePassage(BaseModel):
    chunk_id: str
    text: str


class EvalCaseRequest(BaseModel):
    answer: str
    passages: list[EvalCasePassage] = Field(
        default_factory=list,
        description="The passages the answer claims to cite, in ``[chunk:<id>]`` form.",
    )


class RunEvalsRequest(BaseModel):
    cases: list[EvalCaseRequest] = Field(
        min_length=1, description="At least one answer/passage case to evaluate."
    )


class EvalCaseResultResponse(BaseModel):
    case_index: int
    passed: bool
    coverage: float
    unknown_citations: list[str]
    unused_passages: list[str]
    judge_score: float | None


class EvalRunResponse(BaseModel):
    id: str
    engagement_id: str
    status: str
    case_count: int
    pass_count: int
    # The run-level summary: mean coverage, unknown-citation count, judge_available, and the
    # per-case results (also rendered as `results` below for convenience).
    aggregate: dict[str, object]
    judge_available: bool
    results: list[EvalCaseResultResponse]
    created_by: str | None
    created_at: datetime | None

    @classmethod
    def from_entity(cls, run: EvalRun) -> EvalRunResponse:
        cases = run.aggregate.get("cases", [])
        results = [
            EvalCaseResultResponse(
                case_index=int(case.get("case_index", index)),
                passed=bool(case.get("passed", False)),
                coverage=float(case.get("coverage", 0.0)),
                unknown_citations=list(case.get("unknown_citations", [])),
                unused_passages=list(case.get("unused_passages", [])),
                judge_score=case.get("judge_score"),
            )
            for index, case in enumerate(cases)
            if isinstance(case, dict)
        ]
        return cls(
            id=run.id,
            engagement_id=run.engagement_id,
            status=run.status,
            case_count=run.case_count,
            pass_count=run.pass_count,
            aggregate=run.aggregate,
            judge_available=bool(run.aggregate.get("judge_available", False)),
            results=results,
            created_by=run.created_by,
            created_at=run.created_at,
        )


class GuardrailTestRequest(BaseModel):
    text: str = Field(description="The text to scan for injection patterns and PII.")


class GuardrailTestResponse(BaseModel):
    blocked: bool
    redacted_text: str
    pii_hits: list[dict[str, str]]
    injection_hits: list[dict[str, str]]
