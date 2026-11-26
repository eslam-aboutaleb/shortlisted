"""Independent TypeScript SDK discovers OAuth and exchanges a resource-bound PKCE code."""

import asyncio
import base64
import hashlib
import json
import shutil
import subprocess
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from tests.integration.test_mcp_stdio import BACKEND, _serve

from app.application.capabilities.grants import TokenIdentity
from app.config.settings import McpServerSettings
from app.infrastructure.auth.mcp_oidc import OidcTokenVerifier
from app.infrastructure.db.repositories.sql.mcp_grants import SqlGrantStore
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers import mcp_facade, mcp_grants
from app.interfaces.mcp.http import install_hosted_mcp

pytestmark = pytest.mark.integration


async def test_typescript_sdk_discovers_oidc_and_exchanges_pkce_without_token_passthrough(
    settings,
):
    node = shutil.which("node")
    clients = BACKEND.parent / "tests/mcp_clients"
    if not node or not (clients / "node_modules/@modelcontextprotocol/sdk").exists():
        pytest.skip("Install pinned TypeScript SDK client")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = {
        **json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())),
        "kid": "fixture",
    }
    owner, subject = str(uuid4()), str(uuid4())
    codes, exchanges, discovery = {}, [], []
    issuer_url, resource = "", ""
    issuer = FastAPI()

    @issuer.get("/.well-known/openid-configuration")
    @issuer.get("/.well-known/oauth-authorization-server")
    async def metadata(request: Request):
        discovery.append(request.url.path)
        assert "authorization" not in request.headers
        return {
            "issuer": issuer_url,
            "authorization_endpoint": issuer_url + "/authorize",
            "token_endpoint": issuer_url + "/token",
            "jwks_uri": issuer_url + "/jwks",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": ["jobs:read"],
        }

    @issuer.get("/jwks")
    async def keys(request: Request):
        assert "authorization" not in request.headers
        return {"keys": [jwk]}

    @issuer.get("/authorize")
    async def authorize(request: Request):
        args = dict(request.query_params)
        assert args["client_id"] == "typescript-fixture"
        assert args["resource"] == resource and args["code_challenge_method"] == "S256"
        assert args["redirect_uri"] == "http://127.0.0.1:9/callback"
        code = str(uuid4())
        codes[code] = args
        return RedirectResponse(
            args["redirect_uri"]
            + "?"
            + urlencode({"code": code, "state": args["state"]}),
            status_code=302,
        )

    @issuer.post("/token")
    async def exchange(request: Request):
        form = dict(await request.form())
        args = codes.pop(form["code"], None)
        if args is None:
            raise HTTPException(400, "invalid_grant")
        challenge = (
            base64.urlsafe_b64encode(
                hashlib.sha256(str(form["code_verifier"]).encode()).digest()
            )
            .decode()
            .rstrip("=")
        )
        assert args["code_challenge"] == challenge and form["resource"] == resource
        assert form["client_id"] == "typescript-fixture"
        assert form["redirect_uri"] == args["redirect_uri"]
        now = datetime.now(UTC)
        token = jwt.encode(
            {
                "iss": issuer_url,
                "sub": subject,
                "client_id": "typescript-fixture",
                "aud": resource,
                "scope": "jobs:read",
                "iat": now,
                "exp": now + timedelta(minutes=5),
            },
            key,
            algorithm="RS256",
            headers={"kid": "fixture"},
        )
        exchanges.append({"resource": form["resource"], "pkce": True})
        return {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": 300,
            "scope": "jobs:read",
        }

    engine = create_async_engine(settings.database.url, poolclass=NullPool)
    grants = SqlGrantStore(async_sessionmaker(engine, expire_on_commit=False))

    @asynccontextmanager
    async def lifespan(app):
        async with app.state.mcp_transport.run():
            try:
                yield
            finally:
                verifier = getattr(app.state, "mcp_token_verifier", None)
                if verifier is not None:
                    await verifier.aclose()

    api = FastAPI(lifespan=lifespan)
    api.state.settings = settings.model_copy(
        update={
            "mcp_server": McpServerSettings(
                enabled=True,
                hosted_enabled=True,
                allowed_hosts=["127.0.0.1:*"],
                scopes=["jobs:read"],
            )
        }
    )
    api.state.mcp_transport = install_hosted_mcp(api)
    api.dependency_overrides[mcp_grants.get_grant_store] = lambda: grants
    api.dependency_overrides[mcp_facade.get_uow] = lambda: SqlAlchemyUnitOfWork(
        engine=engine
    )
    verifier = None
    try:
        for issuer_url in _serve(issuer):
            for api_url in _serve(api):
                resource = api_url + "/mcp"
                config = api.state.settings.mcp_server
                config.oidc_issuer, config.oauth_resource = issuer_url, resource
                verifier = OidcTokenVerifier(issuer_url, resource, allow_loopback=True)
                api.state.mcp_token_verifier = verifier
                # Represents an explicit existing account consent, not a token-selected account.
                identity = TokenIdentity(
                    issuer_url,
                    subject,
                    "typescript-fixture",
                    frozenset({"jobs:read"}),
                    datetime.now(UTC) + timedelta(minutes=5),
                )
                await grants.link(
                    owner,
                    identity,
                    identity.scopes,
                    datetime.now(UTC) + timedelta(days=1),
                )
                result = await asyncio.to_thread(
                    subprocess.run,
                    [node, str(clients / "oauth.mjs"), resource, issuer_url],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                assert result.returncode == 0, result.stderr
                assert json.loads(result.stdout)["oauth"] == "authorization_code_pkce"
                assert len(exchanges) == 1 and exchanges[0]["resource"] == resource
                assert discovery and not codes
    finally:
        if verifier and not verifier.client.is_closed:
            await verifier.aclose()
        await engine.dispose()
