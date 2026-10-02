"""Error taxonomy (engineering spec: retries are driven by classification).

Five classes, and the retry policy follows from the class:

=========================  =======================================================
Class                      Retry policy
=========================  =======================================================
``TransientError``          Bounded exponential backoff.
``PermanentError``          Never retry; the operation cannot succeed as-is.
``NeedsUserActionError``    Never blind-retry; surface a pause to the user.
``BlockedError``            Never retry; a policy guard refused the action.
``UnknownError``            Retry once, then surface; never loop.
=========================  =======================================================

CAPTCHA, MFA/OTP, missing credentials and validation failures must land in
``NeedsUserActionError`` or ``BlockedError``. Retrying them blindly is a bug.
"""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """Base class for every error the domain raises deliberately."""

    #: Machine-readable code, stable across refactors and safe to log.
    code: str = "domain_error"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class TransientError(DomainError):
    """A temporary failure: network blip, timeout, 5xx, lock contention."""

    code = "transient"


class PermanentError(DomainError):
    """The operation cannot succeed as requested: 4xx, schema mismatch, bad input."""

    code = "permanent"


class NeedsUserActionError(DomainError):
    """Paused on the human: OTP, MFA, CAPTCHA, unknown question, approval, consent."""

    code = "needs_user_action"

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        prompt: str | None = None,
    ) -> None:
        super().__init__(message, details=details)
        #: Question shown to the user when the run is interrupted.
        self.prompt = prompt or message


class BlockedError(DomainError):
    """Refused by policy: compliance, egress guard, tool allow-list, budget."""

    code = "blocked"

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        rule: str | None = None,
    ) -> None:
        super().__init__(message, details=details)
        #: Identifier of the rule that refused, for audit rows and the UI.
        self.rule = rule


class UnknownError(DomainError):
    """Unclassified failure. Retry once, then surface it."""

    code = "unknown"


#: Classes that must never be blind-retried.
NON_RETRYABLE: frozenset[type[DomainError]] = frozenset(
    {PermanentError, NeedsUserActionError, BlockedError}
)

__all__ = [
    "NON_RETRYABLE",
    "BlockedError",
    "DomainError",
    "NeedsUserActionError",
    "PermanentError",
    "TransientError",
    "UnknownError",
]
