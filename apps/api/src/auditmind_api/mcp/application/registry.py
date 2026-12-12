"""The built-in MCP servers' tool, resource, and prompt catalogue (Wave 5).

This is the single source of truth for what each server exposes: the
JSON-RPC dispatcher, the REST management endpoints, and the frontend
management UI all read from here, so a tool cannot exist on one surface
and not the others. Definitions are data — the *execution* of a tool
lives in ``McpService.call_tool`` and the reader ports it calls.

Read-only first: every tool except the two flagged ``requires_approval``
reads data and returns it. ``propose_finding_draft`` creates a *draft*
finding (never a posting — the existing human sign-off must confirm it
before it becomes audit-ready), and ``request_write_approval`` records
an approval request and returns it pending; neither executes a write.
"""

from __future__ import annotations

from auditmind_api.mcp.domain.entities import (
    McpPromptDefinition,
    McpResourceDefinition,
    McpToolDefinition,
)

# JSON Schema fragments shared by the tools that page a list.
_LIMIT_PROPERTY = {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}

LEDGER_TOOLS: tuple[McpToolDefinition, ...] = (
    McpToolDefinition(
        name="list_transactions",
        server_name="ledger",
        description=(
            "List transactions in the engagement's ledger, most recent first. " "Read-only."
        ),
        input_schema={
            "type": "object",
            "properties": {"limit": _LIMIT_PROPERTY},
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="get_transaction",
        server_name="ledger",
        description="Fetch one transaction by id, with its raw payload. Read-only.",
        input_schema={
            "type": "object",
            "properties": {
                "transaction_id": {"type": "string", "description": "Transaction id (UUID)."}
            },
            "required": ["transaction_id"],
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="list_anomalies",
        server_name="ledger",
        description=(
            "List detected anomalies (duplicate payments, round-dollar, "
            "threshold, vendor-master) for the engagement. Read-only."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "limit": _LIMIT_PROPERTY,
                "severity": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                    "description": "Optional severity filter.",
                },
            },
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="propose_finding_draft",
        server_name="ledger",
        description=(
            "Propose a finding as a DRAFT for a human auditor to review and "
            "sign off. This never posts, publishes, or sends anything — the "
            "draft enters the existing human sign-off flow."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "severity": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "critical"],
                },
                "control_id": {"type": "string"},
            },
            "required": ["title", "description", "severity"],
            "additionalProperties": False,
        },
        requires_approval=True,
    ),
)

DOCUMENTS_TOOLS: tuple[McpToolDefinition, ...] = (
    McpToolDefinition(
        name="search_documents",
        server_name="documents",
        description=(
            "Full-text search over the engagement's ingested documents. "
            "Read-only; returns matching documents with a text excerpt."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": _LIMIT_PROPERTY,
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="get_document",
        server_name="documents",
        description="Fetch one document's metadata by id. Read-only.",
        input_schema={
            "type": "object",
            "properties": {"document_id": {"type": "string", "description": "Document id (UUID)."}},
            "required": ["document_id"],
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="list_chunks",
        server_name="documents",
        description=(
            "List the text chunks of one document, in order, with their "
            "character spans. Read-only."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "document_id": {"type": "string", "description": "Document id (UUID)."},
                "limit": _LIMIT_PROPERTY,
            },
            "required": ["document_id"],
            "additionalProperties": False,
        },
    ),
)

GRAPH_TOOLS: tuple[McpToolDefinition, ...] = (
    McpToolDefinition(
        name="graph_traverse",
        server_name="knowledge-graph",
        description=(
            "Traverse the knowledge graph from one node (document, finding, "
            "vendor, or transaction) to the given depth. Read-only."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "node_id": {"type": "string"},
                "depth": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
            },
            "required": ["node_id"],
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="list_vendors",
        server_name="knowledge-graph",
        description=(
            "List the vendors in the engagement's knowledge graph with their "
            "transaction counts. Read-only."
        ),
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    ),
    McpToolDefinition(
        name="request_write_approval",
        server_name="knowledge-graph",
        description=(
            "Record a request for a human to approve a write (posting, "
            "publishing, or sending). The request is returned pending — this "
            "tool never executes the write itself."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "What is being requested."},
                "reason": {"type": "string"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        requires_approval=True,
    ),
)

# The tool catalogue, keyed by server name.
TOOLS_BY_SERVER: dict[str, tuple[McpToolDefinition, ...]] = {
    "ledger": LEDGER_TOOLS,
    "documents": DOCUMENTS_TOOLS,
    "knowledge-graph": GRAPH_TOOLS,
}

RESOURCES_BY_SERVER: dict[str, tuple[McpResourceDefinition, ...]] = {
    "ledger": (
        McpResourceDefinition(
            uri_template="ledger://transactions/{transaction_id}",
            server_name="ledger",
            name="transaction",
            description="One ledger transaction, as JSON.",
        ),
    ),
    "documents": (
        McpResourceDefinition(
            uri_template="documents://documents/{document_id}",
            server_name="documents",
            name="document",
            description="One ingested document's metadata, as JSON.",
        ),
        McpResourceDefinition(
            uri_template="documents://chunks/{chunk_id}",
            server_name="documents",
            name="chunk",
            description="One text chunk with its span, as JSON.",
        ),
    ),
    "knowledge-graph": (
        McpResourceDefinition(
            uri_template="graph://vendors/{vendor_name}",
            server_name="knowledge-graph",
            name="vendor",
            description="One vendor's graph neighbourhood, as JSON.",
        ),
    ),
}

PROMPTS_BY_SERVER: dict[str, tuple[McpPromptDefinition, ...]] = {
    "ledger": (
        McpPromptDefinition(
            name="investigate-anomaly",
            server_name="ledger",
            description=(
                "Draft an investigation plan for one anomaly, grounded in " "the ledger tools."
            ),
            arguments=({"name": "anomaly_id", "required": True},),
        ),
    ),
    "documents": (
        McpPromptDefinition(
            name="summarise-document",
            server_name="documents",
            description=("Summarise one document from its chunks, citing chunk ids."),
            arguments=({"name": "document_id", "required": True},),
        ),
    ),
    "knowledge-graph": (
        McpPromptDefinition(
            name="trace-vendor-payments",
            server_name="knowledge-graph",
            description="Trace one vendor's payments through the graph.",
            arguments=({"name": "vendor_name", "required": True},),
        ),
    ),
}

# Prompt bodies: a short instruction plus the tool the model should call
# first. These are *templates*, not model output — the model still has to
# call the tools and cite what it finds.
PROMPT_BODIES: dict[str, str] = {
    "investigate-anomaly": (
        "Investigate anomaly {anomaly_id} using the ledger tools: first "
        "list anomalies to confirm it, then fetch the linked transaction "
        "with get_transaction, and ground every claim in a cited span."
    ),
    "summarise-document": (
        "Summarise document {document_id} using the documents tools: list "
        "its chunks with list_chunks and cite the chunk ids you rely on."
    ),
    "trace-vendor-payments": (
        "Trace vendor {vendor_name} through the knowledge graph with "
        "graph_traverse and list_vendors, and report the payment chain "
        "with the evidence for each hop."
    ),
}


# URI scheme per server — the knowledge-graph server's resources live
# under ``graph://``, not ``knowledge-graph://``.
RESOURCE_SCHEMES: dict[str, str] = {
    "ledger": "ledger",
    "documents": "documents",
    "knowledge-graph": "graph",
}


def get_tool(server_name: str, tool_name: str) -> McpToolDefinition | None:
    """Look up one tool definition, or ``None`` if the server/tool is unknown."""
    for tool in TOOLS_BY_SERVER.get(server_name, ()):  # pragma: no branch
        if tool.name == tool_name:
            return tool
    return None


def list_tools(server_name: str) -> tuple[McpToolDefinition, ...]:
    """All tool definitions for one server (empty tuple for an unknown server)."""
    return TOOLS_BY_SERVER.get(server_name, ())
