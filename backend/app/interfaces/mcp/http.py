"""Stateless SDK HTTP transport in the existing API process and lifespan."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from app.application.capabilities.external import ToolError
from app.application.capabilities.grants import ClientGrant, TokenIdentity
from app.domain.common.ids import CandidateId
from app.domain.ports import Principal
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.auth.mcp_oidc import OidcTokenVerifier
from app.infrastructure.db.repositories.sql.mcp_limits import SqlMcpLimits
from app.interfaces.api.routers.mcp_facade import _build_dispatcher, _scopes
from app.interfaces.api.routers.mcp_grants import grant_store
from app.interfaces.mcp.server import build_server


@dataclass(frozen=True, slots=True)
class HostedIdentity:
    token: TokenIdentity
    grant: ClientGrant
    scopes: frozenset[str]


class HostedClient:
    def __init__(self, api: FastAPI) -> None:
        self.api = api
        self.server = build_server(self)

    def dispatcher(self) -> Any:
        inbound = self.server.request_context.request
        if inbound is None:
            raise RuntimeError("Hosted MCP requires an authenticated request")
        # Retain the owning FastAPI app for dependency overrides and composition.
        scope = {**inbound.scope, "app": self.api}
        request = Request(scope)
        identity: HostedIdentity = request.state.mcp_identity
        principal = Principal(CandidateId(identity.grant.candidate_id), is_local=False)
        return _build_dispatcher(
            request,
            principal,
            granted_scopes=lambda: list(identity.scopes & frozenset(_scopes(request))),
            authority={
                "kind": "oauth",
                "grant_id": identity.grant.id,
                "token_expires_at": identity.token.expires_at.isoformat(),
                "token_scopes": sorted(identity.scopes),
                "resource": self.api.state.settings.mcp_server.oauth_resource,
            },
        )

    async def list_tools(self) -> list[dict[str, Any]]:
        return [tool.descriptor() for tool in await self.dispatcher().visible_tools()]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = await self.dispatcher().call(name, arguments)
        return result


class HostedTransport:
    def __init__(self, api: FastAPI) -> None:
        self.api = api
        config = api.state.settings.mcp_server
        self.client = HostedClient(api)
        security = TransportSecuritySettings(
            allowed_hosts=config.allowed_hosts,
            allowed_origins=config.allowed_origins,
        )
        self.security = TransportSecurityMiddleware(security)
        self.manager = StreamableHTTPSessionManager(
            self.client.server,
            stateless=True,
            json_response=True,
            security_settings=security,
            max_request_body_size=256 * 1024,
        )
        self.draining = True

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        async with self.manager.run():
            self.draining = False
            try:
                yield
            finally:
                self.draining = True

    def challenge(self) -> str:
        resource = self.api.state.settings.mcp_server.oauth_resource
        parts = urlsplit(resource)
        metadata = (
            f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource{parts.path}"
        )
        return f'Bearer resource_metadata="{metadata}"'

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request({**scope, "app": self.api}, receive)
        config = self.api.state.settings.mcp_server
        response: Response | None = None
        if not config.enabled or not config.hosted_enabled:
            response = Response(status_code=404)
        elif self.draining:
            response = Response(status_code=503, headers={"Retry-After": "5"})
        else:
            response = await self.security.validate_request(request, request.method == "POST")
        if response is not None:
            await response(scope, receive, send)
            return
        try:
            values = request.headers.getlist("authorization")
            if len(values) != 1 or values[0][:7].casefold() != "bearer ":
                raise ValueError("Missing bearer token")
            verifier: OidcTokenVerifier = self.api.state.mcp_token_verifier
            token = await verifier.verify(values[0][7:])
            grant = await grant_store(request).for_identity(token)
            if grant is None:
                raise ValueError("Explicit account link required")
            scopes = grant.authorize(token)
            scope.setdefault("state", {})["mcp_identity"] = HostedIdentity(token, grant, scopes)
        except (ToolError, ValueError):
            await JSONResponse(
                {"error": "invalid_token"},
                status_code=401,
                headers={"WWW-Authenticate": self.challenge()},
            )(scope, receive, send)
            return
        if not await SqlMcpLimits(grant_store(request).sessions).consume(
            grant.candidate_id, config.requests_per_minute
        ):
            await JSONResponse(
                {"error": "rate_limited"}, status_code=429, headers={"Retry-After": "60"}
            )(scope, receive, send)
            return
        await self.manager.handle_request(scope, receive, send)


def install_hosted_mcp(api: FastAPI) -> HostedTransport:
    transport = HostedTransport(api)
    api.router.routes.append(
        Route("/mcp", transport, methods=["GET", "POST", "DELETE"], name="mcp")
    )

    @api.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
    async def resource_metadata() -> dict[str, Any]:
        config = api.state.settings.mcp_server
        if not config.enabled or not config.hosted_enabled:
            raise HTTPException(404, "Not Found")
        return {
            "resource": config.oauth_resource,
            "authorization_servers": [config.oidc_issuer],
            "scopes_supported": config.scopes,
            "bearer_methods_supported": ["header"],
            "resource_name": "Job Hunting Assistant",
        }

    return transport


@asynccontextmanager
async def hosted_lifespan(api: FastAPI) -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        config = api.state.settings.mcp_server
        if config.hosted_enabled:
            account_auth = getattr(api.state, "auth", None)
            if account_auth is None or (
                isinstance(account_auth, LocalSingleUserAuth) and not account_auth.is_token_required
            ):
                raise ValueError(
                    "Hosted MCP requires authenticated account access for client linking"
                )
            if api.state.settings.environment == "production" and config.oidc_allow_loopback:
                raise ValueError("Production MCP OAuth requires HTTPS")
            if not config.allowed_hosts:
                raise ValueError("Hosted MCP requires an explicit allowed_hosts list")
            if urlsplit(config.oauth_resource).path != "/mcp":
                raise ValueError("The OAuth resource must identify the /mcp endpoint")
            verifier = OidcTokenVerifier(
                config.oidc_issuer,
                config.oauth_resource,
                allow_loopback=config.oidc_allow_loopback,
            )
            api.state.mcp_token_verifier = verifier
            stack.push_async_callback(verifier.aclose)
        await stack.enter_async_context(api.state.mcp_transport.run())
        from app.interfaces.mcp.browser_owner import managed_browser_lifespan

        await stack.enter_async_context(managed_browser_lifespan(api))
        yield
