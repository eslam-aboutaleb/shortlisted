"""Connector contracts: bounded reads, disclosure scope, and official HTTP transport."""

from __future__ import annotations

import json
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from app.domain.common.errors import PermanentError, TransientError
from app.infrastructure.mcp import (
    BraveSearchMcpAdapter,
    CircuitBreaker,
    GitHubPortfolioMcpAdapter,
    McpClient,
)

pytestmark = pytest.mark.unit


async def test_brave_results_are_bounded_attributed_and_never_marked_live():
    source = SimpleNamespace(
        call_tool=AsyncMock(
            return_value={
                "web": {
                    "results": [
                        {
                            "title": "Python Engineer at Fixture",
                            "url": "https://employer.example/1",
                            "description": "Remote role",
                        },
                        {
                            "title": "Python Engineer - Other",
                            "url": "https://other.example/2",
                        },
                        {"title": "No delimiter", "url": "https://unknown.example/3"},
                        {"title": ""},
                        "malformed",
                    ]
                }
            }
        )
    )
    adapter = BraveSearchMcpAdapter(source, max_results_quota=5)
    result = await adapter.search_jobs("Python", count=20, freshness="pd")
    assert len(result) == 3
    assert all(not item.liveness_verified for item in result)
    assert all(item.source_attribution == "Brave Search via MCP" for item in result)
    call = source.call_tool.await_args
    assert call.args[1] == {
        "query": "Python",
        "count": 5,
        "country": "EG",
        "freshness": "pd",
    }
    assert call.kwargs == {"is_read": True}
    with pytest.raises(PermanentError):
        await adapter.search_jobs("Python", count=-1)


@pytest.mark.parametrize(
    "payload",
    [
        {"results": []},
        {"items": [{"title": "Job", "url": "https://employer.example"}]},
        [{"title": "Job", "url": "https://employer.example"}],
        "unparseable",
    ],
)
async def test_brave_result_shapes_remain_unverified(payload):
    source = SimpleNamespace(call_tool=AsyncMock(return_value=payload))
    result = await BraveSearchMcpAdapter(source).search_jobs("Python")
    assert all(item.liveness_verified is False for item in result)


async def test_portfolio_requires_explicit_selection_public_visibility_and_matching_identity():
    meta = {
        "private": False,
        "full_name": "candidate/project",
        "description": "A public Python project",
        "language": "Python",
        "topics": ["queues"],
        "stargazers_count": 3,
    }
    client = SimpleNamespace(
        call_tool=AsyncMock(
            side_effect=[meta, {"content": "Documented queue implementation"}]
        )
    )
    adapter = GitHubPortfolioMcpAdapter(client, allowed_repos=("candidate/project",))
    fact = await adapter.extract_project_evidence("candidate", "project")
    assert fact.primary_language == "Python"
    assert fact.readme_highlights == "Documented queue implementation"
    assert [call.args[0] for call in client.call_tool.await_args_list] == [
        "get_repository",
        "get_file_contents",
    ]
    with pytest.raises(PermanentError):
        await GitHubPortfolioMcpAdapter(client).extract_project_evidence(
            "candidate", "project"
        )
    for bad in [{**meta, "private": True}, {**meta, "full_name": "other/private"}, {}]:
        client.call_tool.side_effect = None
        client.call_tool.return_value = bad
        with pytest.raises(PermanentError):
            await adapter.extract_project_evidence("candidate", "project")


async def test_unavailable_portfolio_readme_keeps_attributed_metadata_without_inventing_details():
    client = SimpleNamespace(
        call_tool=AsyncMock(
            side_effect=[
                {
                    "private": False,
                    "full_name": "candidate/project",
                    "description": "Documented description",
                },
                TransientError("not available"),
            ]
        )
    )
    fact = await GitHubPortfolioMcpAdapter(
        client, allowed_repos=("candidate/project",)
    ).extract_project_evidence("candidate", "project")
    assert fact.readme_highlights == "Documented description"
    assert fact.primary_language == "Unknown"


async def test_official_sdk_http_negotiation_schema_discovery_and_secret_redaction(
    monkeypatch,
):
    client = McpClient(
        "https://tools.example/mcp",
        candidate_id="alice",
        allowed_hosts=frozenset({"tools.example"}),
        api_key="fixture-token",
        read_tools=frozenset({"search"}),
    )

    async def public_dns(*args, **kwargs):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("8.8.8.8", 443),
            )
        ]

    import asyncio

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", public_dns)
    requests = []

    def respond(request):
        packet = json.loads(request.content)
        requests.append(packet["method"])
        assert request.headers["Authorization"] == "Bearer fixture-token"
        if packet["method"] == "notifications/initialized":
            return httpx.Response(202)
        if packet["method"] == "initialize":
            result = {
                "protocolVersion": packet["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            }
        elif packet["method"] == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "search",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                            "required": ["query"],
                        },
                    }
                ]
            }
        else:
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": '{"status":"ok","api_key":"provider-secret"}',
                    }
                ]
            }
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": packet["id"], "result": result}
        )

    with respx.mock() as transport:
        transport.post("https://tools.example/mcp").mock(side_effect=respond)
        result = await client.call_tool("search", {"query": "Python"}, is_read=True)
    assert result["status"] == "ok" and result["api_key"] != "provider-secret"
    assert requests == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/call",
    ]


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "::1", "10.0.0.1"])
async def test_mcp_dns_cannot_resolve_to_internal_services(address, monkeypatch):
    import asyncio

    async def private_dns(*args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 443))
        ]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", private_dns)
    client = McpClient(
        "https://tools.example/mcp",
        candidate_id="alice",
        allowed_hosts=frozenset({"tools.example"}),
    )
    with pytest.raises(PermanentError, match="unsafe"):
        await client._validate_destination()


def test_breaker_recovery_and_unstructured_tool_results():
    breaker = CircuitBreaker(failure_threshold=1)
    breaker.record_failure()
    assert not breaker.allow_request()
    breaker.last_failure_time -= 60
    assert breaker.allow_request()
    breaker.record_success()
    assert breaker.failure_count == 0
    assert (
        McpClient._parse_tool_result(
            {"content": [{"type": "text", "text": "Readable text"}]}
        )
        == "Readable text"
    )
    assert McpClient._parse_tool_result({"content": []}) == {"content": []}
    with pytest.raises(PermanentError):
        McpClient._parse_tool_result({"isError": True})


@pytest.mark.parametrize(
    "location", ["https://tools.example/other", "https://other.example/mcp"]
)
async def test_official_sdk_never_follows_provider_redirects(location, monkeypatch):
    import asyncio

    async def public_dns(*args, **kwargs):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("8.8.8.8", 443),
            )
        ]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", public_dns)
    client = McpClient(
        "https://tools.example/mcp",
        candidate_id="alice",
        allowed_hosts=frozenset({"tools.example"}),
        api_key="fixture-token",
        read_tools=frozenset({"search"}),
        max_read_retries=0,
    )
    with respx.mock(assert_all_called=False) as transport:
        source = transport.post(client.endpoint).respond(
            307, headers={"Location": location}
        )
        destination = transport.post(location).respond(200, json={})
        with pytest.raises(TransientError, match="MCP read failed"):
            await client.call_tool("search", {"query": "Python"}, is_read=True)
        assert source.call_count == 1
        assert destination.call_count == 0
