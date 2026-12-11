"""Request/response schemas for the MCP tool layer context (Wave 5)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from auditmind_api.mcp.domain.entities import ExternalMcpServer, McpCallLogEntry


class CallToolBody(BaseModel):
    """Arguments for one built-in tool call (validated by the tool's own
    input schema inside the service; unknown arguments are rejected
    there, not here)."""

    arguments: dict[str, Any] = Field(default_factory=dict)


class CallExternalToolBody(BaseModel):
    """Arguments for one external tool call, plus the optional per-call
    bearer token forwarded to the external server. The token is never
    stored — it lives only in this request."""

    arguments: dict[str, Any] = Field(default_factory=dict)
    authorization: str | None = Field(
        default=None,
        description=(
            "Optional bearer token for the external server, forwarded as "
            "the Authorization header for this call only."
        ),
    )


class AddExternalServerBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2000)


class ToolResponse(BaseModel):
    name: str
    server_name: str
    description: str
    input_schema: dict[str, Any]
    requires_approval: bool


class ServerResponse(BaseModel):
    name: str
    description: str
    tools: list[str]


class ExternalServerResponse(BaseModel):
    id: str
    name: str
    url: str
    status: str
    added_by: str
    added_at: str


class CallLogEntryResponse(BaseModel):
    id: str
    server_name: str
    tool_name: str
    engagement_id: str | None
    caller_id: str
    status: str
    duration_ms: int
    arguments: dict[str, Any]
    result_summary: str | None
    error: str | None
    created_at: str | None


def external_server_response(
    server: ExternalMcpServer,
) -> dict[str, Any]:
    return {
        "id": server.id,
        "name": server.name,
        "url": server.url,
        "status": server.status.value,
        "added_by": server.added_by,
        "added_at": server.added_at.isoformat(),
    }


def call_log_response(entry: McpCallLogEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "server_name": entry.server_name,
        "tool_name": entry.tool_name,
        "engagement_id": entry.engagement_id,
        "caller_id": entry.caller_id,
        "status": entry.status.value,
        "duration_ms": entry.duration_ms,
        "arguments": entry.arguments,
        "result_summary": entry.result_summary,
        "error": entry.error,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
    }
