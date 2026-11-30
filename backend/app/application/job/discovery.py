"""The discovery pipeline (spec §14).

`DiscoverJobsUseCase` runs one deterministic discovery
cycle:

    idempotency gate -> matrix expansion -> search ->
    normalize -> dedup -> salary policy -> hard filters
    -> liveness -> shortlist cap -> score hook -> persist -> run row

Every stage is pure domain logic or an injected port.
The only LLM boundary is the scoring hook, which the
fit-scoring layer implements: this pipeline defines
the interface and calls it, and no LLM call happens
anywhere else.

The discover budget travels in the `JobQuery` the
matrix builds (`SearchLimits.discover`); the
pipeline's own enforcement point is the shortlist cap
(`SearchLimits.shortlist`). `max_applications`
(`SearchLimits.prepare`) bounds how many applications
a later cycle may prepare — it never bounds discovery
(spec §69).

One cycle may fetch wider than that budget without
ever lowering a threshold: the overfetch factor on
`SearchLimits` multiplies the per-source limit for the
sources that cost nothing per request, so a cycle
whose raw fetch was mostly expired or duplicated
postings still has enough left to fill the shortlist.
Every posting that arrives through a widened query
runs the same salary policy, the same hard filters,
the same liveness probe and the same shortlist cap as
one that arrived through the plain one. And the
capacity one cycle leaves unspent is recorded on its
run row, so the next cycle may spend it — the run row
is the source of truth, so a replayed cycle can
neither lose nor double-apply it.

The use case is a plain class with one `execute`
method, so a worker task wraps it in a task and
calls it directly: no framework lifecycle, no hidden
state. A re-run with a `run_key` that already has a
`search_runs` row replays the recorded outcome instead
of searching again, which makes retrying a failed run
safe.

Nothing in the cycle may fail because of one
misbehaving source: an unavailable source is retried
within a bounded budget and then skipped and recorded,
and the run continues. Retry is not free-form, either —
the attempt budget and the backoff shape are constants
here, the delay is jittered through an injected random
source, and the sleeping happens behind an injected
sleeper, so a test asserts the backoff without waiting
for it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Final, Protocol, runtime_checkable

from app.application.job.dedup import dedup
from app.application.job.filters import HardFilterChain
from app.application.job.search_matrix import SearchMatrix, expand, fetch_limit
from app.application.job.source_health import observed_source_health
from app.application.matching.ranking import JobRanker
from app.domain.common.clock import (
    Clock,
    IdGenerator,
    RandomSource,
    SystemRandomSource,
    ensure_utc,
)
from app.domain.common.errors import (
    NON_RETRYABLE,
    DomainError,
    PermanentError,
    TransientError,
    UnknownError,
)
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import (
    Seniority,
    TextNormalizer,
    stable_hash,
)
from app.domain.job.canonical_keys import source_rank
from app.domain.job.company import (
    CompanyRegistry,
    MatchMode,
    company_key,
)
from app.domain.job.events import (
    DEAD_POSTING,
    DUPLICATE_FINGERPRINT,
    SALARY_BELOW_MINIMUM,
    STAGE_DEDUP,
    STAGE_HARD_FILTERS,
    STAGE_LIVENESS,
    STAGE_SALARY,
    JobScorer,
    JobStore,
    ScoreOutcome,
    SearchMatrixStore,
    SearchRunStore,
    job_discovered,
    job_filtered,
    job_scored,
)
from app.domain.job.fingerprint import JobFingerprint
from app.domain.job.job import (
    EmploymentType,
    Job,
    RemoteType,
    enum_or_unknown,
)
from app.domain.job.posting_guard import inspect_posting
from app.domain.job.salary import SalaryInfo
from app.domain.job.salary_parser import parse_salary_text
from app.domain.job.salary_policy import SalaryOutcome, evaluate
from app.domain.job_search.preferences import MAX_DISCOVER, SearchLimits, SearchPreferences
from app.domain.job_search.sponsorship import analyze_sponsorship
from app.domain.matching.fit_score import FitScore
from app.domain.matching.ports import JobMatchRepository
from app.domain.matching.requirements import JobRequirements, parse_requirements
from app.domain.ports import (
    CompliancePolicy,
    ComplianceVerdict,
    DomainEvent,
    EventBus,
    FXRateProvider,
    JobQuery,
    JobSource,
    LivenessProbe,
    RawJob,
)

logger = logging.getLogger(__name__)

#: HTML tags are stripped with a pattern, not a parser:
#: the domain layer is framework-free, and a posting's
#: description only needs its text.

#: The normalizer is stateless, so one instance is shared.
_NORMALIZER = TextNormalizer()

#: Total attempts per `(source, query)` call: one try plus bounded
#: retries. A source is skipped after this many transient failures,
#: never retried without limit (spec: one unavailable source must
#: not fail the cycle, and an unavailable one must not hang it).
DEFAULT_SOURCE_ATTEMPTS: Final[int] = 3

#: An unclassified failure is retried once and then surfaced, which is
#: the error taxonomy's own policy for `UnknownError`.
UNKNOWN_SOURCE_ATTEMPTS: Final[int] = 2

#: The base backoff between source retries, in seconds. Each retry
#: doubles it, so three attempts cost about a second and a half in
#: total instead of a hot loop against an already-struggling source.
DEFAULT_RETRY_BASE_SECONDS: Final[float] = 0.5

#: The backoff ceiling: a source that is down for minutes must not hold
#: a discovery cycle open for minutes.
DEFAULT_RETRY_MAX_SECONDS: Final[float] = 8.0

#: How long one posting refresh may take, in seconds. The refresh reads the
#: posting's own page, and a source that paces itself per host (Bayt at half
#: a request a second) spends most of the window queueing for its turn: with a
#: three-second cap eight of the twenty Egypt postings came back unrefreshed,
#: while the same twenty all refresh when they are read one at a time.
REFRESH_TIMEOUT_SECONDS: Final[float] = 8.0

#: The event a skipped source is recorded on. Mirrors the spec §59
#: dotted vocabulary the pipeline's other events use; it is written here
#: because `domain/job/events.py` owns the posting-level names only.
SOURCE_SKIPPED: Final[str] = "discovery.source_skipped"

#: The run-row column the unused discover capacity of one cycle is kept
#: in, and the column the next cycle reads it back from. The run row is
#: the source of truth: nothing about the carry lives in the process
#: that ran the cycle, so a restarted worker still rolls it forward and
#: a replayed run reports it without applying it again.
DISCOVER_DEFICIT: Final[str] = "discover_deficit"


def effective_discover_cap(discover: int, *, carried_deficit: int) -> int:
    """The discover cap one cycle may spend, including rolled-over capacity.

    `carried_deficit` is what the previous cycle left unspent. Adding it
    can never push the cap past `MAX_DISCOVER`: the hard ceiling on a
    saved budget holds for the carried capacity too, so a run that keeps
    under-delivering widens its own fetch up to the ceiling and no
    further. A deficit of zero — the common case, and the only case
    before this option exists — returns `discover` untouched.
    """
    if carried_deficit <= 0:
        return discover
    return min(MAX_DISCOVER, discover + carried_deficit)


def discover_deficit(cap: int, unique_live: int) -> int:
    """The discover capacity a cycle left unspent, for the next one.

    `cap` is the cap this cycle was allowed to spend and `unique_live`
    is how many unique live postings it actually delivered. The two are
    subtracted in that direction only: a cycle that delivered more than
    its cap records nothing, so capacity never accumulates across
    several well-filled runs.
    """
    return max(cap - unique_live, 0)


def reported_rubric(outcome: ScoreOutcome) -> tuple[Mapping[str, Any], ...] | None:
    """The rubric a scoring outcome reported, or `None` when it reported none.

    `ScoreOutcome.details` is free-form by design — it is whatever the
    hook wants to say — so the shape is read rather than assumed: a
    `details` that is not a mapping at all, a missing `dimension_scores`
    key, a value that is not a list, or an entry that is not a mapping
    all mean this hook said nothing about the five dimensions. What
    survives here is still raw: turning it into the bounded projection
    is `job_scored`'s job, through `DimensionScore.from_dict`, which is
    also its validation.

    This lives in the pipeline rather than in a worker because the
    pipeline owns the hook that fills `details`, and there are two
    publishers of `job.scored` — this cycle and the scoring task in
    `app.workers.scoring`, whose loop body is this cycle's. Sharing the
    read is what makes them indistinguishable to a subscriber. The
    worker imports it from here rather than the reverse: an import
    from `app.workers.scoring` would drag `celery` into
    `app.application`, which the layering contract forbids.
    """
    reported = getattr(outcome, "details", None)
    if not isinstance(reported, Mapping):
        return None
    dimensions = reported.get("dimension_scores")
    if not isinstance(dimensions, list):
        return None
    return tuple(entry for entry in dimensions if isinstance(entry, Mapping))


@runtime_checkable
class DiscoverCarryStore(Protocol):
    """Reads the discover capacity the previous cycle left unspent.

    Implemented over the same `search_runs` rows the cycle writes, so
    the carry and the run that produced it can never disagree. Reading
    it through a port rather than through `SearchRunStore.find_run`
    keeps the lookup about "the candidate's most recent cycle", which
    no single `run_key` can express.
    """

    async def find_last_run(self, *, candidate_id: CandidateId) -> Mapping[str, Any] | None:
        """The candidate's most recent run row, or `None`."""
        ...


#: Half-jitter: the delay is the backoff scaled into `[1/2, 1]`, so a
#: fleet of workers retrying the same source does not do so in
#: lockstep while the bound still holds.
_JITTER_FLOOR: Final[float] = 0.5

#: Phrasings that make a sentence a *stated* requirement. Mirrors the
#: polarity vocabulary in `domain/matching/requirements.py`, which
#: parses the sentences this filter keeps.
_REQUIRED_SIGNALS: Final[tuple[str, ...]] = (
    "required",
    "requires",
    "requirement",
    "must have",
    "must be",
    "necessary",
    "needed",
    "we expect",
    "you will need",
)
#: Phrasings that soften a sentence into a preference.
_PREFERRED_SIGNALS: Final[tuple[str, ...]] = (
    "preferred",
    "preferably",
    "nice to have",
    "nice-to-have",
    "is a plus",
    "a plus",
    "advantage",
    "desirable",
    "bonus",
    "ideally",
)
#: A sentence naming an experience floor is a requirement even with no
#: polarity word: "Minimum 5 years of experience" asks for five years.
_EXPERIENCE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b\d+\s*\+?\s*(?:years?|months?)\b",
    re.IGNORECASE,
)
#: Sentence and bullet boundaries. Abbreviations are not protected: a
#: clause split mid-sentence only loses a requirement, and losing a
#: stated requirement under-filters rather than vetoing a good posting.
_CLAUSE_RE: Final[re.Pattern[str]] = re.compile(r"[\n;•]|(?<=\.)\s+|\s+[-*]\s+")
#: A bare heading glued to the first requirement by HTML-to-text
#: conversion ("Requirements Master's degree or PhD in ...") is not part
#: of the requirement. The clause splitter has no boundary between a
#: heading and the sentence that follows it, so the heading word is
#: dropped here; a clause that is only the heading drops to empty and
#: is skipped.
_HEADING_RE: Final[re.Pattern[str]] = re.compile(
    "^(?:requirements?|qualifications)\\b\\s*[:\\u2013-]?\\s*", re.IGNORECASE
)
#: A clause that takes its own signal back is not a requirement:
#: "German is not required", "no degree needed", "experience not
#: necessary", "we don't require a certificate". Keeping one would list
#: a skill the employer explicitly said it does *not* want as a demand,
#: so the safer failure is to drop it. Matched on the lowered clause so
#: the many phrasings collapse to one pattern, and bounded so a "no"
#: far from any signal ("no deadlines, Python required") never negates
#: the requirement that follows it.
_NEGATED_REQUIREMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:not|no|never|cannot|can'?t|isn'?t|aren'?t|doesn'?t|don'?t|without)\b"
    r"[^.;\n•]{0,40}?"
    r"\b(?:requir\w*|need\w*|necessar\w*|must\b)",
    re.IGNORECASE,
)
#: Employer-offer prose: benefits, perks and working-model notes that
#: name a requirement word in passing ("If needed, we can also provide
#: you a chair", "You can look forward to flexible hours"). They
#: describe what the company *gives*, not what it asks, so a signal
#: inside one is not a requirement. Anchored on the offer verb so a
#: genuine "Kubernetes required" is never caught by mistake.
_PERK_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:we|we'?ll|you'?ll|you|our)\b[^.;\n•]{0,32}?"
    r"\b(?:offer|offers|provide|provides|providing|giving|give|grant|sponsor|"
    r"get|receive|enjoy|look\s+forward|benefit)\w*"
    r"|\bwhat\s+we\s+offer\b|\b(?:benefits?|perks?)\b"
    r"|\blook\s+forward\s+to\b",
    re.IGNORECASE,
)

#: The injected sleeper, so a test never waits on a real backoff.
Sleeper = Callable[[float], Awaitable[None]]


async def _sleep(seconds: float) -> None:
    """The production sleeper: `asyncio.sleep`, behind an injection point."""
    await asyncio.sleep(seconds)


@dataclass(frozen=True, slots=True)
class DiscoverySummary:
    """The recorded outcome of one discovery cycle.

    `filtered_out` is the funnel's combined rejection
    count (salary policy, hard filters and liveness);
    exact duplicates are reported separately in
    `duplicates`, mirroring the `search_runs` columns. A
    replay reports the counters as recorded: the row stores
    one combined `jobs_filtered_out`, so a replayed
    summary folds salary and liveness rejections into it,
    and the shortlist itself is not reloaded — the job store
    holds the postings.
    """

    candidate_id: CandidateId
    run_key: str
    #: Postings fetched from sources, before normalization.
    raw: int
    #: Postings normalized into `Job` entities.
    discovered: int
    #: Exact duplicates dropped by the dedup stage.
    duplicates: int
    #: Probable duplicates flagged for review and kept.
    fuzzy_candidates: int
    #: Postings rejected by the salary policy.
    salary_rejected: int
    #: Postings KEPT because their cross-currency floor could not be
    #: evaluated: no rate, a rate too old to trust, or no FX provider wired.
    #:
    #: These are not rejections and are deliberately not counted as such. A
    #: posting must not be dropped because a rate was unavailable, so it stays
    #: on the list. But it also must not look checked: the candidate set a
    #: floor they care about, and this posting was never compared against it.
    #: Without a count, an unwired process silently fails to enforce the floor
    #: and the only symptom is a shortlist that quietly ignores it.
    salary_unverified: int
    #: Postings rejected by the hard filters.
    filtered: int
    #: Salary and hard-filter rejections combined.
    filtered_out: int
    #: Postings on the shortlist.
    shortlisted: int
    #: Postings the scoring hook scored.
    scored: int
    #: Postings the liveness stage actually probed. A posting with
    #: no URL is never probed, so this can be below the number of
    #: postings that reached the stage.
    liveness_checked: int = 0
    #: Postings the liveness stage dropped as definitively closed
    #: (404/410). Counted in `filtered_out`: a dead posting is a
    #: rejection, not a shortlist candidate.
    liveness_dropped: int = 0
    #: Unique live postings the cycle delivered, after dedup and every
    #: filter and probe. What the discover quota is measured against.
    unique_live: int = 0
    #: The discover cap the cycle was allowed to spend, including any
    #: capacity rolled over from the previous cycle.
    discover_cap: int = 0
    #: The discover capacity this cycle left unspent, recorded on the
    #: run row for the next cycle to spend.
    discover_deficit: int = 0
    #: Postings by the work-authorization sponsorship tier their text
    #: states, counted over every posting the stage read — before any
    #: filter removed one — so a refusal that was filtered out is still
    #: counted here. Empty when the stage is disabled, which keeps an
    #: unemitted histogram distinguishable from an empty one.
    sponsorship_tiers: Mapping[str, int] = field(default_factory=dict)
    #: Sources the cycle could not use — unconfigured or compliance-
    #: refused ones are silent, a source that failed every attempt
    #: (including its bounded retries) is named here and recorded on
    #: a `discovery.source_skipped` event. One unavailable source must
    #: not fail the cycle, but it must not be invisible either.
    sources_skipped: tuple[str, ...] = ()
    sources_queried: tuple[str, ...] = ()
    sources_unavailable: tuple[str, ...] = ()
    #: The shortlist itself; empty on a replay.
    shortlist: tuple[Job, ...] = ()
    candidates: tuple[Job, ...] = ()
    #: The expanded search matrix; `None` on a replay.
    source_health: Mapping[str, Any] = field(default_factory=dict)
    matrix: SearchMatrix | None = None
    #: True when the run replayed a recorded outcome.
    replayed: bool = False

    @classmethod
    def from_run_row(cls, row: Mapping[str, Any], *, candidate_id: CandidateId) -> DiscoverySummary:
        """The recorded outcome of a completed run.

        The shortlist count is the one the live run recorded, because
        the funnel arithmetic alone cannot recover it: the pipeline
        caps the shortlist, so `discovered - duplicates -
        filtered_out` over-reports every capped run. A row written
        before the cap was persisted falls back to that arithmetic.
        """
        discovered = int(row.get("jobs_discovered") or 0)
        duplicates = int(row.get("jobs_deduplicated") or 0)
        filtered_out = int(row.get("jobs_filtered_out") or 0)
        recorded_shortlist = row.get("jobs_shortlisted")
        shortlisted = (
            max(discovered - duplicates - filtered_out, 0)
            if recorded_shortlist is None
            else int(recorded_shortlist)
        )
        return cls(
            candidate_id=candidate_id,
            run_key=str(row["run_key"]),
            raw=0,
            discovered=discovered,
            duplicates=duplicates,
            fuzzy_candidates=0,
            salary_rejected=0,
            salary_unverified=int(row.get("salary_unverified") or 0),
            filtered=0,
            filtered_out=filtered_out,
            shortlisted=shortlisted,
            scored=0,
            # Zero on a replay, exactly like `raw`: the cycle did not run,
            # so it delivered nothing and left nothing unspent. A row
            # written before the counters existed reads zero too.
            unique_live=int(row.get("jobs_unique_live") or 0),
            discover_deficit=int(row.get(DISCOVER_DEFICIT) or 0),
            source_health=row.get("source_health") or {},
            replayed=True,
        )


@dataclass(frozen=True, slots=True)
class _SourceFetch:
    jobs: list[RawJob]
    error: DomainError | None = None
    queried: bool = False
    unavailable: bool = False


@dataclass(frozen=True, slots=True)
class DiscoverJobsUseCase:
    """The discovery pipeline orchestrator (spec §14).

    Dependencies are injected ports: sources arrive
    already compliance-registered (the registry gates
    registration, spec §11), and persistence goes
    through the store protocols in `domain/job/events.py`,
    so the application layer never names an
    implementation. The optional `compliance` policy
    re-checks each source at search time; the optional
    `scorer` is the fit-scoring hook — when it is unset the
    pipeline stops at the shortlist. The optional `liveness`
    probe is the last gate before the shortlist cap: a
    posting it reports definitively closed is dropped before
    the scorer ever sees it, and an uncertain answer keeps
    the posting. `None` disables the stage.
    """

    sources: tuple[JobSource, ...]
    fx_provider: FXRateProvider
    event_bus: EventBus
    search_run_store: SearchRunStore
    search_matrix_store: SearchMatrixStore
    job_store: JobStore
    clock: Clock
    id_generator: IdGenerator
    compliance: CompliancePolicy | None = None
    scorer: JobScorer | None = None
    #: Zero-token check that a posting is still open, run after
    #: the hard filters and before the shortlist cap, so
    #: evaluation budget is never spent on a closed posting.
    #: `None` (the default) disables the stage.
    liveness: LivenessProbe | None = None
    company_registry: CompanyRegistry | None = None
    company_relation: MatchMode | None = None
    #: Reads the discover capacity the previous cycle left unspent.
    #: `None` — the default — rolls nothing over: the cycle spends its
    #: own budget and records what it left behind, so wiring the read
    #: later cannot change what a cycle that never had it did.
    carry: DiscoverCarryStore | None = None
    #: Writes the analyses this cycle produced. `None` — the default —
    # scores and publishes but stores nothing: a deployment that never
    # had the read surface wired keeps the behaviour it had, rather
    # than gaining a store nobody reads.
    match_store: JobMatchRepository | None = None
    #: Deployment switch for the sponsorship stage. Defaults to on
    #: because the stage is inert on its own: under the default `IGNORE`
    #: policy it filters nothing either way.
    sponsorship_signals_enabled: bool = True
    #: Total attempts per source query before the source is skipped.
    source_attempts: int = DEFAULT_SOURCE_ATTEMPTS
    source_concurrency: int = 3
    source_timeout_seconds: float = 10
    source_interval_seconds: float = 0.2
    source_budget_seconds: float = 25
    #: The base retry backoff in seconds; each retry doubles it, capped
    #: at `retry_max_seconds` and jittered into `[1/2, 1]`.
    retry_base_seconds: float = DEFAULT_RETRY_BASE_SECONDS
    #: The backoff ceiling.
    retry_max_seconds: float = DEFAULT_RETRY_MAX_SECONDS
    #: Injected so a test records the backoff instead of waiting on it.
    sleeper: Sleeper = _sleep
    #: Injected jitter: the domain never calls `random` itself.
    random_source: RandomSource = field(default_factory=SystemRandomSource)

    async def execute(
        self,
        *,
        candidate_id: CandidateId,
        preferences: SearchPreferences,
        run_key: str,
        trace_id: str | None = None,
    ) -> DiscoverySummary:
        """Run one discovery cycle for `candidate_id`.

        A `run_key` that already has a `search_runs` row
        replays the recorded outcome: no source is
        searched, no event is emitted, no row is
        duplicated. Otherwise the cycle runs to
        completion and records itself, so a crash
        mid-cycle leaves no half-written run.

        The replay gate sits ahead of every other read, so a
        replayed cycle spends nothing, adds no rollover
        capacity and writes no deficit of its own: the row
        the first delivery wrote is the outcome, twice over.
        """
        if not run_key or not run_key.strip():
            raise PermanentError("a run_key is required")

        recorded = await self.search_run_store.find_run(candidate_id=candidate_id, run_key=run_key)
        if recorded is not None:
            return DiscoverySummary.from_run_row(recorded, candidate_id=candidate_id)

        carried_deficit = await self._carried_deficit(candidate_id)
        discover_cap = effective_discover_cap(
            preferences.limits.discover, carried_deficit=carried_deficit
        )

        # The window the sources are actually asked about, recorded as the
        # run's `window_start`: computing it again at the end would date the
        # window from the run's own finish, not from the `since` sent.
        since = self.clock.now() - timedelta(days=preferences.max_age_days)
        matrix = expand(preferences, since=since)
        await self.search_matrix_store.replace_matrix(
            candidate_id=candidate_id,
            run_key=run_key,
            entries=matrix.to_dicts(),
        )

        (
            raw_jobs,
            sources_skipped,
            sources_queried,
            sources_unavailable,
            source_failure_reasons,
        ) = await self._search(
            matrix.queries,
            candidate_id=candidate_id,
            trace_id=trace_id,
            limits=preferences.limits,
            discover_cap=discover_cap,
        )
        jobs = tuple(normalize_raw_job(raw, id_generator=self.id_generator) for raw in raw_jobs)
        for job in jobs:
            await self.event_bus.publish(
                job_discovered(
                    occurred_at=self.clock.now(),
                    candidate_id=candidate_id,
                    job=job,
                    trace_id=trace_id,
                )
            )

        deduplicated = dedup(jobs)
        for duplicate in deduplicated.exact_duplicates:
            await self.event_bus.publish(
                job_filtered(
                    occurred_at=self.clock.now(),
                    candidate_id=candidate_id,
                    job=duplicate.dropped,
                    reasons=(DUPLICATE_FINGERPRINT,),
                    stage=STAGE_DEDUP,
                    trace_id=trace_id,
                )
            )

        eligible, residence_rejected = await self._verify_residence(
            deduplicated.unique,
            preferences=preferences,
            candidate_id=candidate_id,
            trace_id=trace_id,
        )
        survivors, salary_rejected, salary_unverified = await self._apply_salary_floor(
            eligible,
            preferences,
            candidate_id=candidate_id,
            trace_id=trace_id,
        )

        chain = HardFilterChain(
            clock=self.clock,
            company_registry=self.company_registry,
            company_relation=self.company_relation,
            sponsorship_signals_enabled=self.sponsorship_signals_enabled,
        )
        sponsorship_tiers = self._sponsorship_tiers(survivors)
        kept, rejected = chain.apply(survivors, preferences)
        for rejection in rejected:
            await self.event_bus.publish(
                job_filtered(
                    occurred_at=self.clock.now(),
                    candidate_id=candidate_id,
                    job=rejection.job,
                    reasons=rejection.reasons,
                    stage=STAGE_HARD_FILTERS,
                    trace_id=trace_id,
                )
            )

        # The last gate before the shortlist cap, so only fully
        # eligible postings are probed and a closed posting never
        # reaches the scorer. Fail-open is the rule: a posting that
        # cannot be confirmed dead is kept, because losing a real
        # posting is worse than spending evaluation budget on a dead
        # one.
        liveness_checked = 0
        liveness_dropped = 0
        if self.liveness is not None:
            kept, liveness_checked, liveness_dropped = await self._check_liveness(
                self.liveness,
                kept,
                candidate_id=candidate_id,
                trace_id=trace_id,
            )

        # What the cycle delivered against the cap it was allowed to spend.
        # Counted after the liveness probe and before the shortlist cap,
        # because a dead posting is one the raw fetch paid for and the
        # candidate did not get.
        unique_live = len(kept)
        deficit = discover_deficit(discover_cap, unique_live)

        shortlist = kept[: preferences.limits.shortlist]

        scored = 0
        analysed: dict[JobId, FitScore] = {}
        if self.scorer is not None:
            scored, analysed = await self._score_shortlist(
                shortlist,
                scorer=self.scorer,
                preferences=preferences,
                candidate_id=candidate_id,
                trace_id=trace_id,
            )

        discovered_at = self.clock.now()
        # Every posting that survived the salary policy, the hard filters
        # and the liveness probe is persisted, not only the capped
        # shortlist. The shortlist is the *scored* budget — how many the
        # fit hook is allowed to spend on — and it is what `JobRanker`
        # ranks below; it is not the number the candidate gets to see.
        # Persisting only it would hide every real posting the searchers
        # returned past the cap, which is a filtered view the candidate
        # never asked for. Persistence stays bounded by the same dedup
        # key and freshness window the rest of the cycle uses, so a
        # re-seen posting updates in place rather than piling up.
        #
        # The stored records come back because a re-seen posting is
        # stored under the id it was first written with, and that is
        # the id its analysis is keyed by. Ranking against the ids
        # this cycle minted would leave every previous analysis
        # orphaned and write a second one beside it.
        stored = await self.job_store.save_discovered(
            candidate_id=candidate_id,
            jobs=[*kept, *residence_rejected],
            discovered_at=discovered_at,
        )
        stored_ids = {record.fingerprint: JobId(str(record.id)) for record in stored}

        # The analyses are stored here, in the transaction that just wrote
        # the postings they describe - and nowhere else. Written earlier
        # they reference a job row this transaction has not committed, and
        # the foreign key refuses; written later, by another transaction,
        # they can land after a rollback that took the posting with them.
        # `job_matches` is the only read path for a fit analysis: the Jobs
        # list, the job's fit page, the dashboard's recommendations and the
        # analytics all read it, so an analysis that is published but never
        # stored leaves every one of them reporting "not scored yet" for
        # ever, with the model call already paid for.
        if analysed:
            persisted = [_persisted(job, stored_ids) for job in shortlist]
            # The analyses arrived keyed by the ids this cycle minted;
            # the rows are written under the stored ones.
            rekeyed = {
                job.id: stored_ids[job.fingerprint]
                for job in shortlist
                if job.id in analysed and job.fingerprint in stored_ids
            }
            await JobRanker(
                clock=self.clock,
                random_source=SystemRandomSource(),
                candidate_id=candidate_id,
                job_match_store=self.match_store,
            ).rank(
                jobs=persisted,
                fits={rekeyed.get(job_id, job_id): fit for job_id, fit in analysed.items()},
                preferences=preferences,
            )

        window_end = self.clock.now()
        previous_health: Mapping[str, Any] = {}
        if isinstance(self.search_run_store, DiscoverCarryStore):
            previous_run = await self.search_run_store.find_last_run(candidate_id=candidate_id)
            previous_health = (previous_run or {}).get("source_health") or {}
        source_health = observed_source_health(
            jobs=jobs,
            checked=[*eligible, *residence_rejected] if preferences.eligibility_country else [],
            queried=sources_queried,
            failed=sources_skipped,
            unavailable=sources_unavailable,
            now=window_end,
            previous=previous_health,
            reasons=source_failure_reasons,
        )
        await self.search_run_store.insert_run(
            run={
                "candidate_id": str(candidate_id),
                "run_key": run_key,
                "preferences_hash": _preferences_hash(preferences),
                "source_health": source_health,
                "search_plan": _search_plan(preferences),
                "window_start": since,
                "window_end": window_end,
                "status": "COMPLETED",
                "jobs_discovered": len(jobs),
                "jobs_deduplicated": len(deduplicated.exact_duplicates),
                "jobs_filtered_out": salary_rejected
                + len(rejected)
                + len(residence_rejected)
                + liveness_dropped,
                # Persisted beside the rejections because it is the number a
                # candidate needs to know the floor was not enforced. The
                # arithmetic above still holds: an unverified posting is
                # shortlisted, not filtered.
                "salary_unverified": salary_unverified,
                # The cap the pipeline actually applied: the funnel
                # arithmetic cannot recover it, and a replay that guessed
                # would report a shortlist larger than the one stored.
                "jobs_shortlisted": len(shortlist),
                # Query provenance: what the fetch asked for, what came
                # back unique and live, and what the cycle therefore left
                # unspent. None of the three can be recovered from the
                # funnel counters — `jobs_discovered` counts duplicates
                # and dead postings too — so a cycle that under-delivers
                # is visible as a number rather than as a short list.
                "jobs_fetched_raw": len(raw_jobs),
                "jobs_unique_live": unique_live,
                DISCOVER_DEFICIT: deficit,
            }
        )

        return DiscoverySummary(
            candidate_id=candidate_id,
            run_key=run_key,
            raw=len(raw_jobs),
            discovered=len(jobs),
            duplicates=len(deduplicated.exact_duplicates),
            fuzzy_candidates=len(deduplicated.fuzzy_candidates),
            salary_rejected=salary_rejected,
            salary_unverified=salary_unverified,
            filtered=len(rejected) + len(residence_rejected),
            filtered_out=salary_rejected
            + len(rejected)
            + len(residence_rejected)
            + liveness_dropped,
            shortlisted=len(shortlist),
            scored=scored,
            liveness_checked=liveness_checked,
            liveness_dropped=liveness_dropped,
            unique_live=unique_live,
            discover_cap=discover_cap,
            discover_deficit=deficit,
            sponsorship_tiers=sponsorship_tiers,
            sources_skipped=sources_skipped,
            sources_queried=sources_queried,
            sources_unavailable=sources_unavailable,
            shortlist=tuple(_persisted(job, stored_ids) for job in shortlist),
            candidates=tuple(_persisted(job, stored_ids) for job in [*kept, *residence_rejected]),
            matrix=matrix,
            source_health=source_health,
        )

    async def _verify_residence(
        self,
        jobs: Sequence[Job],
        *,
        preferences: SearchPreferences,
        candidate_id: CandidateId,
        trace_id: str | None,
    ) -> tuple[list[Job], list[Job]]:
        # Local import avoids the normalizer/refresh dependency cycle. The same
        # identity-checked refresh is used by interactive search and submission.
        from app.application.job.evidence import refresh_listing
        from app.domain.job.remote_eligibility import assess_remote_eligibility

        if not preferences.eligibility_country:
            return list(jobs), []
        adapters = {source.name: source for source in self.sources}
        slots = asyncio.Semaphore(max(1, self.source_concurrency))

        async def verify(job: Job) -> Job:
            async with slots:
                result = await refresh_listing(
                    job,
                    source=adapters.get(job.source),
                    country=preferences.eligibility_country,
                    now=self.clock.now(),
                    ids=self.id_generator,
                    timeout_seconds=min(self.source_timeout_seconds, REFRESH_TIMEOUT_SECONDS),
                    # Employer-board listings carry the full text already.
                    listing_is_current=source_rank(job.source) <= 1 and bool(job.description),
                )
                return result.job

        verified = await asyncio.gather(*(verify(job) for job in jobs))
        kept, rejected = [], []
        for job in verified:
            saved = job.raw_source_data["agent_listing_evidence"]
            evidence = assess_remote_eligibility(
                job.description,
                candidate_country=preferences.eligibility_country,
                posting_url=job.job_url,
                observed_at=self.clock.now(),
                source_name=job.source,
                verified=saved["status"] == "refreshed",
            )
            if saved["status"] in {
                "closed",
                "identity_changed",
            } or not preferences.eligibility_policy.accepts(evidence):
                rejected.append(job)
                await self.event_bus.publish(
                    job_filtered(
                        occurred_at=self.clock.now(),
                        candidate_id=candidate_id,
                        job=job,
                        reasons=("residence_" + evidence.status.value.lower(),),
                        stage="residence_eligibility",
                        trace_id=trace_id,
                    )
                )
            else:
                kept.append(job)
        return kept, rejected

    def _sponsorship_tiers(self, jobs: Sequence[Job]) -> dict[str, int]:
        """The tier histogram over every posting the chain reads.

        Counted here rather than inside the chain because a posting
        filtered out for refusing sponsorship is exactly the one an
        operator wants counted, and the chain itself stays pure: it
        filters, it does not meter. An empty mapping when the stage is
        off keeps an unemitted histogram distinguishable from one that
        read a cycle of silences.
        """
        if not self.sponsorship_signals_enabled:
            return {}
        tiers: dict[str, int] = {}
        for job in jobs:
            tier = analyze_sponsorship(job).tier.value
            tiers[tier] = tiers.get(tier, 0) + 1
        return tiers

    async def _apply_salary_floor(
        self,
        jobs: Sequence[Job],
        preferences: SearchPreferences,
        *,
        candidate_id: CandidateId,
        trace_id: str | None,
    ) -> tuple[list[Job], int, int]:
        """The salary stage: keep the postings that clear the floors.

        A survivor is counted as unverified unless its floor was
        actually compared: SALARY_UNKNOWN (and a rate too old to
        trust) means the posting was never checked against the
        candidate's floor, so an unverified posting is shortlisted,
        never filtered.
        """
        survivors: list[Job] = []
        salary_rejected = 0
        salary_unverified = 0
        for job in jobs:
            verdict = await evaluate(
                job.salary,
                preferences.salary_floors,
                preferences.require_disclosed_salary,
                self.fx_provider,
                clock=self.clock,
            )
            if verdict.passes:
                if verdict.outcome is not SalaryOutcome.ELIGIBLE:
                    salary_unverified += 1
                survivors.append(job)
            else:
                salary_rejected += 1
                await self.event_bus.publish(
                    job_filtered(
                        occurred_at=self.clock.now(),
                        candidate_id=candidate_id,
                        job=job,
                        reasons=verdict.reasons or (SALARY_BELOW_MINIMUM,),
                        stage=STAGE_SALARY,
                        trace_id=trace_id,
                    )
                )
        return survivors, salary_rejected, salary_unverified

    async def _check_liveness(
        self,
        probe: LivenessProbe,
        kept: tuple[Job, ...],
        *,
        candidate_id: CandidateId,
        trace_id: str | None,
    ) -> tuple[tuple[Job, ...], int, int]:
        """The liveness stage: drop definitively closed postings.

        One batch call probes every posting that survived the
        hard filters, keyed by URL. A posting the probe reports
        dead is dropped and published like any other stage's
        rejection; everything else — live, or uncertain — is
        kept. A posting with no URL has nothing to probe and
        stays, and is never counted as checked.
        """
        # A posting read from the employer's own board a moment ago is live by
        # construction: the listing is the board. Probing it again would cost one
        # request per posting for no information, so only copies that came through
        # an aggregator are probed.
        probe_urls = [job.job_url for job in kept if job.job_url and source_rank(job.source) > 1]
        # Nothing to probe means no probe call: every posting
        # here stays, and the batch would be an empty ask.
        results: dict[str, bool] = {}
        if probe_urls:
            try:
                results = await probe.is_live_batch(probe_urls)
            except Exception:
                # A probe bug must never fail or shrink a discovery
                # cycle: with no answers, every posting is live.
                results = {}
        survivors: list[Job] = []
        dropped = 0
        for job in kept:
            if not job.job_url or results.get(job.job_url, True):
                survivors.append(job)
                continue
            dropped += 1
            await self.event_bus.publish(
                job_filtered(
                    occurred_at=self.clock.now(),
                    candidate_id=candidate_id,
                    job=job,
                    reasons=(DEAD_POSTING,),
                    stage=STAGE_LIVENESS,
                    trace_id=trace_id,
                )
            )
        return tuple(survivors), len(probe_urls), dropped

    async def _score_shortlist(
        self,
        shortlist: Sequence[Job],
        *,
        scorer: JobScorer,
        preferences: SearchPreferences,
        candidate_id: CandidateId,
        trace_id: str | None,
    ) -> tuple[int, dict[JobId, FitScore]]:
        """Score the shortlist, publishing one `job.scored` per posting.

        Fail-open per posting: one the scorer refuses costs only itself.
        Forty analysed postings are worth more than one unanalysable one,
        which is the rule the liveness probe already follows - a posting
        that cannot be confirmed dead is kept. The refused posting is
        published with a zero and no rubric, and the count is logged, so
        a reader can tell "scored zero" from "could not be scored"
        without any posting text or payload in the log (spec §8).

        Every posting refusing is the opposite case: that is a scorer
        that is unavailable, not a bad posting, and a cycle that scores
        nothing is a failed cycle rather than a successful empty one.

        Returns the count and the analyses that can be stored: a posting
        the hook answered without an analysis has nothing to store, and
        the ranking store keeps only what it was told.
        """
        refusals = 0
        analysed: dict[JobId, FitScore] = {}
        for job in shortlist:
            try:
                outcome = await scorer.score(job, preferences=preferences)
            except PermanentError:
                refusals += 1
                logger.warning(
                    "discovery cycle carried %d postings unscored: the scoring hook refused them",
                    refusals,
                )
                outcome = ScoreOutcome(score=0, details={"error": "fit_analysis_unavailable"})
            else:
                fit = _fit_from_details(outcome)
                if fit is not None:
                    analysed[job.id] = fit
            await self.event_bus.publish(
                self._scored_event(
                    candidate_id=candidate_id,
                    job=job,
                    outcome=outcome,
                    trace_id=trace_id,
                )
            )
        if refusals and refusals == len(shortlist):
            raise PermanentError("every shortlisted posting failed to score")
        return len(shortlist), analysed

    def _scored_event(
        self,
        *,
        candidate_id: CandidateId,
        job: Job,
        outcome: ScoreOutcome,
        trace_id: str | None,
    ) -> DomainEvent:
        """This cycle's `job.scored`, built by the pipeline's own factory.

        The rubric travels when the hook reported one.
        `outcome.details` is the whole analysis the hook returned — the
        full `FitScore` projection for the cascade — and the bounded
        projection of it is what the factory puts on the wire, so a
        hook that reports no analysis at all publishes the payload this
        event has always carried. The other publisher, the scoring
        task, builds the same event from the same shared read, so
        neither can be told apart from the payload.
        """
        return job_scored(
            occurred_at=self.clock.now(),
            candidate_id=candidate_id,
            job=job,
            score=outcome.score,
            dimension_scores=reported_rubric(outcome),
            trace_id=trace_id,
        )

    async def _search(
        self,
        queries: Sequence[JobQuery],
        *,
        candidate_id: CandidateId,
        trace_id: str | None,
        limits: SearchLimits,
        discover_cap: int,
    ) -> tuple[list[RawJob], tuple[str, ...], tuple[str, ...], tuple[str, ...], dict[str, str]]:
        """Search every source with every query.

        A source that is not configured, that the compliance policy
        disallows, or that cannot answer a query is skipped: one
        unavailable source must not fail the cycle. A transient failure
        is retried with bounded exponential backoff first, so a network
        blip costs a fraction of a second instead of the run; once the
        budget is spent the source is skipped and recorded rather than
        allowed to abort the cycle.

        Each source gets the limit its own cost justifies. A zero-auth
        source is asked for `overfetch_factor` times the cycle's
        discover cap; a metered one — a source that needs a credential,
        and therefore bills per page — gets the cap unchanged, because
        widening its request multiplies the bill and buys the candidate
        nothing the filters would not have rejected anyway. Both limits
        stay under `MAX_DISCOVER`.
        """
        ready: list[tuple[JobSource, int]] = []
        failures: list[tuple[str, DomainError]] = []
        unavailable: list[str] = []
        for source in self.sources:
            limit = fetch_limit(
                discover_cap,
                limits.overfetch_factor,
                overfetch=not source.requires_credentials,
            )
            ready.append((source, limit))

        semaphore = asyncio.Semaphore(max(1, self.source_concurrency))

        async def fetch(source: JobSource, limit: int) -> _SourceFetch:
            collected: list[RawJob] = []
            queried = False
            async with semaphore:
                try:
                    async with asyncio.timeout(self.source_budget_seconds):
                        async with asyncio.timeout(min(self.source_timeout_seconds, 3)):
                            if self.compliance is not None:
                                decision = await self.compliance.check(
                                    source.name, purpose="job_search"
                                )
                                if decision.verdict is ComplianceVerdict.DISALLOWED:
                                    return _SourceFetch(collected, unavailable=True)
                            configured = await source.is_configured()
                        if not configured:
                            return _SourceFetch(collected, unavailable=True)
                        for index, query in enumerate(queries):
                            if index and self.source_interval_seconds > 0:
                                await self.sleeper(self.source_interval_seconds)
                            queried = True
                            collected.extend(
                                await self._search_query(source, replace(query, limit=limit))
                            )
                except TimeoutError:
                    return _SourceFetch(
                        collected, TransientError("Source budget exceeded"), queried
                    )
                except DomainError as exc:
                    return _SourceFetch(collected, exc, queried)
                except Exception:
                    return _SourceFetch(collected, UnknownError("Source check failed"), queried)
            return _SourceFetch(collected, queried=queried)

        # Only provider I/O runs concurrently. Publish events and persist results
        # sequentially: their subscribers can share the caller's SQL session.
        results = await asyncio.gather(*(fetch(source, limit) for source, limit in ready))
        raw_jobs: list[RawJob] = []
        queried_sources: list[str] = []
        for (source, _), result in zip(ready, results, strict=True):
            raw_jobs.extend(result.jobs)
            if result.queried:
                queried_sources.append(source.name)
            if result.unavailable:
                unavailable.append(source.name)
            if result.error is not None:
                failures.append((source.name, result.error))
        skipped: list[str] = []
        reasons: dict[str, str] = {}
        for name, error in failures:
            if name not in skipped:
                skipped.append(name)
            # The classified error is what makes a failure readable later: a
            # transient refusal and a broken parser look the same as "failed".
            reasons.setdefault(name, _failure_reason(error))
            await self.event_bus.publish(
                _source_skipped(
                    occurred_at=self.clock.now(),
                    candidate_id=candidate_id,
                    source=name,
                    error=error,
                    trace_id=trace_id,
                )
            )
        return raw_jobs, tuple(skipped), tuple(queried_sources), tuple(unavailable), reasons

    async def _carried_deficit(self, candidate_id: CandidateId) -> int:
        """The discover capacity the previous cycle left unspent.

        Read through the injected `carry` port off the run row, so the
        carry belongs to the candidate's history rather than to the
        process that ran the cycle. A missing row, a missing column and
        a negative value all read as zero: no history means nothing to
        roll over, and a corrupt value must never widen a cycle.
        """
        if self.carry is None:
            return 0
        row = await self.carry.find_last_run(candidate_id=candidate_id)
        if row is None:
            return 0
        return max(int(row.get(DISCOVER_DEFICIT) or 0), 0)

    async def _search_query(self, source: JobSource, query: JobQuery) -> list[RawJob]:
        """One source query, retried when the failure is transient.

        The domain's own error policy decides the budget:
        `errors.NON_RETRYABLE` — `PermanentError`,
        `NeedsUserActionError` and `BlockedError` — is never
        blind-retried, `TransientError` gets the bounded backoff, and an
        unclassified `UnknownError` is retried once before it is
        surfaced.
        """
        attempt = 0
        while True:
            attempt += 1
            try:
                try:
                    async with asyncio.timeout(self.source_timeout_seconds):
                        return await source.search(query)
                except TimeoutError as exc:
                    raise TransientError("Search source deadline exceeded") from exc
                except DomainError:
                    raise
                except Exception as exc:
                    raise UnknownError("Search source failed") from exc
            except tuple(NON_RETRYABLE):
                raise
            except (TransientError, UnknownError) as exc:
                budget = (
                    UNKNOWN_SOURCE_ATTEMPTS
                    if isinstance(exc, UnknownError)
                    else max(self.source_attempts, 1)
                )
                if attempt >= budget:
                    raise
                await self.sleeper(self._backoff(attempt))

    def _backoff(self, attempt: int) -> float:
        """The delay before attempt `attempt`'s successor.

        Exponential in the attempt number, capped, then scaled into
        `[1/2, 1]` by the injected random source, so retries spread
        without ever exceeding the ceiling or going negative.
        """
        # The exponent is clamped: the ceiling caps the result long
        # before it does, and `2 ** n` stops being a finite float for n
        # in the thousands.
        exponent = min(max(attempt - 1, 0), 32)
        ceiling = min(self.retry_max_seconds, self.retry_base_seconds * 2.0**exponent)
        return ceiling * (_JITTER_FLOOR + self.random_source.random() / 2)


def _failure_reason(error: DomainError) -> str:
    """The reason a source failed, in the words the skip event already uses.

    `code` is the classification - a block, a throttle, a broken response
    shape - and `message` is what the source said. Both are kept, because
    neither alone tells the next reader whether the next run will see the
    same thing, and the pair is what `source_health` shows.
    """
    return f"{error.code}: {error.message}"[:300]


def _source_skipped(
    *,
    occurred_at: datetime,
    candidate_id: CandidateId,
    source: str,
    error: DomainError,
    trace_id: str | None,
) -> DomainEvent:
    """A source the cycle could not use, with the classified reason.

    The cycle continues, so the skip has to be recorded somewhere: an
    empty shortlist and a silently skipped source look identical
    otherwise, which is the same class of defect as a dropped
    `salary_unverified` counter.
    """
    return DomainEvent(
        name=SOURCE_SKIPPED,
        occurred_at=occurred_at,
        candidate_id=candidate_id,
        payload={
            "source": source,
            "error": error.code,
            "message": error.message,
            "details": dict(error.details),
        },
        trace_id=trace_id,
    )


def _persisted(job: Job, stored_ids: Mapping[str, JobId]) -> Job:
    """`job` re-stamped with the id the store gave it.

    A re-discovered posting keeps the id it was first stored
    under, so this cycle's minted id is replaced by the stored
    one. Everything else the ranker reads — title, skills,
    salary, fingerprint — is the same either way.
    """
    stored = stored_ids.get(job.fingerprint)
    return job if stored is None else replace(job, id=stored)


def _fit_from_details(outcome: ScoreOutcome) -> FitScore | None:
    """The analysis a scoring outcome reported, or `None` it reported none.

    `ScoreOutcome.details` is the hook's free-form projection - the
    cascade sends the whole `FitScore` as a dict, a hook with no
    analysis sends nothing. A hook that reports no analysis has
    nothing to store, which is not the same claim as a zero.
    """
    if not outcome.details or outcome.details.get("error"):
        return None
    try:
        return FitScore.from_dict(outcome.details)
    except Exception:
        logger.warning("a scoring outcome could not be read back as an analysis", exc_info=True)
        return None


def normalize_raw_job(raw: RawJob, *, id_generator: IdGenerator) -> Job:
    """A source payload as the normalized `Job` entity (spec §12).

    Classification is best-effort and total: an unknown
    employment type, remote status or seniority surfaces
    as the `UNKNOWN` sentinel, never as an error, and a
    salary that does not parse stays `None` so the salary
    policy reports `SALARY_UNKNOWN` rather than guessing.

    The posting date is coerced to UTC (a JSON-LD `datePosted` is
    naive) and the description's stated requirements are extracted,
    because the deterministic requirement guard downstream can only
    fire on requirements the pipeline actually populated.
    """
    report = inspect_posting(raw.description_html)
    description = " ".join(report.text.split())
    salary = _parse_salary(raw)
    requirements, preferred = _stated_requirements(description)
    posted_at = raw.posted_at
    return Job(
        id=JobId(id_generator.new_id()),
        source=raw.source,
        source_job_id=raw.external_id,
        title=raw.title,
        company=raw.company_raw,
        company_normalized=company_key(raw.company_raw),
        location=_location_parts(raw.location_raw),
        remote_type=_remote_type(raw.remote),
        employment_type=enum_or_unknown(EmploymentType, raw.employment_type),
        seniority=_seniority(raw, description),
        description=description,
        requirements=requirements,
        preferred_requirements=preferred,
        skills=tuple(raw.tags),
        salary=salary,
        posted_at=None if posted_at is None else ensure_utc(posted_at),
        job_url=raw.url,
        apply_url=raw.url,
        raw_source_data={
            key: value
            for key, value in raw.raw.items()
            if key not in {"agent_listing_evidence", "agent_search_review"}
        }
        | ({"posting_guard": report.summary()} if report.flagged else {}),
        fingerprint=JobFingerprint.compute(
            company=raw.company_raw,
            title=raw.title,
            url=raw.url,
            location=raw.location_raw,
            external_id=raw.external_id,
            posted_at=posted_at,
        ),
    )


def _stated_requirements(description: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The requirement sentences a posting states, split by polarity.

    Only sentences the parser would recognize as requirements are
    kept: one that states an experience floor ("Minimum 5 years of
    experience") or carries a polarity word ("Python required",
    "Kubernetes preferred"). Prose about the role is deliberately left
    out — parsing "Build the AI platform" would turn every verb in
    every posting into a hard requirement and veto good postings.

    Each kept sentence is re-parsed to confirm it really states
    something, so an empty or malformed clause never becomes a
    requirement, and a posting that states nothing yields `((), ())`
    — which downstream is "nothing stated", not "requirement unmet".
    """
    required: list[str] = []
    preferred: list[str] = []
    for clause in _CLAUSE_RE.split(description):
        sentence = _HEADING_RE.sub("", clause.strip(" -•*.,:")).strip()
        if not sentence:
            continue
        lowered = sentence.casefold()
        # A clause that takes its own signal back ("German is not
        # required") or that only frames a benefit ("If needed, we can
        # also provide you a chair") is not a requirement, and listing
        # one would put a demand the posting never made on the candidate.
        if _is_negated(lowered) or _is_perk(lowered):
            continue
        states_experience = _EXPERIENCE_RE.search(sentence) is not None
        is_preferred = _is_preferred(lowered)
        if not is_preferred and not states_experience and not _is_required(lowered):
            continue
        parsed = parse_requirements(sentence)
        if not _states_anything(parsed):
            continue
        (preferred if is_preferred else required).append(sentence)
    return tuple(required), tuple(preferred)


def _is_negated(lowered: str) -> bool:
    """Whether a lowered clause takes its own requirement signal back."""
    return _NEGATED_REQUIREMENT_RE.search(lowered) is not None


def _is_perk(lowered: str) -> bool:
    """Whether a lowered clause frames an employer offer rather than a demand."""
    return _PERK_RE.search(lowered) is not None


def _is_preferred(lowered: str) -> bool:
    """Whether a lowered clause states a preference.

    A clause that says both ("X required, Y preferred") is a
    requirement: required wins, because under-filtering is the safer
    failure.
    """
    if _is_required(lowered):
        return False
    return any(signal in lowered for signal in _PREFERRED_SIGNALS)


def _is_required(lowered: str) -> bool:
    """Whether a lowered clause states a requirement."""
    return any(signal in lowered for signal in _REQUIRED_SIGNALS)


def _states_anything(parsed: JobRequirements) -> bool:
    """Whether a parsed clause carries any requirement content."""
    return bool(
        parsed.required_years
        or parsed.preferred_years
        or parsed.leadership_required
        or parsed.management_required
        or parsed.required_tech
        or parsed.preferred_tech
    )


def _parse_salary(raw: RawJob) -> SalaryInfo | None:
    """The posting's salary, parsed from its free text.

    `None` — never a guessed figure — when the posting
    states nothing parseable; the salary policy then
    reports `SALARY_UNKNOWN`.
    """
    if not raw.salary_raw:
        return None
    parsed = parse_salary_text(raw.salary_raw, default_currency=raw.currency_raw)
    if parsed is None:
        return None
    return SalaryInfo.from_parsed(parsed)


def _seniority(raw: RawJob, description: str) -> Seniority:
    """The posting's seniority: the source's label, else detected."""
    if raw.seniority_raw:
        mapped = enum_or_unknown(Seniority, raw.seniority_raw)
        if mapped is not Seniority.UNKNOWN:
            return mapped
    return _NORMALIZER.detect_seniority(f"{raw.title} {description}")


def _location_parts(raw: str | None) -> tuple[str, ...]:
    """The location as parts: "Cairo, Egypt" -> ("Cairo", "Egypt")."""
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _remote_type(remote: bool | None) -> RemoteType:
    """The remote flag as the `RemoteType` vocabulary."""
    if remote is None:
        return RemoteType.UNKNOWN
    return RemoteType.REMOTE if remote else RemoteType.ONSITE


def _preferences_hash(preferences: SearchPreferences) -> str:
    """A stable hash of the preferences, for the run row."""
    return stable_hash(json.dumps(preferences.to_dict(), sort_keys=True))


def _search_plan(preferences: SearchPreferences) -> dict[str, Any]:
    """What this cycle searched with, in the words the candidate set.

    The row has to explain itself long after the settings that produced it
    changed, and a hash cannot be read back. Only the dimensions that
    actually narrow a search are kept: an empty list is recorded as empty,
    which the reader states as "not set" rather than inventing a default.
    """
    return {
        "roles": [str(role) for role in preferences.included_roles],
        "excluded_roles": [str(role) for role in preferences.excluded_roles],
        "technologies": [str(item) for item in preferences.technologies],
        "locations": [str(item) for item in preferences.locations],
        "workplace_types": [str(item) for item in preferences.workplace_types],
        "seniority_levels": [str(item) for item in preferences.seniority_levels],
        "remote_scope": str(preferences.remote_scope),
        "max_age_days": int(preferences.max_age_days),
        "shortlist": int(preferences.limits.shortlist),
    }


__all__ = [
    "DEFAULT_RETRY_BASE_SECONDS",
    "DEFAULT_RETRY_MAX_SECONDS",
    "DEFAULT_SOURCE_ATTEMPTS",
    "DISCOVER_DEFICIT",
    "SOURCE_SKIPPED",
    "DiscoverCarryStore",
    "DiscoverJobsUseCase",
    "DiscoverySummary",
    "Sleeper",
    "discover_deficit",
    "effective_discover_cap",
    "normalize_raw_job",
    "reported_rubric",
]
