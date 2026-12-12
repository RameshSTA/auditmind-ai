"""Unit tests for the governed LLM model registry (Wave 1).

The promotion gate, the shadow → canary → champion flow, and rollback — all over an
in-memory fake repository, no database. The gate's thresholds are the governance constants in
``application/model_registry_service.py``; these tests pin them.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.application.model_registry_service import (
    ModelRegistryService,
    evaluate_promotion,
)
from agent_orchestrator.domain.entities import LlmModelVersion
from agent_orchestrator.shared.errors import NotFoundError, ValidationError

#: A full passing eval — every threshold met, with canary coverage.
_PASSING_SCORES = {
    "citation_precision": 0.92,
    "citation_recall": 0.88,
    "abstention_rate": 0.95,
    "canary_cases": 4,
    "cost_per_task_usd": 0.12,
    "latency_p95_ms": 8_000.0,
}


class FakeRegistryRepository:
    """In-memory ``LlmModelRegistryRepository`` — the service's only dependency."""

    def __init__(self) -> None:
        self.versions: list[LlmModelVersion] = []
        self._next_id = 0

    async def create(self, version: LlmModelVersion) -> LlmModelVersion:
        self._next_id += 1
        stored = LlmModelVersion(
            **{**version.__dict__, "id": f"v{self._next_id}"},
        )
        self.versions.append(stored)
        return stored

    async def get_by_id(self, version_id: str) -> LlmModelVersion | None:
        return next((v for v in self.versions if v.id == version_id), None)

    async def list_versions(
        self, *, alias: str | None = None, status: str | None = None
    ) -> list[LlmModelVersion]:
        rows = list(self.versions)
        if alias is not None:
            rows = [v for v in rows if v.alias == alias]
        if status is not None:
            rows = [v for v in rows if v.status == status]
        return rows

    async def get_champion(self, alias: str) -> LlmModelVersion | None:
        return next(
            (
                v
                for v in self.versions
                if v.alias == alias and v.alias_role == "champion" and v.status == "prod"
            ),
            None,
        )

    async def update(self, version: LlmModelVersion) -> LlmModelVersion:
        for index, stored in enumerate(self.versions):
            if stored.id == version.id:
                self.versions[index] = version
                return version
        raise NotFoundError(f"No model version {version.id}.")


def _service() -> tuple[ModelRegistryService, FakeRegistryRepository]:
    repository = FakeRegistryRepository()
    return (
        ModelRegistryService(
            repository=repository,
            valid_aliases=frozenset({"audit-primary", "audit-cheap"}),
        ),
        repository,
    )


# --- The promotion gate (pure) ---


def test_gate_passes_when_every_threshold_is_met() -> None:
    passed, checks = evaluate_promotion(_PASSING_SCORES)
    assert passed is True
    assert all(c["passed"] for c in checks.values())


def test_gate_fails_on_low_citation_precision_and_names_it() -> None:
    passed, checks = evaluate_promotion({**_PASSING_SCORES, "citation_precision": 0.5})
    assert passed is False
    assert checks["citation_precision"]["passed"] is False
    assert checks["citation_recall"]["passed"] is True


def test_gate_fails_when_a_metric_is_missing() -> None:
    """An unmeasured model must not promote on the strength of the metrics that exist."""
    scores = {k: v for k, v in _PASSING_SCORES.items() if k != "cost_per_task_usd"}
    passed, checks = evaluate_promotion(scores)
    assert passed is False
    assert checks["cost_per_task_usd"]["reason"] == "no measurement"


def test_gate_skips_abstention_when_the_set_has_no_canary_questions() -> None:
    scores = {k: v for k, v in _PASSING_SCORES.items() if k != "abstention_rate"}
    scores["canary_cases"] = 0
    passed, checks = evaluate_promotion(scores)
    assert passed is True
    assert "skipped" in checks["abstention_rate"]["reason"]


def test_gate_fails_on_cost_and_latency_ceiling() -> None:
    passed, _ = evaluate_promotion({**_PASSING_SCORES, "cost_per_task_usd": 5.00})
    assert passed is False
    passed, _ = evaluate_promotion({**_PASSING_SCORES, "latency_p95_ms": 120_000.0})
    assert passed is False


# --- The service ---


async def test_create_starts_as_dev_challenger_at_zero_share() -> None:
    service, _ = _service()
    version = await service.create_version(
        alias="audit-primary",
        vendor_model_id="anthropic/claude-sonnet-5-5",
        provider="anthropic",
    )
    assert version.status == "dev"
    assert version.alias_role == "challenger"
    assert version.traffic_share == 0


async def test_create_rejects_an_alias_the_gateway_does_not_define() -> None:
    service, _ = _service()
    with pytest.raises(ValidationError):
        await service.create_version(
            alias="no-such-alias", vendor_model_id="x", provider="anthropic"
        )


async def test_create_rejects_bad_residency() -> None:
    service, _ = _service()
    with pytest.raises(ValidationError):
        await service.create_version(
            alias="audit-primary",
            vendor_model_id="x",
            provider="anthropic",
            residency="mars",
        )


async def test_promote_requires_an_eval_run_first() -> None:
    """No eval run, no promotion — the gate cannot judge an unmeasured candidate."""
    service, _ = _service()
    version = await service.create_version(
        alias="audit-primary", vendor_model_id="x", provider="anthropic"
    )
    with pytest.raises(ValidationError) as exc_info:
        await service.promote(version.id, approver="user-1")
    assert "eval run" in str(exc_info.value)


async def test_promote_requires_passing_scores() -> None:
    service, _ = _service()
    version = await service.create_version(
        alias="audit-primary", vendor_model_id="x", provider="anthropic"
    )
    await service.record_eval(
        version.id,
        eval_run_id="eval-1",
        eval_scores={**_PASSING_SCORES, "citation_recall": 0.1},
    )
    with pytest.raises(ValidationError) as exc_info:
        await service.promote(version.id, approver="user-1")
    assert "citation_recall" in str(exc_info.value)


async def test_promote_makes_champion_and_demotes_previous() -> None:
    service, repository = _service()
    first = await service.create_version(
        alias="audit-primary", vendor_model_id="v1", provider="anthropic"
    )
    await service.record_eval(first.id, eval_run_id="eval-1", eval_scores=_PASSING_SCORES)
    first = await service.promote(first.id, approver="user-1")
    assert first.alias_role == "champion"
    assert first.status == "prod"
    assert first.traffic_share == 100
    assert first.approver == "user-1"
    assert first.rollback_target_id is None

    second = await service.create_version(
        alias="audit-primary", vendor_model_id="v2", provider="anthropic"
    )
    await service.record_eval(second.id, eval_run_id="eval-2", eval_scores=_PASSING_SCORES)
    second = await service.promote(second.id, approver="user-2")
    assert second.alias_role == "champion"
    assert second.rollback_target_id == first.id
    demoted = await repository.get_by_id(first.id)
    assert demoted is not None
    assert demoted.alias_role == "challenger"
    assert demoted.traffic_share == 0


async def test_promoting_the_current_champion_is_a_noop() -> None:
    service, _ = _service()
    version = await service.create_version(
        alias="audit-primary", vendor_model_id="v1", provider="anthropic"
    )
    await service.record_eval(version.id, eval_run_id="eval-1", eval_scores=_PASSING_SCORES)
    promoted = await service.promote(version.id, approver="user-1")
    again = await service.promote(promoted.id, approver="user-1")
    assert again.id == promoted.id
    assert again.alias_role == "champion"


async def test_rollback_restores_the_previous_champion() -> None:
    """Rollback is one alias update: the recorded target becomes champion again — and a
    previously-serving version re-promotes without re-gating (it is a restore, not a release)."""
    service, _ = _service()
    first = await service.create_version(
        alias="audit-primary", vendor_model_id="v1", provider="anthropic"
    )
    await service.record_eval(first.id, eval_run_id="eval-1", eval_scores=_PASSING_SCORES)
    first = await service.promote(first.id, approver="user-1")
    second = await service.create_version(
        alias="audit-primary", vendor_model_id="v2", provider="anthropic"
    )
    await service.record_eval(second.id, eval_run_id="eval-2", eval_scores=_PASSING_SCORES)
    second = await service.promote(second.id, approver="user-2")

    restored = await service.rollback(second.id, approver="user-1")
    assert restored.id == first.id
    assert restored.alias_role == "champion"
    assert restored.status == "prod"


async def test_rollback_without_a_target_fails() -> None:
    service, _ = _service()
    version = await service.create_version(
        alias="audit-primary", vendor_model_id="v1", provider="anthropic"
    )
    with pytest.raises(ValidationError):
        await service.rollback(version.id, approver="user-1")


async def test_archive_refuses_the_production_champion() -> None:
    service, _ = _service()
    version = await service.create_version(
        alias="audit-primary", vendor_model_id="v1", provider="anthropic"
    )
    await service.record_eval(version.id, eval_run_id="eval-1", eval_scores=_PASSING_SCORES)
    promoted = await service.promote(version.id, approver="user-1")
    with pytest.raises(ValidationError):
        await service.archive(promoted.id)


async def test_canary_resolve_is_deterministic_per_key() -> None:
    """The same traffic key always resolves to the same version — a canary engagement stays on
    the challenger instead of flipping between models run to run."""
    service, repository = _service()
    champion = await service.create_version(
        alias="audit-primary", vendor_model_id="v1", provider="anthropic"
    )
    await service.record_eval(champion.id, eval_run_id="eval-1", eval_scores=_PASSING_SCORES)
    await service.promote(champion.id, approver="user-1")
    challenger = await service.create_version(
        alias="audit-primary", vendor_model_id="v2", provider="anthropic"
    )
    stored = next(v for v in repository.versions if v.id == challenger.id)
    await repository.update(
        LlmModelVersion(**{**stored.__dict__, "status": "staging", "traffic_share": 100})
    )
    first = await service.resolve("audit-primary", traffic_key="engagement-1")
    second = await service.resolve("audit-primary", traffic_key="engagement-1")
    assert first is not None and second is not None
    assert first.id == second.id == challenger.id


async def test_resolve_returns_champion_when_no_canary_takes_traffic() -> None:
    service, _ = _service()
    champion = await service.create_version(
        alias="audit-primary", vendor_model_id="v1", provider="anthropic"
    )
    await service.record_eval(champion.id, eval_run_id="eval-1", eval_scores=_PASSING_SCORES)
    await service.promote(champion.id, approver="user-1")
    resolved = await service.resolve("audit-primary", traffic_key="engagement-1")
    assert resolved is not None
    assert resolved.id == champion.id


async def test_resolve_returns_none_without_a_champion() -> None:
    service, _ = _service()
    assert await service.resolve("audit-primary", traffic_key="engagement-1") is None


async def test_set_traffic_share_refuses_champions_and_bad_values() -> None:
    service, _ = _service()
    version = await service.create_version(
        alias="audit-primary", vendor_model_id="v1", provider="anthropic"
    )
    with pytest.raises(ValidationError):
        await service.set_traffic_share(version.id, traffic_share=101)
    await service.record_eval(version.id, eval_run_id="eval-1", eval_scores=_PASSING_SCORES)
    promoted = await service.promote(version.id, approver="user-1")
    with pytest.raises(ValidationError):
        await service.set_traffic_share(promoted.id, traffic_share=5)


async def test_staging_requires_an_eval_run_and_gates_traffic() -> None:
    """A dev version cannot take traffic and cannot stage unmeasured — only a measured
    candidate may serve, even in shadow-adjacent staging."""
    service, _ = _service()
    version = await service.create_version(
        alias="audit-primary", vendor_model_id="v2", provider="anthropic"
    )
    with pytest.raises(ValidationError):
        await service.advance_to_staging(version.id)
    with pytest.raises(ValidationError):
        await service.set_traffic_share(version.id, traffic_share=5)
    await service.record_eval(version.id, eval_run_id="eval-1", eval_scores=_PASSING_SCORES)
    staged = await service.advance_to_staging(version.id)
    assert staged.status == "staging"
    shared = await service.set_traffic_share(staged.id, traffic_share=5)
    assert shared.traffic_share == 5
