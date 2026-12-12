"""Application service for the MCP tool layer context (Wave 5).

``McpService`` is the single choke point for every MCP tool call —
built-in or external, REST or JSON-RPC. That is deliberate: one place
enforces the three rules that make the layer safe to expose to an LLM
or an outside MCP client:

1. **Only known tools run.** A call to an unknown server or tool is
   refused before any reader is touched.
2. **Writes never execute.** The two approval-gated tools either create
   a *draft* (which the existing human sign-off must confirm) or record
   an approval request and return it pending.
3. **Every call is logged twice.** Once in the MCP call log
   (``mcp.mcp_call_log``) and once in the hash-chained audit trail, so
   a buyer can prove exactly which tool ran, with which arguments, and
   who asked for it.

The external gateway (``call_external_tool``) adds a fourth rule: the
server must be on the allow-list and active, or the call is refused
before any network happens. External credentials are supplied per call
by the caller and never stored.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from auditmind_api.mcp.application import registry
from auditmind_api.mcp.domain.entities import (
    BUILTIN_SERVER_NAMES,
    ExternalMcpServer,
    ExternalMcpServerStatus,
    McpCallLogEntry,
    McpCallStatus,
    McpToolDefinition,
)
from auditmind_api.mcp.domain.ports import (
    AuditTrailRecorder,
    DocumentReader,
    ExternalMcpServerRepository,
    ExternalMcpTransport,
    FindingDraftSink,
    GraphReader,
    LedgerReader,
    McpCallLogRepository,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

# Row caps on tool results — a tool call must never ship an unbounded
# result back to a model or a client.
_DEFAULT_LIMIT = 50
_MAX_LIMIT = 100

# Severities the draft-finding tool accepts (the reporting domain's own
# enum, spelled out here so the MCP boundary validates before the sink).
_SEVERITIES = ("low", "medium", "high", "critical")


class McpService:
    def __init__(
        self,
        *,
        ledger_reader: LedgerReader,
        document_reader: DocumentReader,
        graph_reader: GraphReader,
        finding_draft_sink: FindingDraftSink,
        external_server_repository: ExternalMcpServerRepository,
        call_log_repository: McpCallLogRepository,
        external_transport: ExternalMcpTransport,
        audit_recorder: AuditTrailRecorder,
    ) -> None:
        self._ledger = ledger_reader
        self._documents = document_reader
        self._graph = graph_reader
        self._draft_sink = finding_draft_sink
        self._external_servers = external_server_repository
        self._call_log = call_log_repository
        self._transport = external_transport
        self._audit = audit_recorder

    # -- catalogue ------------------------------------------------------

    def list_servers(self) -> list[dict[str, Any]]:
        """The built-in servers with their tool counts (metadata only)."""
        return [
            {
                "name": name,
                "description": _SERVER_DESCRIPTIONS[name],
                "tools": [tool.name for tool in registry.list_tools(name)],
            }
            for name in BUILTIN_SERVER_NAMES
        ]

    def list_tools(self, server_name: str) -> list[McpToolDefinition]:
        if server_name not in BUILTIN_SERVER_NAMES:
            raise NotFoundError(f"Unknown MCP server: {server_name}")
        return list(registry.list_tools(server_name))

    def get_tool(self, server_name: str, tool_name: str) -> McpToolDefinition:
        tool = registry.get_tool(server_name, tool_name)
        if tool is None:
            raise NotFoundError(f"Unknown MCP tool: {tool_name} on server {server_name}")
        return tool

    # -- built-in tool calls --------------------------------------------

    async def call_tool(
        self,
        *,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        engagement_id: str,
        caller_id: str,
    ) -> dict[str, Any]:
        """Execute one built-in tool call, logging it to the call log and
        the audit trail whether it succeeds, fails, or is refused."""
        started = time.monotonic()
        try:
            tool = self.get_tool(server_name, tool_name)
            result = await self._execute(
                tool=tool,
                arguments=arguments,
                engagement_id=engagement_id,
                caller_id=caller_id,
            )
            await self._log_call(
                server_name=server_name,
                tool_name=tool_name,
                engagement_id=engagement_id,
                caller_id=caller_id,
                status=McpCallStatus.SUCCEEDED,
                duration_ms=int((time.monotonic() - started) * 1000),
                arguments=arguments,
                result_summary=_summarise(result),
            )
            return result
        except Exception as exc:  # noqa: BLE001 — logged, then re-raised
            await self._log_call(
                server_name=server_name,
                tool_name=tool_name,
                engagement_id=engagement_id,
                caller_id=caller_id,
                status=(
                    McpCallStatus.REFUSED
                    if isinstance(exc, NotFoundError | ValidationError)
                    else McpCallStatus.FAILED
                ),
                duration_ms=int((time.monotonic() - started) * 1000),
                arguments=arguments,
                error=str(exc),
            )
            raise

    async def _execute(
        self,
        *,
        tool: McpToolDefinition,
        arguments: dict[str, Any],
        engagement_id: str,
        caller_id: str,
    ) -> dict[str, Any]:
        match tool.name:
            case "list_transactions":
                rows = await self._ledger.list_transactions(
                    engagement_id=engagement_id,
                    limit=_clamp_limit(arguments.get("limit")),
                )
                return {"transactions": rows}
            case "get_transaction":
                row = await self._ledger.get_transaction(
                    engagement_id=engagement_id,
                    transaction_id=_require_str(arguments, "transaction_id"),
                )
                if row is None:
                    raise NotFoundError("Transaction not found.")
                return {"transaction": row}
            case "list_anomalies":
                rows = await self._ledger.list_anomalies(
                    engagement_id=engagement_id,
                    limit=_clamp_limit(arguments.get("limit")),
                    severity=_optional_str(arguments, "severity"),
                )
                return {"anomalies": rows}
            case "propose_finding_draft":
                severity = _require_str(arguments, "severity")
                if severity not in _SEVERITIES:
                    raise ValidationError(f"Unknown severity: {severity}")
                finding_id = await self._draft_sink.propose_finding_draft(
                    engagement_id=engagement_id,
                    title=_require_str(arguments, "title"),
                    description=_require_str(arguments, "description"),
                    severity=severity,
                    created_by=caller_id,
                    control_id=_optional_str(arguments, "control_id"),
                )
                return {
                    "finding_id": finding_id,
                    "status": "draft",
                    "note": (
                        "Draft created. A human auditor must review and sign "
                        "off before this finding becomes audit-ready — nothing "
                        "was posted or published."
                    ),
                }
            case "search_documents":
                rows = await self._documents.search_documents(
                    engagement_id=engagement_id,
                    query=_require_str(arguments, "query"),
                    limit=_clamp_limit(arguments.get("limit")),
                )
                return {"documents": rows}
            case "get_document":
                row = await self._documents.get_document(
                    engagement_id=engagement_id,
                    document_id=_require_str(arguments, "document_id"),
                )
                if row is None:
                    raise NotFoundError("Document not found.")
                return {"document": row}
            case "list_chunks":
                rows = await self._documents.list_chunks(
                    engagement_id=engagement_id,
                    document_id=_require_str(arguments, "document_id"),
                    limit=_clamp_limit(arguments.get("limit")),
                )
                return {"chunks": rows}
            case "graph_traverse":
                return await self._graph.graph_traverse(
                    engagement_id=engagement_id,
                    node_id=_require_str(arguments, "node_id"),
                    depth=_clamp_depth(arguments.get("depth")),
                )
            case "list_vendors":
                rows = await self._graph.list_vendors(engagement_id=engagement_id)
                return {"vendors": rows}
            case "request_write_approval":
                # Approval-gated by construction: the request is recorded
                # and returned pending; the write itself never runs here.
                request_id = str(uuid.uuid4())
                await self._audit.record(
                    engagement_id=engagement_id,
                    actor_id=caller_id,
                    action="mcp.write_approval_requested",
                    subject_type="mcp_write_approval_request",
                    subject_id=request_id,
                    before_state=None,
                    after_state={
                        "action": _require_str(arguments, "action"),
                        "reason": _optional_str(arguments, "reason"),
                        "status": "pending",
                    },
                )
                return {
                    "request_id": request_id,
                    "status": "pending",
                    "note": (
                        "Write-approval request recorded. A human must approve "
                        "it before the requested write can happen."
                    ),
                }
            case _:
                raise NotFoundError(f"Tool not implemented: {tool.name}")

    # -- external gateway -----------------------------------------------

    async def add_external_server(self, *, name: str, url: str, added_by: str) -> ExternalMcpServer:
        if not name.strip():
            raise ValidationError("An external MCP server requires a name.")
        if not url.strip().lower().startswith(("https://", "http://localhost")):
            raise ValidationError(
                "An external MCP server URL must be https " "(http is allowed only for localhost)."
            )
        server = ExternalMcpServer(
            id=str(uuid.uuid4()),
            name=name.strip(),
            url=url.strip(),
            status=ExternalMcpServerStatus.ACTIVE,
            added_by=added_by,
            added_at=datetime.now(),
        )
        return await self._external_servers.add(server)

    async def list_external_servers(self) -> list[ExternalMcpServer]:
        return await self._external_servers.list_all()

    async def disable_external_server(self, server_id: str) -> None:
        server = await self._external_servers.get(server_id)
        if server is None:
            raise NotFoundError(f"Unknown external MCP server: {server_id}")
        await self._external_servers.set_status(server_id, ExternalMcpServerStatus.DISABLED)

    async def call_external_tool(
        self,
        *,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        engagement_id: str,
        caller_id: str,
        authorization: str | None = None,
    ) -> dict[str, Any]:
        """Proxy one tool call to an allow-listed external MCP server.

        Refused before any network happens when the server is unknown or
        disabled. The caller's bearer token (if any) is forwarded as the
        ``Authorization`` header for this call only and is never stored.
        """
        started = time.monotonic()
        server = await self._external_servers.get(server_id)
        if server is None:
            raise NotFoundError(f"Unknown external MCP server: {server_id}")
        if server.status != ExternalMcpServerStatus.ACTIVE:
            await self._log_call(
                server_name=f"external:{server.name}",
                tool_name=tool_name,
                engagement_id=engagement_id,
                caller_id=caller_id,
                status=McpCallStatus.REFUSED,
                duration_ms=int((time.monotonic() - started) * 1000),
                arguments=arguments,
                error=f"External MCP server {server.name} is disabled.",
            )
            raise ValidationError(f"External MCP server {server.name} is disabled.")
        headers: dict[str, str] = {}
        if authorization:
            headers["Authorization"] = authorization
        try:
            result = await self._transport.call_tool(
                url=server.url,
                tool_name=tool_name,
                arguments=arguments,
                headers=headers,
            )
        except Exception as exc:  # noqa: BLE001 — logged, then re-raised
            await self._log_call(
                server_name=f"external:{server.name}",
                tool_name=tool_name,
                engagement_id=engagement_id,
                caller_id=caller_id,
                status=McpCallStatus.FAILED,
                duration_ms=int((time.monotonic() - started) * 1000),
                arguments=arguments,
                error=str(exc),
            )
            raise
        await self._log_call(
            server_name=f"external:{server.name}",
            tool_name=tool_name,
            engagement_id=engagement_id,
            caller_id=caller_id,
            status=McpCallStatus.SUCCEEDED,
            duration_ms=int((time.monotonic() - started) * 1000),
            arguments=arguments,
            result_summary=_summarise(result),
        )
        return result

    async def list_call_log(
        self, *, engagement_id: str, limit: int = _DEFAULT_LIMIT
    ) -> list[McpCallLogEntry]:
        return await self._call_log.list_for_engagement(
            engagement_id=engagement_id, limit=_clamp_limit(limit)
        )

    # -- resources ------------------------------------------------------

    async def read_resource(
        self, *, server_name: str, uri: str, engagement_id: str
    ) -> dict[str, Any]:
        """Read one resource by URI (``resources/read``).

        The URI's scheme must match the server it was asked of — a
        ``ledger://`` URI on the documents server is a 404, not a silent
        cross-server read.
        """
        scheme, _, rest = uri.partition("://")
        if scheme != registry.RESOURCE_SCHEMES.get(server_name) or not rest:
            raise NotFoundError(f"Unknown resource: {uri}")
        kind, _, identifier = rest.partition("/")
        if not identifier:
            raise NotFoundError(f"Unknown resource: {uri}")
        match (server_name, kind):
            case ("ledger", "transactions"):
                row = await self._ledger.get_transaction(
                    engagement_id=engagement_id, transaction_id=identifier
                )
                if row is None:
                    raise NotFoundError(f"Unknown resource: {uri}")
                return {"transaction": row}
            case ("documents", "documents"):
                row = await self._documents.get_document(
                    engagement_id=engagement_id, document_id=identifier
                )
                if row is None:
                    raise NotFoundError(f"Unknown resource: {uri}")
                return {"document": row}
            case ("documents", "chunks"):
                row = await self._documents.get_chunk(
                    engagement_id=engagement_id, chunk_id=identifier
                )
                if row is None:
                    raise NotFoundError(f"Unknown resource: {uri}")
                return {"chunk": row}
            case ("knowledge-graph", "vendors"):
                vendors = await self._graph.list_vendors(engagement_id=engagement_id)
                for vendor in vendors:
                    if str(vendor.get("vendor", "")).lower() == identifier.lower():
                        return {"vendor": vendor}
                raise NotFoundError(f"Unknown resource: {uri}")
            case _:
                raise NotFoundError(f"Unknown resource: {uri}")

    # -- logging ---------------------------------------------------------

    async def _log_call(
        self,
        *,
        server_name: str,
        tool_name: str,
        engagement_id: str | None,
        caller_id: str,
        status: McpCallStatus,
        duration_ms: int,
        arguments: dict[str, Any],
        result_summary: str | None = None,
        error: str | None = None,
    ) -> None:
        entry = McpCallLogEntry(
            id=str(uuid.uuid4()),
            server_name=server_name,
            tool_name=tool_name,
            engagement_id=engagement_id,
            caller_id=caller_id,
            status=status,
            duration_ms=duration_ms,
            arguments=arguments,
            result_summary=result_summary,
            error=error,
            created_at=datetime.now(),
        )
        await self._call_log.record(entry)
        if engagement_id is not None:
            await self._audit.record(
                engagement_id=engagement_id,
                actor_id=caller_id,
                action="mcp.tool_called",
                subject_type="mcp_call",
                subject_id=entry.id,
                before_state=None,
                after_state={
                    "server": server_name,
                    "tool": tool_name,
                    "status": status.value,
                    "duration_ms": duration_ms,
                    "error": error,
                },
            )


_SERVER_DESCRIPTIONS: dict[str, str] = {
    "ledger": "Read access to the engagement ledger (transactions, anomalies).",
    "documents": "Read access to ingested documents and their text chunks.",
    "knowledge-graph": "Read access to the knowledge graph (vendors, traversals).",
}


def _clamp_limit(value: Any) -> int:
    if value is None:
        return _DEFAULT_LIMIT
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_LIMIT
    return max(1, min(_MAX_LIMIT, limit))


def _clamp_depth(value: Any) -> int:
    if value is None:
        return 1
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return 1
    return max(1, min(3, depth))


def _require_str(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"Tool argument {key!r} is required and must be text.")
    return value


def _optional_str(arguments: dict[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"Tool argument {key!r} must be text.")
    return value


def _summarise(result: dict[str, Any]) -> str:
    """A short outcome line for the call log — never the full payload."""
    keys = sorted(result.keys())
    if "finding_id" in result:
        return f"draft finding {result['finding_id']} created"
    if "request_id" in result:
        return f"approval request {result['request_id']} pending"
    return "returned: " + ", ".join(keys) if keys else "returned empty result"
