"""Resource-bound JWT access tokens from an existing OIDC authorization server.

No token is forwarded to the API or any job/model provider. Discovery and JWKS
are fetched only from operator-configured, HTTPS origins without redirects.
"""

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
import jwt

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.grants import TokenIdentity


def validate_provider_url(value: str, *, allow_loopback: bool = False) -> str:
    parsed = urlsplit(value)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (
            parsed.scheme != "https"
            and not (allow_loopback and loopback and parsed.scheme == "http")
        )
    ):
        raise ValueError("OIDC URLs must use HTTPS without credentials, query or fragment")
    return value


class OidcTokenVerifier:
    def __init__(
        self,
        issuer: str,
        resource: str,
        *,
        allow_loopback: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.issuer = validate_provider_url(issuer, allow_loopback=allow_loopback)
        self.resource = validate_provider_url(resource, allow_loopback=allow_loopback)
        self.allow_loopback = allow_loopback
        self.client = httpx.AsyncClient(
            timeout=5,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._keys: list[dict[str, Any]] = []
        self._fresh_until = 0.0
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self.client.aclose()

    async def _json(self, url: str) -> dict[str, Any]:
        validate_provider_url(url, allow_loopback=self.allow_loopback)
        body = bytearray()
        async with self.client.stream("GET", url) as response:
            response.raise_for_status()
            async for part in response.aiter_bytes():
                body.extend(part)
                if len(body) > 256 * 1024:
                    raise ValueError("OIDC metadata is oversized")
        result: Any = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError("Invalid OIDC metadata")
        return result

    async def _load_keys(self) -> None:
        async with self._lock:
            if time.monotonic() < self._fresh_until:
                return
            metadata = await self._json(
                self.issuer.rstrip("/") + "/.well-known/openid-configuration"
            )
            if metadata.get("issuer") != self.issuer:
                raise ValueError("OIDC issuer mismatch")
            jwks_uri = metadata.get("jwks_uri")
            if not isinstance(jwks_uri, str):
                raise ValueError("OIDC JWKS missing")
            # Cross-origin JWKS can be legitimate, but require an explicit proxy
            # at the configured issuer rather than trusting metadata as an SSRF redirect.
            if urlsplit(jwks_uri).netloc != urlsplit(self.issuer).netloc:
                raise ValueError("JWKS must share the configured issuer origin")
            jwks = await self._json(jwks_uri)
            keys = jwks.get("keys")
            if not isinstance(keys, list) or not 1 <= len(keys) <= 100:
                raise ValueError("Invalid JWKS")
            self._keys = [key for key in keys if isinstance(key, dict)]
            self._fresh_until = time.monotonic() + 60

    async def verify(self, token: str) -> TokenIdentity:
        try:
            if not token or len(token) > 16 * 1024:
                raise ValueError("Invalid token length")
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in {"RS256", "ES256"}:
                raise ValueError("Unsupported signing algorithm")
            await self._load_keys()
            candidates = [key for key in self._keys if key.get("kid") == header.get("kid")]
            if len(candidates) != 1:
                # A maximum 60-second cache also bounds attacker-triggered metadata requests.
                raise ValueError("Unknown signing key; retry after issuer key cache refresh")
            key = jwt.PyJWK.from_dict(candidates[0], algorithm=header["alg"])
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256", "ES256"],
                audience=self.resource,
                issuer=self.issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
            subject = claims["sub"]
            client_id = claims.get("client_id") or claims.get("azp")
            scope = claims.get("scope", "")
            if (
                not isinstance(subject, str)
                or not 1 <= len(subject) <= 512
                or not isinstance(client_id, str)
                or not 1 <= len(client_id) <= 2048
                or not isinstance(scope, str)
                or len(scope) > 8192
                or (
                    claims.get("client_id")
                    and claims.get("azp")
                    and claims["client_id"] != claims["azp"]
                )
            ):
                raise ValueError("Invalid token identity")
            return TokenIdentity(
                self.issuer,
                subject,
                client_id,
                frozenset(scope.split()),
                datetime.fromtimestamp(claims["exp"], UTC),
            )
        except (
            jwt.PyJWTError,
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
            httpx.HTTPError,
        ) as exc:
            raise ToolError(ErrorCode.FORBIDDEN, "The resource access token is invalid.") from exc
