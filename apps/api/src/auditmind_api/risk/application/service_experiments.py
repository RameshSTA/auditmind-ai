"""Experiments and serving endpoints (split from services.py)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from auditmind_api.risk.application.service_base import (
    RiskServiceBase,
)
from auditmind_api.risk.domain.entities import (
    EndpointStatus,
    ExperimentRun,
    ExperimentStatus,
    ModelEndpoint,
)
from auditmind_api.risk.domain.ports import (
    ExperimentRepository,
    ModelEndpointRepository,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError


class RiskExperimentsMixin(RiskServiceBase):
    def _require_experiments(self) -> ExperimentRepository:
        if self._experiments is None:
            raise NotFoundError("Experiment storage is not configured.")
        return self._experiments

    def _require_endpoints(self) -> ModelEndpointRepository:
        if self._endpoints is None:
            raise NotFoundError("Serving-endpoint storage is not configured.")
        return self._endpoints

    @staticmethod
    def _validate_metrics(metrics: dict[str, object]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for key, value in metrics.items():
            if not isinstance(key, str) or not key.strip():
                raise ValidationError("Metric names must be non-empty strings.")
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValidationError(f"Metric {key!r} must be numeric.")
            cleaned[key] = float(value)
        return cleaned

    async def create_experiment(
        self,
        *,
        engagement_id: str,
        name: str,
        model_name: str,
        model_version_id: str | None,
        params: dict[str, Any],
        metrics: dict[str, Any],
        actor_id: str,
    ) -> ExperimentRun:
        if not name.strip():
            raise ValidationError("An experiment needs a non-empty name.")
        if not model_name.strip():
            raise ValidationError("An experiment needs a non-empty model name.")
        if model_version_id is not None and self._model_versions is not None:
            version = await self._model_versions.get(model_version_id)
            if version is None:
                raise ValidationError(f"Model version {model_version_id!r} not found.")
        now = datetime.now(UTC)
        run = await self._require_experiments().create(
            ExperimentRun(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                name=name.strip(),
                model_name=model_name.strip(),
                model_version_id=model_version_id,
                params=params,
                metrics=self._validate_metrics(metrics),
                status=ExperimentStatus.RUNNING,
                created_by=actor_id,
                created_at=now,
                updated_at=now,
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.experiment_created",
            subject_type="experiment_run",
            subject_id=run.id,
            before_state=None,
            after_state={"name": run.name, "model_name": run.model_name},
        )
        return run

    async def list_experiments(self, engagement_id: str) -> list[ExperimentRun]:
        return await self._require_experiments().list_for_engagement(engagement_id)

    async def get_experiment(self, run_id: str, *, engagement_id: str) -> ExperimentRun:
        run = await self._require_experiments().get(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"Experiment run {run_id!r} not found.")
        return run

    async def log_experiment_metrics(
        self,
        run_id: str,
        *,
        engagement_id: str,
        params: dict[str, Any],
        metrics: dict[str, Any],
        actor_id: str,
    ) -> ExperimentRun:
        run = await self.get_experiment(run_id, engagement_id=engagement_id)
        if run.status is not ExperimentStatus.RUNNING:
            raise ValidationError(
                f"Experiment {run_id!r} is {run.status.value} — metrics can only "
                "be logged to a running experiment."
            )
        updated = await self._require_experiments().log_metrics(
            run_id, params=params, metrics=self._validate_metrics(metrics)
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.experiment_metrics_logged",
            subject_type="experiment_run",
            subject_id=run_id,
            before_state={"metrics": run.metrics},
            after_state={"metrics": updated.metrics},
        )
        return updated

    async def complete_experiment(
        self,
        run_id: str,
        *,
        engagement_id: str,
        status: ExperimentStatus,
        actor_id: str,
    ) -> ExperimentRun:
        run = await self.get_experiment(run_id, engagement_id=engagement_id)
        if run.status is not ExperimentStatus.RUNNING:
            raise ValidationError(f"Experiment {run_id!r} is already {run.status.value}.")
        if status is ExperimentStatus.RUNNING:
            raise ValidationError("An experiment cannot be completed as 'running'.")
        updated = await self._require_experiments().set_status(run_id, status=status)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.experiment_completed",
            subject_type="experiment_run",
            subject_id=run_id,
            before_state={"status": run.status.value},
            after_state={"status": status.value},
        )
        return updated

    # --- serving endpoints ---------------------------------------------------

    async def create_endpoint(
        self,
        *,
        engagement_id: str,
        name: str,
        model_version_id: str,
        actor_id: str,
    ) -> ModelEndpoint:
        if not name.strip():
            raise ValidationError("An endpoint needs a non-empty name.")
        if self._model_versions is not None:
            version = await self._model_versions.get(model_version_id)
            if version is None:
                raise ValidationError(f"Model version {model_version_id!r} not found.")
            if version.is_archived:
                raise ValidationError(
                    f"Model version {model_version_id!r} is archived and cannot be served."
                )
        repo = self._require_endpoints()
        if await repo.get_by_name(engagement_id=engagement_id, name=name.strip()) is not None:
            raise ValidationError(
                f"An endpoint named {name.strip()!r} already exists on this engagement."
            )
        now = datetime.now(UTC)
        endpoint = await repo.create(
            ModelEndpoint(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                name=name.strip(),
                model_version_id=model_version_id,
                status=EndpointStatus.CREATING,
                url=None,
                created_by=actor_id,
                created_at=now,
                updated_at=now,
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.endpoint_created",
            subject_type="model_endpoint",
            subject_id=endpoint.id,
            before_state=None,
            after_state={"name": endpoint.name, "model_version_id": model_version_id},
        )
        return endpoint

    async def list_endpoints(self, engagement_id: str) -> list[ModelEndpoint]:
        return await self._require_endpoints().list_for_engagement(engagement_id)

    async def get_endpoint(self, endpoint_id: str, *, engagement_id: str) -> ModelEndpoint:
        endpoint = await self._require_endpoints().get(endpoint_id)
        if endpoint is None or endpoint.engagement_id != engagement_id:
            raise NotFoundError(f"Model endpoint {endpoint_id!r} not found.")
        return endpoint

    async def set_endpoint_status(
        self,
        endpoint_id: str,
        *,
        engagement_id: str,
        status: EndpointStatus,
        url: str | None,
        actor_id: str,
    ) -> ModelEndpoint:
        endpoint = await self.get_endpoint(endpoint_id, engagement_id=engagement_id)
        allowed: dict[EndpointStatus, set[EndpointStatus]] = {
            EndpointStatus.CREATING: {
                EndpointStatus.ACTIVE,
                EndpointStatus.INACTIVE,
                EndpointStatus.FAILED,
            },
            EndpointStatus.ACTIVE: {EndpointStatus.INACTIVE, EndpointStatus.FAILED},
            EndpointStatus.INACTIVE: {EndpointStatus.ACTIVE, EndpointStatus.FAILED},
            EndpointStatus.FAILED: set(),
        }
        if status not in allowed[endpoint.status]:
            raise ValidationError(
                f"Endpoint cannot move from {endpoint.status.value} to {status.value}."
            )
        if status is EndpointStatus.ACTIVE and not (url or endpoint.url):
            raise ValidationError("An endpoint cannot go active without a deployment URL.")
        updated = await self._require_endpoints().set_status(endpoint_id, status=status, url=url)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.endpoint_status_changed",
            subject_type="model_endpoint",
            subject_id=endpoint_id,
            before_state={"status": endpoint.status.value},
            after_state={"status": status.value, "url": updated.url},
        )
        return updated

    async def delete_endpoint(self, endpoint_id: str, *, engagement_id: str, actor_id: str) -> None:
        endpoint = await self.get_endpoint(endpoint_id, engagement_id=engagement_id)
        if endpoint.status is EndpointStatus.ACTIVE:
            raise ValidationError("An active endpoint cannot be deleted — deactivate it first.")
        await self._require_endpoints().delete(endpoint_id)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.endpoint_deleted",
            subject_type="model_endpoint",
            subject_id=endpoint_id,
            before_state={"name": endpoint.name, "status": endpoint.status.value},
            after_state=None,
        )
