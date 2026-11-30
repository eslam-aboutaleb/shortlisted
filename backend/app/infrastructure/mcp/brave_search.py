"""Brave Search MCP server adapter for discovering remote and local job postings (Issue #4)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.domain.common.errors import PermanentError
from app.infrastructure.mcp.client import McpClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DiscoveredPostingSnippet:
    """A search result snippet discovered via Brave Search MCP."""

    title: str
    company_hint: str
    url: str
    snippet: str
    discovered_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    source_attribution: str = "Brave Search via MCP"
    liveness_verified: bool = False  # Search snippets do NOT prove liveness


class BraveSearchMcpAdapter:
    """Adapter bridging Brave Search MCP server to the discovery engine."""

    def __init__(
        self,
        mcp_client: McpClient,
        tool_name: str = "brave_web_search",
        default_country: str | None = None,
        max_results_quota: int = 20,
    ) -> None:
        self.client = mcp_client
        self.tool_name = tool_name
        self.default_country = default_country
        self.max_results_quota = max_results_quota

    async def search_jobs(
        self,
        query: str,
        *,
        country: str | None = None,
        freshness: str | None = "pw",  # Past week default for active postings
        count: int = 10,
    ) -> list[DiscoveredPostingSnippet]:
        """Query Brave Search MCP for job postings."""
        if count < 1 or self.max_results_quota < 1:
            raise PermanentError("Search result count must be positive")
        bounded_count = min(count, self.max_results_quota, 20)
        args: dict[str, Any] = {
            "query": query,
            "count": bounded_count,
        }
        if country or self.default_country:
            args["country"] = country or self.default_country
        if freshness:
            args["freshness"] = freshness

        logger.info(
            "Executing bounded Brave Search read (count=%d)",
            bounded_count,
        )
        raw_result = await self.client.call_tool(self.tool_name, args, is_read=True)

        return self._normalize_results(raw_result)

    def _normalize_results(self, raw_result: Any) -> list[DiscoveredPostingSnippet]:
        snippets: list[DiscoveredPostingSnippet] = []
        items = []

        if isinstance(raw_result, dict):
            # Check web.results or results
            if "web" in raw_result and isinstance(raw_result["web"], dict):
                items = raw_result["web"].get("results", [])
            elif "results" in raw_result:
                items = raw_result["results"]
            elif "items" in raw_result:
                items = raw_result["items"]
        elif isinstance(raw_result, list):
            items = raw_result

        for item in items:
            if not isinstance(item, dict):
                continue
            title = item.get("title", "").strip()
            url = item.get("url", "").strip()
            snippet = item.get("description", "") or item.get("snippet", "")

            if not title or not url:
                continue

            # Extract simple company hint from domain or title if present
            company_hint = self._extract_company_hint(title, url)

            snippets.append(
                DiscoveredPostingSnippet(
                    title=title,
                    company_hint=company_hint,
                    url=url,
                    snippet=snippet,
                    liveness_verified=False,
                )
            )

        return snippets

    @staticmethod
    def _extract_company_hint(title: str, url: str) -> str:
        if " at " in title:
            return title.split(" at ")[-1].strip()
        if " - " in title:
            parts = title.split(" - ")
            if len(parts) > 1:
                return parts[-1].strip()
        # Fallback to host
        try:
            from urllib.parse import urlparse

            netloc = urlparse(url).netloc
            return netloc.replace("www.", "").split(".")[0].capitalize()
        except Exception:
            return "Unknown Employer"
