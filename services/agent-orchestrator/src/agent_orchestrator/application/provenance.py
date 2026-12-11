"""Run provenance — "show me exactly how this AI output was produced"
(Wave 2, item 3).

One read-only assembly over data that already exists: the ``agent.runs``
row, the persisted step trace (``agent.run_steps``), the checkpointed state
(the ``prompt_versions`` each node recorded, the ``guardrail_flags``, the
evaluation score, and the ``ai_config`` snapshot the run started under),
the HITL decisions, the usage ledger since the run started, the active
prompt versions per role, and the latest standing-eval run. Nothing here
invents a fact: a missing piece is reported as missing (``None`` / empty),
never synthesised — a run that predates the config snapshot, for example,
reports ``ai_config_at_run_time: None`` and the *current* config beside it,
labelled as current.

The service takes the checkpointed state values as an argument (the route
loads them through ``OrchestrationService.get_run_state``) rather than
owning the graph — provenance is a read over persisted data, not a graph
operation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_orchestrator.domain.agents import AgentRole
from agent_orchestrator.domain.ports import (
    HitlRepository,
    RunRepository,
    StepRepository,
)
from agent_orchestrator.shared.errors import NotFoundError
from agent_orchestrator.shared.logging import get_logger

if TYPE_CHECKING:
    from agent_orchestrator.application.ai_config_service import AiConfigService
    from agent_orchestrator.application.eval_service import EvalRunService
    from agent_orchestrator.application.prompt_service import PromptService
    from agent_orchestrator.application.usage_service import UsageService

logger = get_logger(__name__)


class ProvenanceService:
    """Assembles one run's provenance from its persisted records."""

    def __init__(
        self,
        *,
        run_repository: RunRepository,
        step_repository: StepRepository,
        hitl_repository: HitlRepository,
        prompt_service: PromptService,
        eval_run_service: EvalRunService,
        usage_service: UsageService,
        ai_config_service: AiConfigService,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        self._runs = run_repository
        self._steps = step_repository
        self._hitl = hitl_repository
        self._prompts = prompt_service
        self._evals = eval_run_service
        self._usage = usage_service
        self._ai_config = ai_config_service
        self._prices = prices_per_million

    async def get_run_provenance(
        self,
        *,
        engagement_id: str,
        run_id: str,
        state_values: dict[str, Any],
    ) -> dict[str, Any]:
        """The full provenance for one run. Raises ``NotFoundError`` when the
        run does not exist or belongs to another engagement — the same
        404-for-wrong-engagement rule the run-detail endpoint uses, so a
        provenance lookup can never leak a run across engagements."""
        run = await self._runs.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"No agent run {run_id} on engagement {engagement_id}.")
        steps = await self._steps.list_steps(run_id)
        interrupts = [
            interrupt
            for interrupt in await self._hitl.list_all_for_engagement(engagement_id)
            if interrupt.run_id == run_id
        ]
        prompt_versions_used = state_values.get("prompt_versions", {})
        active_prompt_versions: dict[str, dict[str, Any]] = {}
        for role in AgentRole:
            active = await self._prompts.get_active(role)
            if active is not None:
                active_prompt_versions[role.value] = {
                    "version_id": active.id,
                    "version": active.version,
                    "status": active.status.value,
                }
        usage_by_model = await self._usage.summarize(
            engagement_id,
            since=run.created_at,
            prices_per_million=self._prices,
        )
        models = sorted(usage_by_model.values(), key=lambda m: m.model_alias)
        priced_costs = [m.cost_usd for m in models if m.cost_usd is not None]
        total_cost = sum(priced_costs) if len(priced_costs) == len(models) else None
        latest_standing = await self._latest_standing_eval(engagement_id)
        current_config = await self._ai_config.get_config(engagement_id)
        return {
            "run_id": run.id,
            "engagement_id": run.engagement_id,
            "use_case": run.use_case,
            "status": run.status.value,
            "task": run.task,
            "initiated_by": run.initiated_by,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "steps": [
                {
                    "id": step.id,
                    "run_id": step.run_id,
                    "engagement_id": step.engagement_id,
                    "sequence": step.sequence,
                    "node_name": step.node_name,
                    "status": step.status,
                    "started_at": step.started_at.isoformat() if step.started_at else None,
                    "finished_at": step.finished_at.isoformat() if step.finished_at else None,
                    "duration_ms": step.duration_ms,
                    "output_keys": list(step.output_keys),
                    "error": step.error,
                }
                for step in steps
            ],
            "prompt_versions_used": (
                dict(prompt_versions_used) if isinstance(prompt_versions_used, dict) else {}
            ),
            "active_prompt_versions": active_prompt_versions,
            "guardrail_flags": state_values.get("guardrail_flags", []),
            "hitl_decisions": [
                {
                    "id": interrupt.id,
                    "run_id": interrupt.run_id,
                    "engagement_id": interrupt.engagement_id,
                    "step_name": interrupt.step_name,
                    "decision": interrupt.decision.value if interrupt.decision else None,
                    "reviewer_id": interrupt.reviewer_id,
                    "reason": interrupt.reason,
                    "created_at": interrupt.created_at.isoformat()
                    if interrupt.created_at
                    else None,
                    "resolved_at": interrupt.resolved_at.isoformat()
                    if interrupt.resolved_at
                    else None,
                }
                for interrupt in interrupts
            ],
            "evaluation_score": state_values.get("evaluation_score"),
            "ai_config_at_run_time": state_values.get("ai_config"),
            "current_ai_config": {
                "model_primary": current_config.model_primary,
                "model_fast": current_config.model_fast,
                "top_k": current_config.top_k,
                "guardrail_strictness": current_config.guardrail_strictness,
                "temperature": current_config.temperature,
                "daily_budget_usd": current_config.daily_budget_usd,
                "eval_pending": current_config.eval_pending,
            },
            "usage_since_run_start": {
                "models": [
                    {
                        "model_alias": m.model_alias,
                        "calls": m.calls,
                        "prompt_tokens": m.prompt_tokens,
                        "completion_tokens": m.completion_tokens,
                        "total_tokens": m.total_tokens,
                        "mean_latency_ms": m.mean_latency_ms,
                        "p95_latency_ms": m.p95_latency_ms,
                        "cost_usd": m.cost_usd,
                    }
                    for m in models
                ],
                "total_calls": sum(m.calls for m in models),
                "total_tokens": sum(m.total_tokens for m in models),
                "total_cost_usd": total_cost,
            },
            "latest_standing_eval": latest_standing,
        }

    async def _latest_standing_eval(self, engagement_id: str) -> dict[str, Any] | None:
        """The latest standing-eval run for the engagement (what the report
        generator and the UI panel render) — ``None`` until one has run."""
        for run in await self._evals.list_runs(engagement_id):
            if run.aggregate.get("eval_kind") == "standing":
                return {
                    "run_id": run.id,
                    "created_at": run.created_at.isoformat() if run.created_at else None,
                    "case_count": run.case_count,
                    "pass_count": run.pass_count,
                    "answer_available": run.aggregate.get("answer_available"),
                    "by_query_type": run.aggregate.get("by_query_type"),
                    "rule_metrics": run.aggregate.get("rule_metrics"),
                }
        return None
