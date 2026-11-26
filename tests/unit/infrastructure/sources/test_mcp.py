"""The MCP job-search source: one JSON-RPC ``tools/call`` mapped to `RawJob`.

The adapter is a pure mapper, so these tests pin the two things that
matter and nothing else: the request it sends, and the postings it reads
back — from both payload shapes an MCP server uses, and from a refusal
it must translate faithfully.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery
from app.infrastructure.sources.mcp import MCPSource

pytestmark = pytest.mark.unit


def _posting(**overrides: Any) -> dict[str, Any]:
    base = {
        "id": "ext-1",
        "title": "Data Engineer",
        "url": "https://mcp.example/jobs/1",
        "description": "<p>Build pipelines.</p>",
        "company": "Acme",
        "location": "Berlin",
        "remote": True,
        "tags": ["python", "sql"],
    }
    base.update(overrides)
    return base


def _envelope(result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "result": result}


def _capturing_source(
    payload: dict[str, Any], *, api_key: str = "", tool_name: str = "search_jobs"
) -> tuple[MCPSource, dict[str, Any]]:
    """A source whose transport records the request and answers with
    ``payload``."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    source = MCPSource(
        endpoint="https://mcp.example/rpc",
        tool_name=tool_name,
        api_key=api_key,
        client=client,
    )
    return source, seen


async def test_an_unnamed_endpoint_is_an_unconfigured_source() -> None:
    assert await MCPSource(endpoint="").is_configured() is False
    assert await MCPSource(endpoint="  ").is_configured() is False
    assert await MCPSource(endpoint="https://mcp.example/rpc").is_configured() is True


def test_a_token_makes_the_searcher_credentialed() -> None:
    # A credentialed endpoint is treated as metered, so the discovery
    # overfetch widening never multiplies its request count.
    assert MCPSource(endpoint="https://x").requires_credentials is False
    assert MCPSource(endpoint="https://x", api_key="k").requires_credentials is True


async def test_search_maps_the_structured_jobs() -> None:
    source, _ = _capturing_source(
        _envelope(
            {
                "structuredContent": {
                    "jobs": [
                        _posting(),
                        _posting(
                            id="ext-2",
                            title="ML Engineer",
                            url="https://mcp.example/jobs/2",
                        ),
                    ]
                }
            }
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert [job.title for job in jobs] == ["Data Engineer", "ML Engineer"]
    first = jobs[0]
    assert first.source == "mcp"
    assert first.url == "https://mcp.example/jobs/1"
    assert first.company_raw == "Acme"
    assert first.description_html == "<p>Build pipelines.</p>"
    assert first.location_raw == "Berlin"
    assert first.remote is True
    assert first.tags == ("python", "sql")
    assert first.external_id == "ext-1"


async def test_search_reads_json_carried_as_text_content() -> None:
    source, _ = _capturing_source(
        _envelope(
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps([_posting(title="Text Posting")]),
                    }
                ]
            }
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert [job.title for job in jobs] == ["Text Posting"]


async def test_search_drops_a_posting_without_a_title_or_url() -> None:
    source, _ = _capturing_source(
        _envelope(
            {
                "structuredContent": {
                    "jobs": [_posting(), {"title": "No URL"}, {"url": "https://x/1"}]
                }
            }
        )
    )

    jobs = await source.search(JobQuery(keywords=("engineer",)))

    assert [job.title for job in jobs] == ["Data Engineer"]


async def test_a_search_that_matches_nothing_is_an_empty_answer() -> None:
    source, _ = _capturing_source(_envelope({"structuredContent": {"jobs": []}}))

    assert await source.search(JobQuery(keywords=("engineer",))) == []


async def test_the_call_carries_the_tool_and_the_query() -> None:
    source, seen = _capturing_source(
        _envelope({"structuredContent": {"jobs": []}}), tool_name="find_jobs"
    )

    await source.search(
        JobQuery(keywords=("data", "engineer"), location="Berlin", limit=7)
    )

    body = seen["body"]
    assert body["jsonrpc"] == "2.0"
    assert body["method"] == "tools/call"
    assert body["params"]["name"] == "find_jobs"
    assert body["params"]["arguments"]["query"] == "data engineer"
    assert body["params"]["arguments"]["location"] == "Berlin"
    assert body["params"]["arguments"]["limit"] == 7
    assert seen["authorization"] is None


async def test_a_token_is_sent_as_a_bearer() -> None:
    source, seen = _capturing_source(
        _envelope({"structuredContent": {"jobs": []}}), api_key="secret"
    )

    await source.search(JobQuery(keywords=("engineer",)))

    assert seen["authorization"] == "Bearer secret"


async def test_get_job_returns_the_posting_whose_url_matches() -> None:
    source, _ = _capturing_source(
        _envelope(
            {
                "structuredContent": {
                    "jobs": [
                        _posting(
                            id="a", url="https://mcp.example/jobs/a", title="Other"
                        ),
                        _posting(
                            id="b", url="https://mcp.example/jobs/b", title="Wanted"
                        ),
                    ]
                }
            }
        )
    )

    job = await source.get_job("https://mcp.example/jobs/b")

    assert job.title == "Wanted"


async def test_get_job_without_a_match_is_a_permanent_refusal() -> None:
    source, _ = _capturing_source(
        _envelope(
            {
                "structuredContent": {
                    "jobs": [_posting(url="https://mcp.example/jobs/a")]
                }
            }
        )
    )

    with pytest.raises(PermanentError):
        await source.get_job("https://mcp.example/jobs/missing")


async def test_a_tool_error_is_permanent() -> None:
    source, _ = _capturing_source(_envelope({"isError": True}))

    with pytest.raises(PermanentError):
        await source.search(JobQuery(keywords=("engineer",)))


async def test_a_server_error_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    source = MCPSource(
        endpoint="https://mcp.example/rpc",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(TransientError):
        await source.search(JobQuery(keywords=("engineer",)))


async def test_a_transport_failure_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    source = MCPSource(
        endpoint="https://mcp.example/rpc",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(TransientError):
        await source.search(JobQuery(keywords=("engineer",)))


async def test_a_remote_flag_is_inferred_from_the_location_text() -> None:
    from app.infrastructure.sources.mcp import _raw_job

    entry = _posting(location="Remote - EU", remote=None)
    del entry["remote"]
    job = _raw_job(entry)

    assert job is not None
    assert job.remote is True


async def test_a_date_is_read_from_an_iso_string_or_epoch() -> None:
    from datetime import UTC, datetime

    from app.infrastructure.sources.mcp import _raw_job

    iso = _raw_job(_posting(date_posted="2026-02-10T09:00:00Z"))
    epoch = _raw_job(_posting(created_at=1_770_000_000))
    junk = _raw_job(_posting(posted_at="not a date"))

    assert iso is not None and iso.posted_at == datetime(2026, 2, 10, 9, 0, tzinfo=UTC)
    assert epoch is not None and epoch.posted_at is not None
    assert junk is not None and junk.posted_at is None
