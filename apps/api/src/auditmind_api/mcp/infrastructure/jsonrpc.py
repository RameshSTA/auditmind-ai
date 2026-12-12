"""JSON-RPC 2.0 dispatch for the built-in MCP servers (Wave 5).

This is the MCP wire layer: one FastAPI route per server accepts a
JSON-RPC 2.0 request and this dispatcher answers it, using the MCP
Python SDK's own *types* (``mcp.types.Tool``, ``TextContent``,
``CallToolResult``) for every payload it returns — so what a client
sees is the SDK's serialization of the spec, not a hand-invented shape.
The transport is Streamable HTTP: a client POSTs a request and gets a
JSON-RPC response back. Server-initiated streams (SSE on GET) are not
supported in v1 — the route returns 405 for GET, and this is documented
on the route rather than silently half-implemented.

Protocol versions accepted: ``2025-03-26`` and ``2025-06-18`` (the
two versions the installed SDK 1.30.0 speaks). Anything else is a
``-32602`` invalid-params error on ``initialize``.

AuthN/authZ live on the FastAPI route (the dispatcher never sees an
unauthenticated request): the caller id and engagement id arrive as
arguments, and every tool call the dispatcher makes flows through
``McpService.call_tool`` — the same choke point as the REST endpoints —
so the call log and the audit trail see MCP-client calls exactly like
REST calls.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import CallToolResult, TextContent, Tool

from auditmind_api.mcp.application import registry
from auditmind_api.mcp.application.services import McpService
from auditmind_api.mcp.domain.entities import BUILTIN_SERVER_NAMES
from auditmind_api.shared.errors import NotFoundError, ValidationError

# JSON-RPC 2.0 error codes (the spec's own numbers — never invented).
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2025-06-18")
LATEST_PROTOCOL_VERSION = "2025-06-18"

_SERVER_INFO = {"name": "auditmind", "version": "0.1.0"}


class McpJsonRpcDispatcher:
    """Dispatches one JSON-RPC request for one built-in server."""

    def __init__(self, *, service: McpService, server_name: str) -> None:
        if server_name not in BUILTIN_SERVER_NAMES:
            raise NotFoundError(f"Unknown MCP server: {server_name}")
        self._service = service
        self._server_name = server_name

    async def handle(
        self,
        request: dict[str, Any],
        *,
        engagement_id: str,
        caller_id: str,
    ) -> dict[str, Any] | None:
        """Handle one decoded JSON-RPC request.

        Returns the response object, or ``None`` for a notification (a
        request with no ``id`` gets no response, per JSON-RPC 2.0).
        """
        request_id = request.get("id")
        is_notification = "id" not in request
        if request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return self._error(request_id, INVALID_REQUEST, "Invalid Request")
        method = request["method"]
        params = request.get("params") or {}
        if not isinstance(params, dict):
            return self._error(request_id, INVALID_PARAMS, "params must be an object")
        try:
            result = await self._dispatch(
                method, params, engagement_id=engagement_id, caller_id=caller_id
            )
        except _MethodNotFound as exc:
            return self._error(request_id, METHOD_NOT_FOUND, str(exc))
        except (NotFoundError, ValidationError) as exc:
            return self._error(request_id, INVALID_PARAMS, str(exc))
        except Exception as exc:  # noqa: BLE001 — mapped to -32603, never leaked raw
            return self._error(request_id, INTERNAL_ERROR, f"Internal error: {exc}")
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    async def _dispatch(
        self,
        method: str,
        params: dict[str, Any],
        *,
        engagement_id: str,
        caller_id: str,
    ) -> dict[str, Any]:
        match method:
            case "initialize":
                return self._initialize(params)
            case "ping":
                return {}
            case "notifications/initialized":
                return {}
            case "tools/list":
                return {
                    "tools": [
                        Tool(
                            name=tool.name,
                            description=tool.description,
                            inputSchema=tool.input_schema,
                        ).model_dump(by_alias=True, mode="json")
                        for tool in registry.list_tools(self._server_name)
                    ]
                }
            case "tools/call":
                return await self._call_tool(params, engagement_id, caller_id)
            case "resources/list":
                return {
                    "resources": [
                        {
                            "uri": resource.uri_template,
                            "name": resource.name,
                            "description": resource.description,
                            "mimeType": resource.mime_type,
                        }
                        for resource in registry.RESOURCES_BY_SERVER[self._server_name]
                    ]
                }
            case "resources/templates/list":
                return {
                    "resourceTemplates": [
                        {
                            "uriTemplate": resource.uri_template,
                            "name": resource.name,
                            "description": resource.description,
                            "mimeType": resource.mime_type,
                        }
                        for resource in registry.RESOURCES_BY_SERVER[self._server_name]
                    ]
                }
            case "resources/read":
                return await self._read_resource(params, engagement_id)
            case "prompts/list":
                return {
                    "prompts": [
                        {
                            "name": prompt.name,
                            "description": prompt.description,
                            "arguments": [
                                {
                                    "name": arg["name"],
                                    "required": bool(arg.get("required", False)),
                                }
                                for arg in prompt.arguments
                            ],
                        }
                        for prompt in registry.PROMPTS_BY_SERVER[self._server_name]
                    ]
                }
            case "prompts/get":
                return self._get_prompt(params)
            case _:
                raise _MethodNotFound(method)

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        if requested not in SUPPORTED_PROTOCOL_VERSIONS:
            raise ValidationError(
                f"Unsupported protocol version: {requested}. "
                f"Supported: {', '.join(SUPPORTED_PROTOCOL_VERSIONS)}."
            )
        return {
            "protocolVersion": requested,
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            "serverInfo": {**_SERVER_INFO, "name": f"auditmind-{self._server_name}"},
        }

    async def _call_tool(
        self, params: dict[str, Any], engagement_id: str, caller_id: str
    ) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise ValidationError("tools/call requires a tool name.")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ValidationError("tools/call arguments must be an object.")
        result = await self._service.call_tool(
            server_name=self._server_name,
            tool_name=name,
            arguments=arguments,
            engagement_id=engagement_id,
            caller_id=caller_id,
        )
        call_result = CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result, default=str))],
            isError=False,
        )
        return call_result.model_dump(by_alias=True, mode="json")

    async def _read_resource(self, params: dict[str, Any], engagement_id: str) -> dict[str, Any]:
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise ValidationError("resources/read requires a uri.")
        content = await self._service.read_resource(
            server_name=self._server_name, uri=uri, engagement_id=engagement_id
        )
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(content, default=str),
                }
            ]
        }

    def _get_prompt(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise ValidationError("prompts/get requires a prompt name.")
        prompts = {prompt.name: prompt for prompt in registry.PROMPTS_BY_SERVER[self._server_name]}
        prompt = prompts.get(name)
        if prompt is None:
            raise NotFoundError(f"Unknown prompt: {name}")
        body_template = registry.PROMPT_BODIES.get(name)
        if body_template is None:
            raise NotFoundError(f"Unknown prompt: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ValidationError("prompts/get arguments must be an object.")
        try:
            body = body_template.format(**arguments)
        except KeyError as exc:
            raise ValidationError(f"Missing prompt argument: {exc.args[0]}") from exc
        return {
            "description": prompt.description,
            "messages": [{"role": "user", "content": {"type": "text", "text": body}}],
        }

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }


class _MethodNotFound(Exception):
    """Internal control-flow exception: maps to JSON-RPC -32601."""

    def __init__(self, method: str) -> None:
        super().__init__(f"Method not found: {method}")
        self.method = method
