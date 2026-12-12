"""LLM model versions and traffic routes (split from main.py)."""

from __future__ import annotations

from fastapi import Depends, FastAPI

from agent_orchestrator.application.model_registry_service import ModelRegistryService
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_gateway_model_ids,
    get_model_registry_service,
    require_model_manager,
)
from agent_orchestrator.interface.schemas import (
    CreateModelVersionRequest,
    LlmModelVersionResponse,
    PromoteModelVersionRequest,
    RecordModelEvalRequest,
    SetTrafficShareRequest,
)
from agent_orchestrator.shared.auth import AuthenticatedUser
from agent_orchestrator.shared.errors import (
    NotFoundError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def register_models_routes(app: FastAPI) -> None:
    @app.get("/v1/models", tags=["models"])
    async def list_model_versions(
        alias: str | None = None,
        status: str | None = None,
        _user_id: str = Depends(get_current_db_user_id),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> list[LlmModelVersionResponse]:
        """The governed LLM model registry — every pinned version, newest first, optionally
        narrowed by alias or status. ``gateway_match`` is False when a version's pinned vendor
        model id is no longer one of the alias's gateway deployments (registry/gateway drift
        an operator must reconcile). Reads are open to any authenticated user; writes are
        Auditor/ComplianceManager only."""
        versions = await registry_service.list_versions(alias=alias, status=status)
        return [
            LlmModelVersionResponse.from_entity(
                v, gateway_match=v.vendor_model_id in gateway_models.get(v.alias, [])
            )
            for v in versions
        ]

    @app.get("/v1/models/{version_id}", tags=["models"])
    async def get_model_version(
        version_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """One registry version by id."""
        version = await registry_service.get_version(version_id)
        if version is None:
            raise NotFoundError(f"No model version {version_id}.")
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )

    @app.post("/v1/models", tags=["models"], status_code=201)
    async def create_model_version(
        body: CreateModelVersionRequest,
        user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_model_manager),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """Creates a new *dev challenger* version at 0% traffic (shadow). It becomes live only
        via promote, after the eval gate passes and a human approves. The alias must exist in
        the gateway config, so the registry cannot name a model the gateway cannot route."""
        version = await registry_service.create_version(
            alias=body.alias,
            vendor_model_id=body.vendor_model_id,
            provider=body.provider,
            residency=body.residency,
            prompt_version_id=body.prompt_version_id,
            notes=body.notes,
            created_by=user_id,
        )
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )

    @app.post("/v1/models/{version_id}/eval", tags=["models"])
    async def record_model_eval(
        version_id: str,
        body: RecordModelEvalRequest,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_model_manager),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """Attaches a measured eval run to a version — the numbers the promotion gate judges.
        Recording scores never promotes: promotion is a separate, human-approved act."""
        version = await registry_service.record_eval(
            version_id, eval_run_id=body.eval_run_id, eval_scores=dict(body.eval_scores)
        )
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )

    @app.post("/v1/models/{version_id}/stage", tags=["models"])
    async def stage_model_version(
        version_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_model_manager),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """Moves a dev challenger to staging — the state that may take canary traffic. Requires
        a recorded eval run: only measured candidates may serve any traffic."""
        version = await registry_service.advance_to_staging(version_id)
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )

    @app.post("/v1/models/{version_id}/traffic", tags=["models"])
    async def set_model_traffic_share(
        version_id: str,
        body: SetTrafficShareRequest,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_model_manager),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """Moves a challenger through shadow (0%) → canary (5%) → wider rollout. Champions
        always serve 100% and cannot be share-limited."""
        version = await registry_service.set_traffic_share(
            version_id, traffic_share=body.traffic_share
        )
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )

    @app.post("/v1/models/{version_id}/promote", tags=["models"])
    async def promote_model_version(
        version_id: str,
        body: PromoteModelVersionRequest,
        user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_model_manager),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """Makes a version the alias's *prod champion*: the promotion gate first (the held-out
        eval scores must pass every threshold), then the human approver. The previous champion
        is demoted to challenger and recorded as the new champion's rollback target. A version
        that has served before re-promotes without re-gating — that is the rollback path."""
        version = await registry_service.promote(
            version_id, approver=user_id, eval_run_id=body.eval_run_id
        )
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )

    @app.post("/v1/models/{version_id}/archive", tags=["models"])
    async def archive_model_version(
        version_id: str,
        _user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_model_manager),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """Archives a version: it stops serving and can never be promoted again. The production
        champion cannot be archived — promote a replacement first."""
        version = await registry_service.archive(version_id)
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )

    @app.post("/v1/models/{version_id}/rollback", tags=["models"])
    async def rollback_model_version(
        version_id: str,
        user_id: str = Depends(get_current_db_user_id),
        _manager: AuthenticatedUser = Depends(require_model_manager),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """Rollback is promote-the-recorded-target: the version's previous champion becomes
        champion again — one alias update, no redeploy."""
        version = await registry_service.rollback(version_id, approver=user_id)
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )

    @app.get("/v1/models/{alias}/resolve", tags=["models"])
    async def resolve_model_alias(
        alias: str,
        traffic_key: str,
        _user_id: str = Depends(get_current_db_user_id),
        registry_service: ModelRegistryService = Depends(get_model_registry_service),
        gateway_models: dict[str, list[str]] = Depends(get_gateway_model_ids),
    ) -> LlmModelVersionResponse:
        """The version that would serve ``alias`` for ``traffic_key`` — the prod champion, or
        the canary challenger when the key's deterministic bucket falls inside its share.
        404 when the alias has no production champion."""
        version = await registry_service.resolve(alias, traffic_key=traffic_key)
        if version is None:
            raise NotFoundError(f"No production champion for alias {alias}.")
        return LlmModelVersionResponse.from_entity(
            version,
            gateway_match=version.vendor_model_id in gateway_models.get(version.alias, []),
        )
