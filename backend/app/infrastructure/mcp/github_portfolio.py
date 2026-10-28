"""Read public portfolio evidence from explicitly selected repositories."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.domain.common.errors import PermanentError
from app.infrastructure.mcp.client import McpClient

logger = logging.getLogger(__name__)

# Permitted read-only tools
ALLOWED_READ_TOOLS: frozenset[str] = frozenset(
    {
        "get_file_contents",
        "list_repositories",
        "get_repository",
        "search_repositories",
        "get_readme",
    }
)


@dataclass(frozen=True, slots=True)
class VerifiedPortfolioFact:
    """A verified technical claim extracted directly from a candidate's public repository."""

    repo_full_name: str
    description: str
    primary_language: str
    topics: tuple[str, ...]
    stars: int
    readme_highlights: str
    verified_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    source_attribution: str = "GitHub MCP (Read-Only)"


class GitHubPortfolioMcpAdapter:
    """Read evidence from candidate-selected public repositories."""

    def __init__(
        self,
        mcp_client: McpClient,
        allowed_repos: tuple[str, ...] = (),
    ) -> None:
        self.client = mcp_client
        self.allowed_repos = {r.strip().lower() for r in allowed_repos if r.strip()}

    async def extract_project_evidence(
        self,
        owner: str,
        repo: str,
    ) -> VerifiedPortfolioFact:
        """Fetch repository metadata and README to extract verified project facts."""
        repo_full_name = f"{owner}/{repo}".lower()

        # Enforce repo whitelist if configured
        if repo_full_name not in self.allowed_repos:
            raise PermanentError(
                "Repository is not on the candidate-authorized portfolio whitelist"
            )

        logger.info(
            "Extracting verified portfolio evidence for '%s/%s' via GitHub MCP", owner, repo
        )

        # 1. Fetch repo metadata
        meta = await self.client.call_tool(
            "get_repository",
            {"owner": owner, "repo": repo},
            is_read=True,
        )

        if not isinstance(meta, dict) or meta.get("private") is not False:
            raise PermanentError("Public repository visibility could not be verified")
        if str(meta.get("full_name", "")).casefold() != repo_full_name:
            raise PermanentError("Repository identity could not be verified")
        desc = (meta or {}).get("description", "") or ""
        lang = (meta or {}).get("language", "Unknown") or "Unknown"
        topics = tuple((meta or {}).get("topics", []))
        stars = int((meta or {}).get("stargazers_count", 0))

        # 2. Fetch README content
        readme_highlights = ""
        try:
            readme_data = await self.client.call_tool(
                "get_file_contents",
                {"owner": owner, "repo": repo, "path": "README.md"},
                is_read=True,
            )
            raw_text = ""
            if isinstance(readme_data, dict):
                raw_text = readme_data.get("content", "")
            elif isinstance(readme_data, str):
                raw_text = readme_data
            readme_highlights = raw_text[:500].strip()
        except Exception as e:
            logger.warning("Could not retrieve portfolio README (%s)", type(e).__name__)
            readme_highlights = desc

        return VerifiedPortfolioFact(
            repo_full_name=f"{owner}/{repo}",
            description=desc,
            primary_language=lang,
            topics=topics,
            stars=stars,
            readme_highlights=readme_highlights,
        )
