"""The enrichment task (spec §12, §14, §52).

Search results are summaries: a board's list endpoint truncates the description
and omits the detail a fit analysis needs. Enrichment re-fetches one posting
through its source's `get_job` and persists the normalized entity — using
`normalize_raw_job` (the discovery pipeline's normalizer) and the same
`JobStore`, so there is one mapping from a source payload to a `Job` in the
tree and not two.

What this task deliberately does **not** do is filter, dedup or shortlist. Those
are stages of the discovery pipeline, and re-running a subset of them here would
put postings into `jobs` that the pipeline never admitted — the hard filters and
the salary policy would be bypassed. An enriched posting updates an already
discovered one; it never introduces a new candidate for the funnel.

Per-host pacing is applied here rather than inside the task body: the configured
rate is what a vendor's endpoint deserves, and the wait belongs to the same
`HostRateLimiter` every other worker uses.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources
from app.application.job.discovery import normalize_raw_job
from app.config.settings import Settings
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.ports import EventBus, JobSource
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.queue.celery_app import celery_app
from app.workers.checkpoints import (
    STATUS_SUCCEEDED,
    WorkflowRunWriter,
    record_failure,
)
from app.workers.limits import HostRateLimiter
from app.workers.names import ENRICHMENT_QUEUE, ENRICHMENT_TASK
from app.workers.runtime import WorkerRuntime, get_runtime

TASK_NAME = ENRICHMENT_TASK
QUEUE = ENRICHMENT_QUEUE


@dataclass(frozen=True, slots=True)
class EnrichmentRequest:
    """One posting to re-fetch, by its canonical URL."""

    candidate_id: CandidateId
    job_url: str
    source_name: str = ""
    trace_id: str | None = None

    def to_payload(self) -> dict[str, Any]:
        """The JSON body this task accepts back."""
        return {
            "candidate_id": str(self.candidate_id),
            "job_url": self.job_url,
            "source_name": self.source_name,
            "trace_id": self.trace_id,
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> EnrichmentRequest:
        """Read a task argument. Raises rather than defaulting a missing key."""
        try:
            return cls(
                candidate_id=CandidateId(str(payload["candidate_id"])),
                job_url=str(payload["job_url"]),
                source_name=str(payload.get("source_name") or ""),
                trace_id=(str(payload["trace_id"]) if payload.get("trace_id") else None),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"unusable enrichment task payload: {exc}") from exc

    @property
    def host(self) -> str:
        """The host to pace against."""
        return urlparse(self.job_url).hostname or ""


@dataclass(frozen=True, slots=True)
class EnrichmentResult:
    """What re-fetching one posting produced."""

    job_url: str
    job_id: str = ""
    description_length: int = 0
    workflow_run_id: str = ""

    def to_payload(self) -> dict[str, Any]:
        """The JSON body of a completed task."""
        return {
            "job_url": self.job_url,
            "job_id": self.job_id,
            "description_length": self.description_length,
            "workflow_run_id": self.workflow_run_id,
        }


@dataclass(frozen=True, slots=True)
class EnrichmentDeps:
    """The collaborators the task uses."""

    uow_factory: Callable[[], SqlAlchemyUnitOfWork]
    run_writer: Callable[[SqlAlchemyUnitOfWork], WorkflowRunWriter]
    sources: tuple[JobSource, ...]
    events: EventBus
    settings: Settings
    clock: Clock
    ids: IdGenerator
    rates: HostRateLimiter | None = None

    @classmethod
    def of(cls, runtime: WorkerRuntime) -> EnrichmentDeps:
        """The production wiring, from the worker runtime."""
        return cls(
            uow_factory=runtime.uow_factory,
            run_writer=runtime.run_writer,
            sources=runtime.sources,
            events=runtime.events,
            settings=runtime.settings,
            clock=runtime.clock,
            ids=runtime.ids,
            rates=runtime.host_limiter(),
        )

    @property
    def max_attempts(self) -> int:
        """How many deliveries this task gets."""
        return self.settings.applications.max_retries + 1

    def source_for(self, name: str) -> JobSource:
        """The named source, or a refusal that says which one is missing."""
        if name:
            for source in self.sources:
                if source.name == name:
                    return source
            raise PermanentError(
                "no registered job source has that name",
                details={"source_name": name, "registered": sorted(s.name for s in self.sources)},
            )
        if len(self.sources) != 1:
            raise PermanentError(
                "several sources are registered, so the task must name one",
                details={"registered": sorted(source.name for source in self.sources)},
            )
        return self.sources[0]


async def enrich(
    request: EnrichmentRequest,
    deps: EnrichmentDeps,
    *,
    run_id: str,
) -> EnrichmentResult:
    """Re-fetch one posting and persist the normalized entity."""
    if deps.rates is not None:
        await deps.rates.wait(request.host)
    source = guard_sources(
        (deps.source_for(request.source_name),),
        EffectiveCapabilityResolver(deps.uow_factory, str(request.candidate_id)),
    )[0]
    raw = await source.get_job(request.job_url)
    job = normalize_raw_job(raw, id_generator=deps.ids)
    async with deps.uow_factory() as uow:
        repositories = uow.repositories
        if repositories is None:
            raise PermanentError("the UnitOfWork is not active")
        # The id the row already carries, which is the one a
        # re-fetch of a stored posting is answered with: the
        # analysis and the applications key off it, not off the
        # id this fetch minted.
        stored = await repositories.job_store.save_discovered(
            candidate_id=request.candidate_id,
            jobs=(job,),
            discovered_at=deps.clock.now(),
        )
        await uow.commit()
    stored_id = str(stored[0].id) if stored else str(job.id)
    return EnrichmentResult(
        job_url=request.job_url,
        job_id=stored_id,
        description_length=len(job.description),
        workflow_run_id=run_id,
    )


async def execute(
    request: EnrichmentRequest,
    deps: EnrichmentDeps,
    *,
    attempt: int,
    task: Any | None = None,
) -> EnrichmentResult:
    """One delivery of the task, with the run bookkeeping around it."""
    async with deps.uow_factory() as uow:
        run = await deps.run_writer(uow).open(
            candidate_id=request.candidate_id,
            kind="enrichment",
            celery_task_id=getattr(getattr(task, "request", None), "id", None),
        )
        await uow.commit()
    try:
        result = await enrich(request, deps, run_id=run.id)
    except Exception as error:
        async with deps.uow_factory() as uow:
            decision = await record_failure(
                deps.run_writer(uow),
                run_id=run.id,
                attempt=attempt,
                error=error,
                max_attempts=deps.max_attempts,
            )
            await uow.commit()
        if decision.retry and task is not None:
            raise task.retry(exc=error, countdown=decision.countdown) from error
        raise
    async with deps.uow_factory() as uow:
        await deps.run_writer(uow).attempt(run.id, attempt=attempt, retry=False, error_code=None)
        await deps.run_writer(uow).finish(
            run.id, status=STATUS_SUCCEEDED, payload=result.to_payload()
        )
        await uow.commit()
    return result


def _enrich_job(self: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """The Celery entry point. Registered on the `enrichment` queue by name."""
    return asyncio.run(
        execute(
            EnrichmentRequest.from_payload(payload),
            EnrichmentDeps.of(get_runtime()),
            attempt=int(getattr(self.request, "retries", 0)) + 1,
            task=self,
        )
    ).to_payload()


#: The Celery task object. Typed by hand because `celery_app.task` is
#: untyped and `mypy --strict` refuses an untyped decorator.
enrich_job: Callable[[Any, Mapping[str, Any]], dict[str, Any]] = celery_app.task(
    bind=True, name=TASK_NAME, ignore_result=False
)(_enrich_job)


__all__ = [
    "QUEUE",
    "TASK_NAME",
    "EnrichmentDeps",
    "EnrichmentRequest",
    "EnrichmentResult",
    "enrich",
    "enrich_job",
    "execute",
]
