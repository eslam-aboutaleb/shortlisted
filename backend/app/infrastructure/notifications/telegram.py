"""Telegram delivery over the Bot API.

The token is a credential and the chat id is a routing address; neither ever
leaves this process in an error message. `httpx` is already a dependency, so
this provider adds nothing.

**Status codes are classified before the taxonomy sees them**, because the Bot
API reports a revoked token and a rate limit in the same shape and they must
not be treated alike: `401` will never succeed on a retry, `429` is the API
asking for patience.

The token travels in the URL path, which is how the Bot API authenticates, so
the URL is never logged, never recorded in an error, and never persisted.
"""

from __future__ import annotations

import logging
from typing import Any, Final

import httpx

from app.config.settings import Settings
from app.domain.common.errors import (
    DomainError,
    PermanentError,
    TransientError,
    UnknownError,
)

logger = logging.getLogger(__name__)

#: `429` is the API's own rate limit; retrying after the delay it asks for is
#: the correct behaviour, and retrying immediately is not.
TRANSIENT_STATUS: Final[frozenset[int]] = frozenset({408, 425, 429, 500, 502, 503, 504})

#: Nothing above 100 characters is needed to identify a message in a log.
MAX_DESCRIPTION: Final[int] = 100


class TelegramProvider:
    """`NotificationProvider` over the Telegram Bot API."""

    name = "telegram"

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = client
        self._owns_client = client is None

    async def send(
        self,
        *,
        recipient: str,
        subject: str,
        body: str,
        metadata: dict[str, Any] | None = None,  # noqa: ARG002 - the port's signature
    ) -> None:
        channel = self._settings.notifications
        if not channel.telegram_enabled:
            raise PermanentError("telegram notifications are not enabled")
        if not channel.telegram_bot_token or not recipient:
            raise PermanentError("telegram notifications are enabled but unaddressed")
        client = self._client or httpx.AsyncClient(timeout=channel.http_timeout_seconds)
        try:
            response = await client.post(
                self._endpoint(recipient),
                json={"text": f"{subject}\n\n{body}"},
            )
        except httpx.HTTPError as exc:
            # An `httpx` transport failure carries the URL in its message, and
            # the URL carries the token. Classify it and drop the text.
            raise TransientError("the telegram channel is unreachable") from exc
        finally:
            if self._owns_client:
                await client.aclose()
        _raise_for_status(response.status_code, response.text)

    def _endpoint(self, chat_id: str) -> str:
        channel = self._settings.notifications
        return (
            f"{channel.telegram_api_base.rstrip('/')}/bot{channel.telegram_bot_token}"
            f"/sendMessage?chat_id={chat_id}"
        )


def _raise_for_status(status_code: int, body: str) -> None:
    """Translate a Bot API reply into the project's taxonomy.

    The body's description is truncated and discarded from the message: it is
    the server's rendering of whatever was sent, and it must not end up in a
    log line or a notification row.
    """
    if 200 <= status_code < 300:
        return
    if status_code in TRANSIENT_STATUS:
        raise TransientError(
            "the telegram channel is temporarily unavailable",
            details={"status_code": status_code, "description": _description(body)},
        )
    if 400 <= status_code < 500:
        raise PermanentError(
            "the telegram channel refused the message",
            details={"status_code": status_code, "description": _description(body)},
        )
    raise UnknownError(
        "the telegram channel replied in an unclassified way",
        details={"status_code": status_code},
    )


def _description(body: str) -> str:
    """At most a truncated, token-free excerpt of the API's own explanation."""
    return body[:MAX_DESCRIPTION]


def is_retryable(error: DomainError) -> bool:
    """Whether the taxonomy considers this refusal worth another attempt."""
    from app.infrastructure.notifications.dispatch import should_retry

    return should_retry(error, attempt=1, max_attempts=2)


__all__ = ["MAX_DESCRIPTION", "TRANSIENT_STATUS", "TelegramProvider", "is_retryable"]
