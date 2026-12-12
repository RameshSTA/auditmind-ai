"""Anomaly verbalisation and Ray messages routes (split from main.py)."""

from __future__ import annotations

from fastapi import Depends, FastAPI

from agent_orchestrator.application.llm_usage import UsageLedger
from agent_orchestrator.application.ray_chat_service import RayChatService
from agent_orchestrator.application.usage_service import UsageService
from agent_orchestrator.application.verbalisation_service import (
    VerbalisationDriver,
    VerbaliseAnomalyExplanationService,
)
from agent_orchestrator.infrastructure.repositories import (
    PostgresKillSwitchRepository,
    PostgresMessageRepository,
    PostgresRunRepository,
)
from agent_orchestrator.interface.dependencies import (
    get_current_db_user_id,
    get_kill_switch_repository,
    get_message_repository,
    get_ray_chat_service,
    get_request_usage_ledger,
    get_run_repository,
    get_usage_service,
    get_verbalisation_service,
    require_body_engagement_member,
    require_engagement_member,
)
from agent_orchestrator.interface.schemas import (
    MessageResponse,
    RayMessageProvenanceResponse,
    ResolveCheckpointRequest,
    SendMessageRequest,
    VerbaliseAnomalyExplanationRequest,
    VerbaliseAnomalyExplanationResponse,
)
from agent_orchestrator.route_roles import (  # noqa: E501
    _CAN_RESOLVE_HITL,
    _CAN_START_RUNS,
)
from agent_orchestrator.shared.errors import (
    KillSwitchActiveError,
    NotFoundError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def register_ray_routes(app: FastAPI) -> None:
    @app.post("/v1/verbalise/anomaly-explanation", tags=["verbalisation"])
    async def verbalise_anomaly_explanation(
        body: VerbaliseAnomalyExplanationRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_body_engagement_member(*_CAN_START_RUNS)),
        verbalisation_service: VerbaliseAnomalyExplanationService = Depends(
            get_verbalisation_service
        ),
        usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
        usage_service: UsageService = Depends(get_usage_service),
        kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    ) -> VerbaliseAnomalyExplanationResponse:
        """Verbalises one anomaly's engine-produced drivers through the
        governed router (``audit-primary``) — the endpoint apps/api's
        gateway leg POSTs to. The model only ever sees the drivers and
        numbers the caller supplies; a reply citing a driver the engine
        did not produce, an empty reply, or an ``ABSTAIN`` reply comes back
        as an abstention (``text=None`` with the reason), never as a
        verbalisation — the caller falls back to the deterministic
        verbalisation. The kill-switch halts the call like any other LLM
        call. The call's usage is flushed to the ledger afterwards —
        best-effort, never failing the verbalisation itself."""
        if await kill_switch.is_active():
            raise KillSwitchActiveError(
                "The kill-switch is active: verbalisations are halted by an admin."
            )
        result = await verbalisation_service.verbalise(
            engagement_id=body.engagement_id,
            anomaly_id=body.anomaly_id,
            summary=body.summary,
            drivers=[
                VerbalisationDriver(
                    driver_id=d.driver_id,
                    label=d.label,
                    text=d.text,
                    evidence=dict(d.evidence),
                )
                for d in body.drivers
            ],
            numbers=dict(body.numbers),
        )
        await usage_service.flush(usage_ledger, engagement_id=body.engagement_id, user_id=user_id)
        return VerbaliseAnomalyExplanationResponse(
            text=result.text,
            model_alias=result.model_alias,
            model_used=result.model_used,
            prompt_version=result.prompt_version,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cost_usd=result.cost_usd,
            abstained=result.abstained,
            abstention_reason=result.abstention_reason,
            cited_driver_ids=list(result.cited_driver_ids),
            offending_driver_ids=list(result.offending_driver_ids),
            offending_numbers=list(result.offending_numbers),
        )

    @app.post("/v1/engagements/{engagement_id}/ray/messages", tags=["ray"], status_code=201)
    async def send_ray_message(
        engagement_id: str,
        body: SendMessageRequest,
        user_id: str = Depends(get_current_db_user_id),
        # Same role gate as starting a run directly (`_CAN_START_RUNS`): a chat message may itself
        # trigger a real investigation or a data-mutating direct action (import transactions, run
        # a scan, generate a report, ...), so it needs the same authoring rights, not the broader
        # "any member" a read-only question alone would technically need. CAE cannot chat under
        # this rule — a deliberate restriction, not an oversight.
        _membership: str = Depends(require_engagement_member(*_CAN_START_RUNS)),
        ray_chat_service: RayChatService = Depends(get_ray_chat_service),
        usage_ledger: UsageLedger = Depends(get_request_usage_ledger),
        usage_service: UsageService = Depends(get_usage_service),
        kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    ) -> list[MessageResponse]:
        """Sends one chat turn to Ray — answers directly, invokes a direct action, or hands
        off to a real investigation, per ``RayChatService.send_message``'s routing. The
        turn's LLM calls (router + any graph nodes an investigation hand-off ran) are flushed
        to the persisted usage ledger afterwards — best-effort, never failing the turn.
        ``page_context`` (optional) tells the router which workspace page the user is looking
        at; it is UI-generated context for this turn only, never stored."""
        if await kill_switch.is_active():
            raise KillSwitchActiveError("The kill-switch is active: Ray is halted by an admin.")
        messages = await ray_chat_service.send_message(
            engagement_id=engagement_id,
            user_id=user_id,
            content=body.content,
            page_context=body.page_context,
        )
        await usage_service.flush(usage_ledger, engagement_id=engagement_id, user_id=user_id)
        return [MessageResponse.from_entity(m) for m in messages]

    @app.get("/v1/engagements/{engagement_id}/ray/messages", tags=["ray"])
    async def list_ray_messages(
        engagement_id: str,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member()),
        ray_chat_service: RayChatService = Depends(get_ray_chat_service),
    ) -> list[MessageResponse]:
        """The calling user's own private thread for this engagement — RLS (``user_id =
        current_setting(...)``) means this is never another teammate's conversation."""
        messages = await ray_chat_service.list_messages(
            engagement_id=engagement_id, user_id=user_id
        )
        return [MessageResponse.from_entity(m) for m in messages]

    @app.get(
        "/v1/engagements/{engagement_id}/ray/messages/{message_id}/provenance",
        tags=["ray"],
    )
    async def get_ray_message_provenance(
        engagement_id: str,
        message_id: str,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member()),
        message_repository: PostgresMessageRepository = Depends(get_message_repository),
        run_repository: PostgresRunRepository = Depends(get_run_repository),
    ) -> RayMessageProvenanceResponse:
        """How one Ray message was produced: the model and router prompt that
        made it (persisted on the message since Commit 2), the guardrail
        outcome for the turn, and — for a run-reference message — the
        investigation run it points at, with its status and the path to that
        run's full provenance. A message is private to its own user: another
        user's message 404s here, exactly as the message list never shows
        it."""
        message = await message_repository.get_message(message_id)
        if message is None or message.engagement_id != engagement_id or message.user_id != user_id:
            raise NotFoundError(f"No Ray message {message_id} on engagement {engagement_id}.")
        metadata = message.metadata or {}
        run_id = message.run_id
        run_status: str | None = None
        run_provenance_path: str | None = None
        if run_id is not None:
            run = await run_repository.get_run(run_id)
            if run is not None and run.engagement_id == engagement_id:
                run_status = run.status.value
                run_provenance_path = (
                    f"/v1/engagements/{engagement_id}/agent-runs/{run_id}/provenance"
                )
        return RayMessageProvenanceResponse(
            message_id=message.id,
            engagement_id=message.engagement_id,
            user_id=message.user_id,
            role=message.role.value,
            message_type=message.message_type.value,
            content=message.content,
            created_at=message.created_at,
            model=metadata.get("model") if isinstance(metadata.get("model"), str) else None,
            router_prompt=(
                metadata.get("router_prompt")
                if isinstance(metadata.get("router_prompt"), str)
                else None
            ),
            guardrail=(
                metadata.get("guardrail") if isinstance(metadata.get("guardrail"), str) else None
            ),
            pii_redacted=bool(metadata.get("pii_redacted", False)),
            run_id=run_id,
            run_status=run_status,
            run_provenance_path=run_provenance_path,
        )

    @app.post(
        "/v1/engagements/{engagement_id}/ray/messages/{message_id}/resolve",
        tags=["ray"],
    )
    async def resolve_ray_checkpoint(
        engagement_id: str,
        message_id: str,
        body: ResolveCheckpointRequest,
        user_id: str = Depends(get_current_db_user_id),
        _membership: str = Depends(require_engagement_member(*_CAN_RESOLVE_HITL)),
        ray_chat_service: RayChatService = Depends(get_ray_chat_service),
        kill_switch: PostgresKillSwitchRepository = Depends(get_kill_switch_repository),
    ) -> MessageResponse:
        """Resolves the HITL checkpoint an earlier chat message handed off to — the same
        governance act (and the same role gate) as the standalone HITL resolve endpoint above,
        reached from the chat thread instead of a separate run-detail view."""
        if await kill_switch.is_active():
            raise KillSwitchActiveError(
                "The kill-switch is active: resuming agent work is halted by an admin."
            )
        resolution = await ray_chat_service.resolve_checkpoint(
            engagement_id=engagement_id,
            user_id=user_id,
            message_id=message_id,
            decision=body.decision,
            reason=body.reason,
        )
        return MessageResponse.from_entity(resolution)
