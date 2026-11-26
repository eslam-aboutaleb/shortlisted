"""Signed OAuth access over real SDK HTTP, with SQL grants and owned services."""

import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from tests.integration.test_mcp_stdio import _serve
from tests.unit.infrastructure.test_mcp_oidc import ISSUER, RESOURCE, _issuer_fixture

from app.config.settings import McpServerSettings
from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.auth.mcp_oidc import OidcTokenVerifier
from app.infrastructure.db.repositories.sql.capability_operations import (
    SqlOperationStore,
)
from app.infrastructure.db.repositories.sql.mcp_grants import SqlGrantStore
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import mcp_facade, mcp_grants
from app.interfaces.api.routers.deps import get_principal
from app.interfaces.mcp.http import install_hosted_mcp
from app.workers.mcp_operations import require_authority

pytestmark = pytest.mark.integration


async def test_http_signed_clients_link_explicitly_and_revoke_before_effects(settings):
    owner, other = str(uuid4()), str(uuid4())
    transport, token, issuer_calls = _issuer_fixture()
    verifier = OidcTokenVerifier(ISSUER, RESOURCE, transport=transport)
    engine = create_async_engine(settings.database.url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    grants, operations = SqlGrantStore(sessions), SqlOperationStore(sessions)
    credential = token(sub=owner)
    other_credential = token(sub=other)

    @asynccontextmanager
    async def lifespan(app):
        async with app.state.mcp_transport.run():
            yield

    app = FastAPI(lifespan=lifespan)
    register_exception_handlers(app)
    app.state.settings = settings.model_copy(
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                hosted_enabled=True,
                discovery_enabled=True,
                oidc_issuer=ISSUER,
                oauth_resource=RESOURCE,
                allowed_hosts=["127.0.0.1:*"],
                allowed_origins=["https://ui.example"],
                scopes=["jobs:read", "discovery:write", "operations:read"],
            )
        }
    )
    from tests.unit.application.job.test_discovery import FakeSource

    from app.infrastructure.sources.registry import SourceRegistry

    app.state.sources = SourceRegistry()
    app.state.sources.register_job_source(FakeSource([]))
    app.state.mcp_token_verifier = verifier
    app.state.mcp_transport = install_hosted_mcp(app)
    app.include_router(mcp_grants.router, prefix="/api")

    async def principal(request: Request):
        return Principal(
            CandidateId(request.headers.get("x-test-owner", owner)), is_local=True
        )

    app.dependency_overrides[get_principal] = principal
    app.dependency_overrides[mcp_grants.get_grant_store] = lambda: grants
    app.dependency_overrides[mcp_facade.get_operation_store] = lambda: operations
    app.dependency_overrides[mcp_facade.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    try:
        for url in _serve(app):
            async with httpx.AsyncClient(base_url=url, follow_redirects=False) as http:
                challenge = await http.post("/mcp", json={})
                assert challenge.status_code == 401
                assert (
                    'resource_metadata="https://api.example/.well-known/oauth-protected-resource/mcp"'
                    in challenge.headers["www-authenticate"]
                )
                metadata = (
                    await http.get("/.well-known/oauth-protected-resource/mcp")
                ).json()
                assert metadata["authorization_servers"] == [ISSUER]
                refused = await http.post(
                    "/mcp", headers={"Authorization": "Bearer " + credential}, json={}
                )
                assert (
                    refused.status_code == 401
                )  # A valid token cannot choose a candidate itself.
                linked = await http.post(
                    "/api/mcp/grants",
                    headers={"X-MCP-Link-Token": credential},
                    json={"scopes": ["jobs:read", "discovery:write"]},
                )
                assert linked.status_code == 200, linked.text
                grant_id = linked.json()["id"]
                mismatch = await http.post(
                    "/api/mcp/grants",
                    headers={
                        "X-MCP-Link-Token": credential,
                        "x-test-owner": other,
                    },
                    json={"scopes": ["jobs:read"]},
                )
                assert mismatch.status_code == 403
                linked_other = await http.post(
                    "/api/mcp/grants",
                    headers={
                        "X-MCP-Link-Token": other_credential,
                        "x-test-owner": other,
                    },
                    json={"scopes": ["jobs:read"]},
                )
                assert linked_other.status_code == 200

            async with httpx.AsyncClient(base_url=url) as http:
                case_insensitive = await http.post(
                    "/mcp",
                    headers={
                        "Authorization": "bearer " + credential,
                        "Accept": "application/json, text/event-stream",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {
                                "name": "case-insensitive-auth",
                                "version": "1",
                            },
                        },
                    },
                )
                assert case_insensitive.status_code == 200
                assert (
                    case_insensitive.json()["result"]["serverInfo"]["name"]
                    == "job-hunting-assistant"
                )

            async def sdk_call(access, *, write=False, backend_url=url):
                async with (
                    httpx.AsyncClient(
                        headers={"Authorization": "Bearer " + access}
                    ) as http,
                    streamable_http_client(backend_url + "/mcp", http_client=http) as (
                        read,
                        send,
                        _,
                    ),
                    ClientSession(read, send) as client,
                ):
                    await client.initialize()
                    names = {tool.name for tool in (await client.list_tools()).tools}
                    assert "list_jobs" in names
                    result = await client.call_tool("list_jobs", {})
                    assert result.structuredContent["status"] == "succeeded"
                    assert result.structuredContent["data"]["jobs"] == []
                    if write:
                        assert "search_jobs" in names
                        return (
                            await client.call_tool(
                                "search_jobs",
                                {
                                    "query": "Engineer",
                                    "idempotency_key": "hosted-job",
                                },
                            )
                        ).structuredContent
                    assert "search_jobs" not in names
                    denied = await client.call_tool(
                        "search_jobs", {"query": "Engineer", "idempotency_key": "x"}
                    )
                    assert denied.structuredContent["error"]["code"] == "not_found"
                    return None

            accepted, _ = await asyncio.gather(
                sdk_call(credential, write=True), sdk_call(other_credential)
            )
            record = await operations.get(owner, accepted["operation_id"])
            assert record.arguments["_mcp_authority"]["grant_id"] == grant_id
            assert credential not in str(record.arguments)
            await require_authority(record, app.state.settings, grants)
            assert await operations.get(other, record.id) is None
            async with httpx.AsyncClient(base_url=url) as http:
                bad_origin = await http.post(
                    "/mcp", headers={"Origin": "https://evil.example"}, json={}
                )
                assert bad_origin.status_code == 403
                bad_host = await http.post(
                    "/mcp", headers={"Host": "evil.example"}, json={}
                )
                assert bad_host.status_code == 421
                foreign = await http.delete(
                    "/api/mcp/grants/" + grant_id, headers={"x-test-owner": other}
                )
                assert foreign.status_code == 404
                assert (
                    await http.delete("/api/mcp/grants/" + grant_id)
                ).status_code == 200
                from app.application.capabilities.external import ToolError

                with pytest.raises(ToolError, match="revoked"):
                    await require_authority(record, app.state.settings, grants)
                assert (
                    await http.post(
                        "/mcp",
                        headers={"Authorization": "Bearer " + credential},
                        json={},
                    )
                ).status_code == 401
                app.state.settings.mcp_server.hosted_enabled = False
                assert (await http.post("/mcp", json={})).status_code == 404
                # Grant management stays available for rollback/revocation.
                assert (await http.get("/api/mcp/grants")).status_code == 200
            assert all(
                "authorization" not in request.headers for request in issuer_calls
            )
    finally:
        await verifier.aclose()
        await engine.dispose()
