"""HTTP routes for the MCP tool layer context (Wave 5).

Three surfaces share one service:

* **Built-in servers** (``/v1/mcp/servers`` and
  ``/v1/engagements/{id}/mcp/...``) — the catalogue, tool calls, and
  the call log. Tool calls need ``CAN_AUTHOR_FINDINGS`` (the draft
  tool creates findings); reads need ``CAN_READ_FINDINGS``.
* **JSON-RPC endpoint** (``POST /v1/mcp/servers/{server}/rpc``) —
  the MCP wire protocol over Streamable HTTP. The engagement comes
  from the ``X-AuditMind-Engagement-Id`` header (an MCP client has no
  path engagement), and membership is re-checked against the database
  for that engagement before the dispatcher runs. ``GET`` on the same
  path is 405: server-initiated streams are not supported in v1.
* **External gateway** (``/v1/mcp/external/...``) — the allow-list and
  proxied calls. Adding or disabling a server is an admin act
  (``require_mcp_admin``); calling through the gateway needs
  ``CAN_AUTHOR_FINDINGS`` on the engagement, and the call is refused
  before any network happens when the server is not allow-listed.

Every tool call — REST or JSON-RPC, built-in or external — flows
through ``McpService.call_tool`` / ``call_external_tool``, so the call
log and the hash-chained audit trail see it exactly once.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from auditmind_api.identity.application.services import IdentityService
from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    get_identity_service,
    require_engagement_member,
)
from auditmind_api.mcp.application.services import McpService
from auditmind_api.mcp.infrastructure.jsonrpc import (
    PARSE_ERROR,
    McpJsonRpcDispatcher,
)
from auditmind_api.mcp.interface.dependencies import (
    McpActor,
    get_mcp_service,
    require_mcp_admin,
    require_mcp_member,
)
from auditmind_api.mcp.interface.schemas import (
    AddExternalServerBody,
    CallExternalToolBody,
    CallLogEntryResponse,
    CallToolBody,
    ExternalServerResponse,
    ServerResponse,
    ToolResponse,
    call_log_response,
    external_server_response,
)
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["mcp"])


@dataclass(frozen=True)
class RpcActor:
    """An authenticated MCP-client caller: who they are, and which
    engagement (from the header) their calls are scoped to."""

    user_id: str
    engagement_id: str


async def _require_rpc_actor(
    engagement_id: str = Header(alias="X-AuditMind-Engagement-Id"),
    db_user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> RpcActor:
    await identity_service.require_membership(user_id=db_user.id, engagement_id=engagement_id)
    return RpcActor(user_id=db_user.id, engagement_id=engagement_id)


@router.get("/v1/mcp/servers", response_model=list[ServerResponse])
async def list_servers(
    actor: McpActor = Depends(require_mcp_member),
    service: McpService = Depends(get_mcp_service),
) -> list[dict[str, object]]:
    return service.list_servers()


@router.get(
    "/v1/engagements/{engagement_id}/mcp/servers/{server_name}/tools",
    response_model=list[ToolResponse],
)
async def list_tools(
    server_name: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: McpService = Depends(get_mcp_service),
) -> list[dict[str, object]]:
    return [
        {
            "name": tool.name,
            "server_name": tool.server_name,
            "description": tool.description,
            "input_schema": tool.input_schema,
            "requires_approval": tool.requires_approval,
        }
        for tool in service.list_tools(server_name)
    ]


@router.post(
    "/v1/engagements/{engagement_id}/mcp/servers/{server_name}/tools/{tool_name}/call",
    status_code=200,
)
async def call_tool(
    engagement_id: str,
    server_name: str,
    tool_name: str,
    body: CallToolBody,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: McpService = Depends(get_mcp_service),
) -> dict[str, object]:
    return await service.call_tool(
        server_name=server_name,
        tool_name=tool_name,
        arguments=body.arguments,
        engagement_id=engagement_id,
        caller_id=membership.user_id,
    )


@router.get(
    "/v1/engagements/{engagement_id}/mcp/call-log",
    response_model=list[CallLogEntryResponse],
)
async def list_call_log(
    engagement_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: McpService = Depends(get_mcp_service),
) -> list[dict[str, object]]:
    entries = await service.list_call_log(engagement_id=engagement_id)
    return [call_log_response(entry) for entry in entries]


@router.post("/v1/mcp/servers/{server_name}/rpc")
async def mcp_rpc(
    server_name: str,
    request: Request,
    actor: RpcActor = Depends(_require_rpc_actor),
    service: McpService = Depends(get_mcp_service),
) -> JSONResponse:
    """One MCP JSON-RPC 2.0 request over Streamable HTTP.

    A malformed JSON body is a ``-32700`` parse error, not a 400 — the
    MCP client speaks JSON-RPC, so errors speak JSON-RPC too. A
    notification (no ``id``) gets 202 with an empty body.
    """
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse(
            status_code=200,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": PARSE_ERROR, "message": "Parse error"},
            },
        )
    if not isinstance(payload, dict):
        return JSONResponse(
            status_code=200,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": PARSE_ERROR,
                    "message": "Parse error: request must be a JSON object",
                },
            },
        )
    dispatcher = McpJsonRpcDispatcher(service=service, server_name=server_name)
    response = await dispatcher.handle(
        payload, engagement_id=actor.engagement_id, caller_id=actor.user_id
    )
    if response is None:
        return JSONResponse(status_code=202, content=None)
    return JSONResponse(status_code=200, content=response)


@router.get("/v1/mcp/servers/{server_name}/rpc", status_code=405)
async def mcp_rpc_get_not_supported(server_name: str) -> dict[str, str]:
    """Server-initiated SSE streams are not supported in v1 — the
    Streamable HTTP endpoint is POST-only. Documented here rather than
    left to FastAPI's default 405, so an MCP client sees why."""
    return {
        "detail": (
            "MCP server-initiated streams are not supported in v1; "
            "use POST with a JSON-RPC request."
        )
    }


@router.get("/v1/mcp/external/servers", response_model=list[ExternalServerResponse])
async def list_external_servers(
    actor: McpActor = Depends(require_mcp_member),
    service: McpService = Depends(get_mcp_service),
) -> list[dict[str, object]]:
    servers = await service.list_external_servers()
    return [external_server_response(server) for server in servers]


@router.post(
    "/v1/mcp/external/servers",
    response_model=ExternalServerResponse,
    status_code=201,
)
async def add_external_server(
    body: AddExternalServerBody,
    actor: McpActor = Depends(require_mcp_admin),
    service: McpService = Depends(get_mcp_service),
) -> dict[str, object]:
    server = await service.add_external_server(name=body.name, url=body.url, added_by=actor.user.id)
    return external_server_response(server)


@router.post("/v1/mcp/external/servers/{server_id}/disable", status_code=200)
async def disable_external_server(
    server_id: str,
    actor: McpActor = Depends(require_mcp_admin),
    service: McpService = Depends(get_mcp_service),
) -> dict[str, str]:
    await service.disable_external_server(server_id)
    return {"status": "disabled"}


@router.post(
    "/v1/engagements/{engagement_id}/mcp/external/{server_id}/tools/{tool_name}/call",
    status_code=200,
)
async def call_external_tool(
    engagement_id: str,
    server_id: str,
    tool_name: str,
    body: CallExternalToolBody,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: McpService = Depends(get_mcp_service),
) -> dict[str, object]:
    return await service.call_external_tool(
        server_id=server_id,
        tool_name=tool_name,
        arguments=body.arguments,
        engagement_id=engagement_id,
        caller_id=membership.user_id,
        authorization=body.authorization,
    )
