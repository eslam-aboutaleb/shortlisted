"""MCP server built on the official SDK. Tools are discovered from the facade, so
the client only ever sees tools its grants allow."""

from __future__ import annotations

import json
from typing import Any, Protocol, cast

from mcp import types
from mcp.server.lowlevel import Server

from app.interfaces.mcp.tool_groups import GROUPS, focused_tools

SERVER_NAME = "shortlisted"


class CapabilityClient(Protocol):
    async def list_tools(self) -> list[dict[str, Any]]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


def build_server(client: CapabilityClient, *, tool_group: str = "all") -> Server:
    server: Server = Server(SERVER_NAME)
    focused = tool_group != "all"
    if tool_group not in {*GROUPS, "all"}:
        raise ValueError("Unknown MCP tool group")
    current_group = tool_group
    selector = types.Tool(
        name="select_tool_group",
        description="Switch the visible tool schemas for this task. "
        "Use cv for parsing/editing, search for discovery, apply for browser/form work, "
        "review for application status. Permissions are unchanged.",
        inputSchema={
            "type": "object",
            "properties": {"group": {"enum": [*GROUPS, "all"]}},
            "required": ["group"],
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False),
    )

    describe_tool = types.Tool(
        name="describe_focused_tool",
        description="Read one permitted tool schema in the selected group.",
        inputSchema={
            "type": "object",
            "properties": {"name": {"type": "string", "maxLength": 64}},
            "required": ["name"],
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    call_tool = types.Tool(
        name="call_focused_tool",
        description="Call a selected tool on fixed-catalog hosts. "
        "Backend grants, validation and submission rules still apply.",
        inputSchema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "maxLength": 64},
                "arguments": {"type": "object", "maxProperties": 30},
            },
            "required": ["name", "arguments"],
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False),
    )

    read_tool = call_tool.model_copy(
        update={
            "name": "read_focused_tool",
            "description": "Call a selected read-only tool. Write tools are refused.",
            "annotations": types.ToolAnnotations(readOnlyHint=True, openWorldHint=True),
        }
    )

    async def focused_descriptor(name: str) -> dict[str, Any] | None:
        return next(
            (
                tool
                for tool in focused_tools(await client.list_tools(), current_group)
                if tool["name"] == name
            ),
            None,
        )

    @server.list_tools()  # type: ignore[no-untyped-call,untyped-decorator]
    async def _list_tools() -> list[types.Tool]:
        descriptors = await client.list_tools()
        tools = [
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
            for d in focused_tools(descriptors, current_group)
        ]

        return (
            [selector, describe_tool, read_tool, call_tool, *tools]
            if focused and len(descriptors) > 1
            else tools
        )

    # The facade validates arguments and grants on every call, so the SDK's own
    # input validation is disabled to keep one authoritative error contract.
    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def _call_tool(name: str, arguments: dict[str, Any] | None) -> types.CallToolResult:
        nonlocal current_group
        if focused and name in {"describe_focused_tool", "call_focused_tool", "read_focused_tool"}:
            args = arguments or {}
            target = args.get("name")
            descriptor = await focused_descriptor(target) if isinstance(target, str) else None
            expected = {"name"} if name == "describe_focused_tool" else {"name", "arguments"}
            invalid = set(args) != expected or not isinstance(target, str) or len(target) > 64
            if name in {"call_focused_tool", "read_focused_tool"}:
                payload = args.get("arguments")
                invalid = invalid or not isinstance(payload, dict) or len(payload) > 30
            if invalid:
                envelope = {
                    "status": "failed",
                    "error": {
                        "code": "invalid_arguments",
                        "message": "Invalid focused-tool arguments.",
                    },
                }
            elif descriptor is None:
                envelope = {
                    "status": "failed",
                    "error": {"code": "not_found", "message": "No permitted tool in this group."},
                }
            elif name == "read_focused_tool" and not descriptor["annotations"]["readOnlyHint"]:
                envelope = {
                    "status": "failed",
                    "error": {"code": "forbidden", "message": "This tool is not read-only."},
                }
            elif name == "describe_focused_tool":
                envelope = {
                    "status": "succeeded",
                    "data": {
                        "name": target,
                        "description": descriptor["description"],
                        "input_schema": descriptor["input_schema"],
                    },
                }
            elif not isinstance(args.get("arguments"), dict):
                envelope = {
                    "status": "failed",
                    "error": {
                        "code": "invalid_arguments",
                        "message": "Tool arguments must be an object.",
                    },
                }
            else:
                assert isinstance(target, str)
                envelope = await client.call_tool(target, args["arguments"])
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(envelope))],
                structuredContent=envelope,
                isError=envelope.get("status") == "failed",
            )
        if name == "select_tool_group" and focused:
            args = arguments or {}
            if set(args) != {"group"} or args.get("group") not in {*GROUPS, "all"}:
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text="Choose a known tool group.")],
                    isError=True,
                )
            current_group = args["group"]
            await server.request_context.session.send_tool_list_changed()
            return types.CallToolResult(
                content=[
                    types.TextContent(
                        type="text",
                        text=json.dumps(
                            {
                                "active_group": current_group,
                                "permissions_changed": False,
                                "tools": [
                                    tool["name"]
                                    for tool in focused_tools(
                                        await client.list_tools(), current_group
                                    )
                                ],
                                "next_step": "Use native tools when visible; otherwise "
                                "describe_focused_tool, then read_focused_tool for reads "
                                "or call_focused_tool for writes.",
                            }
                        ),
                    )
                ]
            )
        envelope = await client.call_tool(name, arguments or {})
        if name == "get_capabilities" and focused and envelope.get("status") != "failed":
            data = cast(dict[str, Any], envelope.setdefault("data", {}))
            data.update(
                {
                    "active_group": current_group,
                    "available_groups": [*GROUPS, "all"],
                    "select_group_tool": "select_tool_group",
                }
            )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(envelope, default=str))],
            structuredContent=envelope,
            isError=envelope.get("status") == "failed",
        )

    return server
