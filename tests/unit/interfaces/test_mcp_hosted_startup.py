"""Hosted linking must never inherit the unprotected local development account."""

from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI

from app.config.settings import McpServerSettings
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.interfaces.mcp.http import hosted_lifespan


@pytest.mark.parametrize("protected", [False, True])
async def test_hosted_requires_a_protected_account_boundary_before_discovery(
    settings, protected
):
    api = FastAPI()
    api.state.settings = settings.model_copy(
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                hosted_enabled=True,
                oidc_issuer="https://issuer.example",
                oauth_resource="https://api.example/mcp",
                allowed_hosts=["api.example"],
            )
        }
    )
    api.state.auth = LocalSingleUserAuth(
        api_token="fixture-account-token" if protected else ""
    )
    entered = []

    class Transport:
        @asynccontextmanager
        async def run(self):
            entered.append(True)
            yield

    api.state.mcp_transport = Transport()
    if not protected:
        with pytest.raises(ValueError, match="authenticated account access"):
            async with hosted_lifespan(api):
                pytest.fail("Unprotected account must not start hosted MCP")
        assert entered == []
    else:
        async with hosted_lifespan(api):
            assert entered == [True]
        assert api.state.mcp_token_verifier.client.is_closed
