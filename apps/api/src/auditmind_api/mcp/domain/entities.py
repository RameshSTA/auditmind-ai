"""Domain entities for the MCP tool layer context (Wave 5).

Plain, framework-free dataclasses — this module imports nothing from
SQLAlchemy, FastAPI, or the MCP SDK (domain never depends on
infrastructure). The three built-in servers (``ledger``, ``documents``,
``knowledge-graph``) are defined in code, not in the database: they are
part of the product, and their tool definitions live in
``application/registry.py``. Only the *external* server allow-list and
the call log are stored rows — an external server is a buyer-controlled
configuration choice, and the call log is the audit evidence that every
MCP call happened, whether it came from inside AuditMind or from an
outside MCP client.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class ExternalMcpServerStatus(str, Enum):
    """Allow-list state of an external MCP server."""

    ACTIVE = "active"
    DISABLED = "disabled"


class McpCallStatus(str, Enum):
    """Outcome of one MCP tool call, as recorded in the call log."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUSED = "refused"


# The three built-in servers. A client that asks for anything else gets a
# JSON-RPC "method not found" / unknown-server error, never a guess.
BUILTIN_SERVER_NAMES = ("ledger", "documents", "knowledge-graph")


@dataclass(frozen=True)
class McpToolDefinition:
    """One tool a built-in MCP server exposes.

    ``requires_approval`` marks a write: the tool never executes the
    write itself — it either creates a *draft* that the existing human
    sign-off must approve (``propose_finding_draft``) or records an
    approval request and returns it pending (``request_write_approval``).
    """

    name: str
    server_name: str
    description: str
    input_schema: dict[str, object]
    requires_approval: bool = False


@dataclass(frozen=True)
class McpResourceDefinition:
    """One resource a built-in MCP server exposes (read-only)."""

    uri_template: str
    server_name: str
    name: str
    description: str
    mime_type: str = "application/json"


@dataclass(frozen=True)
class McpPromptDefinition:
    """One prompt template a built-in MCP server exposes."""

    name: str
    server_name: str
    description: str
    arguments: tuple[dict[str, object], ...] = ()


@dataclass
class ExternalMcpServer:
    """One allow-listed external MCP server (a client's SharePoint/Drive).

    The URL is the only connection detail stored. Authentication is
    supplied per call by the caller (a bearer token in the request) and
    is never persisted — storing a client's SharePoint credential would
    make AuditMind a credential store for a system it does not own.
    """

    id: str
    name: str
    url: str
    status: ExternalMcpServerStatus
    added_by: str
    added_at: datetime


@dataclass
class McpCallLogEntry:
    """One recorded MCP tool call — the audit evidence for the gateway.

    ``arguments`` are stored as given (they are the caller's own
    arguments, and the log is engagement-scoped like everything else);
    ``result_summary`` is a short human-readable outcome, never the full
    result payload — a tool can return evidence text that is large, and
    the log's job is to prove the call happened, not to duplicate it.
    """

    id: str
    server_name: str
    tool_name: str
    engagement_id: str | None
    caller_id: str
    status: McpCallStatus
    duration_ms: int
    arguments: dict[str, object] = field(default_factory=dict)
    result_summary: str | None = None
    error: str | None = None
    created_at: datetime | None = None
