"""In-memory `NotificationProvider` for tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.domain.common.errors import TransientError
from app.domain.ports import NotificationProvider


@dataclass(frozen=True, slots=True)
class SentNotification:
    recipient: str
    subject: str
    body: str
    metadata: dict[str, Any] = field(default_factory=dict)


class FakeNotificationProvider(NotificationProvider):
    """Records what would have been sent. Fails on demand for retry tests."""

    def __init__(self, *, name: str = "fake") -> None:
        self.name = name
        self.sent: list[SentNotification] = []
        self.fail_times = 0

    def fail_next(self, times: int = 1) -> None:
        """Make the next `times` sends raise a transient error."""
        self.fail_times = times

    async def send(
        self,
        *,
        recipient: str,
        subject: str,
        body: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise TransientError(f"fake {self.name} notification failed")
        self.sent.append(
            SentNotification(
                recipient=recipient, subject=subject, body=body, metadata=metadata or {}
            )
        )

    def reset(self) -> None:
        self.sent.clear()
        self.fail_times = 0


__all__ = ["FakeNotificationProvider", "SentNotification"]
