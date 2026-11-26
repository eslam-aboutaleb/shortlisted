"""Unit tests: notification retry classification comes from the error taxonomy.

The failure mode this suite exists to prevent is a second retry policy. A
notification layer that invents its own notion of "retryable" drifts from the
one the workers use, and then a permanent failure - a bad address, a revoked
bot token - gets hammered five times against a server that will never accept
it, while a genuinely transient blip gets given up on.

Two things are pinned here:

* the classification agrees, error class by error class, with
  `app.workers.checkpoints.decide_retry` - the policy the rest of the system
  already uses, imported rather than reimplemented;
* a permanent failure stops. The attempt counter, not the return value, is
  what proves it: a stubbed transport that "succeeded" would prove only that
  the code called the stub.
"""

from __future__ import annotations

import smtplib

import pytest

from app.domain.common.errors import (
    BlockedError,
    NeedsUserActionError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.infrastructure.notifications.dispatch import (
    DeliveryOutcome,
    NotificationDispatcher,
    classify_delivery_error,
    should_retry,
)

pytestmark = pytest.mark.unit

TAXONOMY_ERRORS = [
    TransientError("blip"),
    PermanentError("no"),
    NeedsUserActionError("you"),
    BlockedError("policy"),
    UnknownError("unclassified"),
]


class _AlwaysFails:
    """A transport that never succeeds and counts what it was asked to do."""

    name = "stub"

    def __init__(self, error: Exception) -> None:
        self._error = error
        self.attempts = 0

    async def send(self, **kwargs: object) -> None:
        self.attempts += 1
        raise self._error


class _Succeeds:
    name = "stub"

    def __init__(self) -> None:
        self.attempts = 0
        self.sent: list[dict[str, object]] = []

    async def send(self, **kwargs: object) -> None:
        self.attempts += 1
        self.sent.append(dict(kwargs))


def _dispatcher(provider: object, *, max_attempts: int = 3) -> NotificationDispatcher:
    async def _never_sleep(_seconds: float) -> None:
        return None

    return NotificationDispatcher(
        provider=provider,  # type: ignore[arg-type]
        max_attempts=max_attempts,
        sleep=_never_sleep,
    )


@pytest.mark.parametrize("error", TAXONOMY_ERRORS, ids=lambda e: type(e).__name__)
def test_the_classification_matches_the_worker_policy_for_every_taxonomy_class(
    error: Exception,
) -> None:
    """The notification layer reads the taxonomy; it does not restate it."""
    from app.workers.checkpoints import decide_retry

    taxonomy_says_retry = decide_retry(error=error, attempt=1, max_attempts=3).retry
    assert should_retry(error, attempt=1, max_attempts=3) is taxonomy_says_retry


@pytest.mark.parametrize(
    "error",
    TAXONOMY_ERRORS,
    ids=lambda e: type(e).__name__,
)
def test_every_attempt_number_classifies_the_same_way_as_the_worker_policy(
    error: Exception,
) -> None:
    from app.workers.checkpoints import decide_retry

    for attempt in (1, 2, 3):
        assert (
            should_retry(error, attempt=attempt, max_attempts=3)
            is decide_retry(error=error, attempt=attempt, max_attempts=3).retry
        )


def test_a_permanent_failure_is_permanent_even_on_the_first_attempt() -> None:
    assert (
        should_retry(PermanentError("unknown recipient"), attempt=1, max_attempts=5)
        is False
    )


def test_a_transient_failure_is_retried_up_to_the_attempt_budget() -> None:
    assert should_retry(TransientError("timeout"), attempt=1, max_attempts=3) is True
    assert should_retry(TransientError("timeout"), attempt=2, max_attempts=3) is True
    # Attempt 3 of 3 has spent the budget, whatever the error class says.
    assert should_retry(TransientError("timeout"), attempt=3, max_attempts=3) is False


def test_an_unclassified_error_gets_exactly_one_retry() -> None:
    """The rule, not a new one: unknown is retried once, then given up on."""
    assert should_retry(UnknownError("?"), attempt=1, max_attempts=5) is True
    assert should_retry(UnknownError("?"), attempt=2, max_attempts=5) is False


def test_a_classification_carries_a_code_a_log_line_can_use() -> None:
    """A code, not a message: the message may quote a server response."""
    assert classify_delivery_error(PermanentError("550 no such user")) == "permanent"
    assert (
        classify_delivery_error(TransientError("421 service not available"))
        == "transient"
    )
    assert classify_delivery_error(UnknownError("?")) == "unclassified"
    assert classify_delivery_error(RuntimeError("socket closed")) == "unclassified"


# ---------------------------------------------------------------------------
# Attempts
# ---------------------------------------------------------------------------


async def test_a_permanent_failure_sends_exactly_one_attempt() -> None:
    provider = _AlwaysFails(PermanentError("550 unknown recipient"))
    result = await _dispatcher(provider).deliver(
        recipient="nobody@example.test",
        subject="s",
        body="b",
    )
    assert provider.attempts == 1, "a refusal must not be retried"
    assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE
    assert result.attempts == 1


async def test_a_blocked_send_sends_exactly_one_attempt() -> None:
    provider = _AlwaysFails(BlockedError("compliance refuses this channel"))
    result = await _dispatcher(provider).deliver(
        recipient="a@b.test", subject="s", body="b"
    )
    assert provider.attempts == 1
    assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE


async def test_a_transient_failure_is_retried_and_the_attempts_are_reported() -> None:
    provider = _AlwaysFails(TransientError("421 try later"))
    result = await _dispatcher(provider, max_attempts=3).deliver(
        recipient="a@b.test", subject="s", body="b"
    )
    assert provider.attempts == 3
    assert result.outcome is DeliveryOutcome.EXHAUSTED
    assert [record.attempt for record in result.attempt_log] == [1, 2, 3]
    assert [record.classification for record in result.attempt_log] == ["transient"] * 3


async def test_every_attempt_records_its_own_classification() -> None:
    """A mixed run - transient, transient, permanent - stops at the refusal."""

    class _FlakyThenRefuses:
        name = "stub"

        def __init__(self) -> None:
            self.attempts = 0

        async def send(self, **kwargs: object) -> None:
            self.attempts += 1
            if self.attempts < 3:
                raise TransientError("421 later")
            raise PermanentError("550 mailbox unavailable")

    provider = _FlakyThenRefuses()
    result = await _dispatcher(provider, max_attempts=5).deliver(
        recipient="a@b.test", subject="s", body="b"
    )
    assert provider.attempts == 3
    assert [record.classification for record in result.attempt_log] == [
        "transient",
        "transient",
        "permanent",
    ]
    assert [record.retry for record in result.attempt_log] == [True, True, False]
    assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE


async def test_the_backoff_grows_with_the_attempt() -> None:
    provider = _AlwaysFails(TransientError("421 later"))
    slept: list[float] = []

    async def _record(seconds: float) -> None:
        slept.append(seconds)

    dispatcher = NotificationDispatcher(
        provider=provider,  # type: ignore[arg-type]
        max_attempts=4,
        sleep=_record,
        backoff_base_seconds=2.0,
    )
    result = await dispatcher.deliver(recipient="a@b.test", subject="s", body="b")
    assert slept == [2.0, 4.0, 8.0]
    assert result.attempts == 4


async def test_a_delivery_that_succeeds_is_recorded_once() -> None:
    provider = _Succeeds()
    result = await _dispatcher(provider).deliver(
        recipient="a@b.test", subject="s", body="b"
    )
    assert provider.attempts == 1
    assert result.outcome is DeliveryOutcome.SENT
    assert result.attempts == 1
    assert provider.sent[0]["recipient"] == "a@b.test"


async def test_the_backoff_is_never_slept_after_a_permanent_failure() -> None:
    """Zero sleeps, not zero retries: the proof there was nothing to wait for."""
    provider = _AlwaysFails(PermanentError("550 no such user"))
    slept: list[float] = []

    async def _record(seconds: float) -> None:
        slept.append(seconds)

    dispatcher = NotificationDispatcher(
        provider=provider,  # type: ignore[arg-type]
        max_attempts=5,
        sleep=_record,
    )
    await dispatcher.deliver(recipient="a@b.test", subject="s", body="b")
    assert slept == []


# ---------------------------------------------------------------------------
# Provider-specific classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (smtplib.SMTPServerDisconnected("connection closed"), "transient"),
        (smtplib.SMTPConnectError(421, "service unavailable"), "transient"),
        (TimeoutError("timed out"), "transient"),
        (smtplib.SMTPAuthenticationError(535, "bad credentials"), "permanent"),
        (smtplib.SMTPRecipientsRefused({}), "permanent"),
        (smtplib.SMTPNotSupportedError(502, "STARTTLS refused"), "permanent"),
        (smtplib.SMTPResponseException(550, "no such user"), "permanent"),
    ],
    ids=lambda value: type(value).__name__,
)
def test_smtp_failures_are_classified_before_they_reach_the_taxonomy(
    error: Exception, expected: str
) -> None:
    assert classify_delivery_error(error) == expected


async def test_an_smtp_refusal_costs_one_attempt_not_five() -> None:
    provider = _AlwaysFails(smtplib.SMTPRecipientsRefused({}))
    result = await _dispatcher(provider, max_attempts=5).deliver(
        recipient="nobody@example.test", subject="s", body="b"
    )
    assert provider.attempts == 1
    assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE
