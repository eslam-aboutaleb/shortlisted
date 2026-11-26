"""The Gmail side of the verification reader: fetch narrow, believe nothing.

The adapter knows exactly one query - mail from one sender domain, newer
than the moment the wall appeared - and exactly one scope,
`gmail.readonly`, which the candidate grants to their own mailbox over
their own OAuth. Everything the response contains is handed to
`email_verification` as raw material; this file decides nothing about
what to believe.

OAuth note: the adapter takes an async `token_provider` callable rather
than a token, because a readonly token expires hourly and the consent
flow that mints it belongs to the candidate's account settings, not to
a job run. Wiring the consent screen and the token store is account
plumbing outside this module's scope.
"""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from app.application.application.email_verification import (
    RawMessage,
    VerificationCode,
    select_verification_code,
)

_API_ROOT = "https://gmail.googleapis.com/gmail/v1/users/me"
_TIMEOUT_SECONDS = 10.0

#: The scope string, kept visible so a reviewer can check the OAuth
#: consent asks for exactly this and nothing more.
REQUIRED_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class GmailVerificationReader:
    """Fetches candidate codes from the candidate's own mailbox."""

    def __init__(
        self,
        *,
        token_provider: Callable[[], Awaitable[str]],
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token_provider = token_provider
        self._client = client

    async def fetch_code(
        self,
        *,
        sender_domain: str,
        not_before: datetime,
        max_messages: int = 10,
    ) -> VerificationCode | None:
        """The single unambiguous code, or None to stop and notify."""
        messages = await self._fetch(sender_domain, max_messages)
        return select_verification_code(
            messages, sender_domain=sender_domain, not_before=not_before
        )

    async def _fetch(self, sender_domain: str, max_messages: int) -> list[RawMessage]:
        # The window is Gmail's own coarse one; the precise `not_before`
        # check runs on the parsed dates in `select_verification_code`.
        token = await self._token_provider()
        headers = {"Authorization": f"Bearer {token}"}
        async with self._client or httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            listing = await client.get(
                f"{_API_ROOT}/messages",
                headers=headers,
                params={
                    "q": f"from:{sender_domain} newer_than:10m",
                    "maxResults": str(max_messages),
                },
            )
            listing.raise_for_status()
            ids = [item["id"] for item in listing.json().get("messages", [])]
            messages: list[RawMessage] = []
            for message_id in ids:
                response = await client.get(
                    f"{_API_ROOT}/messages/{message_id}",
                    headers=headers,
                    params={"format": "full"},
                )
                response.raise_for_status()
                parsed = _parse_message(response.json())
                if parsed is not None:
                    messages.append(parsed)
            return messages


def _parse_message(payload: dict[str, Any]) -> RawMessage | None:
    """Headers plus plain text out of a Gmail `full` message, nothing else."""
    message = payload.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in message.get("headers", [])}
    sender = headers.get("from", "")
    subject = headers.get("subject", "")
    internal_ms = payload.get("internalDate")
    received_at = (
        datetime.fromtimestamp(int(internal_ms) / 1000, tz=UTC)
        if internal_ms is not None
        else datetime.now(UTC)
    )
    body = _plain_text(message)
    if not sender or not body:
        return None
    return RawMessage(sender=sender, subject=subject, body=body, received_at=received_at)


def _plain_text(part: dict[str, Any]) -> str:
    """The text/plain leaves of a MIME tree; HTML is not trusted either."""
    if part.get("mimeType") == "text/plain":
        data = part.get("body", {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", "replace")
        return ""
    pieces = [_plain_text(child) for child in part.get("parts", [])]
    return "\n".join(piece for piece in pieces if piece)
