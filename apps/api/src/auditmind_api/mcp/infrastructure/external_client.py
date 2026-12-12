"""The real MCP client transport for external servers (Wave 5).

This speaks genuine MCP over Streamable HTTP using the SDK's own
client (``streamablehttp_client`` + ``ClientSession``) — the gateway
never invents a wire format of its own. Each call opens a fresh
session, initializes, makes the one call, and closes: the gateway is
stateless with respect to external servers, so a failed or slow server
cannot leak a session into the next call.

The transport is deliberately dumb — URL, headers, tool, arguments in;
a plain dict out. Allow-listing, audit logging, and credential handling
all live in ``McpService``; this module only moves bytes.
"""

from __future__ import annotations

from typing import Any

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client


class StreamableHttpExternalMcpTransport:
    """``ExternalMcpTransport`` via the MCP SDK's Streamable HTTP client."""

    async def list_tools(self, *, url: str, headers: dict[str, str]) -> list[dict[str, Any]]:
        async with streamablehttp_client(url, headers=headers or None) as (
            read_stream,
            write_stream,
            _get_session_id,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.list_tools()
                return [tool.model_dump(by_alias=True, mode="json") for tool in result.tools]

    async def call_tool(
        self,
        *,
        url: str,
        tool_name: str,
        arguments: dict[str, Any],
        headers: dict[str, str],
    ) -> dict[str, Any]:
        async with streamablehttp_client(url, headers=headers or None) as (
            read_stream,
            write_stream,
            _get_session_id,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments)
                if result.isError:
                    text = " ".join(block.text for block in result.content if block.type == "text")
                    raise RuntimeError(
                        f"External MCP tool {tool_name} failed: " f"{text or 'unknown error'}"
                    )
                return {
                    "content": [
                        block.model_dump(by_alias=True, mode="json") for block in result.content
                    ]
                }
