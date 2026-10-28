"""Untrusted MCP tool names must never become an authenticated route proxy."""

import httpx
import pytest

from app.interfaces.mcp.api_client import BackendClient

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "name",
    [
        "../../../../api/connections/search/disconnect",
        "../tools/get_capabilities",
        "submit_application",
        "get_job?secret=anything",
    ],
)
async def test_unregistered_tool_name_makes_zero_backend_requests(name):
    calls = []

    async def backend(request):
        calls.append(request)
        return httpx.Response(200, json={"status": "succeeded", "data": {}})

    client = BackendClient(
        "http://127.0.0.1:8000", "fixture-token", transport=httpx.MockTransport(backend)
    )
    try:
        result = await client.call_tool(name, {})
        assert result["status"] == "failed"
        assert result["error"]["code"] == "not_found"
        assert calls == []
    finally:
        await client.aclose()
