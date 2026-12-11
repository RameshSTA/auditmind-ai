"""Per-engagement AI configuration (Wave 2, item 6).

The user chooses, per engagement: model (primary/fast aliases), retrieval
depth (top_k), guardrail strictness, temperature, and a daily spend limit.
The service owns validation (model aliases must exist in the gateway config,
top_k 1-20, temperature 0-2, strictness standard/strict, budget positive
when set — the migration's CHECK constraints enforce the same bounds at the
database level, so a bad row can never be written by any path) and the
eval-re-run contract: **any actual change sets ``eval_pending``**, so the
published evaluation numbers are never silently stale — the standing-eval
run endpoint clears the flag (``mark_eval_completed``) when the re-run
lands, recording that run's id.

A missing row is not an error: the engagement runs on the safe defaults
(``AiConfig.defaults``) until the user changes a setting.
"""

from __future__ import annotations

import dataclasses

from agent_orchestrator.domain.entities import AiConfig
from agent_orchestrator.domain.ports import AiConfigRepository
from agent_orchestrator.shared.errors import ValidationError
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)

_TOP_K_MIN = 1
_TOP_K_MAX = 20
_TEMPERATURE_MIN = 0.0
_TEMPERATURE_MAX = 2.0
_VALID_STRICTNESS = ("standard", "strict")
_VALID_RESIDENCY = ("standard", "au-only")


class AiConfigService:
    """Reads and writes one engagement's AI settings."""

    def __init__(
        self,
        *,
        repository: AiConfigRepository,
        valid_models: frozenset[str],
    ) -> None:
        self._repository = repository
        self._valid_models = valid_models

    async def get_config(self, engagement_id: str) -> AiConfig:
        stored = await self._repository.get_by_engagement(engagement_id)
        return stored if stored is not None else AiConfig.defaults(engagement_id)

    def _validate_model(self, alias: str, *, field: str) -> None:
        if not alias or alias not in self._valid_models:
            raise ValidationError(
                f"{field} must be a model alias from the gateway config "
                f"({', '.join(sorted(self._valid_models)) or 'none configured'}); "
                f"got {alias!r}."
            )

    async def update_config(
        self,
        engagement_id: str,
        *,
        model_primary: str | None = None,
        model_fast: str | None = None,
        top_k: int | None = None,
        guardrail_strictness: str | None = None,
        temperature: float | None = None,
        daily_budget_usd: float | None = None,
        clear_daily_budget_usd: bool = False,
        model_rag: str | None = None,
        model_orchestration: str | None = None,
        model_classification: str | None = None,
        model_adjudication: str | None = None,
        model_report: str | None = None,
        clear_task_models: bool = False,
        data_residency: str | None = None,
    ) -> AiConfig:
        """Applies the provided fields (``None`` = leave unchanged) and
        persists. ``clear_daily_budget_usd`` removes the spend limit
        (``None`` alone cannot express "clear" vs "leave unchanged"). Any
        actual change marks the evaluation as pending a re-run; a no-op
        update (same values) does not."""
        current = await self.get_config(engagement_id)
        if model_primary is not None:
            self._validate_model(model_primary, field="model_primary")
        if model_fast is not None:
            self._validate_model(model_fast, field="model_fast")
        if top_k is not None and not (_TOP_K_MIN <= top_k <= _TOP_K_MAX):
            raise ValidationError(
                f"top_k must be between {_TOP_K_MIN} and {_TOP_K_MAX}; got {top_k}."
            )
        if guardrail_strictness is not None and guardrail_strictness not in _VALID_STRICTNESS:
            raise ValidationError(
                "guardrail_strictness must be 'standard' or 'strict'; "
                f"got {guardrail_strictness!r}."
            )
        if temperature is not None and not (_TEMPERATURE_MIN <= temperature <= _TEMPERATURE_MAX):
            raise ValidationError(
                f"temperature must be between {_TEMPERATURE_MIN} and "
                f"{_TEMPERATURE_MAX}; got {temperature}."
            )
        if daily_budget_usd is not None and daily_budget_usd <= 0:
            raise ValidationError(
                f"daily_budget_usd must be positive when set; got {daily_budget_usd}."
            )
        task_models = {
            "model_rag": model_rag,
            "model_orchestration": model_orchestration,
            "model_classification": model_classification,
            "model_adjudication": model_adjudication,
            "model_report": model_report,
        }
        for field, alias in task_models.items():
            if alias is not None:
                self._validate_model(alias, field=field)
        if data_residency is not None and data_residency not in _VALID_RESIDENCY:
            raise ValidationError(
                "data_residency must be 'standard' or 'au-only'; " f"got {data_residency!r}."
            )
        updated = dataclasses.replace(
            current,
            model_primary=model_primary if model_primary is not None else current.model_primary,
            model_fast=model_fast if model_fast is not None else current.model_fast,
            top_k=top_k if top_k is not None else current.top_k,
            guardrail_strictness=(
                guardrail_strictness
                if guardrail_strictness is not None
                else current.guardrail_strictness
            ),
            temperature=temperature if temperature is not None else current.temperature,
            daily_budget_usd=(
                None
                if clear_daily_budget_usd
                else (
                    daily_budget_usd if daily_budget_usd is not None else current.daily_budget_usd
                )
            ),
            model_rag=(
                None
                if clear_task_models
                else (model_rag if model_rag is not None else current.model_rag)
            ),
            model_orchestration=(
                None
                if clear_task_models
                else (
                    model_orchestration
                    if model_orchestration is not None
                    else current.model_orchestration
                )
            ),
            model_classification=(
                None
                if clear_task_models
                else (
                    model_classification
                    if model_classification is not None
                    else current.model_classification
                )
            ),
            model_adjudication=(
                None
                if clear_task_models
                else (
                    model_adjudication
                    if model_adjudication is not None
                    else current.model_adjudication
                )
            ),
            model_report=(
                None
                if clear_task_models
                else (model_report if model_report is not None else current.model_report)
            ),
            data_residency=(
                data_residency if data_residency is not None else current.data_residency
            ),
        )
        changed = updated != current
        if changed:
            updated = dataclasses.replace(updated, eval_pending=True)
            logger.info(
                "ai_config_changed",
                engagement_id=engagement_id,
                eval_pending=True,
            )
        return await self._repository.upsert(updated)

    async def mark_eval_completed(self, engagement_id: str, run_id: str) -> AiConfig | None:
        """Clears ``eval_pending`` after a standing-eval run completes and
        records that run — the UI then shows numbers measured under the
        current settings. A no-op (``None``) when the engagement has no
        stored config row: defaults need no flag to clear."""
        stored = await self._repository.get_by_engagement(engagement_id)
        if stored is None:
            return None
        return await self._repository.upsert(
            dataclasses.replace(stored, eval_pending=False, last_eval_run_id=run_id)
        )
