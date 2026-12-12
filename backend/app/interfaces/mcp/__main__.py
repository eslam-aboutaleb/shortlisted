"""Local stdio launcher: `uv run --project backend python -m app.interfaces.mcp`.

Stdout carries only protocol messages; every log line goes to stderr.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

from mcp.server.lowlevel import NotificationOptions
from mcp.server.stdio import stdio_server

from app.interfaces.mcp.api_client import BackendClient
from app.interfaces.mcp.server import build_server


async def _run() -> None:
    client = BackendClient()
    server = build_server(client, tool_group=os.environ.get("JOB_AGENT_MCP_TOOL_GROUP", "all"))
    try:
        async with stdio_server() as (read, write):
            await server.run(
                read,
                write,
                server.create_initialization_options(
                    notification_options=NotificationOptions(tools_changed=True)
                ),
            )
    finally:
        await client.aclose()


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    asyncio.run(_run())


if __name__ == "__main__":
    main()
