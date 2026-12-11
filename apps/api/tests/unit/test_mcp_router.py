"""Router wiring tests for the MCP tool layer endpoints — the routes
exist at the right paths, enforce engagement membership + roles,
speak JSON-RPC 2.0 on the wire endpoint, and gate the external-server
allow-list to admins. The service itself is faked; its behaviour is
covered in ``test_mcp_service.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    User,
)
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    get_identity_service,
)
from auditmind_api.mcp.interface.dependencies import get_mcp_service
from auditmind_api.mcp.interface.router import router as mcp_router
from auditmind_api.shared.errors import (
    AuditMindError,
    AuthorizationError,
    NotFoundError,
    auditmind_error_handler,
)

ENGAGEMENT_ID = "eng-1"
USER_ID = "user-1"


class FakeIdentityService:
    def __init__(self, role: EngagementRole = EngagementRole.AUDITOR) -> None:
        self.role = role

    async def require_membership(
        self, *, user_id: str, engagement_id: str, allowed_roles: object = None
    ) -> EngagementMembership:
        if allowed_roles is not None and self.role not in allowed_roles:
            raise AuthorizationError(f"Role {self.role.value} may not perform this action.")
        return EngagementMembership(
            engagement_id=engagement_id,
            user_id=user_id,
            role=self.role,
            granted_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
        )

    async def list_current_user_memberships(self) -> list[EngagementMembership]:
        return [
            EngagementMembership(
                engagement_id=ENGAGEMENT_ID,
                user_id=USER_ID,
                role=self.role,
                granted_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
            )
        ]


async def _fake_db_user() -> User:
    return User(
        id=USER_ID,
        entra_object_id="entra-1",
        display_name="Auditor",
        email="auditor@example.com",
        created_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
    )


class FakeMcpService:
    def __init__(self) -> None:
        self.external_servers: list[dict[str, Any]] = []
        self.disabled: list[str] = []

    def list_servers(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "ledger",
                "description": "Ledger.",
                "tools": ["list_transactions", "propose_finding_draft"],
            },
            {"name": "documents", "description": "Docs.", "tools": ["search_documents"]},
            {
                "name": "knowledge-graph",
                "description": "Graph.",
                "tools": ["graph_traverse"],
            },
        ]

    def list_tools(self, server_name: str) -> list[Any]:
        from auditmind_api.mcp.application import registry

        if server_name not in ("ledger", "documents", "knowledge-graph"):
            raise NotFoundError(f"Unknown MCP server: {server_name}")
        return list(registry.list_tools(server_name))

    async def call_tool(
        self,
        *,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        engagement_id: str,
        caller_id: str,
    ) -> dict[str, Any]:
        if server_name not in ("ledger", "documents", "knowledge-graph"):
            raise NotFoundError(f"Unknown MCP server: {server_name}")
        return {"transactions": [{"id": "tx-1"}]}

    async def list_call_log(self, *, engagement_id: str, limit: int = 50) -> list[Any]:
        return []

    async def list_external_servers(self) -> list[dict[str, Any]]:
        return self.external_servers

    async def add_external_server(self, *, name: str, url: str, added_by: str) -> Any:
        from auditmind_api.mcp.domain.entities import (
            ExternalMcpServer,
            ExternalMcpServerStatus,
        )

        server = ExternalMcpServer(
            id="ext-1",
            name=name,
            url=url,
            status=ExternalMcpServerStatus.ACTIVE,
            added_by=added_by,
            added_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
        )
        self.external_servers.append(server)
        return server

    async def disable_external_server(self, server_id: str) -> None:
        self.disabled.append(server_id)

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
        if server_id != "ext-1":
            raise NotFoundError(f"Unknown external MCP server: {server_id}")
        return {"content": [{"type": "text", "text": "ok"}]}


def _client(role: EngagementRole = EngagementRole.AUDITOR) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)
    app.include_router(mcp_router)
    service = FakeMcpService()
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService(role)
    app.dependency_overrides[get_mcp_service] = lambda: service
    client = TestClient(app, raise_server_exceptions=False)
    client._fake_service = service  # type: ignore[attr-defined]
    return client


def test_list_servers_returns_three_builtin_servers() -> None:
    client = _client()
    response = client.get("/v1/mcp/servers")
    assert response.status_code == 200
    assert [s["name"] for s in response.json()] == [
        "ledger",
        "documents",
        "knowledge-graph",
    ]


def test_list_tools_unknown_server_is_404() -> None:
    client = _client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/mcp/servers/billing/tools")
    assert response.status_code == 404


def test_call_tool_returns_service_result() -> None:
    client = _client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/mcp/servers/ledger/tools/list_transactions/call",
        json={"arguments": {"limit": 5}},
    )
    assert response.status_code == 200
    assert response.json()["transactions"] == [{"id": "tx-1"}]


def test_call_tool_forbidden_for_cae_role() -> None:
    # CAE can read findings but cannot author them — tool calls (which
    # include the draft-finding tool) need CAN_AUTHOR_FINDINGS.
    client = _client(role=EngagementRole.CAE)
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/mcp/servers/ledger/tools/list_transactions/call",
        json={"arguments": {}},
    )
    assert response.status_code == 403


def test_rpc_initialize_and_tools_list() -> None:
    client = _client()
    headers = {"X-AuditMind-Engagement-Id": ENGAGEMENT_ID}
    init = client.post(
        "/v1/mcp/servers/ledger/rpc",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
    )
    assert init.status_code == 200
    assert init.json()["result"]["protocolVersion"] == "2025-06-18"
    tools = client.post(
        "/v1/mcp/servers/ledger/rpc",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    names = [t["name"] for t in tools.json()["result"]["tools"]]
    assert "list_transactions" in names


def test_rpc_malformed_json_is_parse_error() -> None:
    client = _client()
    response = client.post(
        "/v1/mcp/servers/ledger/rpc",
        headers={"X-AuditMind-Engagement-Id": ENGAGEMENT_ID},
        content="{not json",
    )
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32700


def test_rpc_notification_gets_202_empty() -> None:
    client = _client()
    response = client.post(
        "/v1/mcp/servers/ledger/rpc",
        headers={"X-AuditMind-Engagement-Id": ENGAGEMENT_ID},
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert response.status_code == 202


def test_rpc_get_is_405() -> None:
    client = _client()
    response = client.get(
        "/v1/mcp/servers/ledger/rpc",
        headers={"X-AuditMind-Engagement-Id": ENGAGEMENT_ID},
    )
    assert response.status_code == 405


def test_rpc_requires_engagement_header() -> None:
    client = _client()
    response = client.post(
        "/v1/mcp/servers/ledger/rpc",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert response.status_code == 422


def test_add_external_server_requires_admin() -> None:
    client = _client(role=EngagementRole.AUDITOR)
    response = client.post(
        "/v1/mcp/external/servers",
        json={"name": "Drive", "url": "https://drive.example.com/mcp"},
    )
    assert response.status_code == 403


def test_add_and_disable_external_server_as_admin() -> None:
    client = _client(role=EngagementRole.ADMIN)
    created = client.post(
        "/v1/mcp/external/servers",
        json={"name": "Drive", "url": "https://drive.example.com/mcp"},
    )
    assert created.status_code == 201
    assert created.json()["name"] == "Drive"
    assert created.json()["status"] == "active"
    listed = client.get("/v1/mcp/external/servers")
    assert len(listed.json()) == 1
    disabled = client.post("/v1/mcp/external/servers/ext-1/disable")
    assert disabled.status_code == 200
    assert disabled.json() == {"status": "disabled"}


def test_call_external_tool_unknown_server_is_404() -> None:
    client = _client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/mcp/external/nope/tools/search_files/call",
        json={"arguments": {}},
    )
    assert response.status_code == 404


def test_call_log_lists_entries() -> None:
    client = _client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/mcp/call-log")
    assert response.status_code == 200
    assert response.json() == []
