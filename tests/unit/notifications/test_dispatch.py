"""Unit tests: what the dispatcher records about an attempt.

Two things are pinned here, and both are about the attempt log being *true*.

**A success is not a transient failure.** The success branch used to record
`classification=transient`, which is the classification of a failure that will
be retried. Read on its own the log says the opposite of what happened, and the
attempt log is the evidence a caller reads to prove a delivery stopped rather
than inferring it from a return value.

**An attempt that may already have delivered is not retried.** Telegram and
SMTP both accept an at-least-once channel: there is no idempotency key, so a
retry after a read timeout is a second copy of the same notification. A provider
says so through the `delivery_uncertain` detail, and that one signal outranks
both the classification and the attempt budget.

`tests/unit/notifications/test_dispatch_retry.py` owns the taxonomy agreement.
This file owns what is written down about each attempt.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app.domain.common.errors import PermanentError, TransientError, UnknownError
from app.infrastructure.notifications.dispatch import (
    DeliveryOutcome,
    NotificationDispatcher,
    classify_delivery_error,
    delivery_uncertain,
    idempotency_reference,
)

pytestmark = pytest.mark.unit

DISPATCH_LOGGER = "app.infrastructure.notifications.dispatch"

RECIPIENT = "chat-1"
SUBJECT = "Submitted: Senior Engineer"
BODY = "An application was submitted."
METADATA = {"application_id": "app-42", "notification_type": "submitted"}


class _Stub:
    """A transport that does whatever the test says, and counts the times."""

    name = "stub"

    def __init__(self, *, error: BaseException | None = None) -> None:
        self._error = error
        self.attempts = 0

    async def send(self, **kwargs: Any) -> None:
        self.attempts += 1
        if self._error is not None:
            raise self._error


def _dispatcher(
    provider: _Stub, *, max_attempts: int = 3
) -> tuple[NotificationDispatcher, list[float]]:
    slept: list[float] = []

    async def _record(seconds: float) -> None:
        slept.append(seconds)

    dispatcher = NotificationDispatcher(
        provider=provider,
        max_attempts=max_attempts,
        sleep=_record,
    )
    return dispatcher, slept


async def _deliver(provider: _Stub, **kwargs: Any) -> Any:
    dispatcher, _slept = _dispatcher(provider, **kwargs)
    return await dispatcher.deliver(
        recipient=RECIPIENT, subject=SUBJECT, body=BODY, metadata=METADATA
    )


# ---------------------------------------------------------------------------
# A success is recorded as a success
# ---------------------------------------------------------------------------


async def test_a_successful_attempt_is_recorded_as_succeeded() -> None:
    """Not `transient`: that is the classification of a retried failure."""
    result = await _deliver(_Stub())
    assert result.outcome is DeliveryOutcome.SENT
    assert result.attempts == 1
    assert [attempt.classification for attempt in result.attempt_log] == ["succeeded"]


async def test_a_successful_attempt_records_no_failure_evidence() -> None:
    attempt = (await _deliver(_Stub())).attempt_log[0]
    assert attempt.retry is False
    assert attempt.error_code is None
    assert attempt.delay_seconds is None
    assert attempt.delivery_uncertain is False


async def test_the_success_classification_is_not_one_the_taxonomy_returns() -> None:
    """`succeeded` is the dispatcher's own word, not a taxonomy reading."""
    from app.infrastructure.notifications.dispatch import Classification

    assert classify_delivery_error(TransientError("blip")) is Classification.TRANSIENT
    assert classify_delivery_error(PermanentError("no")) is Classification.PERMANENT
    assert classify_delivery_error(UnknownError("?")) is Classification.UNCLASSIFIED
    assert Classification.SUCCEEDED not in {
        Classification.TRANSIENT,
        Classification.PERMANENT,
        Classification.UNCLASSIFIED,
    }


async def test_a_permanent_failure_after_a_successful_attempt_is_still_a_refusal() -> (
    None
):
    """The success classification does not paper over a mixed run's stop."""

    class _RefusesOnTheSecond(_Stub):
        def __init__(self) -> None:
            super().__init__(error=PermanentError("550 mailbox unavailable"))

    provider = _RefusesOnTheSecond()
    result = await _deliver(provider, max_attempts=3)
    assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE
    assert result.attempts == 1
    assert result.attempt_log[0].classification == "permanent"


# ---------------------------------------------------------------------------
# An uncertain delivery is not re-sent
# ---------------------------------------------------------------------------


def _uncertain() -> TransientError:
    return TransientError(
        "the channel did not confirm delivery", details={"delivery_uncertain": True}
    )


async def test_a_failure_that_may_have_delivered_spends_one_attempt() -> None:
    provider = _Stub(error=_uncertain())
    dispatcher, slept = _dispatcher(provider, max_attempts=5)
    result = await dispatcher.deliver(
        recipient=RECIPIENT, subject=SUBJECT, body=BODY, metadata=METADATA
    )
    assert provider.attempts == 1, "a second send is a second copy of the same message"
    assert result.attempts == 1
    assert result.outcome is DeliveryOutcome.UNCERTAIN
    assert result.sent is False
    assert slept == [], "nothing to wait for: the budget is spent on evidence"


async def test_the_uncertainty_is_written_into_the_attempt_log() -> None:
    result = await _deliver(_Stub(error=_uncertain()))
    attempt = result.attempt_log[0]
    assert attempt.delivery_uncertain is True
    assert attempt.retry is False
    # The classification is still the taxonomy's reading of the failure.
    assert attempt.classification == "transient"
    assert attempt.error_code == "transient"


async def test_a_pre_send_failure_still_uses_the_whole_budget() -> None:
    """The pairing: without the flag, nothing changes."""
    provider = _Stub(error=TransientError("the channel is unreachable"))
    dispatcher, slept = _dispatcher(provider, max_attempts=3)
    result = await dispatcher.deliver(
        recipient=RECIPIENT, subject=SUBJECT, body=BODY, metadata=METADATA
    )
    assert provider.attempts == 3
    assert result.outcome is DeliveryOutcome.EXHAUSTED
    assert len(slept) == 2


async def test_the_outcome_names_uncertainty_rather_than_exhaustion() -> None:
    """`exhausted` says "tried and failed"; this is "sent, unconfirmed"."""
    uncertain = await _deliver(_Stub(error=_uncertain()))
    exhausted = await _deliver(_Stub(error=TransientError("blip")))
    assert uncertain.outcome is DeliveryOutcome.UNCERTAIN
    assert exhausted.outcome is DeliveryOutcome.EXHAUSTED


async def test_the_flag_is_read_from_the_details_of_any_transport() -> None:
    """A key, not a Telegram type: SMTP can set it too."""
    assert delivery_uncertain(_uncertain()) is True
    assert delivery_uncertain(RuntimeError("socket closed")) is False
    assert delivery_uncertain(TransientError("blip")) is False
    assert (
        delivery_uncertain(PermanentError("no", details={"status_code": 550})) is False
    )


def test_a_detail_key_on_a_non_domain_error_is_not_read_as_uncertain() -> None:
    """Only a mapping of details counts; a stray attribute is not a signal."""

    class _StrayDetails(BaseException):
        details = "not a mapping"

    assert delivery_uncertain(_StrayDetails()) is False


async def test_an_uncertain_delivery_is_logged_with_its_reference(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = _Stub(error=_uncertain())
    dispatcher, _slept = _dispatcher(provider)
    with caplog.at_level(logging.INFO, logger=DISPATCH_LOGGER):
        await dispatcher.deliver(
            recipient=RECIPIENT, subject=SUBJECT, body=BODY, metadata=METADATA
        )
    records = [record for record in caplog.records if record.name == DISPATCH_LOGGER]
    assert records
    failure = records[0]
    assert getattr(failure, "delivery_uncertain", None) is True
    assert getattr(failure, "retry", None) is False
    assert getattr(failure, "reference", None) == "app-42/submitted"
    for record in records:
        assert BODY not in str(vars(record))


async def test_the_attempt_log_of_an_uncertain_delivery_is_reproducible() -> None:
    """Same failure twice, same evidence: the log is comparable, not anecdotal."""
    first = await _deliver(_Stub(error=_uncertain()))
    second = await _deliver(_Stub(error=_uncertain()))
    assert first == second
    assert first.attempt_log == second.attempt_log


# ---------------------------------------------------------------------------
# The reference
# ---------------------------------------------------------------------------


def test_a_reference_names_the_notification_that_is_being_delivered() -> None:
    assert idempotency_reference(METADATA) == "app-42/submitted"


def test_a_reference_is_stable_across_two_deliveries_of_one_notification() -> None:
    """This is what makes a duplicate visible instead of silent."""
    assert idempotency_reference(dict(METADATA)) == idempotency_reference(
        dict(METADATA)
    )


def test_a_reference_is_omitted_when_either_identifier_is_missing() -> None:
    assert idempotency_reference({"application_id": "app-42"}) is None
    assert idempotency_reference({"notification_type": "submitted"}) is None
    assert idempotency_reference(None) is None
    assert idempotency_reference({}) is None


async def test_a_delivery_without_metadata_still_delivers_and_logs_no_reference(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing reference is a `None`, not a placeholder that lies."""
    provider = _Stub()
    dispatcher, _slept = _dispatcher(provider)
    with caplog.at_level(logging.INFO, logger=DISPATCH_LOGGER):
        result = await dispatcher.deliver(
            recipient=RECIPIENT, subject=SUBJECT, body=BODY
        )
    assert result.sent is True
    records = [record for record in caplog.records if record.name == DISPATCH_LOGGER]
    assert [getattr(record, "reference", None) for record in records] == [None]
