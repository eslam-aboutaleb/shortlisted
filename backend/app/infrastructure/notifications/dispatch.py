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

**A delivery that might already have arrived is never re-sent.** There is no
idempotency key on either channel, so a retry after a read timeout is a second
message. `delivery_uncertain` is the one thing a provider can say that
outranks the retry decision: when it is set, the attempt budget is spent on
evidence rather than on another copy of the same notification, and the outcome
says `uncertain` rather than `exhausted`.
"""

from __future__ import annotations

import logging
import smtplib
from collections.abc import Awaitable, Callable, Mapping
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
    """How one attempt was read.

    A failure is read in the taxonomy's own words; a success has no failure to
    read, so it gets its own member rather than borrowing one.
    """

    TRANSIENT = "transient"
    PERMANENT = "permanent"
    UNCLASSIFIED = "unclassified"
    #: There was no failure to read: the attempt delivered.
    SUCCEEDED = "succeeded"


class DeliveryOutcome(StrEnum):
    """What a delivery attempt sequence ended in."""

    SENT = "sent"
    #: The failure was a refusal: no further attempt was made.
    PERMANENT_FAILURE = "permanent_failure"
    #: The attempt budget was spent on a failure that might have succeeded later.
    EXHAUSTED = "exhausted"
    #: The last attempt may already have delivered the message, so no further
    #: attempt was made: a retry would be a second copy, not a second chance.
    UNCERTAIN = "uncertain"


#: The `DomainError.details` key a provider sets when a failure may already
#: have delivered the message. A key rather than a class, so a provider in
#: another channel can set it without importing the Telegram error type.
DELIVERY_UNCERTAIN: Final[str] = "delivery_uncertain"

#: The metadata keys a stable delivery reference is built from. Identifiers
#: only: a reference names *which* notification, never what it said.
REFERENCE_KEYS: Final[tuple[str, ...]] = ("application_id", "notification_type")


def delivery_uncertain(error: BaseException) -> bool:
    """Whether a failure may already have delivered the message.

    The one signal that outranks the retry budget. A read timeout after the
    request was written is not "nothing happened": the server may have taken
    the message and lost the answer, so the honest reading is "delivered,
    unconfirmed" and the honest action is to stop and report it.
    """
    details = getattr(error, "details", None)
    if not isinstance(details, Mapping):
        return False
    return details.get(DELIVERY_UNCERTAIN) is True


def idempotency_reference(metadata: Mapping[str, Any] | None) -> str | None:
    """`application_id/notification_type`, or `None` when either is missing.

    A stable name for one notification. Neither channel accepts an idempotency
    key, so this cannot prevent a duplicate; it makes one visible, because two
    log lines that share a reference are the same message sent twice rather
    than two notifications.
    """
    if not metadata:
        return None
    parts = [str(metadata.get(key) or "").strip() for key in REFERENCE_KEYS]
    if not all(parts):
        return None
    return "/".join(parts)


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
    #: Whether this attempt may already have delivered the message, which is
    #: why it was not followed by another one.
    delivery_uncertain: bool = False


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

    The taxonomy says "retry" and this still answers `False` for one case: a
    failure that may already have delivered the message. There is no idempotency
    key on either channel, so a second send is a second message rather than a
    second chance.
    """
    if delivery_uncertain(error):
        return False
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
        reference = idempotency_reference(metadata)
        while attempt < self._max_attempts:
            attempt += 1
            try:
                await self._provider.send(
                    recipient=recipient, subject=subject, body=body, metadata=metadata
                )
            except Exception as exc:  # any channel failure is an answer, not a crash
                classified = translate(exc)
                uncertain = delivery_uncertain(exc)
                decision = decide_retry(
                    classified,
                    attempt=attempt,
                    max_attempts=self._max_attempts,
                    base_delay_seconds=self._base,
                    max_delay_seconds=MAX_DELAY_SECONDS,
                )
                # The taxonomy's answer, narrowed by the one thing it cannot
                # know: this attempt may already have delivered the message.
                retry = decision.retry and not uncertain
                last = DeliveryAttempt(
                    attempt=attempt,
                    classification=classify_delivery_error(exc),
                    retry=retry,
                    error_code=classified.code,
                    delay_seconds=decision.countdown,
                    delivery_uncertain=uncertain,
                )
                log.append(last)
                logger.warning(
                    "notification attempt failed",
                    extra={
                        "channel": self._provider.name,
                        "attempt": attempt,
                        "classification": str(last.classification),
                        "retry": retry,
                        "error_code": classified.code,
                        "reference": reference,
                        "delivery_uncertain": uncertain,
                    },
                )
                if not retry:
                    break
                await self._sleep(decision.countdown or 0.0)
                continue
            # A success has no failure to classify, so it gets its own member
            # rather than borrowing `TRANSIENT` and misreporting the log.
            log.append(
                DeliveryAttempt(
                    attempt=attempt,
                    classification=Classification.SUCCEEDED,
                    retry=False,
                )
            )
            logger.info(
                "notification delivered",
                extra={
                    "channel": self._provider.name,
                    "attempt": attempt,
                    "reference": reference,
                },
            )
            return DeliveryResult(
                outcome=DeliveryOutcome.SENT, attempts=attempt, attempt_log=tuple(log)
            )

        assert last is not None  # a loop that never ran cannot reach here
        if last.classification is Classification.PERMANENT:
            outcome = DeliveryOutcome.PERMANENT_FAILURE
        elif last.delivery_uncertain:
            outcome = DeliveryOutcome.UNCERTAIN
        else:
            outcome = DeliveryOutcome.EXHAUSTED
        return DeliveryResult(outcome=outcome, attempts=attempt, attempt_log=tuple(log))


__all__ = [
    "DELIVERY_UNCERTAIN",
    "MAX_DELAY_SECONDS",
    "REFERENCE_KEYS",
    "UNKNOWN_ERROR_ATTEMPTS",
    "Classification",
    "DeliveryAttempt",
    "DeliveryOutcome",
    "DeliveryResult",
    "NotificationDispatcher",
    "classify_delivery_error",
    "delivery_uncertain",
    "idempotency_reference",
    "should_retry",
    "translate",
]
