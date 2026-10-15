"""The candidate's own "not interested" decision (plan 41, workstream B).

Shortlisting is a statement about the posting's lifecycle, so it is a
`jobs.status` the pipeline can see. "Not interested" is a statement
about the *candidate*, and the two must never be confused: the
employer's posting is unchanged by it, so a dismissed posting keeps the
status the pipeline gave it and no employer-facing surface can learn
that a candidate dismissed it.

That is why the decision has a table of its own instead of a status
value, and why four rules shape this module.

**The decision is the candidate's alone.** Every method on the port is
scoped by `candidate_id`, so one candidate's dismissal is invisible to
another: a posting one candidate dismissed reads as an ordinary posting
to everybody else, never as somebody's data.

**Undo is a delete, not a flag.** Restoring a posting is exact: the row
goes away and the posting reads exactly as it did before, with no
revoked timestamp left behind to explain away.

**A reason is optional and never invented.** `normalize_reason` trims
what the candidate typed and turns a blank into no reason at all, so a
details screen cannot render an empty line as though the candidate had
explained themselves.

**The store stamps the decision, not the caller.** `decided_at` is what
the database holds, so two callers cannot disagree about when a
candidate made up their mind.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from app.domain.common.ids import CandidateId, JobId


@dataclass(frozen=True, slots=True)
class NotInterestedDecision:
    """The candidate's decision that one of their postings is not for them."""

    candidate_id: CandidateId
    job_id: JobId
    #: The candidate's own words, or `None` when they gave none.
    reason: str | None = None
    #: When the decision was recorded, as the store holds it.
    decided_at: datetime | None = None


def normalize_reason(reason: str | None) -> str | None:
    """The reason as it is stored: trimmed, and `None` when it says nothing.

    A field the candidate typed nothing into is no reason at all. Storing
    the empty string as one would let a screen render a blank line as
    though the candidate had explained themselves.
    """
    if reason is None:
        return None
    trimmed = reason.strip()
    return trimmed or None


@runtime_checkable
class NotInterestedRepository(Protocol):
    """Persistence for the candidate's `job_not_interested` decisions."""

    async def get(
        self, job_id: JobId, *, candidate_id: CandidateId
    ) -> NotInterestedDecision | None:
        """The candidate's decision for one posting, or `None`.

        Scoped by candidate, so `None` is both "no such decision" and
        "not your decision"; the caller turns it into the same absence
        either way.
        """
        ...

    async def mark(self, decision: NotInterestedDecision) -> NotInterestedDecision:
        """Record the decision, replacing an earlier one for the same pair.

        Marking twice is one stored decision, never two: this endpoint is
        a toggle a UI may fire twice, exactly like the shortlist. The
        original `decided_at` survives a re-mark, because the candidate
        made up their mind when they made up their mind.
        """
        ...

    async def unmark(self, job_id: JobId, *, candidate_id: CandidateId) -> bool:
        """Remove the decision. False when there was none to remove."""
        ...

    async def marked_job_ids(
        self, candidate_id: CandidateId, job_ids: Sequence[JobId]
    ) -> frozenset[JobId]:
        """Which of these postings the candidate has marked.

        Bounded by the caller's page: a listing asks about the rows it
        read, so no read ever walks a candidate's whole dismissal history
        to answer a question about twenty postings.
        """
        ...


__all__ = [
    "NotInterestedDecision",
    "NotInterestedRepository",
    "normalize_reason",
]
