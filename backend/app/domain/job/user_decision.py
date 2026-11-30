"""The candidate's own standing decisions about jobs and companies.

Three kinds exist. `approve` says a posting is wanted, `skip` says it is not,
and `exclude_company` says no posting from a company is wanted. A decision is
the candidate's alone and is read back by the host agent so it does not offer
again what the candidate already settled.

Subjects are matched on a canonical key so "Acme, Inc." and "ACME" are one
company, and a posting id is matched exactly. Recording the same decision twice
is one decision, and removing it is a delete, not a flag.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Protocol

from app.domain.common.errors import PermanentError
from app.domain.job.canonical_keys import canonical_company_key

APPROVE: Final = "approve"
SKIP: Final = "skip"
EXCLUDE_COMPANY: Final = "exclude_company"
DECISION_KINDS: Final[tuple[str, ...]] = (APPROVE, SKIP, EXCLUDE_COMPANY)

MAX_SUBJECT_CHARS: Final = 200
MAX_REASON_CHARS: Final = 500


@dataclass(frozen=True, slots=True)
class UserDecision:
    """One decision the candidate made."""

    kind: str
    subject: str
    reason: str | None = None
    decided_at: datetime | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "subject": self.subject,
            "reason": self.reason,
            "decided_at": self.decided_at.isoformat() if self.decided_at else None,
        }


def subject_key(kind: str, subject: str) -> str:
    """The identity a decision is matched on."""
    if kind == EXCLUDE_COMPANY:
        return canonical_company_key(subject)
    return subject.strip().lower()


def build_decision(kind: str, subject: str, reason: str | None = None) -> UserDecision:
    """A validated decision: a known kind, a real subject, a trimmed reason."""
    if kind not in DECISION_KINDS:
        raise PermanentError(f"unknown decision kind: {kind!r}")
    cleaned = " ".join(str(subject).split())
    if not cleaned or not subject_key(kind, cleaned):
        raise PermanentError("a decision needs a subject")
    if len(cleaned) > MAX_SUBJECT_CHARS:
        raise PermanentError("the subject is too long")
    note = (reason or "").strip() or None
    if note is not None and len(note) > MAX_REASON_CHARS:
        raise PermanentError("the reason is too long")
    return UserDecision(kind=kind, subject=cleaned, reason=note)


class UserDecisionRepository(Protocol):
    async def record(self, candidate_id: str, decision: UserDecision) -> UserDecision: ...

    async def remove(self, candidate_id: str, kind: str, subject: str) -> bool: ...

    async def list(
        self, candidate_id: str, *, kind: str | None = None, limit: int = 100
    ) -> Sequence[UserDecision]: ...


__all__ = [
    "APPROVE",
    "DECISION_KINDS",
    "EXCLUDE_COMPANY",
    "SKIP",
    "UserDecision",
    "UserDecisionRepository",
    "build_decision",
    "subject_key",
]
