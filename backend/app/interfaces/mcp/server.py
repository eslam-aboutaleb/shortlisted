"""MCP server built on the official SDK. Tools are discovered from the facade, so
the client only ever sees tools its grants allow."""

from __future__ import annotations

import json
from typing import Any, Protocol

from mcp import types
from mcp.server.lowlevel import Server

SERVER_NAME = "job-hunting-assistant"


class CapabilityClient(Protocol):
    async def list_tools(self) -> list[dict[str, Any]]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


def build_server(client: CapabilityClient) -> Server:
    server: Server = Server(SERVER_NAME)

    @server.list_tools()  # type: ignore[no-untyped-call,untyped-decorator]
    async def _list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=d["name"],
                title=d["title"],
                description=d["description"],
                inputSchema=d["input_schema"],
                outputSchema=d["output_schema"],
                annotations=types.ToolAnnotations(
                    title=d["title"],
                    readOnlyHint=d["annotations"]["readOnlyHint"],
                    destructiveHint=d["annotations"]["destructiveHint"],
                    idempotentHint=d["annotations"]["idempotentHint"],
                    openWorldHint=d["annotations"]["openWorldHint"],
                ),
            )
            for d in await client.list_tools()
        ]

    # The facade validates arguments and grants on every call, so the SDK's own
    # input validation is disabled to keep one authoritative error contract.
    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def _call_tool(name: str, arguments: dict[str, Any] | None) -> types.CallToolResult:
        envelope = await client.call_tool(name, arguments or {})
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(envelope, default=str))],
            structuredContent=envelope,
            isError=envelope.get("status") == "failed",
        )

    return server
