"""Outbound notification channels (spec §60).

Two modules, deliberately separate:

* `render` decides what a notification *says*. It is pure, it takes only
  identifiers and already-public text, and it cannot reach a CV, an answer or
  a credential. A Telegram message is a message on somebody else's servers,
  so the content rule is a code boundary rather than a convention.
* `email` and `telegram` decide how a message is *delivered*, and
  `dispatch` decides whether a failure is worth another attempt.

Retry classification is read from the project's error taxonomy through
`app.workers.checkpoints.decide_retry` rather than restated here; see
`tests/unit/notifications/test_dispatch_retry.py`, which asserts the two agree
error class by error class.
"""

from app.infrastructure.notifications.dispatch import (
    DeliveryAttempt,
    DeliveryOutcome,
    DeliveryResult,
    NotificationDispatcher,
    classify_delivery_error,
    should_retry,
)
from app.infrastructure.notifications.email import SmtpEmailProvider
from app.infrastructure.notifications.render import (
    NotificationType,
    RenderedNotification,
    render,
)
from app.infrastructure.notifications.telegram import TelegramProvider

__all__ = [
    "DeliveryAttempt",
    "DeliveryOutcome",
    "DeliveryResult",
    "NotificationDispatcher",
    "NotificationType",
    "RenderedNotification",
    "SmtpEmailProvider",
    "TelegramProvider",
    "classify_delivery_error",
    "render",
    "should_retry",
]
