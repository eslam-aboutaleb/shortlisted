"""Local stdio launcher: `uv run --project backend python -m app.interfaces.mcp`.

Stdout carries only protocol messages; every log line goes to stderr.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from mcp.server.stdio import stdio_server

from app.interfaces.mcp.api_client import BackendClient
from app.interfaces.mcp.server import build_server


async def _run() -> None:
    client = BackendClient()
    server = build_server(client)
    try:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        await client.aclose()


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    asyncio.run(_run())


if __name__ == "__main__":
    main()
