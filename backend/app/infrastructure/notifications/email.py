"""SMTP delivery.

`aiosmtplib` is not a dependency of this project, and adding one to send a
handful of notifications would be a poor trade, so this provider uses the
standard library's `smtplib` on a worker thread. That keeps the async surface
intact - the caller's event loop is never blocked on a socket - with nothing
installed.

The transport is injectable so a test can drive the retry policy without a
mail server. That is only useful if the retry policy is asserted through the
attempt count rather than through "the stub was called"; see
`tests/unit/notifications/test_dispatch_retry.py`.
"""

from __future__ import annotations

import asyncio
import smtplib
from collections.abc import Callable
from email.message import EmailMessage
from typing import Any, Final

from app.config.settings import Settings
from app.domain.common.errors import PermanentError

#: The headers that are safe to log. Everything else about a message - the
#: recipient, the subject, the body - is either candidate data or a place a
#: credential could hide.
SAFE_HEADERS: Final[tuple[str, ...]] = ("content-type", "mime-version", "x-notification-channel")

#: Longest a single SMTP transaction may take.
SMTP_TIMEOUT_SECONDS: Final[float] = 10.0


class SmtpEmailProvider:
    """`NotificationProvider` over SMTP."""

    name = "email"

    def __init__(
        self,
        settings: Settings,
        *,
        connect: Callable[..., Any] | None = None,
    ) -> None:
        self._settings = settings
        self._connect = connect or smtplib.SMTP

    async def send(
        self,
        *,
        recipient: str,
        subject: str,
        body: str,
        metadata: dict[str, Any] | None = None,  # noqa: ARG002 - the port's signature
    ) -> None:
        channel = self._settings.notifications
        if not channel.email_enabled:
            raise PermanentError("email notifications are not enabled")
        if not channel.smtp_host or not channel.smtp_from:
            raise PermanentError("email notifications are enabled but not addressed")
        message = self._message(recipient=recipient, subject=subject, body=body)
        await asyncio.to_thread(self._transmit, message)

    def _message(self, *, recipient: str, subject: str, body: str) -> EmailMessage:
        channel = self._settings.notifications
        message = EmailMessage()
        message["From"] = channel.smtp_from
        message["To"] = recipient
        message["Subject"] = subject
        message["X-Notification-Channel"] = self.name
        message.set_content(body)
        return message

    def _transmit(self, message: EmailMessage) -> None:
        channel = self._settings.notifications
        timeout = float(channel.smtp_timeout_seconds or SMTP_TIMEOUT_SECONDS)
        with self._connect(channel.smtp_host, channel.smtp_port, timeout=timeout) as client:
            if channel.smtp_starttls:
                client.starttls()
            if channel.smtp_username:
                client.login(channel.smtp_username, channel.smtp_password)
            client.send_message(message)


__all__ = ["SAFE_HEADERS", "SMTP_TIMEOUT_SECONDS", "SmtpEmailProvider"]
