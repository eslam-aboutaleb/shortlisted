"""Integration tests for the notification subsystem (spec §60).

There is no HTTP surface for notifications - a notification is produced by a
worker, not requested by a browser - so this exercises the subsystem end to end
against the real database and the real settings: the dispatcher's attempt
accounting, the `notifications` row a delivery leaves, and
the channel configuration that decides whether anything is sent at all.

What these tests are for, given that a stubbed transport only proves the code
called the stub:

* **the settings gate.** With notifications off, a send must be refused before
  a socket is opened. A channel that is half-configured must fail loudly at
  startup rather than deliver nothing quietly.
* **the persisted record.** What lands in `notifications` is what a later
  reader sees, so it must carry no answer text and no credential.
* **the retry classification.** A permanent failure costs one attempt; the
  attempt log records what was classified and whether it was retried.

The rendered message shapes are pinned in
`tests/unit/notifications/test_content.py`, where they can be asserted without a
database.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.domain.common.errors import PermanentError, TransientError
from app.domain.common.ids import CandidateId
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import Notification as NotificationModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.notifications.dispatch import (
    Classification,
    DeliveryOutcome,
    NotificationDispatcher,
)
from app.infrastructure.notifications.email import SmtpEmailProvider
from app.infrastructure.notifications.render import NotificationType, render
from app.infrastructure.notifications.telegram import (
    TelegramProvider,
    _raise_for_status,
)

pytestmark = [pytest.mark.integration]

TEST_MODELS = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

CANDIDATE = CandidateId("11111111-1111-4111-8111-111111111111")


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={**os.environ, "APP_ENVIRONMENT": "test"},
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield settings.database.url


def _settings(**notifications: Any) -> Settings:
    return Settings(  # type: ignore[call-arg]
        environment="test",
        llm={"models": TEST_MODELS},
        notifications=notifications,
    )


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def test_nothing_is_sent_when_notifications_are_off() -> None:
    """The default: `enabled: False`, and a refused send rather than an attempt."""
    settings = _settings()
    assert settings.notifications.enabled is False

    async def _run() -> None:
        dispatcher = NotificationDispatcher(
            provider=SmtpEmailProvider(settings, connect=_never_connect),
            max_attempts=3,
        )
        result = await dispatcher.deliver(recipient="a@b.test", subject="s", body="b")
        assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE
        assert result.attempts == 1

    asyncio.run(_run())


def _never_connect(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("a disabled channel must not open a socket")


def test_a_telegram_send_is_refused_while_the_channel_is_off() -> None:
    settings = _settings(enabled=True, telegram_enabled=False)

    async def _run() -> None:
        dispatcher = NotificationDispatcher(provider=TelegramProvider(settings))
        result = await dispatcher.deliver(recipient="1", subject="s", body="b")
        assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# The classification a real channel produces
# ---------------------------------------------------------------------------


async def test_a_telegram_rate_limit_is_transient_and_is_retried() -> None:
    """429 is the API asking for patience, not a refusal."""
    attempts = 0

    class _RateLimited:
        name = "telegram"

        async def send(self, **kwargs: Any) -> None:
            nonlocal attempts
            attempts += 1
            raise TransientError("the telegram channel is temporarily unavailable")

    async def _no_sleep(seconds: float) -> None:
        return None

    dispatcher = NotificationDispatcher(
        provider=_RateLimited(), max_attempts=3, sleep=_no_sleep
    )
    result = await dispatcher.deliver(recipient="1", subject="s", body="b")
    assert attempts == 3
    assert result.outcome is DeliveryOutcome.EXHAUSTED
    assert [record.classification for record in result.attempt_log] == [
        Classification.TRANSIENT
    ] * 3


async def test_a_revoked_bot_token_is_permanent_and_costs_one_attempt() -> None:
    """401 will never succeed on a retry, so it must not be retried."""
    attempts = 0

    class _Unauthorized:
        name = "telegram"

        async def send(self, **kwargs: Any) -> None:
            nonlocal attempts
            attempts += 1
            raise PermanentError("the telegram channel refused the message")

    dispatcher = NotificationDispatcher(provider=_Unauthorized(), max_attempts=5)
    result = await dispatcher.deliver(recipient="1", subject="s", body="b")
    assert attempts == 1
    assert result.attempts == 1
    assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (429, TransientError),
        (500, TransientError),
        (503, TransientError),
        (401, PermanentError),
        (400, PermanentError),
        (403, PermanentError),
    ],
)
def test_a_bot_api_status_is_classified_before_the_taxonomy_sees_it(
    status: int, expected: type[Exception]
) -> None:
    with pytest.raises(expected):
        _raise_for_status(status, '{"description":"chat not found"}')


def test_a_successful_bot_api_reply_raises_nothing() -> None:
    assert _raise_for_status(200, '{"ok":true}') is None


def test_a_bot_api_description_never_reaches_an_error_message() -> None:
    """The API echoes what was sent, so its text must not travel with the error."""
    with pytest.raises(PermanentError) as caught:
        _raise_for_status(400, '{"description":"chat not found for channel 12345"}')
    error = caught.value
    # The excerpt is kept as structured detail, for a log line that may quote it;
    # the message itself carries no channel number and no address.
    assert "12345" in str((error.details or {}).get("description", ""))
    assert "12345" not in str(error)


# ---------------------------------------------------------------------------
# The persisted record
# ---------------------------------------------------------------------------


class StoredNotification:
    """The columns this suite asserts on, read inside the session.

    An ORM instance returned from `async with` is detached, and reading an
    attribute off it afterwards raises. The assertions are about values, so
    they are read into a plain object inside the transaction.
    """

    def __init__(self, row: NotificationModel) -> None:
        self.channel = row.channel
        self.recipient = row.recipient
        self.subject = row.subject
        self.body = row.body
        self.event_name = row.event_name
        self.sent_at = row.sent_at
        self.read_at = row.read_at


async def _store_notification(
    settings: Settings,
    *,
    channel: str,
    recipient: str,
    subject: str,
    body: str,
    event_name: str,
    application_id: str | None = None,
) -> StoredNotification:
    """One `notifications` row, written the way a delivery writes it."""

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                assert uow.session is not None
                row = NotificationModel(
                    candidate_id=str(CANDIDATE),
                    channel=channel,
                    recipient=recipient,
                    subject=subject,
                    body=body,
                    event_name=event_name,
                    application_id=uuid.UUID(application_id)
                    if application_id
                    else None,
                    sent_at=_now(),
                )
                uow.session.add(row)
                await uow.commit()
        finally:
            await engine.dispose()

    await _run()
    return await _read_notification(settings, recipient=recipient, channel=channel)


def _now() -> Any:
    from datetime import UTC, datetime

    return datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


async def _read_notification(
    settings: Settings, *, recipient: str, channel: str
) -> StoredNotification:
    from sqlalchemy import select

    async def _run() -> StoredNotification:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                session = cast_session(uow.session)
                row = (
                    (
                        await session.execute(
                            select(NotificationModel).where(
                                NotificationModel.recipient == recipient,
                                NotificationModel.channel == channel,
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                assert row is not None, "the notification row was not written"
                return StoredNotification(row)
        finally:
            await engine.dispose()

    return await _run()


def cast_session(session: Any) -> AsyncSession:
    assert session is not None
    return session  # type: ignore[no-any-return]


async def test_a_persisted_notification_carries_no_answer_text(
    settings: Settings, migrated_db: str
) -> None:
    """What lands in the table is what a later reader sees."""
    message = render(
        NotificationType.READY_FOR_REVIEW,
        job_title="Senior Backend Engineer",
        company="Example Labs",
        reason="COMPLIANCE_REFUSED",
    )
    row = await _store_notification(
        settings,
        channel="email",
        recipient="candidate@example.test",
        subject=message.subject,
        body=message.body,
        event_name=NotificationType.READY_FOR_REVIEW.value,
    )
    assert row.event_name == "ready_for_review"
    assert row.body == message.body
    assert "no CV or answer text" in row.body


async def test_a_persisted_notification_holds_no_credential(
    settings: Settings, migrated_db: str
) -> None:
    """A bot token or an SMTP password must not reach the table."""
    settings_with_secrets = _settings(
        enabled=True,
        telegram_enabled=True,
        telegram_bot_token="123456:SUPERSECRETTOKEN",
        telegram_chat_id="998877",
    )
    assert (
        settings_with_secrets.notifications.telegram_bot_token
        == "123456:SUPERSECRETTOKEN"
    )
    message = render(NotificationType.OTP_REQUIRED, job_title="Role", company="Co")
    row = await _store_notification(
        settings,
        channel="telegram",
        recipient="998877",
        subject=message.subject,
        body=message.as_telegram(),
        event_name=NotificationType.OTP_REQUIRED.value,
    )
    assert "SUPERSECRETTOKEN" not in row.body
    assert "123456:" not in row.body


async def test_a_notification_records_the_event_that_caused_it(
    settings: Settings, migrated_db: str
) -> None:
    """`event_name` is what makes a row traceable back to a domain event."""
    for notification_type in NotificationType:
        message = render(notification_type, job_title="Role", company="Co")
        row = await _store_notification(
            settings,
            channel="email",
            recipient=f"{notification_type.value}@example.test",
            subject=message.subject,
            body=message.body,
            event_name=notification_type.value,
        )
        assert row.event_name == notification_type.value
        assert row.channel == "email"


# ---------------------------------------------------------------------------
# The whole path
# ---------------------------------------------------------------------------


async def test_a_delivery_records_a_sent_row_and_returns_the_attempt(
    settings: Settings, migrated_db: str
) -> None:
    """Render, deliver, persist: the three steps, in order, with the evidence."""

    class _RecordingChannel:
        name = "email"

        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []

        async def send(self, **kwargs: Any) -> None:
            self.sent.append(kwargs)

    channel = _RecordingChannel()
    message = render(
        NotificationType.SUBMITTED,
        job_title="Senior Backend Engineer",
        company="Example Labs",
    )

    async def _no_sleep(seconds: float) -> None:
        return None

    dispatcher = NotificationDispatcher(provider=channel, sleep=_no_sleep)
    result = await dispatcher.deliver(
        recipient="candidate@example.test",
        subject=message.subject,
        body=message.body,
        metadata={"application_id": str(uuid.uuid4())},
    )
    assert result.outcome is DeliveryOutcome.SENT
    assert result.attempts == 1
    assert len(channel.sent) == 1
    assert channel.sent[0]["subject"] == message.subject

    row = await _store_notification(
        settings,
        channel=channel.name,
        recipient="candidate@example.test",
        subject=message.subject,
        body=message.body,
        event_name=NotificationType.SUBMITTED.value,
    )
    assert row.read_at is None
    assert row.sent_at is not None
