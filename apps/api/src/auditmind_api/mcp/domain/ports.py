"""Ports (outbound dependencies) of the MCP tool layer context (Wave 5).

A context may depend on another context's *schema* at most, never its
classes — so every cross-context read the MCP servers need is behind a
port defined here, implemented in the composition root
(``composition/mcp_bridges.py``) over parameterised raw SQL. The
external-server transport is likewise a port, so the gateway can be
tested against a fake transport without any network.
"""

from __future__ import annotations

from typing import Any, Protocol

from auditmind_api.mcp.domain.entities import (
    ExternalMcpServer,
    ExternalMcpServerStatus,
    McpCallLogEntry,
)


class AuditTrailRecorder(Protocol):
    """The one thing this context needs from ``audit_trail``: a way to record that something
    happened. Its own minimal protocol, not a shared import — the same reasoning as every other
    context's copy. Every MCP tool call is an event the hash-chained trail must make
    permanently reconstructible: which tool ran, with which arguments, for whom, and whether it
    succeeded, failed, or was refused.
    """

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
    ) -> None: ...


class LedgerReader(Protocol):
    """Read-only access to the engagement's ledger data (``risk`` schema)."""

    async def list_transactions(
        self, *, engagement_id: str, limit: int
    ) -> list[dict[str, Any]]: ...

    async def get_transaction(
        self, *, engagement_id: str, transaction_id: str
    ) -> dict[str, Any] | None: ...

    async def list_anomalies(
        self, *, engagement_id: str, limit: int, severity: str | None = None
    ) -> list[dict[str, Any]]: ...


class DocumentReader(Protocol):
    """Read-only access to ingested documents and chunks (``ingestion`` schema)."""

    async def search_documents(
        self, *, engagement_id: str, query: str, limit: int
    ) -> list[dict[str, Any]]: ...

    async def get_document(
        self, *, engagement_id: str, document_id: str
    ) -> dict[str, Any] | None: ...

    async def get_chunk(self, *, engagement_id: str, chunk_id: str) -> dict[str, Any] | None: ...

    async def list_chunks(
        self, *, engagement_id: str, document_id: str, limit: int
    ) -> list[dict[str, Any]]: ...


class GraphReader(Protocol):
    """Read-only access to the knowledge graph (Postgres-backed in v1)."""

    async def graph_traverse(
        self, *, engagement_id: str, node_id: str, depth: int
    ) -> dict[str, Any]: ...

    async def list_vendors(self, *, engagement_id: str) -> list[dict[str, Any]]: ...


class FindingDraftSink(Protocol):
    """Creates a *draft* finding through the reporting context.

    A draft is not a posting: it enters the existing human sign-off flow
    (HITL) and only becomes audit-ready when a human confirms it. The
    sink never posts, publishes, or sends anything.
    """

    async def propose_finding_draft(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: str,
        created_by: str,
        control_id: str | None = None,
    ) -> str: ...


class ExternalMcpTransport(Protocol):
    """The wire client for an external MCP server (Streamable HTTP).

    Implementations speak real MCP over HTTP — the SDK's
    ``streamablehttp_client`` + ``ClientSession`` in production. The
    gateway never invents a transport of its own.
    """

    async def list_tools(self, *, url: str, headers: dict[str, str]) -> list[dict[str, Any]]: ...

    async def call_tool(
        self,
        *,
        url: str,
        tool_name: str,
        arguments: dict[str, Any],
        headers: dict[str, str],
    ) -> dict[str, Any]: ...


class ExternalMcpServerRepository(Protocol):
    """Persistence for the external-server allow-list."""

    async def add(self, server: ExternalMcpServer) -> ExternalMcpServer: ...

    async def list_all(self) -> list[ExternalMcpServer]: ...

    async def get(self, server_id: str) -> ExternalMcpServer | None: ...

    async def set_status(self, server_id: str, status: ExternalMcpServerStatus) -> None: ...


class McpCallLogRepository(Protocol):
    """Persistence for the MCP call log (append-only)."""

    async def record(self, entry: McpCallLogEntry) -> McpCallLogEntry: ...

    async def list_for_engagement(
        self, *, engagement_id: str, limit: int
    ) -> list[McpCallLogEntry]: ...
