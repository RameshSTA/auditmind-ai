"""The orchestration service — the application-layer entry point a run starts and resumes through.

Composes the three pieces the graph needs: the injected :class:`LlmClient` (real gateway or fake),
the :class:`RunRepository` (persists the ``agent.runs`` row), and a checkpointer. It builds the
graph, records the run, and drives one execution up to the human-in-the-loop interrupt — then
stops, because resumption is a separate act that may happen minutes or days later from a fresh
process: an interrupt is a durable pause, not an in-memory hold. ``resume_after_review`` is that
separate act — it feeds a reviewer's decision back into the same checkpointed thread, wherever the
graph left off.

What this service does *not* do: make the agents produce real audit findings. Every LLM-calling
node routes through the injected ``LlmClient``; with the real gateway and no API key that raises a
clean ``LlmProviderNotConfiguredError`` at the first model call (the Planner). So ``start_run``
persists the run, builds the graph, and — in an unconfigured environment — surfaces that typed 503
rather than fabricating output. That is the built-vs-unverifiable line for this scaffold.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

if TYPE_CHECKING:
    from agent_orchestrator.application.usage_service import UsageService

from agent_orchestrator.application import in_flight_runs
from agent_orchestrator.application.budget_guard import BudgetGuard
from agent_orchestrator.application.budget_guarded_llm_client import BudgetGuardedLlmClient
from agent_orchestrator.application.graph import GraphState, build_graph
from agent_orchestrator.application.guarded_llm_client import GuardedLlmClient
from agent_orchestrator.application.nodes import AgentNodes
from agent_orchestrator.domain.agents import HitlDecision, RunStatus
from agent_orchestrator.domain.entities import AgentRun, AiConfig, HitlInterrupt, RunStep
from agent_orchestrator.domain.ports import (
    AiConfigRepository,
    AuditTrailClient,
    HitlRepository,
    KillSwitchRepository,
    LlmClient,
    PromptResolver,
    RagApiClient,
    RunRepository,
    StepRepository,
)
from agent_orchestrator.shared.errors import (
    BudgetExceededError,
    KillSwitchActiveError,
    NotFoundError,
    RunKilledError,
    ValidationError,
)
from agent_orchestrator.shared.logging import get_logger

if TYPE_CHECKING:
    from agent_orchestrator.application.hooks import HookRunner
    from agent_orchestrator.application.reasoning_service import ReasoningService

logger = get_logger(__name__)

#: A run that records this many steps is compacted once, mid-drive:
#: the steps so far are summarised and the compaction event logged, so
#: a long investigation keeps a reviewable handoff without dropping
#: its durable step trace. One compaction per drive, not per step.
COMPACTION_STEP_THRESHOLD = 50

#: The statuses a force-kill may move a run out of. Everything else is
#: terminal — a kill that lands after the run finished is not a kill, it is
#: a report that the run already ended (see :meth:`OrchestrationService.request_kill`).
_KILLABLE_STATUSES: tuple[RunStatus, ...] = (
    RunStatus.PENDING,
    RunStatus.RUNNING,
    RunStatus.AWAITING_HUMAN_REVIEW,
)


@dataclass(frozen=True)
class KillOutcome:
    """The result of one force-kill request.

    ``outcome`` is ``"killed"`` when this request (or the driving task it
    signalled) moved the run to ``killed``, and ``"already_terminal"`` when
    the run had already reached a terminal status before the kill landed —
    the race, resolved deterministically by the conditional transition, with
    the run's actual status carried so the caller can say which.
    """

    outcome: str  # "killed" | "already_terminal"
    run_id: str
    status: RunStatus


class OrchestrationService:
    """Starts and resumes agent runs over the compiled LangGraph graph."""

    def __init__(
        self,
        *,
        llm_client: LlmClient,
        api_client: RagApiClient,
        run_repository: RunRepository,
        hitl_repository: HitlRepository,
        checkpointer: BaseCheckpointSaver[Any],
        default_model: str,
        max_replans: int,
        prompt_resolver: PromptResolver | None = None,
        step_repository: StepRepository | None = None,
        kill_switch: KillSwitchRepository | None = None,
        ai_config_repository: AiConfigRepository | None = None,
        usage_service: UsageService | None = None,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
        audit_trail_client: AuditTrailClient | None = None,
        constitution_preamble: str | None = None,
        hook_runner: HookRunner | None = None,
        reasoning_service: ReasoningService | None = None,
        compaction_step_threshold: int = COMPACTION_STEP_THRESHOLD,
    ) -> None:
        self._llm_client = llm_client
        self._api_client = api_client
        self._run_repository = run_repository
        self._hitl_repository = hitl_repository
        self._checkpointer = checkpointer
        self._default_model = default_model
        self._max_replans = max_replans
        self._prompt_resolver = prompt_resolver
        # Optional: when set, every graph node execution is persisted as a
        # RunStep (the durable step trace the UI renders); with None the graph
        # still runs exactly as before. The kill-switch gate is likewise
        # optional at this layer — the HTTP routes are the primary gate — so
        # existing callers constructing the service without either keep working.
        self._step_repository = step_repository
        self._kill_switch = kill_switch
        # Optional: when set, each run loads its engagement's AI config
        # (model, retrieval depth, temperature, guardrail strictness, spend
        # limit) and runs under it; with None every run uses the service
        # defaults, exactly as before. ``usage_service`` + ``prices_per_million``
        # are what make the spend limit enforceable — without prices every
        # model's cost is unknown, so the limit cannot block (see
        # ``_enforce_budget``).
        self._audit_trail_client = audit_trail_client
        # Optional: when set, a run reaching a terminal status is reported
        # into apps/api's audit trail as ``agent.run_completed`` (the bridge
        # that puts agent runs where a reviewer actually reads them). With
        # None no bridge call is made, exactly as before — the run still
        # completes and its own record still exists in this service.
        self._ai_config_repository = ai_config_repository
        self._usage_service = usage_service
        self._prices_per_million = prices_per_million
        # The hard budget cap's enforcement point (Wave 1): when a usage service is wired,
        # every graph node call runs through a budget-guarded client, so a run that crosses
        # its engagement's daily budget mid-investigation is refused on the next node call
        # instead of silently spending past it. The guard is built once here and shared by
        # every run (its 15s check cache is per engagement).
        self._budget_guard = (
            BudgetGuard(usage_service, prices_per_million=prices_per_million)
            if usage_service is not None
            else None
        )
        # Optional: when set, graph nodes resolve their system prompts from the versioned
        # prompt store; with None they use the hardcoded fallbacks, exactly as before.
        self._constitution_preamble = constitution_preamble
        self._hook_runner = hook_runner
        self._reasoning_service = reasoning_service
        self._compaction_step_threshold = compaction_step_threshold
        self._nodes = AgentNodes(
            llm_client,
            api_client,
            default_model=default_model,
            prompt_resolver=prompt_resolver,
            constitution_preamble=constitution_preamble,
            hook_runner=hook_runner,
            reasoning_service=reasoning_service,
        )
        self._graph = build_graph(self._nodes, checkpointer=checkpointer, max_replans=max_replans)

    async def _load_config(self, engagement_id: str) -> AiConfig:
        """The engagement's AI config, or the safe defaults when no row is
        stored (or no repository is wired)."""
        if self._ai_config_repository is None:
            return AiConfig.defaults(engagement_id)
        stored = await self._ai_config_repository.get_by_engagement(engagement_id)
        return stored if stored is not None else AiConfig.defaults(engagement_id)

    async def _enforce_budget(self, engagement_id: str, config: AiConfig) -> None:
        """Refuses the run before any model call when the engagement's
        configured daily spend limit is already exceeded (trailing 24h,
        priced from the gateway config). No limit configured, no usage
        service wired, or an unpriced model (cost unknown) all mean the
        limit cannot block — an unknown spend is allowed and logged, never
        silently treated as under budget."""
        if config.daily_budget_usd is None or self._usage_service is None:
            return
        alert = await self._usage_service.budget_alert(
            engagement_id,
            daily_budget_usd=config.daily_budget_usd,
            prices_per_million=self._prices_per_million,
        )
        if alert.total_cost_usd is None:
            logger.warning(
                "budget_unknown_cost",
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

    async def _record_run_completed(
        self,
        *,
        run_id: str,
        engagement_id: str,
        use_case: str,
        status: RunStatus,
    ) -> None:
        """Best-effort bridge: reports a terminal run outcome into apps/api's
        audit trail as ``agent.run_completed``. A bridge failure is logged and
        swallowed — the run already finished and its own record is durable in
        this service, so a trail-write failure must never fail (or re-fail)
        the run itself. No client wired means no call at all."""
        if self._audit_trail_client is None:
            return
        try:
            await self._audit_trail_client.record_agent_run_completed(
                engagement_id=engagement_id,
                run_id=run_id,
                use_case=use_case,
                status=status.value,
            )
        except Exception as exc:  # noqa: BLE001 — the trail must never fail a run
            logger.warning(
                "agent_run_audit_bridge_failed",
                run_id=run_id,
                engagement_id=engagement_id,
                error=str(exc),
            )

    def _graph_for_config(self, config: AiConfig, *, engagement_id: str | None = None) -> Any:
        """The compiled graph for one run under ``config``: nodes bound to
        the config's model, retrieval depth and temperature, and — when the
        injected client is the guarded wrapper — a copy of it screening at
        the config's guardrail strictness. The service-default graph
        (``self._graph``) is what a caller without a config gets; a config
        always builds its own graph, so two engagements never share node
        behaviour. A resume rebuilds the graph from the config in force at
        resume time (documented in ``resume_after_review``).

        When the config sets a daily budget and an engagement id is known, the node client
        is wrapped in the budget guard: the run-start check (``_enforce_budget``) only
        refuses a run that is *already* over budget, but a long investigation can cross the
        cap mid-run — the guarded client refuses the next node call, so the cap is a hard
        stop, not a soft alert. Unknown cost is allowed here (``allow_unpriced=True``),
        matching the run-start policy: an unpriced model logs a warning and proceeds, never
        silently treated as under budget."""
        llm_client = self._llm_client
        if isinstance(llm_client, GuardedLlmClient):
            llm_client = llm_client.with_strictness(config.guardrail_strictness)
        if (
            config.daily_budget_usd is not None
            and engagement_id is not None
            and self._budget_guard is not None
        ):
            llm_client = BudgetGuardedLlmClient(
                llm_client,
                self._budget_guard,
                engagement_id=engagement_id,
                daily_budget_usd=config.daily_budget_usd,
                allow_unpriced=True,
            )
        nodes = AgentNodes(
            llm_client,
            self._api_client,
            default_model=config.model_primary,
            prompt_resolver=self._prompt_resolver,
            top_k=config.top_k,
            temperature=config.temperature,
            task_models={
                task: config.resolve_task_model(task)
                for task in (
                    "rag",
                    "orchestration",
                    "classification",
                    "adjudication",
                    "report",
                )
            },
            residency=config.data_residency,
            prices_per_million=self._prices_per_million,
            constitution_preamble=self._constitution_preamble,
            hook_runner=self._hook_runner,
            reasoning_service=self._reasoning_service,
        )
        return build_graph(nodes, checkpointer=self._checkpointer, max_replans=self._max_replans)

    async def get_run_state(self, run_id: str) -> dict[str, Any]:
        """The checkpointed state values for a run (the provenance endpoint
        reads them: the ``prompt_versions`` each node recorded, the
        ``guardrail_flags``, the evaluation score, and the ``ai_config``
        snapshot the run started under). An empty dict when the run has no
        checkpoint yet — a run that failed before its first node wrote state
        still has its ``agent.runs`` row and step trace to show."""
        snapshot = await self._graph.aget_state({"configurable": {"thread_id": run_id}})
        return dict(snapshot.values) if snapshot.values else {}

    async def _classify_terminal_status(
        self, config: RunnableConfig, *, graph: Any | None = None
    ) -> RunStatus:
        """Inspects the checkpoint's own ``next`` pointer to classify where the graph actually
        stopped, rather than guessing.

        ``next`` is non-empty exactly when the compiled graph's ``interrupt_before=[_HITL]`` fired
        — a genuine, durable pause — so a non-empty ``next`` is unambiguously
        ``AWAITING_HUMAN_REVIEW``. Every other stopping point is a real ``END``, and the graph's own
        topology (``application/graph.py``) makes the two ``END``-reaching paths distinguishable
        from the final state alone: a hard Guardrail stop always leaves a ``violation``-severity
        flag in ``guardrail_flags`` (the only way to route to ``END`` other than through HITL or
        cannot-conclude); anything else that reached ``END`` without pausing did so via the
        evaluation-driven ``cannot_conclude`` route — the honest "could not reach a confident
        answer" terminal.
        """
        snapshot = await (graph or self._graph).aget_state(config)
        if snapshot.next:
            return RunStatus.AWAITING_HUMAN_REVIEW

        flags = snapshot.values.get("guardrail_flags", [])
        if any(flag.get("severity") == "violation" for flag in flags):
            return RunStatus.HALTED
        return RunStatus.CANNOT_CONCLUDE

    async def _ensure_not_halted(self) -> None:
        """Raises before any graph or LLM work starts when the kill-switch
        is engaged. The HTTP routes check first; this is the second gate, so
        a run can never start through this service while halted."""
        if self._kill_switch is not None and await self._kill_switch.is_active():
            raise KillSwitchActiveError(
                "The kill-switch is active: agent runs are halted by an admin."
            )

    async def _persist_killed(
        self,
        *,
        run_id: str,
        engagement_id: str,
        use_case: str,
        actor_id: str,
        reason: str,
    ) -> bool:
        """Persists a force-killed run — the single writer of the killed
        state, so both the killer's request and the driving task's own
        cancellation handler call this and exactly one wins.

        The conditional transition is the arbiter: it moves the run to
        ``killed`` only from a killable status, so a run that finished
        normally a moment before the kill landed stays finished and this
        returns ``False``. Only the winner records the halted ``kill_switch``
        step (the label that the steps before it are partial results
        preserved from before the kill) and reports the kill into the audit
        trail. A bridge failure never fails the kill itself.
        """
        moved = await self._run_repository.transition_status(
            run_id,
            from_statuses=_KILLABLE_STATUSES,
            to_status=RunStatus.KILLED,
        )
        if not moved:
            return False
        if self._step_repository is not None and engagement_id:
            steps = await self._step_repository.list_steps(run_id)
            now = datetime.now(UTC)
            await self._step_repository.record_step(
                RunStep(
                    id="",
                    run_id=run_id,
                    engagement_id=engagement_id,
                    sequence=len(steps) + 1,
                    node_name="kill_switch",
                    status="halted",
                    started_at=now,
                    finished_at=now,
                    duration_ms=0,
                    error=(
                        f"Run killed by the kill-switch: {reason}. Steps "
                        "before this point are partial results preserved "
                        "from before the kill."
                    ),
                )
            )
        await self._record_run_completed(
            run_id=run_id,
            engagement_id=engagement_id,
            use_case=use_case,
            status=RunStatus.KILLED,
        )
        logger.warning(
            "run_killed",
            run_id=run_id,
            engagement_id=engagement_id,
            actor_id=actor_id,
            reason=reason,
        )
        return True

    async def request_kill(self, *, run_id: str, actor_id: str, reason: str) -> KillOutcome:
        """Force-kills one run, whether it is mid-flight in this process or
        paused at the human-in-the-loop interrupt.

        A live driving task is signalled first (kill event set, task
        cancelled — ``_drive_graph`` also observes the event between node
        executions, so a kill requested while the graph is between awaits
        still stops it at the next node boundary). The killed state is then
        persisted through the conditional transition: if the run finished
        normally in the meantime, the outcome is ``already_terminal`` with
        its real status, never a kill recorded over a finished run. A run
        with no row is a 404, not a silent no-op.
        """
        run = await self._run_repository.get_run(run_id)
        if run is None:
            raise NotFoundError(f"No agent run {run_id!r}.")
        if run.status not in _KILLABLE_STATUSES:
            return KillOutcome(outcome="already_terminal", run_id=run_id, status=run.status)
        in_flight_runs.request_kill(run_id)
        killed = await self._persist_killed(
            run_id=run_id,
            engagement_id=run.engagement_id,
            use_case=run.use_case,
            actor_id=actor_id,
            reason=reason,
        )
        if killed:
            return KillOutcome(outcome="killed", run_id=run_id, status=RunStatus.KILLED)
        # The transition lost — either the run finished first, or this
        # request's session cannot see the row (RLS: a kill-switch admin is
        # not necessarily an engagement member). A live task was signalled
        # above, and the driving task persists the killed state under its
        # own session when its cancellation handler runs — so a signalled
        # run is killed even when this request cannot verify it.
        if in_flight_runs.is_kill_requested(run_id):
            return KillOutcome(outcome="killed", run_id=run_id, status=RunStatus.KILLED)
        current = await self._run_repository.get_run(run_id)
        status = current.status if current is not None else run.status
        if status == RunStatus.KILLED:
            return KillOutcome(outcome="killed", run_id=run_id, status=RunStatus.KILLED)
        return KillOutcome(outcome="already_terminal", run_id=run_id, status=status)

    async def kill_all_in_flight(self, *, actor_id: str, reason: str) -> list[str]:
        """Force-kills every graph execution mid-flight in this process —
        what engaging the kill-switch does after recording its event, so
        halting is not only about new runs. Runs already terminal (or gone)
        are skipped; the returned ids are the runs this call killed (or
        signalled — see below).

        RLS note: the admin engaging the switch is not necessarily a member
        of the run's engagement, so this request's repository may not see
        the run row at all. The kill still lands: signalling the live task
        is registry-only, and the driving task persists the killed state
        under its own (member) session when its cancellation handler runs.
        A ``NotFoundError`` from ``request_kill`` therefore falls back to a
        pure signal rather than dropping the kill.
        """
        killed: list[str] = []
        for run_id in in_flight_runs.in_flight_run_ids():
            try:
                outcome = await self.request_kill(run_id=run_id, actor_id=actor_id, reason=reason)
            except NotFoundError:
                if in_flight_runs.request_kill(run_id):
                    killed.append(run_id)
                continue
            if outcome.outcome == "killed":
                killed.append(run_id)
        return killed

    async def _drive_graph(
        self,
        payload: GraphState | Command[Any],
        config: RunnableConfig,
        *,
        run_id: str,
        engagement_id: str,
        graph: Any | None = None,
        use_case: str = "",
    ) -> None:
        """Drives one graph execution to its stopping point, persisting a
        step per executed node when a step repository is configured.

        ``astream(stream_mode="updates")`` yields one ``{node: output}``
        event per node execution — the same execution ``ainvoke`` would run,
        observed node by node. A step's duration is the wall time between
        successive node completions as observed by the stream (the first
        step's is measured from the drive start): the time the graph spent
        reaching that node, not a per-node profiler measurement. Only the
        output's *keys* are stored, never values — node outputs can carry
        evidence text, which stays in the checkpoint. On failure a final
        ``graph`` step records the error and the exception propagates, so the
        caller's FAILED handling is unchanged.
        """
        started_at = datetime.now(UTC)
        previous_monotonic = time.monotonic()
        previous_finished_at = started_at
        sequence = 0
        # Wave 5 — context compaction: the step summaries this drive has
        # seen so far, in order. When the count crosses the threshold
        # (once per drive), the steps are summarised and the compaction
        # event logged — the durable step trace is never dropped, the
        # compaction only records the handoff summary the next steps (and
        # the reviewer) continue from.
        compacted = False
        step_summaries: list[dict[str, Any]] = []
        # A resume for a run the repository cannot find has no engagement to
        # scope steps to — the graph still runs (as before), but no steps are
        # recorded rather than persisting unscoped rows.
        step_repo = self._step_repository if bool(engagement_id) else None
        # Force-kill, checked at the node boundary: a kill requested while
        # the graph is between awaits still stops the drive at the next
        # node, rather than running to its natural end. The task
        # cancellation in ``in_flight_runs.request_kill`` covers the
        # mid-await case; this check covers the between-await case.
        if in_flight_runs.is_kill_requested(run_id):
            raise RunKilledError(f"Agent run {run_id} was killed by the kill-switch.")
        try:
            async for event in (graph or self._graph).astream(
                payload, config, stream_mode="updates"
            ):
                if in_flight_runs.is_kill_requested(run_id):
                    raise RunKilledError(f"Agent run {run_id} was killed by the kill-switch.")
                finished_at = datetime.now(UTC)
                now_monotonic = time.monotonic()
                for node_name, output in event.items():
                    sequence += 1
                    output_keys = (
                        sorted(str(k) for k in output.keys()) if isinstance(output, dict) else []
                    )
                    step_summaries.append(
                        {
                            "node_name": str(node_name),
                            "status": "succeeded",
                            "output_keys": output_keys,
                        }
                    )
                    if step_repo is not None:
                        await step_repo.record_step(
                            RunStep(
                                id="",
                                run_id=run_id,
                                engagement_id=engagement_id,
                                sequence=sequence,
                                node_name=str(node_name),
                                status="succeeded",
                                started_at=previous_finished_at,
                                finished_at=finished_at,
                                duration_ms=int((now_monotonic - previous_monotonic) * 1000),
                                output_keys=output_keys,
                            )
                        )
                if (
                    not compacted
                    and self._reasoning_service is not None
                    and len(step_summaries) >= self._compaction_step_threshold
                ):
                    compacted = True
                    try:
                        # No tokenizer is wired in this service, so the
                        # pre-compaction size is a ~4-chars-per-token
                        # estimate, not a measured count — the event
                        # records the estimate honestly as the "before"
                        # size, and the summary itself is the durable
                        # record of what was kept.
                        await self._reasoning_service.compact_run(
                            engagement_id=engagement_id,
                            run_id=run_id,
                            steps=list(step_summaries),
                            tokens_before=max(
                                1,
                                sum(len(str(s)) for s in step_summaries) // 4,
                            ),
                        )
                    except Exception as exc:  # noqa: BLE001 — compaction must never fail a run
                        logger.warning(
                            "compaction_failed",
                            run_id=run_id,
                            error=str(exc),
                        )
                previous_monotonic = now_monotonic
                previous_finished_at = finished_at
        except asyncio.CancelledError:
            # The driving task was cancelled — only a force-kill cancels it
            # (nothing else in this service cancels a drive). Persist the
            # killed state when the kill was requested, then re-raise: a
            # cancelled task must stay cancelled. The conditional transition
            # makes this safe against the killer's own persist attempt —
            # exactly one of the two records the halted step.
            if in_flight_runs.is_kill_requested(run_id):
                await self._persist_killed(
                    run_id=run_id,
                    engagement_id=engagement_id,
                    use_case=use_case,
                    actor_id="kill-switch",
                    reason="kill-switch engaged while the run was mid-flight",
                )
            raise
        except RunKilledError:
            # Observed at a node boundary — the caller (start/resume)
            # persists the killed state and reports the killed run.
            raise
        except Exception as exc:
            if step_repo is not None:
                finished_at = datetime.now(UTC)
                await step_repo.record_step(
                    RunStep(
                        id="",
                        run_id=run_id,
                        engagement_id=engagement_id,
                        sequence=sequence + 1,
                        node_name="graph",
                        status="failed",
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=int((time.monotonic() - previous_monotonic) * 1000),
                        error=str(exc),
                    )
                )
            raise

    async def start_run(
        self, *, engagement_id: str, use_case: str, task: str, initiated_by: str
    ) -> AgentRun:
        """Persist a new run and drive the graph to its first stopping point.

        Records the ``agent.runs`` row first (so the run is durable and RLS-scoped before any work),
        then invokes the graph. The graph's ``thread_id`` is the run id — that is what ties every
        checkpoint and any resume back to this specific run. In an unconfigured
        environment the first LLM node raises ``LlmProviderNotConfiguredError``, the status is set
        to ``FAILED``, and the error propagates to the caller as a 503 — the run row still exists,
        recording the attempt.

        The run executes under the engagement's AI config (model, retrieval
        depth, temperature, guardrail strictness) when a config repository is
        wired; the spend limit is enforced before any model call (a
        ``BudgetExceededError`` 429 refuses the run with no spend accrued).
        """
        await self._ensure_not_halted()
        ai_config = await self._load_config(engagement_id)
        await self._enforce_budget(engagement_id, ai_config)
        graph = (
            self._graph
            if self._ai_config_repository is None
            else self._graph_for_config(ai_config, engagement_id=engagement_id)
        )
        run = await self._run_repository.create_run(
            AgentRun(
                id="",  # assigned by the DB default; the returned entity carries the real id
                engagement_id=engagement_id,
                use_case=use_case,
                status=RunStatus.RUNNING,
                initiated_by=initiated_by,
                task=task,
            )
        )
        config: RunnableConfig = {"configurable": {"thread_id": run.id}}
        initial_state: GraphState = {
            "run_id": run.id,
            "engagement_id": engagement_id,
            "initiated_by": initiated_by,
            "task": task,
            # Snapshot of the AI config this run executes under — the
            # provenance endpoint reads it back from the checkpoint, so a
            # reviewer sees the settings the run actually used.
            "ai_config": {
                "model_primary": ai_config.model_primary,
                "model_fast": ai_config.model_fast,
                "top_k": ai_config.top_k,
                "guardrail_strictness": ai_config.guardrail_strictness,
                "temperature": ai_config.temperature,
                "daily_budget_usd": ai_config.daily_budget_usd,
            },
        }
        # The drive registers its task process-wide, so a kill-switch engage
        # from another request can find and cancel it (see
        # ``application/in_flight_runs.py``); unregistered in the finally,
        # whatever the outcome — a finished run must not stay killable.
        in_flight_runs.register_run(run.id)
        try:
            await self._drive_graph(
                initial_state,
                config,
                run_id=run.id,
                engagement_id=engagement_id,
                graph=graph,
                use_case=use_case,
            )
        except RunKilledError:
            # Force-killed mid-flight: persist the killed state (the
            # conditional transition also covers a kill that landed just as
            # the drive observed it) and report the killed run — a kill is
            # not a failure, so the run is returned, not raised.
            await self._persist_killed(
                run_id=run.id,
                engagement_id=engagement_id,
                use_case=use_case,
                actor_id="kill-switch",
                reason="kill-switch engaged while the run was mid-flight",
            )
            return AgentRun(
                id=run.id,
                engagement_id=run.engagement_id,
                use_case=run.use_case,
                status=RunStatus.KILLED,
                initiated_by=run.initiated_by,
                task=run.task,
                created_at=run.created_at,
            )
        except asyncio.CancelledError:
            # Task cancellation re-raised by _drive_graph after it persisted
            # the killed state (when kill-requested). The driving request
            # ends cancelled, as a cancelled request should.
            raise
        except Exception:
            await self._run_repository.set_status(run.id, RunStatus.FAILED)
            logger.warning("run_failed", run_id=run.id, use_case=use_case)
            await self._record_run_completed(
                run_id=run.id,
                engagement_id=engagement_id,
                use_case=use_case,
                status=RunStatus.FAILED,
            )
            raise
        finally:
            in_flight_runs.unregister_run(run.id)

        status = await self._classify_terminal_status(config, graph=graph)
        await self._run_repository.set_status(run.id, status)
        if status != RunStatus.AWAITING_HUMAN_REVIEW:
            # Terminal (completed / cannot-conclude / halted) — the run is
            # over, so its outcome belongs in the engagement's audit trail.
            # Awaiting review is not terminal: the run resumes later, and
            # the bridge fires from `resume_after_review` when it ends.
            await self._record_run_completed(
                run_id=run.id,
                engagement_id=engagement_id,
                use_case=use_case,
                status=status,
            )
        if status == RunStatus.AWAITING_HUMAN_REVIEW:
            # The queryable "pending human decision" record — distinct from the graph's own
            # checkpoint (which is what actually resumes execution). Without this row,
            # `GET .../hitl-interrupts` would have nothing to show a reviewing UI even though the
            # graph really is paused; `resume_after_review` still works off the run id alone, but a
            # reviewer needs something to list and to attach their reason/decision to.
            await self._hitl_repository.open_interrupt(
                HitlInterrupt(
                    id="",
                    run_id=run.id,
                    engagement_id=engagement_id,
                    step_name="hitl",
                )
            )
        return AgentRun(
            id=run.id,
            engagement_id=run.engagement_id,
            use_case=run.use_case,
            status=status,
            initiated_by=run.initiated_by,
            task=run.task,
            created_at=run.created_at,
        )

    async def resume_after_review(self, *, run_id: str, decision: HitlDecision) -> RunStatus:
        """Feeds a reviewer's decision back into a run paused at the HITL interrupt.

        ``Command(resume=...)`` is what LangGraph delivers as the return value of the in-node
        ``interrupt(...)`` call (``application/graph.py``'s ``_hitl_node``) — the graph continues
        from exactly the checkpoint it paused at, in this or an entirely different process from the
        one that started it, which is the whole point of a durable interrupt. Approval routes to
        Report Generation and ends ``COMPLETED``; rejection or an edit ends the run without a
        published report — both the AI's draft and the human's decision remain in the checkpoint
        history either way, this method only advances the durable ``agent.runs.status`` to match.

        Rejection/edit maps to ``HALTED`` rather than a dedicated "human rejected" status: the
        domain model (``domain/agents.py``) does not yet distinguish "a reviewer declined to
        publish" from "a guardrail hard-stopped the run" as separate terminal states — both mean
        "this run ends with no approved report," and the *reviewer's own decision* (with their
        reason, on ``agent.hitl_interrupts``) is the durable record of which one actually happened.
        Adding a dedicated status is a small, real schema change, named here as a known gap rather
        than done silently.

        The resume rebuilds the graph from the AI config in force at resume
        time (not the config at start time) — the config is an engagement
        setting, not a per-run snapshot, so a change between start and resume
        takes effect for the remaining nodes.
        """
        await self._ensure_not_halted()
        run = await self._run_repository.get_run(run_id)
        engagement_id = run.engagement_id if run is not None else ""
        if run is not None and run.status == RunStatus.KILLED:
            # A killed run stays killed: its checkpoint is preserved, but
            # resuming it would restart work an admin deliberately stopped.
            raise ValidationError(
                f"Agent run {run_id} was killed by the kill-switch and "
                "cannot be resumed. Start a new run instead."
            )
        ai_config = await self._load_config(engagement_id)
        await self._enforce_budget(engagement_id, ai_config)
        graph = (
            self._graph
            if self._ai_config_repository is None
            else self._graph_for_config(ai_config, engagement_id=engagement_id)
        )
        config: RunnableConfig = {"configurable": {"thread_id": run_id}}
        in_flight_runs.register_run(run_id)
        try:
            await self._drive_graph(
                Command(resume=decision.value),
                config,
                run_id=run_id,
                engagement_id=engagement_id,
                graph=graph,
                use_case=run.use_case if run is not None else "",
            )
        except RunKilledError:
            await self._persist_killed(
                run_id=run_id,
                engagement_id=engagement_id,
                use_case=run.use_case if run is not None else "",
                actor_id="kill-switch",
                reason="kill-switch engaged while the resume was mid-flight",
            )
            return RunStatus.KILLED
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._run_repository.set_status(run_id, RunStatus.FAILED)
            logger.warning("resume_failed", run_id=run_id)
            if run is not None:
                await self._record_run_completed(
                    run_id=run_id,
                    engagement_id=engagement_id,
                    use_case=run.use_case,
                    status=RunStatus.FAILED,
                )
            raise
        finally:
            in_flight_runs.unregister_run(run_id)

        status = RunStatus.COMPLETED if decision == HitlDecision.APPROVE else RunStatus.HALTED
        await self._run_repository.set_status(run_id, status)
        if run is not None:
            await self._record_run_completed(
                run_id=run_id,
                engagement_id=engagement_id,
                use_case=run.use_case,
                status=status,
            )
        return status
