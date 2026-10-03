"""The shared HTTP client for source adapters.

One client, one timeout policy: a source never constructs
its own transport, so timeouts and redirect policy cannot
drift between adapters.
"""

from __future__ import annotations

import httpx

DEFAULT_TIMEOUT_SECONDS = 30.0


def build_source_client(*, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> httpx.AsyncClient:
    """A client for source adapters, with a bounded timeout."""
    return httpx.AsyncClient(timeout=timeout, follow_redirects=True)


__all__ = ["DEFAULT_TIMEOUT_SECONDS", "build_source_client"]
