"""Discovery pipeline events, store ports and the scoring hook.

The pipeline's domain-side contracts live here, next to
the events they feed:

* **Events** (spec §59 vocabulary): `job.discovered`,
  `job.filtered` and `job.scored`. The name strings are
  the wire vocabulary the frontend subscribes to; the
  same strings are mirrored in
  `infrastructure/events/bus.py`'s `EventName`, which
  predates this module and cannot import the domain.
  A payload may grow a key and stay additive — an
  optional key a consumer has never heard of is one it
  ignores — but a key a consumer reads must never move
  or change shape, so what is added here is added, never
  renamed.

* **Store ports**: `SearchRunStore` (`search_runs`,
  idempotent by `run_key`), `SearchMatrixStore`
  (`search_matrix_entries`, replaced per run) and
  `JobStore` (discovered postings). The ports are
  implemented in infrastructure; the application layer
  depends on the abstractions only.

* **The scoring hook**: `JobScorer` is the pipeline's
  only LLM boundary. The interface is defined here;
  the fit-scoring layer owns the implementation and injects it.

Every factory takes the event timestamp explicitly:
domain code never reads the wall clock, so event time
is reproducible from the injected clock.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Protocol, runtime_checkable

from app.domain.common.ids import CandidateId
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.matching.fit_score import DimensionScore
from app.domain.ports import DomainEvent, JobRecord

#: A posting was normalized from a source payload.
JOB_DISCOVERED: Final[str] = "job.discovered"
#: A posting was refused by a pipeline stage.
JOB_FILTERED: Final[str] = "job.filtered"
#: A shortlisted posting was scored by the hook.
JOB_SCORED: Final[str] = "job.scored"

#: The dedup stage's rejection reason for an exact duplicate.
DUPLICATE_FINGERPRINT: Final[str] = "duplicate_fingerprint"
#: The salary stage's rejection reason for a below-floor posting.
SALARY_BELOW_MINIMUM: Final[str] = "salary_below_minimum"
#: The liveness stage's rejection reason for a closed posting.
DEAD_POSTING: Final[str] = "dead_posting"

#: Pipeline stages that emit `job.filtered`.
STAGE_DEDUP: Final[str] = "dedup"
STAGE_SALARY: Final[str] = "salary"
STAGE_HARD_FILTERS: Final[str] = "hard_filters"
STAGE_LIVENESS: Final[str] = "liveness"


def job_discovered(
    *,
    occurred_at: datetime,
    candidate_id: CandidateId,
    job: Job,
    trace_id: str | None = None,
) -> DomainEvent:
    """A posting survived normalization into a `Job`."""
    return DomainEvent(
        name=JOB_DISCOVERED,
        occurred_at=occurred_at,
        candidate_id=candidate_id,
        payload={
            "job_id": str(job.id),
            "source": job.source,
            "title": job.title,
            "company": job.company,
            "fingerprint": job.fingerprint,
        },
        trace_id=trace_id,
        job_id=job.id,
    )


def job_filtered(
    *,
    occurred_at: datetime,
    candidate_id: CandidateId,
    job: Job,
    reasons: Sequence[str],
    stage: str,
    trace_id: str | None = None,
) -> DomainEvent:
    """A posting was refused by `stage`, with machine-readable reasons."""
    return DomainEvent(
        name=JOB_FILTERED,
        occurred_at=occurred_at,
        candidate_id=candidate_id,
        payload={
            "job_id": str(job.id),
            "title": job.title,
            "company": job.company,
            "fingerprint": job.fingerprint,
            "reasons": tuple(reasons),
            "stage": stage,
        },
        trace_id=trace_id,
        job_id=job.id,
    )


def job_scored(
    *,
    occurred_at: datetime,
    candidate_id: CandidateId,
    job: Job,
    score: int,
    dimension_scores: Sequence[DimensionScore | Mapping[str, Any]] | None = None,
    trace_id: str | None = None,
) -> DomainEvent:
    """A shortlisted posting was scored by the injected hook.

    `dimension_scores` is the v2 five-dimension rubric, and it is
    optional on purpose: an analysis that carries none publishes
    exactly the payload this event has always carried. When the
    rubric is reported it travels in its bounded form — five
    dimension names with their tier and their 1-5 score, and no
    free text — so an operator watching the stream can see the
    breakdown without the event becoming a document.
    """
    payload: dict[str, Any] = {"job_id": str(job.id), "score": score}
    rubric = _wire_rubric(dimension_scores)
    if rubric:
        payload["dimension_scores"] = rubric
    return DomainEvent(
        name=JOB_SCORED,
        occurred_at=occurred_at,
        candidate_id=candidate_id,
        payload=payload,
        trace_id=trace_id,
        job_id=job.id,
    )


def _wire_rubric(
    dimension_scores: Sequence[DimensionScore | Mapping[str, Any]] | None,
) -> tuple[dict[str, Any], ...]:
    """The rubric as it travels: name, score and tier, and no free text.

    A mapping entry is rebuilt through `DimensionScore.from_dict`,
    which is also its validation: a dimension outside the closed
    set, a score outside [1, 5] or a tier outside the closed set
    raises rather than reaching the stream. The evidence and the
    gaps stay out of the event deliberately — they are stored on
    the match, and an event is read at a glance.
    """
    if dimension_scores is None:
        return ()
    rubric: list[dict[str, Any]] = []
    for entry in dimension_scores:
        dimension = entry if isinstance(entry, DimensionScore) else DimensionScore.from_dict(entry)
        rubric.append(
            {
                "dimension": dimension.dimension,
                "score": dimension.score,
                "evidence_tier": dimension.evidence_tier,
            }
        )
    return tuple(rubric)


@runtime_checkable
class SearchRunStore(Protocol):
    """Persistence for `search_runs` (spec §14).

    `run_key` is unique per candidate: a re-run with a
    key that already exists is a replay, not a second
    row, which is what makes retrying a failed run safe.
    """

    async def find_run(
        self, *, candidate_id: CandidateId, run_key: str
    ) -> Mapping[str, Any] | None:
        """The stored row for `run_key`, or `None`."""
        ...

    async def find_last_run(self, *, candidate_id: CandidateId) -> Mapping[str, Any] | None:
        """The candidate's most recent run row, or `None`.

        The one caller is the discovery carry: a cycle starts by
        asking what the previous cycle left unspent, and a `run_key`
        cannot answer that because callers generate their own. Ordered
        by `window_end` descending and bounded to one row.
        """
        ...

    async def insert_run(self, *, run: Mapping[str, Any]) -> None:
        """Insert one run row; a duplicate `run_key` is rejected."""
        ...


@runtime_checkable
class SearchMatrixStore(Protocol):
    """Persistence for `search_matrix_entries` (spec §66)."""

    async def replace_matrix(
        self,
        *,
        candidate_id: CandidateId,
        run_key: str,
        entries: Sequence[Mapping[str, Any]],
    ) -> None:
        """Replace the candidate's active matrix with `entries`."""
        ...


@runtime_checkable
class JobStore(Protocol):
    """Persistence for discovered postings (spec §14).

    The mapping from `Job` to the persistence record is
    the store's concern: the application layer hands
    over domain entities and never builds a row itself.
    """

    async def save_discovered(
        self,
        *,
        candidate_id: CandidateId,
        jobs: Sequence[Job],
        discovered_at: datetime,
    ) -> Sequence[JobRecord]:
        """Upsert `jobs`, returning the records as they were stored.

        The stored identity, not the offered one: `(candidate_id,
        fingerprint)` is the dedup authority, so a posting an
        earlier cycle already stored keeps the id its analyses
        are keyed by. A caller that writes those analyses needs
        the id the row carries, which is why the records come
        back rather than nothing.
        """
        ...


@dataclass(frozen=True, slots=True)
class ScoreOutcome:
    """What the scoring hook reported for one posting."""

    score: int
    details: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class JobScorer(Protocol):
    """The pipeline's scoring hook (spec §14).

    The fit-scoring layer owns the implementation; the discovery
    pipeline calls it on the shortlist and emits
    `job.scored` with whatever it returns. No LLM call
    happens anywhere else in the pipeline.
    """

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        """Score one shortlisted posting."""
        ...


__all__ = [
    "DEAD_POSTING",
    "DUPLICATE_FINGERPRINT",
    "JOB_DISCOVERED",
    "JOB_FILTERED",
    "JOB_SCORED",
    "SALARY_BELOW_MINIMUM",
    "STAGE_DEDUP",
    "STAGE_HARD_FILTERS",
    "STAGE_LIVENESS",
    "STAGE_SALARY",
    "JobScorer",
    "JobStore",
    "ScoreOutcome",
    "SearchMatrixStore",
    "SearchRunStore",
    "job_discovered",
    "job_filtered",
    "job_scored",
]
