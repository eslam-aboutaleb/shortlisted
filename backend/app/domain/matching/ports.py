"""Matching ports: the scorer hook and fit persistence.

The scorer and persistence contracts live here, next to the domain
model they return:

* **`FitScorer`** — the pipeline's scoring hook
  (spec §14/§15). It is deliberately shaped exactly like
  `JobScorer` in `domain/job/events.py`, so an
  implementation plugs into `DiscoverJobsUseCase`'s
  `scorer` field through plain dependency injection,
  with no change to the pipeline.

* **`JobMatchRepository`** — persistence for `job_matches`
  (spec §15). The table already exists with
  ``score``, ``weighted_score``, ``components`` (JSONB),
  ``strengths`` and ``gaps`` columns. The `FitScore`
  fields that have no column of their own
  (``hard_failures``, ``required_match``, ``preferred_match``)
  travel inside ``components``, which is that column's
  designed purpose.

The application layer depends on these abstractions only;
the implementations live in infrastructure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from app.domain.common.ids import CandidateId, JobId
from app.domain.job.events import ScoreOutcome
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.matching.fit_score import FitScore


@runtime_checkable
class FitScorer(Protocol):
    """The fit-scoring hook (spec §15, §65).

    Satisfies `JobScorer` from `domain/job/events.py`:
    the discovery pipeline calls it on the shortlist and
    emits `job.scored` with whatever it returns. The
    richer :meth:`analyze` returns the full `FitScore`
    for ranking and persistence; :meth:`score` is the
    pipeline-facing projection of the same result.
    """

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        """Score one shortlisted posting (the pipeline hook)."""
        ...

    async def analyze(self, job: Job, *, preferences: SearchPreferences) -> FitScore:
        """The full structured analysis of one posting."""
        ...


@dataclass(frozen=True, slots=True)
class JobMatchRecord:
    """A fit analysis at the persistence boundary.

    ``components`` is the JSONB column: it carries the
    `FitScore` fields that have no column of their own
    (``hard_failures``, ``required_match``,
    ``preferred_match``) plus the ranking component
    breakdown, so a stored match is fully reconstructable
    and auditable without a schema change.
    """

    candidate_id: CandidateId
    job_id: JobId
    #: The `FitScore.fit_score` percentage.
    score: int
    #: The ranking's weighted score (spec §68).
    weighted_score: float
    components: dict[str, Any] = field(default_factory=dict)
    strengths: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    model_version: str | None = None
    prompt_version: str | None = None
    is_shortlisted: bool = False
    scored_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe serialization for transport and tests."""
        return {
            "candidate_id": str(self.candidate_id),
            "job_id": str(self.job_id),
            "score": self.score,
            "weighted_score": self.weighted_score,
            "components": dict(self.components),
            "strengths": list(self.strengths),
            "gaps": list(self.gaps),
            "model_version": self.model_version,
            "prompt_version": self.prompt_version,
            "is_shortlisted": self.is_shortlisted,
            "scored_at": self.scored_at.isoformat() if self.scored_at else None,
        }


@runtime_checkable
class JobMatchRepository(Protocol):
    """Persistence for `job_matches` (spec §15).

    ``job_id`` is the unique key (`uq_job_matches_job_id`):
    a second analysis of the same posting replaces the
    first, which is what makes re-scoring a run idempotent.
    """

    async def upsert(self, record: JobMatchRecord) -> JobMatchRecord:
        """Insert or update by `job_id`. Returns the stored record."""
        ...

    async def get(self, *, job_id: JobId) -> JobMatchRecord | None:
        """The stored analysis for `job_id`, or `None`."""
        ...

    async def list_for_candidate(
        self,
        *,
        candidate_id: CandidateId,
        limit: int = 50,
    ) -> list[JobMatchRecord]:
        """The candidate's stored analyses, highest weighted score first."""
        ...


__all__ = ["FitScorer", "JobMatchRecord", "JobMatchRepository"]
