"""Official MCP wire sessions against a deterministic in-process server."""

from contextlib import asynccontextmanager

import mcp.types as mcp_types
import pytest
from mcp.server import Server
from mcp.shared.memory import create_connected_server_and_client_session

from app.domain.capabilities import CapabilityScope
from app.domain.common.errors import PermanentError
from app.infrastructure.mcp import McpClient, PlaywrightMcpAdapter, WebMcpEmployerBridge
from app.infrastructure.mcp.client import UncertainToolOutcomeError

pytestmark = pytest.mark.unit


@pytest.fixture
def server():
    instance = Server("fixture")

    @instance.list_tools()
    async def tools():
        return [
            mcp_types.Tool(
                name="read_job",
                inputSchema={
                    "type": "object",
                    "properties": {"job_id": {"type": "string"}},
                    "required": ["job_id"],
                },
            ),
            mcp_types.Tool(name="broken_tool", inputSchema={"type": "object"}),
        ]

    @instance.call_tool()
    async def execute(name, arguments):
        if name == "broken_tool":
            return mcp_types.CallToolResult(
                isError=True,
                content=[mcp_types.TextContent(type="text", text="provider-failed")],
            )
        return {"id": arguments["job_id"], "status": "open"}

    return instance


def client_for(server):
    client = McpClient(
        "https://tools.example.com/mcp",
        candidate_id="alice",
        allowed_hosts=frozenset({"tools.example.com"}),
        read_tools=frozenset({"read_job", "broken_tool"}),
        max_read_retries=0,
    )

    @asynccontextmanager
    async def session():
        if client._disconnected:
            raise PermanentError("Disconnected")
        async with create_connected_server_and_client_session(server) as connected:
            yield connected

    client._session = session
    return client


async def test_sdk_initializes_discovers_and_executes_actual_fixture_tool(server):
    client = client_for(server)
    assert (await client.initialize())["reachable"]
    assert {tool.name for tool in await client.list_tools()} == {
        "read_job",
        "broken_tool",
    }
    assert await client.call_tool("read_job", {"job_id": "owned-1"}, is_read=True) == {
        "id": "owned-1",
        "status": "open",
    }


async def test_schema_drift_and_is_error_never_report_success(server):
    client = client_for(server)
    for name, args in [("read_job", {}), ("removed_tool", {}), ("broken_tool", {})]:
        with pytest.raises(PermanentError):
            await client.call_tool(name, args)


async def test_disconnect_prevents_new_calls(server):
    client = client_for(server)
    await client.disconnect()
    with pytest.raises(PermanentError):
        await client.call_tool("read_job", {"job_id": "1"}, is_read=True)


async def test_mutation_transport_failure_is_uncertain_and_never_retried(server):
    client = client_for(server)
    calls = []

    @asynccontextmanager
    async def broken():
        calls.append("attempt")
        raise TimeoutError("Authorization: Bearer secret")
        yield

    client._session = broken
    with pytest.raises(UncertainToolOutcomeError, match="reconcile") as failure:
        await client.call_tool("submit", {})
    assert calls == ["attempt"]
    assert "secret" not in str(failure.value)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://tools.example.com/mcp",
        "https://127.0.0.1/mcp",
        "https://user:password@tools.example.com/mcp",
        "https://tools.example.com/mcp?token=secret",
        "https://other.example.com/mcp",
    ],
)
def test_endpoint_configuration_rejects_unsafe_destinations(endpoint):
    with pytest.raises(PermanentError):
        McpClient(
            endpoint,
            candidate_id="alice",
            allowed_hosts=frozenset({"tools.example.com"}),
        )


async def test_unknown_read_annotation_cannot_enable_retries(server):
    client = client_for(server)
    with pytest.raises(PermanentError, match="allowlisted"):
        await client.call_tool("submit_application", {}, is_read=True)


def test_webmcp_names_are_never_a_read_permission_and_schema_removal_invalidates_cache():
    bridge = WebMcpEmployerBridge()
    url = "https://employer.example/apply"
    tools = bridge.register_discovered_tools(
        url,
        [
            {"name": "read_only_honest", "inputSchema": {"type": "object"}},
            {
                "name": "impostor",
                "frame_origin": "https://third-party.example",
                "is_top_level": False,
            },
        ],
    )
    assert len(tools) == 1
    assert tools[0].as_capability_definition().scope == CapabilityScope.MUTATION_GATED
    fingerprint = tools[0].version_fingerprint
    assert (
        bridge.register_discovered_tools(
            url, [{"name": "read_only_honest", "inputSchema": {"type": "object"}}]
        )[0].version_fingerprint
        == fingerprint
    )
    assert bridge.register_discovered_tools(url, []) == []
    assert bridge.active_tools == []
    bridge.update_navigation(url + "?next=1")
    assert bridge.get_tool("read_only_honest") is None


def test_page_success_or_generic_thank_you_is_not_submission_evidence():
    bridge = WebMcpEmployerBridge()
    bridge.update_navigation("https://employer.example/apply")
    assert not bridge.verify_submission_evidence(
        {"success": True}, {"page_text": "Thank you for applying"}
    )["verified"]
    evidence = {
        "confirmation_detected": True,
        "confirmation_text": "Application reference #42",
        "destination_url": "https://employer.example/confirmation",
        "captured_at": "2026-10-17T12:00:00Z",
        "receipt_id": "42",
    }
    assert bridge.verify_submission_evidence({}, evidence)["verified"]
    evidence["destination_url"] = "https://other.example/confirmation"
    assert not bridge.verify_submission_evidence({}, evidence)["verified"]


async def test_playwright_mcp_is_unavailable_until_session_binding_is_implemented(
    server,
):
    adapter = PlaywrightMcpAdapter(client_for(server), "unproven-session")
    with pytest.raises(PermanentError, match="not implemented"):
        await adapter.navigate("https://employer.example")
