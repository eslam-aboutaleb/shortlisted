"""OIDC/JWKS verification uses resource-bound signed tokens and bounded metadata."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.application.capabilities.external import ToolError
from app.infrastructure.auth.mcp_oidc import OidcTokenVerifier, validate_provider_url

ISSUER = "https://issuer.example/tenant"
RESOURCE = "https://api.example/mcp"


def _issuer_fixture():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = {
        **json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())),
        "kid": "one",
    }
    calls = []

    def transport(request):
        calls.append(request)
        assert "authorization" not in request.headers
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(
                200, json={"issuer": ISSUER, "jwks_uri": ISSUER + "/keys"}
            )
        return httpx.Response(200, json={"keys": [public]})

    def token(**overrides):
        now = datetime.now(UTC)
        claims = {
            "iss": ISSUER,
            "aud": RESOURCE,
            "sub": "owned-subject",
            "client_id": "sdk-client",
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "scope": "jobs:read discovery:write",
            **overrides,
        }
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "one"})

    return httpx.MockTransport(transport), token, calls


async def test_resource_token_identity_and_cached_jwks():
    transport, token, calls = _issuer_fixture()
    verifier = OidcTokenVerifier(ISSUER, RESOURCE, transport=transport)
    try:
        for _ in range(2):
            identity = await verifier.verify(token())
            assert (
                identity.subject == "owned-subject"
                and identity.client_id == "sdk-client"
            )
            assert identity.scopes == {"jobs:read", "discovery:write"}
        assert len(calls) == 2
    finally:
        await verifier.aclose()


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://other.example"},
        {"aud": "upstream-model-provider"},
        {"exp": 1},
        {"iat": 9999999999},
        {"sub": ""},
        {"client_id": None},
        {"azp": "different-client"},
        {"scope": ["jobs:read"]},
    ],
)
async def test_invalid_token_claims_are_redacted(claims):
    transport, token, _ = _issuer_fixture()
    verifier = OidcTokenVerifier(ISSUER, RESOURCE, transport=transport)
    try:
        with pytest.raises(ToolError, match="resource access token is invalid"):
            await verifier.verify(token(**claims))
    finally:
        await verifier.aclose()


async def test_symmetric_or_oversized_token_does_not_fetch_metadata():
    transport, _, calls = _issuer_fixture()
    verifier = OidcTokenVerifier(ISSUER, RESOURCE, transport=transport)
    try:
        for token in [
            jwt.encode({"sub": "x"}, "x" * 32, algorithm="HS256"),
            "x" * 16385,
        ]:
            with pytest.raises(ToolError):
                await verifier.verify(token)
        assert calls == []
    finally:
        await verifier.aclose()


@pytest.mark.parametrize(
    "url",
    [
        "http://issuer.example",
        "https://user:secret@issuer.example",
        "https://issuer.example?token=secret",
        "https://issuer.example#x",
    ],
)
def test_operator_urls_refuse_unsafe_shapes(url):
    with pytest.raises(ValueError):
        validate_provider_url(url)


@pytest.mark.parametrize(
    "metadata",
    [
        {"issuer": ISSUER + "/other", "jwks_uri": ISSUER + "/keys"},
        {"issuer": ISSUER, "jwks_uri": "https://elsewhere.example/keys"},
        {"issuer": ISSUER, "jwks_uri": "http://169.254.169.254/keys"},
    ],
)
async def test_discovery_cannot_redirect_key_fetch(metadata):
    _, token, _ = _issuer_fixture()
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=metadata)

    verifier = OidcTokenVerifier(
        ISSUER, RESOURCE, transport=httpx.MockTransport(respond)
    )
    try:
        with pytest.raises(ToolError):
            await verifier.verify(token())
        assert len(calls) == 1
    finally:
        await verifier.aclose()
