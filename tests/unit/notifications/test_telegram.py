"""Unit tests: Telegram delivery does not silently duplicate.

The failure mode this suite exists to prevent is one notification arriving
twice. The Bot API has no idempotency key, and `httpx` reports *every*
transport failure - including a read timeout that happens **after** the API has
already accepted the message - as one `HTTPError`. Classified the same way,
both look like "try again", and a retry re-sends a `READY_FOR_REVIEW` or a
`SUBMITTED` that the candidate has already read.

Three things are pinned here:

* a read timeout after the request was written is classified apart from a
  pre-send failure, and the dispatcher spends its budget on evidence instead of
  on a second copy;
* the client is built once and reused, so a notification is not a TCP and TLS
  handshake each time;
* nothing logged carries the message, the token or the chat id - and what *is*
  logged is a stable `application_id/notification_type` reference, so a
  duplicate is recognisable rather than silent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.config.settings import Settings, load_settings
from app.domain.common.errors import TransientError
from app.infrastructure.notifications.dispatch import (
    Classification,
    NotificationDispatcher,
    classify_delivery_error,
    delivery_uncertain,
    idempotency_reference,
    should_retry,
)
from app.infrastructure.notifications.telegram import (
    TRANSIENT_STATUS,
    DeliveryUncertainError,
    TelegramProvider,
    _raise_for_status,
)

pytestmark = pytest.mark.unit

MODEL_ROLES = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

BOT_TOKEN = "settings-token"
SUBJECT = "Ready for review: Senior Engineer"
BODY = "An application is prepared and waiting for you."
METADATA = {"application_id": "app-42", "notification_type": "ready_for_review"}


def _settings(**overrides: Any) -> Settings:
    return load_settings(
        _env_file=None,
        environment="test",
        llm={"models": MODEL_ROLES},
        notifications={
            "enabled": True,
            "telegram_enabled": True,
            "telegram_bot_token": BOT_TOKEN,
            "telegram_chat_id": "chat-1",
            **overrides,
        },
    )


def _transport(
    failure: BaseException | None = None,
) -> tuple[httpx.MockTransport, list[str]]:
    """The Bot API, answered by a handler, plus the URLs it was asked for."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if failure is not None:
            raise failure
        return httpx.Response(200, json={"ok": True})

    return httpx.MockTransport(handler), seen


def _provider(
    failure: BaseException | None = None,
    *,
    settings: Settings | None = None,
) -> tuple[TelegramProvider, list[str]]:
    transport, seen = _transport(failure)
    provider = TelegramProvider(
        settings or _settings(), client=httpx.AsyncClient(transport=transport)
    )
    return provider, seen


async def _send(provider: TelegramProvider) -> None:
    await provider.send(
        recipient="chat-1", subject=SUBJECT, body=BODY, metadata=METADATA
    )


def _dispatcher(
    provider: TelegramProvider, *, max_attempts: int = 3
) -> NotificationDispatcher:
    async def _never_sleep(_seconds: float) -> None:
        return None

    return NotificationDispatcher(
        provider=provider,
        max_attempts=max_attempts,
        sleep=_never_sleep,
    )


# ---------------------------------------------------------------------------
# A timeout that may already have delivered
# ---------------------------------------------------------------------------


async def test_a_read_timeout_after_the_request_is_classified_apart() -> None:
    """Not "unreachable": the message may already be on Telegram's servers."""
    provider, _seen = _provider(httpx.ReadTimeout("the read timed out"))
    with pytest.raises(DeliveryUncertainError) as failure:
        await _send(provider)

    assert delivery_uncertain(failure.value) is True
    # Still transient - the channel is healthy - so the taxonomy is not bent.
    assert isinstance(failure.value, TransientError)
    assert classify_delivery_error(failure.value) is Classification.TRANSIENT
    # The URL carries the token, so neither the message nor the transport text
    # may travel in the error.
    assert BOT_TOKEN not in str(failure.value)
    assert BOT_TOKEN not in str(failure.value.details)


async def test_a_read_timeout_after_the_request_is_never_retried() -> None:
    """The whole defect: a retry here is a second copy, not a second chance."""
    provider, seen = _provider(httpx.ReadTimeout("the read timed out"))
    result = await _dispatcher(provider).deliver(
        recipient="chat-1", subject=SUBJECT, body=BODY, metadata=METADATA
    )
    assert len(seen) == 1, "a timeout after delivery must not be re-sent"
    assert result.outcome.value == "uncertain"
    assert result.attempts == 1
    assert result.sent is False
    assert result.attempt_log[0].delivery_uncertain is True
    assert result.attempt_log[0].retry is False


async def test_a_connect_failure_could_not_have_delivered_and_is_retried() -> None:
    """The pairing that makes the distinction real: pre-send, retry."""
    provider, seen = _provider(httpx.ConnectError("api.telegram.org is unreachable"))
    result = await _dispatcher(provider).deliver(
        recipient="chat-1", subject=SUBJECT, body=BODY, metadata=METADATA
    )
    assert len(seen) == 3
    assert result.outcome.value == "exhausted"
    assert result.attempts == 3
    assert all(not attempt.delivery_uncertain for attempt in result.attempt_log)


async def test_the_uncertainty_flag_outranks_the_retry_budget() -> None:
    """`should_retry` answers `False` where the taxonomy would have said yes."""
    uncertain = DeliveryUncertainError()
    assert should_retry(uncertain, attempt=1, max_attempts=5) is False
    assert should_retry(TransientError("blip"), attempt=1, max_attempts=5) is True


async def test_a_write_timeout_is_also_uncertain() -> None:
    """`WriteTimeout` and `PoolTimeout` share the shape: sent, unconfirmed."""
    for failure in (
        httpx.WriteTimeout("the write timed out"),
        httpx.PoolTimeout("the pool timed out"),
    ):
        provider, _seen = _provider(failure)
        with pytest.raises(DeliveryUncertainError):
            await _send(provider)


async def test_a_transport_status_is_still_classified_by_status_code() -> None:
    """The two classifications are independent: a 429 stays transient."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(_rate_limited()))
    provider = TelegramProvider(_settings(), client=client)
    with pytest.raises(TransientError) as failure:
        await _send(provider)
    assert delivery_uncertain(failure.value) is False
    assert should_retry(failure.value, attempt=1, max_attempts=3) is True


def _rate_limited() -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"description": "Too Many Requests"})

    return handler


# ---------------------------------------------------------------------------
# The stable reference
# ---------------------------------------------------------------------------


def test_a_reference_names_one_notification() -> None:
    assert idempotency_reference(METADATA) == "app-42/ready_for_review"


def test_a_reference_is_stable_across_the_same_notification() -> None:
    """Stability is the whole point: a duplicate has to be *recognisable*."""
    assert idempotency_reference(dict(METADATA)) == idempotency_reference(
        dict(METADATA)
    )


def test_a_reference_is_absent_rather_than_partial() -> None:
    assert idempotency_reference({"application_id": "app-42"}) is None
    assert idempotency_reference({"notification_type": "submitted"}) is None
    assert idempotency_reference({}) is None
    assert idempotency_reference(None) is None


def test_a_reference_carries_identifiers_only() -> None:
    reference = idempotency_reference(METADATA)
    assert reference is not None
    assert SUBJECT not in reference
    assert BODY not in reference


DISPATCH_LOGGER = "app.infrastructure.notifications.dispatch"


def _dispatcher_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == DISPATCH_LOGGER]


async def test_the_reference_reaches_the_log_and_the_message_does_not(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """At-least-once is only honest if the duplicate can be seen."""
    provider, _seen = _provider()
    with caplog.at_level(logging.INFO, logger=DISPATCH_LOGGER):
        await _dispatcher(provider).deliver(
            recipient="chat-1", subject=SUBJECT, body=BODY, metadata=METADATA
        )
    records = _dispatcher_records(caplog)
    assert records, caplog.text
    assert getattr(records[0], "reference", None) == "app-42/ready_for_review"
    # Nothing about *what* was sent is on the record.
    for record in records:
        assert BODY not in str(record.msg)
        assert BODY not in str(record.args)
        assert BOT_TOKEN not in str(vars(record))


async def test_a_duplicated_delivery_shares_one_reference(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two sends of one notification: two lines, one reference."""
    provider, _seen = _provider()
    dispatcher = _dispatcher(provider)
    metadata = dict(METADATA)
    with caplog.at_level(logging.INFO, logger=DISPATCH_LOGGER):
        await dispatcher.deliver(
            recipient="chat-1", subject=SUBJECT, body=BODY, metadata=metadata
        )
        await dispatcher.deliver(
            recipient="chat-1", subject=SUBJECT, body=BODY, metadata=metadata
        )
    references = [
        getattr(record, "reference", None) for record in _dispatcher_records(caplog)
    ]
    assert references == ["app-42/ready_for_review"] * 2, (
        "the same reference twice is the visible duplicate"
    )


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


def _install_counting_client(
    monkeypatch: pytest.MonkeyPatch, created: list[httpx.AsyncClient]
) -> None:
    """Replace `httpx.AsyncClient` with a factory that records what it built.

    The real class is captured first: patching the module attribute and then
    calling it from inside the factory would recurse into the patch.
    """

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        transport, _seen = _transport()
        client = real_client_factory(transport=transport, **kwargs)
        created.append(client)
        return client

    real_client_factory = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", factory)


async def test_the_client_is_built_once_and_reused_across_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One connection pool, not one per notification."""
    created: list[httpx.AsyncClient] = []
    _install_counting_client(monkeypatch, created)
    provider = TelegramProvider(_settings())

    await _send(provider)
    first = provider._client
    await _send(provider)

    assert len(created) == 1, (
        "a provider that builds a client per send leaks a pool each time"
    )
    assert provider._client is first


async def test_aclose_closes_what_the_provider_owns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[httpx.AsyncClient] = []
    _install_counting_client(monkeypatch, created)
    provider = TelegramProvider(_settings())
    await _send(provider)
    owned = provider._client
    assert owned is not None

    await provider.aclose()
    assert provider._client is None
    assert owned.is_closed

    # A second send gets a working client rather than a closed one.
    await _send(provider)
    assert len(created) == 2


async def test_an_injected_client_is_never_closed_by_the_provider() -> None:
    """The caller owns the lifetime of a client it injected."""
    provider, seen = _provider()
    injected = provider._client
    assert injected is not None
    await _send(provider)

    await provider.aclose()

    assert provider._client is injected
    assert injected.is_closed is False
    assert len(seen) == 1


async def test_aclose_is_idempotent_and_safe_before_any_send() -> None:
    provider, _seen = _provider()
    await provider.aclose()
    await provider.aclose()
    assert provider._client is not None


async def test_the_shared_client_honours_the_configured_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_timeouts: list[Any] = []

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        seen_timeouts.append(kwargs.get("timeout"))
        transport, _seen = _transport()
        return real_client_factory(transport=transport, **kwargs)

    real_client_factory = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    provider = TelegramProvider(_settings(http_timeout_seconds=7))
    await _send(provider)

    assert seen_timeouts == [7]


async def test_every_transient_status_is_still_transient() -> None:
    """The status classification is untouched by the timeout distinction."""
    for status in sorted(TRANSIENT_STATUS):
        with pytest.raises(TransientError) as failure:
            _raise_for_status(status, '{"description":"try later"}')
        assert delivery_uncertain(failure.value) is False
