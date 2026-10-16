#!/usr/bin/env python3
"""A tiny, local MCP job-search server for end-to-end testing.

It speaks the Streamable-HTTP slice the app's `MCPSource` adapter uses: it
accepts a JSON-RPC 2.0 ``tools/call`` and answers with a `result` carrying the
postings under both `structuredContent` (preferred) and a JSON `content` text
item. No third-party dependency, so it runs anywhere Python 3.12 does.

Two purposes:

* prove the MCP discovery path end to end against a *real* HTTP endpoint, and
* give the requirements parser and the fit scorer realistic material - each
  posting mixes genuine requirements ("5+ years of Python required") with the
  benefit and negation phrasings the candidate must never be judged against
  ("You can look forward to flexible hours", "German is not required").

Point the app at it with:

    APP_SOURCES__MCP__ENABLED=true
    APP_SOURCES__MCP__ENDPOINT=http://mcp-searcher:8099/mcp

Run it standalone (host) or as the `mcp-searcher` compose service, which is
opt-in (`docker compose --profile mcp up -d mcp-searcher`); it listens on
0.0.0.0:8099 and answers any POST path so both reach it.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

LISTEN_HOST = "0.0.0.0"  # noqa: S104 - must accept connections from other containers
LISTEN_PORT = 8099
TOOL_NAME = "search_jobs"

#: Postings the server returns. They are shaped to satisfy the local candidate's
#: saved SearchPreferences (technologies ["AI"], seniority MID, AI/backend roles,
#: within 7 days) so the MCP path yields *visible* jobs end to end; swap _JOBS for
#: real material without touching anything else. URLs use a reserved `.example`
#: host on purpose: they resolve as a liveness *uncertain* case, which the
#: pipeline keeps, and real posting pages need no code change. A couple of
#: postings keep benefit/negation phrasings so the requirements fix is visible.
_JOBS: list[dict[str, Any]] = [
    {
        "id": "mcp-1",
        "title": "Mid-Level AI Engineer (LLM Apps)",
        "url": "https://boards.mcp-searcher.example/jobs/mid-ai-engineer-llm-apps",
        "company": "Northwind AI",
        "location": "Remote",
        "remote": True,
        "salary": "EUR 70,000 - 90,000",
        "currency": "EUR",
        "employment_type": "full_time",
        "seniority": "MID",
        "posted_at": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
        "tags": ["AI", "Python", "FastAPI", "LLM", "LangChain"],
        "description": (
            "Build production AI features on top of LLMs and retrieval pipelines. "
            "You will need 3+ years of Python required, hands-on LLM application work, "
            "and FastAPI in production. Kubernetes is required for deployment. "
            "You can look forward to flexible hours and a home-office stipend."
        ),
    },
    {
        "id": "mcp-2",
        "title": "Senior AI Engineer (GenAI)",
        "url": "https://boards.mcp-searcher.example/jobs/senior-ai-engineer-genai",
        "company": "Acme AI",
        "location": "Remote",
        "remote": True,
        "salary": "EUR 80,000 - 105,000",
        "currency": "EUR",
        "employment_type": "full_time",
        "seniority": "SENIOR",
        "posted_at": (datetime.now(UTC) - timedelta(days=2)).isoformat(),
        "tags": ["AI", "Python", "PyTorch", "LLM", "Evaluation"],
        "description": (
            "Train, evaluate and serve GenAI models. 5+ years of Python required. "
            "Experience with PyTorch and LLM evaluation harnesses is required. "
            "A MSc in AI/CS or equivalent is preferred. A learning budget is included."
        ),
    },
    {
        "id": "mcp-3",
        "title": "AI Fullstack Engineer",
        "url": "https://boards.mcp-searcher.example/jobs/ai-fullstack",
        "company": "Initech AI",
        "location": "Remote",
        "remote": True,
        "salary": "USD 90,000 - 130,000",
        "currency": "USD",
        "employment_type": "full_time",
        "seniority": "MID",
        "posted_at": (datetime.now(UTC) - timedelta(days=3)).isoformat(),
        "tags": ["AI", "Python", "React", "TypeScript", "FastAPI"],
        "description": (
            "Ship AI features across the stack. React and TypeScript required on the front, "
            "Python/FastAPI required on the back. 3+ years of AI fullstack work required. "
            "If needed, we can also provide you with an ergonomic chair."
        ),
    },
    {
        "id": "mcp-4",
        "title": "Applied AI Engineer (RAG)",
        "url": "https://boards.mcp-searcher.example/jobs/applied-ai-engineer-rag",
        "company": "Soylent AI",
        "location": "Remote",
        "remote": True,
        "salary": "EUR 75,000 - 95,000",
        "currency": "EUR",
        "employment_type": "full_time",
        "seniority": "SENIOR",
        "posted_at": (datetime.now(UTC) - timedelta(days=4)).isoformat(),
        "tags": ["AI", "Python", "RAG", "Vector Databases", "LLM"],
        "description": (
            "Design retrieval and evaluation for our AI assistants. Python required. "
            "4+ years of AI engineering experience required, including vector search and "
            "RAG evaluation in production. Salary disclosed on request."
        ),
    },
    {
        "id": "mcp-5",
        "title": "Backend Engineer, AI Platform",
        "url": "https://boards.mcp-searcher.example/jobs/backend-engineer-ai-platform",
        "company": "Globex AI",
        "location": "Remote",
        "remote": True,
        "salary": "EUR 85,000 - 110,000",
        "currency": "EUR",
        "employment_type": "full_time",
        "seniority": "MID",
        "posted_at": (datetime.now(UTC) - timedelta(days=5)).isoformat(),
        "tags": ["AI", "Python", "PostgreSQL", "Vector Databases", "Docker"],
        "description": (
            "Own the services behind our AI platform and its vector store. "
            "Python and PostgreSQL required. 4+ years building AI backend systems required. "
            "Experience with embeddings/RAG is preferred. German is not required."
        ),
    },
    {
        "id": "mcp-6",
        "title": "MLOps / AI Platform Engineer",
        "url": "https://boards.mcp-searcher.example/jobs/mlops-ai-platform-engineer",
        "company": "Umbrella AI",
        "location": "Remote",
        "remote": True,
        "salary": "EUR 70,000 - 95,000",
        "currency": "EUR",
        "employment_type": "full_time",
        "seniority": "SENIOR",
        "posted_at": (datetime.now(UTC) - timedelta(days=6)).isoformat(),
        "tags": ["AI", "Terraform", "Kubernetes", "MLOps", "Python"],
        "description": (
            "Keep the AI training and serving platform reliable. Terraform required. "
            "You will need 2+ years operating Kubernetes for AI workloads in production. "
            "A home-office stipend and flexible hours are part of the package."
        ),
    },
]


class _Handler(BaseHTTPRequestHandler):
    """Answers a JSON-RPC ``tools/call`` with the postings; logs the rest."""

    server_version = "mcp-searcher/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        logging.info("%s - %s", self.address_string(), format % args)

    def do_GET(self) -> None:
        self._send(200, {"service": "mcp-searcher", "tools": [TOOL_NAME]})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            request = json.loads(raw or b"{}")
        except ValueError:
            self._send(
                200,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
            )
            return

        if not isinstance(request, dict) or request.get("method") != "tools/call":
            self._send(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": request.get("id") if isinstance(request, dict) else None,
                    "error": {"code": -32601, "message": "method not found"},
                },
            )
            return

        result = {
            "content": [{"type": "text", "text": json.dumps({"jobs": _JOBS})}],
            "structuredContent": {"jobs": _JOBS},
            "isError": False,
        }
        self._send(200, {"jsonrpc": "2.0", "id": request.get("id"), "result": result})

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), _Handler)
    logging.info("mcp-searcher listening on http://%s:%s", LISTEN_HOST, LISTEN_PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
