"""The discovery pipeline (spec §14).

`DiscoverJobsUseCase` runs one deterministic discovery
cycle:

    idempotency gate -> matrix expansion -> search ->
    normalize -> dedup -> salary policy -> hard filters
    -> shortlist cap -> score hook -> persist -> run row

Every stage is pure domain logic or an injected port.
The only LLM boundary is the scoring hook, which Plan
05 owns: this pipeline defines the interface and calls
it, and no LLM call happens anywhere else.

The discover budget travels in the `JobQuery` the
matrix builds (`SearchLimits.discover`); the
pipeline's own enforcement point is the shortlist cap
(`SearchLimits.shortlist`). `max_applications`
(`SearchLimits.prepare`) bounds how many applications
a later cycle may prepare — it never bounds discovery
(spec §69).

The use case is a plain class with one `execute`
method, so a worker (Plan 12) wraps it in a task and
calls it directly: no framework lifecycle, no hidden
state. A re-run with a `run_key` that already has a
`search_runs` row replays the recorded outcome instead
of searching again, which makes retrying a failed run
safe.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from app.application.job.dedup import dedup
from app.application.job.filters import HardFilterChain
from app.application.job.search_matrix import SearchMatrix, expand
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import (
    Seniority,
    TextNormalizer,
    stable_hash,
)
from app.domain.job.company import (
    CompanyRegistry,
    MatchMode,
    company_key,
)
from app.domain.job.events import (
    DUPLICATE_FINGERPRINT,
    SALARY_BELOW_MINIMUM,
    STAGE_DEDUP,
    STAGE_HARD_FILTERS,
    STAGE_SALARY,
    JobScorer,
    JobStore,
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
from app.domain.job.salary import SalaryInfo
from app.domain.job.salary_parser import parse_salary_text
from app.domain.job.salary_policy import SalaryOutcome, evaluate
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import (
    CompliancePolicy,
    ComplianceVerdict,
    EventBus,
    FXRateProvider,
    JobQuery,
    JobSource,
    RawJob,
)

#: HTML tags are stripped with a pattern, not a parser:
#: the domain layer is framework-free, and a posting's
#: description only needs its text.
_HTML_TAG_RE: Final[re.Pattern[str]] = re.compile(r"<[^>]*>")

#: The normalizer is stateless, so one instance is shared.
_NORMALIZER = TextNormalizer()


@dataclass(frozen=True, slots=True)
class DiscoverySummary:
    """The recorded outcome of one discovery cycle.

    `filtered_out` is the funnel's combined rejection
    count (salary policy plus hard filters); exact
    duplicates are reported separately in `duplicates`,
    mirroring the `search_runs` columns. A replay
    reports the counters as recorded: the row stores
    one combined `jobs_filtered_out`, so a replayed
    summary folds salary rejections into it, and the
    shortlist itself is not reloaded — the job store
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
    #: The shortlist itself; empty on a replay.
    shortlist: tuple[Job, ...] = ()
    #: The expanded search matrix; `None` on a replay.
    matrix: SearchMatrix | None = None
    #: True when the run replayed a recorded outcome.
    replayed: bool = False

    @classmethod
    def from_run_row(cls, row: Mapping[str, Any], *, candidate_id: CandidateId) -> DiscoverySummary:
        """The recorded outcome of a completed run.

        The shortlist count is derived from the funnel
        arithmetic the pipeline guarantees — every
        normalized posting is either an exact
        duplicate, a salary or hard-filter rejection,
        or a shortlisted posting — so a replay
        reports it without reloading the postings.
        """
        discovered = int(row.get("jobs_discovered") or 0)
        duplicates = int(row.get("jobs_deduplicated") or 0)
        filtered_out = int(row.get("jobs_filtered_out") or 0)
        return cls(
            candidate_id=candidate_id,
            run_key=str(row["run_key"]),
            raw=0,
            discovered=discovered,
            duplicates=duplicates,
            fuzzy_candidates=0,
            salary_rejected=0,
            salary_unverified=0,
            filtered=0,
            filtered_out=filtered_out,
            shortlisted=max(discovered - duplicates - filtered_out, 0),
            scored=0,
            replayed=True,
        )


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
    `scorer` is Plan 05's hook — when it is unset the
    pipeline stops at the shortlist.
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
    company_registry: CompanyRegistry | None = None
    company_relation: MatchMode | None = None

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
        """
        if not run_key or not run_key.strip():
            raise PermanentError("a run_key is required")

        recorded = await self.search_run_store.find_run(candidate_id=candidate_id, run_key=run_key)
        if recorded is not None:
            return DiscoverySummary.from_run_row(recorded, candidate_id=candidate_id)

        matrix = expand(preferences)
        await self.search_matrix_store.replace_matrix(
            candidate_id=candidate_id,
            run_key=run_key,
            entries=matrix.to_dicts(),
        )

        raw_jobs = await self._search(matrix.queries)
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

        survivors: list[Job] = []
        salary_rejected = 0
        salary_unverified = 0
        for job in deduplicated.unique:
            verdict = await evaluate(
                job.salary,
                preferences.salary_floors,
                preferences.require_disclosed_salary,
                self.fx_provider,
                clock=self.clock,
            )
            if verdict.passes:
                # Kept, but only sound if the floor was actually compared.
                # SALARY_UNKNOWN (and a rate too old to trust) means the
                # posting was never checked against the candidate's floor.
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

        chain = HardFilterChain(
            clock=self.clock,
            company_registry=self.company_registry,
            company_relation=self.company_relation,
        )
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

        shortlist = kept[: preferences.limits.shortlist]

        scored = 0
        if self.scorer is not None:
            for job in shortlist:
                outcome = await self.scorer.score(job, preferences=preferences)
                scored += 1
                await self.event_bus.publish(
                    job_scored(
                        occurred_at=self.clock.now(),
                        candidate_id=candidate_id,
                        job=job,
                        score=outcome.score,
                        trace_id=trace_id,
                    )
                )

        discovered_at = self.clock.now()
        await self.job_store.save_discovered(
            candidate_id=candidate_id,
            jobs=shortlist,
            discovered_at=discovered_at,
        )

        window_end = self.clock.now()
        await self.search_run_store.insert_run(
            run={
                "candidate_id": str(candidate_id),
                "run_key": run_key,
                "preferences_hash": _preferences_hash(preferences),
                "window_start": window_end - timedelta(days=preferences.max_age_days),
                "window_end": window_end,
                "status": "COMPLETED",
                "jobs_discovered": len(jobs),
                "jobs_deduplicated": len(deduplicated.exact_duplicates),
                "jobs_filtered_out": salary_rejected + len(rejected),
                # Persisted beside the rejections because it is the number a
                # candidate needs to know the floor was not enforced. The
                # arithmetic above still holds: an unverified posting is
                # shortlisted, not filtered.
                "salary_unverified": salary_unverified,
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
            filtered=len(rejected),
            filtered_out=salary_rejected + len(rejected),
            shortlisted=len(shortlist),
            scored=scored,
            shortlist=shortlist,
            matrix=matrix,
        )

    async def _search(self, queries: Sequence[JobQuery]) -> list[RawJob]:
        """Search every source with every query.

        A source that is not configured, that the
        compliance policy disallows, or that refuses a
        search (`BlockedError`) is skipped: one
        unavailable source must not fail the cycle.
        """
        raw_jobs: list[RawJob] = []
        for source in self.sources:
            if not await source.is_configured():
                continue
            if self.compliance is not None:
                decision = await self.compliance.check(source.name, purpose="job_search")
                if decision.verdict is ComplianceVerdict.DISALLOWED:
                    continue
            for query in queries:
                try:
                    raw_jobs.extend(await source.search(query))
                except BlockedError:
                    continue
        return raw_jobs


def normalize_raw_job(raw: RawJob, *, id_generator: IdGenerator) -> Job:
    """A source payload as the normalized `Job` entity (spec §12).

    Classification is best-effort and total: an unknown
    employment type, remote status or seniority surfaces
    as the `UNKNOWN` sentinel, never as an error, and a
    salary that does not parse stays `None` so the salary
    policy reports `SALARY_UNKNOWN` rather than guessing.
    """
    description = _plain_text(raw.description_html)
    salary = _parse_salary(raw)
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
        skills=tuple(raw.tags),
        salary=salary,
        posted_at=raw.posted_at,
        job_url=raw.url,
        apply_url=raw.url,
        raw_source_data=dict(raw.raw),
        fingerprint=JobFingerprint.compute(
            company=raw.company_raw,
            title=raw.title,
            url=raw.url,
            location=raw.location_raw,
            external_id=raw.external_id,
            posted_at=raw.posted_at,
        ),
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


def _plain_text(html: str) -> str:
    """The text of an HTML fragment, tags stripped."""
    return " ".join(_HTML_TAG_RE.sub(" ", html).split())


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


__all__ = [
    "DiscoverJobsUseCase",
    "DiscoverySummary",
    "normalize_raw_job",
]
