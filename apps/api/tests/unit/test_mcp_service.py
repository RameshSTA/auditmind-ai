"""Service and JSON-RPC dispatcher tests for the MCP tool layer (Wave 5).

The service runs against fakes: readers return canned rows, the draft
sink records drafts, the external transport returns canned tool
results, and the audit recorder captures events in memory. What is
real here is the service's enforcement — only known tools run, writes
never execute (a draft, or a pending approval request), every call is
logged to the call log *and* the audit trail — and the dispatcher's
JSON-RPC 2.0 behaviour, including its use of the SDK's own types.
"""

from __future__ import annotations

from typing import Any

import pytest

from auditmind_api.mcp.application.services import McpService
from auditmind_api.mcp.domain.entities import (
    ExternalMcpServer,
    ExternalMcpServerStatus,
    McpCallLogEntry,
    McpCallStatus,
)
from auditmind_api.mcp.infrastructure.jsonrpc import McpJsonRpcDispatcher
from auditmind_api.shared.errors import NotFoundError, ValidationError

ENGAGEMENT_ID = "eng-1"
USER_ID = "user-1"


class FakeLedgerReader:
    def __init__(self) -> None:
        self.transactions = [
            {
                "id": "tx-1",
                "amount": "2321.70",
                "currency": "AUD",
                "transaction_date": "2026-11-01",
                "source_system": "xero",
                "raw_payload": {"vendor": "Meridian Supplies"},
            }
        ]

    async def list_transactions(self, *, engagement_id: str, limit: int) -> list[dict[str, Any]]:
        return self.transactions[:limit]

    async def get_transaction(
        self, *, engagement_id: str, transaction_id: str
    ) -> dict[str, Any] | None:
        return next((t for t in self.transactions if t["id"] == transaction_id), None)

    async def list_anomalies(
        self, *, engagement_id: str, limit: int, severity: str | None = None
    ) -> list[dict[str, Any]]:
        return [
            {
                "id": "an-1",
                "transaction_id": "tx-1",
                "anomaly_type": "duplicate",
                "severity": "high",
                "status": "open",
                "details": {},
                "detected_at": "2026-11-02T00:00:00+00:00",
            }
        ]


class FakeDocumentReader:
    async def search_documents(
        self, *, engagement_id: str, query: str, limit: int
    ) -> list[dict[str, Any]]:
        return [
            {
                "id": "doc-1",
                "filename": "invoice.pdf",
                "status": "processed",
                "matching_chunk_id": "c1",
                "excerpt": "Invoice INV-10456",
            }
        ]

    async def get_document(self, *, engagement_id: str, document_id: str) -> dict[str, Any] | None:
        if document_id != "doc-1":
            return None
        return {"id": "doc-1", "filename": "invoice.pdf", "status": "processed"}

    async def get_chunk(self, *, engagement_id: str, chunk_id: str) -> dict[str, Any] | None:
        if chunk_id != "c1":
            return None
        return {"id": "c1", "document_id": "doc-1", "text": "Invoice INV-10456"}

    async def list_chunks(
        self, *, engagement_id: str, document_id: str, limit: int
    ) -> list[dict[str, Any]]:
        return [{"id": "c1", "chunk_index": 0, "text": "Invoice INV-10456"}]


class FakeGraphReader:
    async def graph_traverse(
        self, *, engagement_id: str, node_id: str, depth: int
    ) -> dict[str, Any]:
        return {"node_id": node_id, "nodes": [{"id": node_id, "depth": 0}], "edges": []}

    async def list_vendors(self, *, engagement_id: str) -> list[dict[str, Any]]:
        return [
            {
                "vendor_id": "v-1",
                "vendor": "Meridian Supplies",
                "transaction_count": 2,
                "total_amount": "4643.40",
                "currency": "AUD",
            }
        ]


class FakeDraftSink:
    def __init__(self) -> None:
        self.drafts: list[dict[str, Any]] = []

    async def propose_finding_draft(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: str,
        created_by: str,
        control_id: str | None = None,
    ) -> str:
        self.drafts.append(
            {
                "engagement_id": engagement_id,
                "title": title,
                "description": description,
                "severity": severity,
                "created_by": created_by,
            }
        )
        return "finding-1"


class FakeExternalServerRepository:
    def __init__(self) -> None:
        self.servers: dict[str, ExternalMcpServer] = {}

    async def add(self, server: ExternalMcpServer) -> ExternalMcpServer:
        self.servers[server.id] = server
        return server

    async def list_all(self) -> list[ExternalMcpServer]:
        return list(self.servers.values())

    async def get(self, server_id: str) -> ExternalMcpServer | None:
        return self.servers.get(server_id)

    async def set_status(self, server_id: str, status: ExternalMcpServerStatus) -> None:
        if server_id in self.servers:
            self.servers[server_id].status = status


class FakeCallLogRepository:
    def __init__(self) -> None:
        self.entries: list[McpCallLogEntry] = []

    async def record(self, entry: McpCallLogEntry) -> McpCallLogEntry:
        self.entries.append(entry)
        return entry

    async def list_for_engagement(self, *, engagement_id: str, limit: int) -> list[McpCallLogEntry]:
        return [e for e in self.entries if e.engagement_id == engagement_id][:limit]


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def list_tools(self, *, url: str, headers: dict[str, str]) -> list[dict[str, Any]]:
        return [{"name": "search_files", "description": "Search."}]

    async def call_tool(
        self,
        *,
        url: str,
        tool_name: str,
        arguments: dict[str, Any],
        headers: dict[str, str],
    ) -> dict[str, Any]:
        self.calls.append({"url": url, "tool_name": tool_name, "arguments": arguments})
        return {"content": [{"type": "text", "text": "found 3 files"}]}


class FakeAuditRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, Any] | None,
        after_state: dict[str, Any] | None,
    ) -> None:
        self.events.append({"engagement_id": engagement_id, "actor_id": actor_id, "action": action})


@pytest.fixture
def service() -> (
    tuple[McpService, FakeDraftSink, FakeCallLogRepository, FakeAuditRecorder, FakeTransport]
):
    sink = FakeDraftSink()
    call_log = FakeCallLogRepository()
    audit = FakeAuditRecorder()
    transport = FakeTransport()
    return (
        McpService(
            ledger_reader=FakeLedgerReader(),
            document_reader=FakeDocumentReader(),
            graph_reader=FakeGraphReader(),
            finding_draft_sink=sink,
            external_server_repository=FakeExternalServerRepository(),
            call_log_repository=call_log,
            external_transport=transport,
            audit_recorder=audit,
        ),
        sink,
        call_log,
        audit,
        transport,
    )


async def _call(service: McpService, server: str, tool: str, **args: Any) -> dict[str, Any]:
    return await service.call_tool(
        server_name=server,
        tool_name=tool,
        arguments=args,
        engagement_id=ENGAGEMENT_ID,
        caller_id=USER_ID,
    )


async def test_list_servers_returns_three_builtin_servers(service) -> None:
    mcp, *_ = service
    servers = mcp.list_servers()
    assert [s["name"] for s in servers] == [
        "ledger",
        "documents",
        "knowledge-graph",
    ]
    assert "list_transactions" in servers[0]["tools"]
    assert "search_documents" in servers[1]["tools"]
    assert "graph_traverse" in servers[2]["tools"]


async def test_call_tool_lists_transactions_and_logs_call(service) -> None:
    mcp, _, call_log, audit, _ = service
    result = await _call(mcp, "ledger", "list_transactions", limit=10)
    assert result["transactions"][0]["id"] == "tx-1"
    assert len(call_log.entries) == 1
    entry = call_log.entries[0]
    assert entry.server_name == "ledger"
    assert entry.tool_name == "list_transactions"
    assert entry.status is McpCallStatus.SUCCEEDED
    assert audit.events[-1]["action"] == "mcp.tool_called"


async def test_call_tool_unknown_tool_refused_and_logged(service) -> None:
    mcp, _, call_log, _, _ = service
    with pytest.raises(NotFoundError):
        await _call(mcp, "ledger", "delete_everything")
    assert call_log.entries[0].status is McpCallStatus.REFUSED


async def test_call_tool_unknown_server_refused(service) -> None:
    mcp, *_ = service
    with pytest.raises(NotFoundError):
        await _call(mcp, "billing", "list_transactions")


async def test_get_transaction_missing_is_not_found(service) -> None:
    mcp, *_ = service
    with pytest.raises(NotFoundError):
        await _call(mcp, "ledger", "get_transaction", transaction_id="tx-nope")


async def test_propose_finding_draft_creates_draft_not_posting(service) -> None:
    mcp, sink, _, _, _ = service
    result = await _call(
        mcp,
        "ledger",
        "propose_finding_draft",
        title="Duplicate payment",
        description="Meridian invoice paid twice.",
        severity="high",
    )
    assert result["finding_id"] == "finding-1"
    assert result["status"] == "draft"
    assert "human auditor" in result["note"]
    assert len(sink.drafts) == 1
    assert sink.drafts[0]["severity"] == "high"


async def test_propose_finding_draft_rejects_bad_severity(service) -> None:
    mcp, *_ = service
    with pytest.raises(ValidationError):
        await _call(
            mcp,
            "ledger",
            "propose_finding_draft",
            title="T",
            description="D",
            severity="catastrophic",
        )


async def test_request_write_approval_returns_pending(service) -> None:
    mcp, _, _, audit, _ = service
    result = await _call(
        mcp,
        "knowledge-graph",
        "request_write_approval",
        action="post to Xero",
        reason="Client asked.",
    )
    assert result["status"] == "pending"
    assert result["request_id"]
    assert any(e["action"] == "mcp.write_approval_requested" for e in audit.events)


async def test_read_resource_transaction_and_vendor(service) -> None:
    mcp, *_ = service
    tx = await mcp.read_resource(
        server_name="ledger",
        uri="ledger://transactions/tx-1",
        engagement_id=ENGAGEMENT_ID,
    )
    assert tx["transaction"]["id"] == "tx-1"
    vendor = await mcp.read_resource(
        server_name="knowledge-graph",
        uri="graph://vendors/Meridian Supplies",
        engagement_id=ENGAGEMENT_ID,
    )
    assert vendor["vendor"]["transaction_count"] == 2
    with pytest.raises(NotFoundError):
        await mcp.read_resource(
            server_name="ledger",
            uri="documents://documents/doc-1",
            engagement_id=ENGAGEMENT_ID,
        )
    with pytest.raises(NotFoundError):
        await mcp.read_resource(
            server_name="ledger",
            uri="ledger://transactions/tx-nope",
            engagement_id=ENGAGEMENT_ID,
        )


async def test_external_server_requires_https(service) -> None:
    mcp, *_ = service
    with pytest.raises(ValidationError):
        await mcp.add_external_server(
            name="SharePoint", url="http://sharepoint.example.com/mcp", added_by=USER_ID
        )
    server = await mcp.add_external_server(
        name="SharePoint",
        url="https://sharepoint.example.com/mcp",
        added_by=USER_ID,
    )
    assert server.status is ExternalMcpServerStatus.ACTIVE


async def test_external_call_refused_when_server_disabled(service) -> None:
    mcp, _, call_log, _, transport = service
    server = await mcp.add_external_server(
        name="Drive",
        url="https://drive.example.com/mcp",
        added_by=USER_ID,
    )
    await mcp.disable_external_server(server.id)
    with pytest.raises(ValidationError):
        await mcp.call_external_tool(
            server_id=server.id,
            tool_name="search_files",
            arguments={"query": "invoice"},
            engagement_id=ENGAGEMENT_ID,
            caller_id=USER_ID,
        )
    assert transport.calls == []
    assert call_log.entries[0].status is McpCallStatus.REFUSED


async def test_external_call_proxies_and_logs(service) -> None:
    mcp, _, call_log, _, transport = service
    server = await mcp.add_external_server(
        name="Drive",
        url="https://drive.example.com/mcp",
        added_by=USER_ID,
    )
    result = await mcp.call_external_tool(
        server_id=server.id,
        tool_name="search_files",
        arguments={"query": "invoice"},
        engagement_id=ENGAGEMENT_ID,
        caller_id=USER_ID,
        authorization="Bearer token-1",
    )
    assert result["content"][0]["text"] == "found 3 files"
    assert transport.calls[0]["url"] == "https://drive.example.com/mcp"
    assert call_log.entries[0].server_name == "external:Drive"
    assert call_log.entries[0].status is McpCallStatus.SUCCEEDED


async def test_external_call_unknown_server_is_not_found(service) -> None:
    mcp, *_ = service
    with pytest.raises(NotFoundError):
        await mcp.call_external_tool(
            server_id="nope",
            tool_name="search_files",
            arguments={},
            engagement_id=ENGAGEMENT_ID,
            caller_id=USER_ID,
        )


# -- JSON-RPC dispatcher -------------------------------------------------


async def _rpc(service, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    mcp, *_ = service
    dispatcher = McpJsonRpcDispatcher(service=mcp, server_name="ledger")
    response = await dispatcher.handle(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        engagement_id=ENGAGEMENT_ID,
        caller_id=USER_ID,
    )
    assert response is not None
    return response


async def test_rpc_initialize_echoes_supported_protocol(service) -> None:
    response = await _rpc(
        service,
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    )
    assert response["result"]["protocolVersion"] == "2025-03-26"
    assert response["result"]["serverInfo"]["name"] == "auditmind-ledger"
    assert set(response["result"]["capabilities"]) == {"tools", "resources", "prompts"}


async def test_rpc_initialize_rejects_unknown_protocol(service) -> None:
    response = await _rpc(service, "initialize", {"protocolVersion": "2024-11-05"})
    assert response["error"]["code"] == -32602


async def test_rpc_tools_list_uses_sdk_tool_shape(service) -> None:
    response = await _rpc(service, "tools/list")
    tools = response["result"]["tools"]
    names = [t["name"] for t in tools]
    assert "list_transactions" in names
    assert "propose_finding_draft" in names
    assert tools[0]["inputSchema"]["type"] == "object"


async def test_rpc_tools_call_returns_sdk_call_tool_result(service) -> None:
    response = await _rpc(
        service, "tools/call", {"name": "list_transactions", "arguments": {"limit": 5}}
    )
    content = response["result"]["content"]
    assert content[0]["type"] == "text"
    assert content[0]["text"].startswith('{"transactions":')
    assert response["result"]["isError"] is False


async def test_rpc_unknown_method_is_method_not_found(service) -> None:
    response = await _rpc(service, "sampling/createMessage")
    assert response["error"]["code"] == -32601


async def test_rpc_unknown_tool_is_invalid_params(service) -> None:
    response = await _rpc(service, "tools/call", {"name": "delete_everything", "arguments": {}})
    assert response["error"]["code"] == -32602


async def test_rpc_notification_returns_none(service) -> None:
    mcp, *_ = service
    dispatcher = McpJsonRpcDispatcher(service=mcp, server_name="ledger")
    response = await dispatcher.handle(
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        engagement_id=ENGAGEMENT_ID,
        caller_id=USER_ID,
    )
    assert response is None


async def test_rpc_prompts_get_renders_template(service) -> None:
    response = await _rpc(
        service,
        "prompts/get",
        {"name": "investigate-anomaly", "arguments": {"anomaly_id": "an-1"}},
    )
    message = response["result"]["messages"][0]
    assert message["role"] == "user"
    assert "an-1" in message["content"]["text"]
    assert "list anomalies" in message["content"]["text"]


async def test_rpc_prompts_get_missing_argument_is_invalid_params(service) -> None:
    response = await _rpc(service, "prompts/get", {"name": "investigate-anomaly"})
    assert response["error"]["code"] == -32602
