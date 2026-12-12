"""Wave B unit tests — LLM verbalisation + kill-switch force-kill.

All against the real compiled graph with an in-memory checkpointer, fake LLM
clients, and fake repositories — no database, no network, no live LLM.

The force-kill tests drive a real run whose second model call hangs, kill it
mid-flight from a second task, and assert the run is persisted as ``killed``
with its partial step trace preserved and a halted ``kill_switch`` step
labelling it partial — plus the race: a kill that lands after the run
finished reports ``already_terminal`` and never overwrites the real outcome.
"""

from __future__ import annotations

import asyncio

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent_orchestrator.application import in_flight_runs
from agent_orchestrator.application.orchestrator import OrchestrationService
from agent_orchestrator.application.verbalisation_service import (
    VerbalisationDriver,
    VerbaliseAnomalyExplanationService,
)
from agent_orchestrator.domain.agents import HitlDecision, RunStatus
from agent_orchestrator.domain.entities import AgentRun, RetrievedChunk
from agent_orchestrator.shared.errors import NotFoundError, ValidationError
from tests.conftest import FakeApiClient, FakeLlmClient
from tests.unit.test_orchestrator import FakeHitlRepository, FakeRunRepository
from tests.unit.test_phase7_agentic import FakeKillSwitchRepository, FakeStepRepository


class KillableFakeRunRepository(FakeRunRepository):
    """The shared fake run repository plus the conditional transition the
    force-kill arbitrates on."""

    async def transition_status(
        self,
        run_id: str,
        *,
        from_statuses: tuple[RunStatus, ...],
        to_status: RunStatus,
    ) -> bool:
        run = self._runs.get(run_id)
        if run is None or run.status not in from_statuses:
            return False
        await self.set_status(run_id, to_status)
        return True


class SlowFakeLlmClient(FakeLlmClient):
    """A fake LLM client whose calls hang on a schedule: the first call is
    fast (so the Planner node completes and records a step), later calls
    sleep, so the run is genuinely mid-flight when the test kills it.
    ``smart_defaults`` keeps every node parseable while the two drives in
    the kill-all test share one client."""

    first_call_delay: float = 0.05
    later_call_delay: float = 5.0

    async def complete(self, **kwargs):  # type: ignore[no-untyped-def]
        delay = self.first_call_delay if not self.calls else self.later_call_delay
        await asyncio.sleep(delay)
        return await super().complete(**kwargs)


def _service(
    llm: FakeLlmClient,
    run_repository: KillableFakeRunRepository,
    steps: FakeStepRepository | None = None,
    kill_switch: FakeKillSwitchRepository | None = None,
) -> OrchestrationService:
    return OrchestrationService(
        llm_client=llm,
        api_client=FakeApiClient(
            chunks=[
                RetrievedChunk(chunk_id="c1", document_id="d1", text="a cited draft", rank=0.5)
            ],
        ),
        run_repository=run_repository,
        hitl_repository=FakeHitlRepository(),
        checkpointer=InMemorySaver(),
        default_model="fast-model",
        max_replans=2,
        step_repository=steps,
        kill_switch=kill_switch,
    )


def _clean_run_llm() -> FakeLlmClient:
    return FakeLlmClient(
        default_text="a cited draft",
        responses=['["retrieval"]', "a cited draft", "0.95"],
    )


async def _wait_for_run(runs: KillableFakeRunRepository, *, timeout: float = 5.0) -> AgentRun:
    """Polls the fake repository until the driving task has created the run
    row (the run exists before the graph drives, so a kill can land while
    the graph is still mid-flight)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        stored = await runs.list_runs("e1")
        if stored:
            return stored[0]
        await asyncio.sleep(0.02)
    raise AssertionError("no run row appeared")


async def _wait_for_step(
    steps: FakeStepRepository, run_id: str, node_name: str, *, timeout: float = 5.0
) -> None:
    """Polls the step trace until ``node_name`` has completed — the kill in
    the mid-flight test must land *after* a node finished, so the test can
    assert the partial trace is preserved, not while the first node is
    still running (when nothing is preserved yet, correctly)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        recorded = await steps.list_steps(run_id)
        if any(s.node_name == node_name and s.status == "succeeded" for s in recorded):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"no succeeded {node_name} step appeared")


@pytest.fixture(autouse=True)
def _clear_in_flight_registry() -> None:
    in_flight_runs.clear_registry()
    yield
    in_flight_runs.clear_registry()


# ------------------------------------------------------------ force-kill


async def test_mid_flight_run_is_cancelled_and_persisted_as_killed() -> None:
    runs = KillableFakeRunRepository()
    steps = FakeStepRepository()
    service = _service(SlowFakeLlmClient(smart_defaults=True), runs, steps=steps)

    drive = asyncio.create_task(
        service.start_run(
            engagement_id="e1",
            use_case="control_test",
            task="Investigate",
            initiated_by="u1",
        )
    )
    run = await _wait_for_run(runs)
    assert run.status == RunStatus.RUNNING
    assert run.id in in_flight_runs.in_flight_run_ids()
    # The Planner node must have completed first — the kill then lands
    # while a later node is still in flight, so a partial trace exists.
    await _wait_for_step(steps, run.id, "planner")

    outcome = await service.request_kill(run_id=run.id, actor_id="admin-1", reason="runaway loop")
    assert outcome.outcome == "killed"
    assert outcome.status == RunStatus.KILLED

    with pytest.raises(asyncio.CancelledError):
        await drive

    stored = await runs.get_run(run.id)
    assert stored is not None and stored.status == RunStatus.KILLED
    assert run.id not in in_flight_runs.in_flight_run_ids()

    recorded = await steps.list_steps(run.id)
    # The Planner step completed before the kill is preserved (partial
    # results), and the halted kill_switch step labels them partial.
    assert any(s.node_name == "planner" and s.status == "succeeded" for s in recorded)
    halted = [s for s in recorded if s.node_name == "kill_switch"]
    assert len(halted) == 1
    assert halted[0].status == "halted"
    assert "partial results" in (halted[0].error or "")
    assert "runaway loop" in (halted[0].error or "")


async def test_kill_after_completion_reports_already_terminal() -> None:
    runs = KillableFakeRunRepository()
    steps = FakeStepRepository()
    service = _service(_clean_run_llm(), runs, steps=steps)

    run = await service.start_run(
        engagement_id="e1",
        use_case="control_test",
        task="Investigate",
        initiated_by="u1",
    )
    assert run.status == RunStatus.AWAITING_HUMAN_REVIEW
    # Awaiting review is *not* terminal — a paused run is still killable
    # (see test_kill_of_paused_run_blocks_resume). The race is against a
    # run that really finished: approve the review so it completes.
    status = await service.resume_after_review(run_id=run.id, decision=HitlDecision.APPROVE)
    assert status == RunStatus.COMPLETED

    outcome = await service.request_kill(run_id=run.id, actor_id="admin-1", reason="too late")
    assert outcome.outcome == "already_terminal"
    assert outcome.status == RunStatus.COMPLETED

    stored = await runs.get_run(run.id)
    assert stored is not None
    assert stored.status == RunStatus.COMPLETED
    recorded = await steps.list_steps(run.id)
    assert not [s for s in recorded if s.node_name == "kill_switch"]


async def test_kill_of_paused_run_blocks_resume() -> None:
    runs = KillableFakeRunRepository()
    service = _service(_clean_run_llm(), runs)

    run = await service.start_run(
        engagement_id="e1",
        use_case="control_test",
        task="Investigate",
        initiated_by="u1",
    )
    outcome = await service.request_kill(
        run_id=run.id, actor_id="admin-1", reason="stale investigation"
    )
    assert outcome.outcome == "killed"

    with pytest.raises(ValidationError, match="killed"):
        await service.resume_after_review(run_id=run.id, decision=HitlDecision.APPROVE)


async def test_kill_of_unknown_run_is_not_found() -> None:
    service = _service(_clean_run_llm(), KillableFakeRunRepository())
    with pytest.raises(NotFoundError):
        await service.request_kill(run_id="no-such-run", actor_id="admin-1", reason="x")


async def test_kill_all_in_flight_kills_every_running_run() -> None:
    runs = KillableFakeRunRepository()
    service = _service(SlowFakeLlmClient(smart_defaults=True), runs)

    drives = [
        asyncio.create_task(
            service.start_run(
                engagement_id="e1",
                use_case="control_test",
                task=f"Investigate {n}",
                initiated_by="u1",
            )
        )
        for n in range(2)
    ]
    first = await _wait_for_run(runs)
    # Wait until both drives have registered (the second run row appears).
    deadline = asyncio.get_running_loop().time() + 5.0
    while len(in_flight_runs.in_flight_run_ids()) < 2:
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.02)

    killed = await service.kill_all_in_flight(actor_id="admin-1", reason="kill-switch engaged")
    assert set(killed) == {r.id for r in await runs.list_runs("e1")}
    assert len(killed) == 2
    assert first.id in killed

    for drive in drives:
        with pytest.raises(asyncio.CancelledError):
            await drive
    for run in await runs.list_runs("e1"):
        assert run.status == RunStatus.KILLED


# ------------------------------------------------------------ verbalisation


def _drivers() -> list[VerbalisationDriver]:
    return [
        VerbalisationDriver(
            driver_id="duplicate_match",
            label="Duplicate payment",
            text="matches an earlier payment of $2,321.70 to the same vendor",
            evidence={"amount": "2321.70"},
        ),
        VerbalisationDriver(
            driver_id="vendor_amount_zscore",
            label="Amount vs vendor mean",
            text="amount $2,321.70 is 3.2σ above the vendor mean of $410.00 (n=12)",
            evidence={"z_score": 3.2},
        ),
    ]


async def test_verbalisation_returns_valid_text_with_cost_and_provenance() -> None:
    llm = FakeLlmClient(
        default_text=(
            "This $2,321.70 payment was flagged because it matches an earlier "
            "payment to the same vendor [driver:duplicate_match] and sits "
            "3.2σ above the vendor mean [driver:vendor_amount_zscore]."
        )
    )
    service = VerbaliseAnomalyExplanationService(
        llm_client=llm,
        prices_per_million={"audit-primary": (1.0, 2.0)},
    )
    result = await service.verbalise(
        engagement_id="e1",
        anomaly_id="a1",
        summary="Flagged duplicate.",
        drivers=_drivers(),
        numbers={"amount": "2321.70"},
    )
    assert result.model_used is True
    assert result.abstained is False
    assert result.text is not None and "[driver:duplicate_match]" in result.text
    assert result.model_alias == "audit-primary"
    assert result.prompt_version == "anomaly-verbalisation-v1"
    # 10 input + 10 output tokens at ($1, $2)/million.
    assert result.cost_usd == pytest.approx(0.00003)
    assert result.cited_driver_ids == (
        "duplicate_match",
        "vendor_amount_zscore",
    )
    # The model was only given the engine's drivers — nothing else to invent from.
    assert "duplicate_match" in llm.last_user_content
    assert "2321.70" in llm.last_user_content


async def test_verbalisation_rejects_an_invented_driver() -> None:
    llm = FakeLlmClient(
        default_text=(
            "This payment was flagged because the vendor is a shell company "
            "[driver:shell_company] and it duplicates an earlier payment "
            "[driver:duplicate_match]."
        )
    )
    service = VerbaliseAnomalyExplanationService(llm_client=llm)
    result = await service.verbalise(
        engagement_id="e1",
        anomaly_id="a1",
        summary="Flagged duplicate.",
        drivers=_drivers(),
        numbers={"amount": "2321.70"},
    )
    # The invented driver is rejected: no text is returned, the abstention
    # names the offending id, and the caller falls back to the deterministic
    # verbalisation.
    assert result.text is None
    assert result.model_used is False
    assert result.abstained is True
    assert result.abstention_reason == "unsupported_driver_citation:shell_company"
    assert result.offending_driver_ids == ("shell_company",)
    assert result.cited_driver_ids == ("shell_company", "duplicate_match")


async def test_verbalisation_rejects_an_invented_amount() -> None:
    llm = FakeLlmClient(
        default_text=(
            "This $9,999.99 payment was flagged because it matches an earlier "
            "payment to the same vendor [driver:duplicate_match]."
        )
    )
    service = VerbaliseAnomalyExplanationService(llm_client=llm)
    result = await service.verbalise(
        engagement_id="e1",
        anomaly_id="a1",
        summary="Flagged duplicate.",
        drivers=_drivers(),
        numbers={"amount": "2321.70"},
    )
    # The invented amount is rejected exactly like an invented driver:
    # no text is returned, the abstention names the offending number, and
    # the caller falls back to the deterministic verbalisation.
    assert result.text is None
    assert result.model_used is False
    assert result.abstained is True
    assert result.abstention_reason == "unsupported_number:$9999.99"
    assert result.offending_numbers == ("$9999.99",)


async def test_verbalisation_rejects_an_invented_multiple() -> None:
    llm = FakeLlmClient(
        default_text=(
            "This payment was flagged because it is 9.9x the vendor mean "
            "[driver:vendor_amount_zscore]."
        )
    )
    service = VerbaliseAnomalyExplanationService(llm_client=llm)
    result = await service.verbalise(
        engagement_id="e1",
        anomaly_id="a1",
        summary="Flagged duplicate.",
        drivers=_drivers(),
        numbers={"amount": "2321.70"},
    )
    assert result.text is None
    assert result.abstained is True
    assert result.abstention_reason == "unsupported_number:9.9x"
    assert result.offending_numbers == ("9.9x",)


async def test_verbalisation_accepts_a_figure_supplied_in_numbers() -> None:
    # A figure the caller supplied in the numbers dict — here a multiple —
    # is usable, even though it appears nowhere in the driver text.
    llm = FakeLlmClient(
        default_text=(
            "This $2,321.70 payment was flagged because it is 9.9x the "
            "vendor mean [driver:vendor_amount_zscore]."
        )
    )
    service = VerbaliseAnomalyExplanationService(llm_client=llm)
    result = await service.verbalise(
        engagement_id="e1",
        anomaly_id="a1",
        summary="Flagged duplicate.",
        drivers=_drivers(),
        numbers={"amount": "2321.70", "multiple_vs_mean": "9.9x"},
    )
    assert result.model_used is True
    assert result.abstained is False
    assert result.text is not None and "9.9x" in result.text


async def test_verbalisation_abstention_is_returned_not_raised() -> None:
    for reply in ("ABSTAIN", "", "   "):
        llm = FakeLlmClient(default_text=reply)
        service = VerbaliseAnomalyExplanationService(llm_client=llm)
        result = await service.verbalise(
            engagement_id="e1",
            anomaly_id="a1",
            summary="Flagged duplicate.",
            drivers=_drivers(),
            numbers={},
        )
        assert result.text is None
        assert result.abstained is True
        assert result.abstention_reason == "model_abstained"


async def test_verbalisation_cost_is_unknown_when_alias_unpriced() -> None:
    llm = FakeLlmClient(default_text="Flagged. [driver:duplicate_match]")
    service = VerbaliseAnomalyExplanationService(
        llm_client=llm, prices_per_million={"audit-cheap": (0.5, 0.5)}
    )
    result = await service.verbalise(
        engagement_id="e1",
        anomaly_id="a1",
        summary="Flagged duplicate.",
        drivers=_drivers(),
        numbers={},
    )
    assert result.model_used is True
    assert result.cost_usd is None
