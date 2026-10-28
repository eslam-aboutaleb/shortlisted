"""Model Context Protocol (MCP) and WebMCP infrastructure adapters (Issue #4)."""

from app.infrastructure.mcp.brave_search import (
    BraveSearchMcpAdapter,
    DiscoveredPostingSnippet,
)
from app.infrastructure.mcp.client import (
    CircuitBreaker,
    CircuitBreakerOpenError,
    McpClient,
    McpToolDescription,
)
from app.infrastructure.mcp.github_portfolio import (
    GitHubPortfolioMcpAdapter,
    VerifiedPortfolioFact,
)
from app.infrastructure.mcp.playwright_mcp import PlaywrightMcpAdapter
from app.infrastructure.mcp.webmcp_bridge import (
    DiscoveredWebMcpTool,
    WebMcpEmployerBridge,
)

__all__ = [
    "BraveSearchMcpAdapter",
    "CircuitBreaker",
    "CircuitBreakerOpenError",
    "DiscoveredPostingSnippet",
    "DiscoveredWebMcpTool",
    "GitHubPortfolioMcpAdapter",
    "McpClient",
    "McpToolDescription",
    "PlaywrightMcpAdapter",
    "VerifiedPortfolioFact",
    "WebMcpEmployerBridge",
]
