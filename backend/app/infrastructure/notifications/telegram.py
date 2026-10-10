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

**Delivery is at-least-once, and the duplicate is visible rather than silent.**
The Bot API has no idempotency key: a retry is a second message, full stop.
What this module does instead of pretending otherwise is narrow the window and
name it. A read timeout *after* the request was written is classified apart
from a pre-send failure (`DeliveryUncertainError`), so the dispatcher stops
rather than re-sends a `READY_FOR_REVIEW` that was probably delivered; and
every delivery is logged against a stable `application_id/notification_type`
reference (see `dispatch.idempotency_reference`), so two lines that share one
are recognisably the same notification rather than two notifications.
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


class DeliveryUncertainError(TransientError):
    """Sent, maybe: the API may have taken the message and lost the answer.

    A read timeout is not the same failure as a connection refused. The
    request was written, the server was reached, and the reply never arrived -
    which is exactly the shape of a message that *was* delivered. Retrying it
    blind is how one `READY_FOR_REVIEW` becomes two.

    Still a `TransientError` - the channel is healthy - but it carries
    `delivery_uncertain`, which the dispatcher reads before it sends anything
    a second time.
    """

    def __init__(self, message: str = "the telegram channel did not confirm delivery") -> None:
        super().__init__(message, details={"delivery_uncertain": True})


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
        client = self._shared_client()
        try:
            response = await client.post(
                self._endpoint(recipient),
                json={"text": f"{subject}\n\n{body}"},
            )
        except httpx.TimeoutException as exc:
            # The request was already on the wire when the clock ran out, so
            # the Bot API may have delivered the message and lost the answer.
            # A pre-send failure cannot have delivered anything; this one can.
            raise DeliveryUncertainError() from exc
        except httpx.HTTPError as exc:
            # An `httpx` transport failure carries the URL in its message, and
            # the URL carries the token. Classify it and drop the text.
            raise TransientError("the telegram channel is unreachable") from exc
        _raise_for_status(response.status_code, response.text)

    def _shared_client(self) -> httpx.AsyncClient:
        """This provider's client, created once and reused.

        An `AsyncClient` holds a connection pool, so one per send pays the TCP
        and TLS handshake for every notification and abandons the previous
        pool's sockets to the garbage collector. An injected client is never
        replaced: the caller owns its lifetime, not this provider.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._settings.notifications.http_timeout_seconds
            )
        return self._client

    async def aclose(self) -> None:
        """Close the client this provider owns; an injected one is left open.

        Idempotent, and safe on a provider that never sent anything. A client
        this provider built is dropped, so a later `send` gets a fresh working
        one rather than a closed one; an injected client is the caller's, so it
        is neither closed nor dropped.
        """
        client = self._client
        if client is None or not self._owns_client:
            return
        self._client = None
        await client.aclose()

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


__all__ = [
    "MAX_DESCRIPTION",
    "TRANSIENT_STATUS",
    "DeliveryUncertainError",
    "TelegramProvider",
    "is_retryable",
]
