"""Notification delivery and its retry policy.

**Classification is the project's, not this module's.** `should_retry` is a
thin wrapper over `app.workers.checkpoints.decide_retry`, the same function a
Celery task uses, so a notification cannot develop a second opinion about what
deserves another attempt. The wrapper exists only to name the argument order;
the decision itself comes from the taxonomy, where `TransientError` is the
retryable class, `NON_RETRYABLE` never is, and an unclassified failure is
retried exactly once.

**A transport failure is classified before the taxonomy sees it.** SMTP and the
Telegram Bot API both report refusals as exception classes and status codes
rather than as domain errors, and those two vocabularies do not line up: an
SMTP `550 no such user` looks like a generic exception to the taxonomy and
would be retried once for no reason. `translate` maps each transport failure
onto the taxonomy class that describes it, so the retry decision is made in the
project's own terms instead of the library's.

**The attempt log is the evidence.** Every attempt records its number, its
classification and whether it was retried, so a caller can prove a permanent
failure stopped rather than infer it from a return value.
"""

from __future__ import annotations

import logging
import smtplib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from app.domain.common.errors import (
    NON_RETRYABLE,
    DomainError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.domain.ports import NotificationProvider
from app.workers.checkpoints import (
    DEFAULT_RETRY_BASE_SECONDS,
    UNKNOWN_ERROR_ATTEMPTS,
    decide_retry,
)

logger = logging.getLogger(__name__)

#: Cap on the exponential backoff between attempts.
MAX_DELAY_SECONDS: Final[float] = 600.0


class Classification(StrEnum):
    """How a failure was read, in the taxonomy's own words."""

    TRANSIENT = "transient"
    PERMANENT = "permanent"
    UNCLASSIFIED = "unclassified"


class DeliveryOutcome(StrEnum):
    """What a delivery attempt sequence ended in."""

    SENT = "sent"
    #: The failure was a refusal: no further attempt was made.
    PERMANENT_FAILURE = "permanent_failure"
    #: The attempt budget was spent on a failure that might have succeeded later.
    EXHAUSTED = "exhausted"


@dataclass(frozen=True, slots=True)
class DeliveryAttempt:
    """One attempt, as it happened."""

    #: 1-based position in this delivery's attempt sequence.
    attempt: int
    classification: Classification
    #: Whether this attempt was followed by another one.
    retry: bool
    #: The taxonomy's own code, safe for a log line: an exception message may
    #: quote a server response, which can carry an address.
    error_code: str | None = None
    delay_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """The outcome of a delivery, with the evidence behind it."""

    outcome: DeliveryOutcome
    attempts: int
    attempt_log: tuple[DeliveryAttempt, ...]

    @property
    def sent(self) -> bool:
        return self.outcome is DeliveryOutcome.SENT


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


#: SMTP failures that mean "the server or the network misbehaved". Retrying is
#: reasonable: a 4xx reply is the server asking for later.
_SMTP_TRANSIENT: Final[tuple[type[BaseException], ...]] = (
    smtplib.SMTPServerDisconnected,
    smtplib.SMTPConnectError,
    smtplib.SMTPResponseException,
    ConnectionError,
    TimeoutError,
    OSError,
)

#: SMTP failures that mean "this will never work", whatever the code says.
#: `SMTPAuthenticationError`, `SMTPRecipientsRefused` and `SMTPNotSupportedError`
#: are all `SMTPResponseException` subclasses, so they are matched first.
_SMTP_PERMANENT: Final[tuple[type[BaseException], ...]] = (
    smtplib.SMTPAuthenticationError,
    smtplib.SMTPRecipientsRefused,
    smtplib.SMTPSenderRefused,
    smtplib.SMTPNotSupportedError,
    smtplib.SMTPDataError,
)


def classify_delivery_error(error: BaseException) -> Classification:  # noqa: PLR0911
    """Read one failure as transient, permanent, or unclassified.

    Order matters: the permanent SMTP classes are subclasses of the transient
    `SMTPResponseException`, so they are tested first and a revoked credential
    cannot be read as a temporary glitch.
    """
    # `NON_RETRYABLE` is the exact set of taxonomy classes that must not be
    # retried, matched by type as `decide_retry` itself matches it.
    if type(error) in NON_RETRYABLE:
        return Classification.PERMANENT
    if isinstance(error, TransientError):
        return Classification.TRANSIENT
    if isinstance(error, UnknownError):
        return Classification.UNCLASSIFIED
    if isinstance(error, _SMTP_PERMANENT):
        return Classification.PERMANENT
    # A 4xx SMTP reply raises `SMTPResponseException` with a 4xx code, and so
    # does a 5xx one. The code decides, not the class.
    if isinstance(error, smtplib.SMTPResponseException):
        return (
            Classification.TRANSIENT
            if 400 <= int(error.smtp_code) < 500
            else Classification.PERMANENT
        )
    if isinstance(error, _SMTP_TRANSIENT):
        return Classification.TRANSIENT
    return Classification.UNCLASSIFIED


def translate(error: BaseException) -> DomainError:
    """Express a transport failure in the project's taxonomy.

    The message is discarded: `smtplib` and `httpx` both put server text in
    it, and that text can quote the recipient address or the bot token. The
    taxonomy's `code` is what travels with the error instead.
    """
    if isinstance(error, DomainError):
        return error
    # `DomainError.code` defaults to the class name, which is exactly the safe
    # label wanted here: the library's own text stays out of the taxonomy.
    classification = classify_delivery_error(error)
    if classification is Classification.TRANSIENT:
        return TransientError("the notification channel is temporarily unavailable")
    if classification is Classification.PERMANENT:
        return PermanentError("the notification channel refused the message")
    return UnknownError("the notification channel failed in an unclassified way")


def should_retry(error: BaseException, *, attempt: int, max_attempts: int) -> bool:
    """Whether a failed attempt will be tried again.

    Delegates to the worker's `decide_retry`, so this cannot drift from the
    policy the rest of the system runs on. The transport is classified first,
    which is the one thing the worker path does not need to do.
    """
    return decide_retry(translate(error), attempt=attempt, max_attempts=max_attempts).retry


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


class NotificationDispatcher:
    """Send one message, retrying only what the taxonomy says is worth it."""

    def __init__(
        self,
        *,
        provider: NotificationProvider,
        max_attempts: int = 3,
        backoff_base_seconds: float = DEFAULT_RETRY_BASE_SECONDS,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        import asyncio

        self._provider = provider
        self._max_attempts = max(1, max_attempts)
        self._base = backoff_base_seconds
        self._sleep = sleep or asyncio.sleep

    async def deliver(
        self,
        *,
        recipient: str,
        subject: str,
        body: str,
        metadata: dict[str, Any] | None = None,
    ) -> DeliveryResult:
        """Deliver, and report every attempt that was made.

        Never raises for a delivery failure: the caller asked whether a message
        went out, and a channel that is down is an answer, not an exception.
        """
        log: list[DeliveryAttempt] = []
        attempt = 0
        last: DeliveryAttempt | None = None
        while attempt < self._max_attempts:
            attempt += 1
            try:
                await self._provider.send(
                    recipient=recipient, subject=subject, body=body, metadata=metadata
                )
            except Exception as exc:  # any channel failure is an answer, not a crash
                classified = translate(exc)
                retry = decide_retry(
                    classified,
                    attempt=attempt,
                    max_attempts=self._max_attempts,
                    base_delay_seconds=self._base,
                    max_delay_seconds=MAX_DELAY_SECONDS,
                )
                last = DeliveryAttempt(
                    attempt=attempt,
                    classification=classify_delivery_error(exc),
                    retry=retry.retry,
                    error_code=classified.code,
                    delay_seconds=retry.countdown,
                )
                log.append(last)
                logger.warning(
                    "notification attempt failed",
                    extra={
                        "channel": self._provider.name,
                        "attempt": attempt,
                        "classification": str(last.classification),
                        "retry": retry.retry,
                        "error_code": classified.code,
                    },
                )
                if not retry.retry:
                    break
                await self._sleep(retry.countdown or 0.0)
                continue
            log.append(
                DeliveryAttempt(
                    attempt=attempt,
                    classification=Classification.TRANSIENT,
                    retry=False,
                )
            )
            return DeliveryResult(
                outcome=DeliveryOutcome.SENT, attempts=attempt, attempt_log=tuple(log)
            )

        assert last is not None  # a loop that never ran cannot reach here
        outcome = (
            DeliveryOutcome.PERMANENT_FAILURE
            if last.classification is Classification.PERMANENT
            else DeliveryOutcome.EXHAUSTED
        )
        return DeliveryResult(outcome=outcome, attempts=attempt, attempt_log=tuple(log))


__all__ = [
    "MAX_DELAY_SECONDS",
    "UNKNOWN_ERROR_ATTEMPTS",
    "Classification",
    "DeliveryAttempt",
    "DeliveryOutcome",
    "DeliveryResult",
    "NotificationDispatcher",
    "classify_delivery_error",
    "should_retry",
    "translate",
]
