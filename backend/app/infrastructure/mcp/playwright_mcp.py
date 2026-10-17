"""Disabled evaluation adapter until shared browser ownership can be proved."""

from __future__ import annotations

from typing import Any

from app.domain.common.errors import PermanentError
from app.infrastructure.mcp.client import McpClient


class PlaywrightMcpAdapter:
    def __init__(self, mcp_client: McpClient, session_id: str) -> None:
        self.client = mcp_client
        self.session_id = session_id

    async def navigate(self, url: str) -> dict[str, Any]:
        del url
        raise PermanentError("Playwright MCP shared-session binding is not implemented")

    async def take_screenshot(self) -> str:
        raise PermanentError("Playwright MCP shared-session binding is not implemented")

    async def fill_field(self, selector: str, value: str) -> bool:
        del selector, value
        raise PermanentError("Playwright MCP shared-session binding is not implemented")
