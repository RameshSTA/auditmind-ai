"""Unit tests for per-engagement AI configuration (Wave 2, item 6).

Covers the service (defaults, validation, the eval-pending contract), the
gateway-config sources (model aliases and prices), the guarded client's
strictness copy, the nodes' top_k/temperature passthrough, and the spend
limit actually blocking a run and a Ray turn — plus the honest unknown-cost
case, where an unpriced model can never block.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent_orchestrator.application.ai_config_service import AiConfigService
from agent_orchestrator.application.guarded_llm_client import GuardedLlmClient
from agent_orchestrator.application.nodes import AgentNodes
from agent_orchestrator.application.orchestrator import OrchestrationService
from agent_orchestrator.application.ray_chat_service import RayChatService
from agent_orchestrator.application.usage_service import BudgetAlert
from agent_orchestrator.domain.agents import RunStatus
from agent_orchestrator.domain.entities import (
    AiConfig,
    ModelResponse,
    PromptMessage,
    RetrievedChunk,
)
from agent_orchestrator.infrastructure.gateway_config import (
    load_gateway_config,
    model_aliases,
    model_prices,
)
from agent_orchestrator.shared.errors import (
    BudgetExceededError,
    GuardrailViolationError,
    ValidationError,
)
from tests.conftest import FakeApiClient, FakeLlmClient
from tests.unit.test_orchestrator import FakeHitlRepository, FakeRunRepository
from tests.unit.test_ray_chat_service import FakeMessageRepository

_VALID_MODELS = frozenset({"audit-primary", "audit-cheap"})


class FakeAiConfigRepository:
    """In-memory ``AiConfigRepository``."""

    def __init__(self, stored: AiConfig | None = None) -> None:
        self._stored = stored

    async def get_by_engagement(self, engagement_id: str) -> AiConfig | None:
        return self._stored

    async def upsert(self, config: AiConfig) -> AiConfig:
        self._stored = config
        return config


class FakeUsageService:
    """A ``UsageService``-shaped fake: ``budget_alert`` returns the canned
    alert (``total_cost_usd`` / ``budget_exceeded``) the test sets."""

    def __init__(self, *, total_cost_usd: float | None, budget_exceeded: bool) -> None:
        self._total_cost_usd = total_cost_usd
        self._budget_exceeded = budget_exceeded

    async def spend_in_window(
        self,
        engagement_id: str,
        *,
        since,
        prices_per_million=None,  # type: ignore[no-untyped-def]
    ) -> float | None:
        # The budget guard's spend read — the same canned total the alert returns.
        return self._total_cost_usd

    async def budget_alert(self, engagement_id: str, **kwargs: object) -> BudgetAlert:
        return BudgetAlert(
            engagement_id=engagement_id,
            window_start=datetime.now(UTC),
            window_end=datetime.now(UTC),
            calls=3,
            total_tokens=1000,
            total_cost_usd=self._total_cost_usd,
            p95_latency_ms=None,
            daily_budget_usd=kwargs.get("daily_budget_usd"),  # type: ignore[arg-type]
            max_p95_latency_ms=None,
            budget_exceeded=self._budget_exceeded,
            latency_exceeded=False,
        )


class RecordingLlmClient:
    """An ``LlmClient`` that records every call's model and temperature."""

    def __init__(self, text: str = "a cited draft", responses: list[str] | None = None) -> None:
        self.text = text
        self.responses = list(responses or [])
        self.calls: list[dict[str, object]] = []

    async def complete(
        self,
        *,
        messages: list[PromptMessage],
        model: str,
        max_tokens: int = 1024,
        temperature: float | None = None,
        residency: str | None = None,
    ) -> ModelResponse:
        self.calls.append({"model": model, "temperature": temperature})
        text = self.responses.pop(0) if self.responses else self.text
        return ModelResponse(text=text, model=model)


class RecordingApiClient(FakeApiClient):
    """A ``FakeApiClient`` that records the retrieval limit each search used."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.limits: list[int] = []

    async def hybrid_search(
        self, *, engagement_id: str, query: str, limit: int = 5
    ) -> list[RetrievedChunk]:
        self.limits.append(limit)
        return self.chunks


def _service(stored: AiConfig | None = None) -> AiConfigService:
    return AiConfigService(repository=FakeAiConfigRepository(stored), valid_models=_VALID_MODELS)


# --- AiConfigService ---


async def test_get_config_returns_defaults_when_no_row() -> None:
    config = await _service().get_config("e1")
    assert config == AiConfig.defaults("e1")
    assert config.model_primary == "audit-primary"
    assert config.model_fast == "audit-cheap"
    assert config.top_k == 5
    assert config.guardrail_strictness == "standard"
    assert config.temperature == 0.0
    assert config.daily_budget_usd is None
    assert config.eval_pending is False


async def test_update_marks_eval_pending_on_change_only() -> None:
    service = _service()
    changed = await service.update_config("e1", top_k=8)
    assert changed.top_k == 8
    assert changed.eval_pending is True
    # A no-op update (same values) does not re-mark pending.
    service2 = AiConfigService(
        repository=FakeAiConfigRepository(changed), valid_models=_VALID_MODELS
    )
    unchanged = await service2.update_config("e1", top_k=8)
    assert unchanged.eval_pending is True  # still pending from the real change
    cleared = await service2.mark_eval_completed("e1", "eval-1")
    assert cleared is not None
    assert cleared.eval_pending is False
    assert cleared.last_eval_run_id == "eval-1"


async def test_update_validates_every_field() -> None:
    service = _service()
    with pytest.raises(ValidationError):
        await service.update_config("e1", model_primary="gpt-99")
    with pytest.raises(ValidationError):
        await service.update_config("e1", model_fast="")
    with pytest.raises(ValidationError):
        await service.update_config("e1", top_k=0)
    with pytest.raises(ValidationError):
        await service.update_config("e1", top_k=21)
    with pytest.raises(ValidationError):
        await service.update_config("e1", guardrail_strictness="paranoid")
    with pytest.raises(ValidationError):
        await service.update_config("e1", temperature=-0.1)
    with pytest.raises(ValidationError):
        await service.update_config("e1", temperature=2.5)
    with pytest.raises(ValidationError):
        await service.update_config("e1", daily_budget_usd=0)
    with pytest.raises(ValidationError):
        await service.update_config("e1", daily_budget_usd=-5)


async def test_update_can_set_and_clear_the_spend_limit() -> None:
    service = _service()
    with_budget = await service.update_config("e1", daily_budget_usd=10.0)
    assert with_budget.daily_budget_usd == 10.0
    cleared = await service.update_config("e1", clear_daily_budget_usd=True)
    assert cleared.daily_budget_usd is None


async def test_mark_eval_completed_is_noop_without_a_row() -> None:
    assert await _service().mark_eval_completed("e1", "eval-1") is None


# --- Gateway config sources ---


def test_gateway_config_aliases_and_prices() -> None:
    path = Path(__file__).resolve().parents[2] / "config" / "litellm.yaml"
    router_config = load_gateway_config(str(path))
    assert model_aliases(router_config) == {
        "audit-primary",
        "audit-escalation",
        "audit-long-doc",
        "audit-cheap",
        "audit-openai-fallback",
        "audit-sovereign",
        "gpt-4o-legacy",
        "primary-model",
        "fast-model",
    }
    prices = model_prices(router_config)
    assert prices["audit-primary"] == (2.00, 10.00)
    assert prices["audit-cheap"] == (0.10, 0.50)
    assert model_prices({}) == {}
    assert model_prices({"pricing": {"x": {"input_per_million": "bad"}}}) == {}


# --- GuardedLlmClient.with_strictness ---


async def test_with_strictness_blocks_pii_while_standard_redacts() -> None:
    inner = RecordingLlmClient()
    base = GuardedLlmClient(inner, halted=False)
    strict = base.with_strictness("strict")
    with pytest.raises(GuardrailViolationError):
        await strict.complete(
            messages=[PromptMessage(role="user", content="Contact me at jane@example.com please.")],
            model="fast-model",
        )
    assert inner.calls == []  # the provider was never contacted
    response = await base.complete(
        messages=[PromptMessage(role="user", content="Contact me at jane@example.com please.")],
        model="fast-model",
    )
    assert response.text == "a cited draft"
    assert len(inner.calls) == 1


# --- Nodes: top_k and temperature passthrough ---


async def test_nodes_use_config_top_k_and_temperature() -> None:
    llm = RecordingLlmClient(responses=['["retrieval"]', "a cited draft"])
    api = RecordingApiClient(
        chunks=[RetrievedChunk(chunk_id="c1", document_id="d1", text="a cited draft", rank=0.5)]
    )
    nodes = AgentNodes(llm, api, default_model="primary-model", top_k=8, temperature=0.7)
    await nodes.planner(
        {
            "run_id": "r1",
            "engagement_id": "e1",
            "initiated_by": "u1",
            "task": "Investigate.",
        }
    )
    await nodes.retrieval(
        {
            "run_id": "r1",
            "engagement_id": "e1",
            "initiated_by": "u1",
            "task": "Investigate the duplicate payments.",
        }
    )
    assert api.limits == [8]
    assert llm.calls[0]["temperature"] == 0.7
    assert llm.calls[0]["model"] == "primary-model"
    assert llm.calls[1]["temperature"] == 0.7


# --- Orchestrator: spend limit blocks, unknown cost allows ---


def _orchestration_service(*, config: AiConfig, usage: FakeUsageService) -> OrchestrationService:
    return OrchestrationService(
        llm_client=FakeLlmClient(),
        api_client=FakeApiClient(
            chunks=[RetrievedChunk(chunk_id="c1", document_id="d1", text="a cited draft", rank=0.5)]
        ),
        run_repository=FakeRunRepository(),
        hitl_repository=FakeHitlRepository(),
        checkpointer=InMemorySaver(),
        default_model="primary-model",
        max_replans=2,
        ai_config_repository=FakeAiConfigRepository(config),
        usage_service=usage,  # type: ignore[arg-type]
        prices_per_million={"primary-model": (2.50, 10.00)},
    )


async def test_start_run_refused_when_spend_limit_exceeded() -> None:
    service = _orchestration_service(
        config=AiConfig(engagement_id="e1", daily_budget_usd=1.0),
        usage=FakeUsageService(total_cost_usd=5.0, budget_exceeded=True),
    )
    with pytest.raises(BudgetExceededError, match="Daily AI spend limit"):
        await service.start_run(
            engagement_id="e1",
            use_case="control_test",
            task="Investigate",
            initiated_by="u1",
        )


async def test_start_run_allowed_when_cost_unknown() -> None:
    # Unpriced models mean the spend is unknown — the limit cannot block on
    # unknown cost, so the run proceeds to its normal stopping point (the
    # HITL interrupt here, driven by the scripted clean-run LLM sequence).
    service = _orchestration_service(
        config=AiConfig(engagement_id="e1", daily_budget_usd=1.0),
        usage=FakeUsageService(total_cost_usd=None, budget_exceeded=False),
    )
    service._llm_client = FakeLlmClient(
        default_text="a cited draft",
        responses=['["retrieval"]', "a cited draft", "0.95"],
    )
    run = await service.start_run(
        engagement_id="e1",
        use_case="control_test",
        task="Investigate",
        initiated_by="u1",
    )
    assert run.status == RunStatus.AWAITING_HUMAN_REVIEW


# --- Ray: strict PII block and spend limit ---


def _ray_service(
    *, config: AiConfig, usage: FakeUsageService
) -> tuple[RayChatService, FakeMessageRepository]:
    messages = FakeMessageRepository()
    hitl = FakeHitlRepository()
    orchestration = OrchestrationService(
        llm_client=FakeLlmClient(),
        api_client=FakeApiClient(),
        run_repository=FakeRunRepository(),
        hitl_repository=hitl,
        checkpointer=InMemorySaver(),
        default_model="fast-model",
        max_replans=2,
    )
    service = RayChatService(
        llm_client=FakeLlmClient(default_text='{"type": "answer", "content": "hello"}'),
        message_repository=messages,
        hitl_repository=hitl,
        orchestration_service=orchestration,
        default_model="fast-model",
        ai_config_repository=FakeAiConfigRepository(config),
        usage_service=usage,  # type: ignore[arg-type]
        prices_per_million={"fast-model": (0.15, 0.60)},
    )
    return service, messages


async def test_ray_strict_config_blocks_pii_turn() -> None:
    service, messages = _ray_service(
        config=AiConfig(engagement_id="e1", guardrail_strictness="strict"),
        usage=FakeUsageService(total_cost_usd=0.0, budget_exceeded=False),
    )
    returned = await service.send_message(
        engagement_id="e1",
        user_id="u1",
        content="My email is jane@example.com, what does this page do?",
    )
    assert len(returned) == 2
    assert returned[1].metadata is not None
    assert returned[1].metadata.get("guardrail") == "pii_blocked"
    assert "personal information" in returned[1].content


async def test_ray_turn_refused_when_spend_limit_exceeded() -> None:
    service, _messages = _ray_service(
        config=AiConfig(engagement_id="e1", daily_budget_usd=1.0),
        usage=FakeUsageService(total_cost_usd=5.0, budget_exceeded=True),
    )
    with pytest.raises(BudgetExceededError, match="Daily AI spend limit"):
        await service.send_message(
            engagement_id="e1", user_id="u1", content="What does this page do?"
        )


# --- Wave 1: per-task models + data residency ---


def test_resolve_task_model_defaults_to_primary_fast_and_escalation() -> None:
    config = AiConfig(engagement_id="e1")
    assert config.resolve_task_model("rag") == "audit-primary"
    assert config.resolve_task_model("orchestration") == "audit-primary"
    assert config.resolve_task_model("classification") == "audit-cheap"
    assert config.resolve_task_model("adjudication") == "audit-escalation"
    assert config.resolve_task_model("report") == "audit-primary"
    with pytest.raises(ValueError, match="unknown AI task"):
        config.resolve_task_model("nope")


def test_resolve_task_model_prefers_the_engagements_choice() -> None:
    config = AiConfig(
        engagement_id="e1",
        model_primary="audit-primary",
        model_rag="audit-long-doc",
        model_classification="audit-cheap",
        model_adjudication="audit-escalation",
        model_report="audit-long-doc",
    )
    assert config.resolve_task_model("rag") == "audit-long-doc"
    assert config.resolve_task_model("report") == "audit-long-doc"
    # A changed primary moves the tasks that still follow it.
    config = AiConfig(engagement_id="e1", model_primary="audit-long-doc")
    assert config.resolve_task_model("rag") == "audit-long-doc"
    assert config.resolve_task_model("classification") == "audit-cheap"


async def test_update_config_accepts_per_task_models_and_residency() -> None:
    service = AiConfigService(
        repository=FakeAiConfigRepository(),
        valid_models=frozenset(
            {"audit-primary", "audit-cheap", "audit-long-doc", "audit-escalation"}
        ),
    )
    updated = await service.update_config(
        "e1",
        model_rag="audit-long-doc",
        model_adjudication="audit-escalation",
        data_residency="au-only",
    )
    assert updated.model_rag == "audit-long-doc"
    assert updated.model_adjudication == "audit-escalation"
    assert updated.data_residency == "au-only"
    assert updated.eval_pending is True  # any change flags the eval as pending


async def test_update_config_rejects_unknown_task_model_and_residency() -> None:
    service = AiConfigService(
        repository=FakeAiConfigRepository(),
        valid_models=frozenset({"audit-primary", "audit-cheap"}),
    )
    with pytest.raises(ValidationError, match="model_rag must be a model alias"):
        await service.update_config("e1", model_rag="gpt-4o-legacy")
    with pytest.raises(ValidationError, match="data_residency must be"):
        await service.update_config("e1", data_residency="eu-only")


async def test_update_config_can_clear_task_models_back_to_defaults() -> None:
    service = AiConfigService(
        repository=FakeAiConfigRepository(),
        valid_models=frozenset({"audit-primary", "audit-cheap", "audit-long-doc"}),
    )
    await service.update_config("e1", model_rag="audit-long-doc")
    cleared = await service.update_config("e1", clear_task_models=True)
    assert cleared.model_rag is None
    assert cleared.resolve_task_model("rag") == "audit-primary"
