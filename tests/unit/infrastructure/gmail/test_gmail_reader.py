"""The Gmail adapter against a stubbed HTTP boundary.

The thing under test is the adapter - its query, its headers, its MIME
parsing - so the only double is the network itself, which answers with
real Gmail-shaped payloads.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime

import httpx
import pytest

from app.infrastructure.email.gmail_reader import GmailVerificationReader

pytestmark = pytest.mark.unit

NOW = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
INTERNAL_MS = str(int(NOW.timestamp() * 1000))


def _gmail_message(message_id: str, sender: str, body: str) -> dict:
    return {
        "id": message_id,
        "internalDate": INTERNAL_MS,
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": "Verify your account"},
            ],
            "parts": [
                {"mimeType": "text/html", "body": {"data": ""}},
                {
                    "mimeType": "text/plain",
                    "body": {
                        "data": base64.urlsafe_b64encode(body.encode())
                        .decode()
                        .rstrip("=")
                    },
                },
            ],
        },
    }


def _api(messages: list[dict]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.url.path.endswith("/messages"):
            assert "from:greenhouse.io" in str(request.url.params["q"])
            return httpx.Response(
                200, json={"messages": [{"id": m["id"]} for m in messages]}
            )
        message_id = request.url.path.rsplit("/", 1)[-1]
        match = next(m for m in messages if m["id"] == message_id)
        return httpx.Response(200, json=match)

    return httpx.MockTransport(handler)


async def _token() -> str:
    return "test-token"


async def test_a_matching_message_yields_its_code() -> None:
    messages = [
        _gmail_message(
            "m1", "no-reply@greenhouse.io", "Your verification code is 482913."
        )
    ]
    client = httpx.AsyncClient(transport=_api(messages))
    reader = GmailVerificationReader(token_provider=_token, client=client)
    found = await reader.fetch_code(sender_domain="greenhouse.io", not_before=NOW)
    assert found is not None and found.code == "482913"
    await client.aclose()


async def test_a_mailbox_of_other_peoples_mail_yields_nothing() -> None:
    messages = [
        _gmail_message("m1", "offers@marketing.example.test", "Your code is 482913."),
        _gmail_message("m2", "no-reply@greenhouse.io", "Your account 99123 is ready."),
    ]
    client = httpx.AsyncClient(transport=_api(messages))
    reader = GmailVerificationReader(token_provider=_token, client=client)
    found = await reader.fetch_code(sender_domain="greenhouse.io", not_before=NOW)
    assert found is None
    await client.aclose()


async def test_the_token_provider_exchanges_the_refresh_token_once_and_caches():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == "/token"
        assert b"grant_type=refresh_token" in request.content
        assert b"refresh_token=the-refresh-token" in request.content
        return httpx.Response(
            200, json={"access_token": "fresh-token", "expires_in": 3600}
        )

    from app.infrastructure.email.gmail_reader import GoogleOAuthTokenProvider

    provider = GoogleOAuthTokenProvider(
        client_id="client-id",
        client_secret="client-secret",
        refresh_token="the-refresh-token",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert await provider() == "fresh-token"
    assert await provider() == "fresh-token"
    assert len(calls) == 1


async def test_an_expired_cached_token_is_refreshed():
    issued = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        issued["n"] += 1
        return httpx.Response(
            200, json={"access_token": f"token-{issued['n']}", "expires_in": 30}
        )

    from app.infrastructure.email.gmail_reader import GoogleOAuthTokenProvider

    provider = GoogleOAuthTokenProvider(
        client_id="client-id",
        client_secret="client-secret",
        refresh_token="the-refresh-token",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert await provider() == "token-1"
    # expires_in under the 60-second early-refresh margin counts as expired
    assert await provider() == "token-2"
    assert issued["n"] == 2
