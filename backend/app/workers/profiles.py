"""The profile-extraction task.

A CV upload stores the document; the profile is the work that turns it into
the verified facts every later feature reads. The wizard polls `GET /profile`
after an upload and says the extraction runs server-side — this is that
server side: the endpoint stores the document and enqueues this task, the
task runs the extraction agent, and the profile the poll waits for appears
when it commits.

Extraction lives on its own queue rather than inside the API request: the
model call takes longer than a request should, and a candidate who closes
the tab mid-parse should still end up with a profile on the Profile page.
The use case is idempotent — facts are replaced for a resume, never
accumulated — so a duplicate upload re-enqueues the same work safely.

The knowledge-base rebuild rides along: without it the facts exist but no
answer engine can retrieve them. It is best-effort, because an embedding
providers outage should not mark the extraction failed when the profile is
already durable; the rebuilt surface can be recomputed later.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.application.candidate.ingest_cv import extract_profile, rebuild_knowledge_base
from app.config.settings import Settings
from app.domain.common.ids import CandidateId, ResumeId
from app.infrastructure.queue.celery_app import celery_app
from app.workers.names import PROFILES_QUEUE, PROFILES_TASK
from app.workers.runtime import WorkerRuntime, get_runtime

TASK_NAME = PROFILES_TASK
QUEUE = PROFILES_QUEUE

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProfileRequest:
    """One extraction: whose CV, and which stored document."""

    candidate_id: CandidateId
    resume_id: ResumeId
    #: The accounts-mode owner, `None` for the local single user.
    user_id: str | None = None

    def to_payload(self) -> dict[str, Any]:
        """The JSON body this task accepts back."""
        return {
            "candidate_id": str(self.candidate_id),
            "resume_id": str(self.resume_id),
            "user_id": self.user_id,
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ProfileRequest:
        return cls(
            candidate_id=CandidateId(str(payload["candidate_id"])),
            resume_id=ResumeId(str(payload["resume_id"])),
            user_id=(str(payload["user_id"]) if payload.get("user_id") else None),
        )


@dataclass(frozen=True, slots=True)
class ProfileDeps:
    """The collaborators one extraction needs."""

    uow_factory: Callable[[], Any]
    llm_factory: Callable[[], Any]
    embeddings_factory: Callable[[], Any | None] | None
    ids: Any

    @classmethod
    def of(cls, runtime: WorkerRuntime) -> ProfileDeps:
        """The production wiring, from the worker runtime."""
        from app.infrastructure.composition import build_embeddings
        from app.infrastructure.llm.gateway import build_llm_gateway

        settings: Settings = runtime.settings
        return cls(
            uow_factory=runtime.uow_factory,
            # A runtime built with an injected provider (host tests, the
            # acceptance composition) means it: building the deployment's
            # gateway here would ignore the injection the runtime was
            # given.
            llm_factory=lambda: (
                runtime.llm if runtime.llm is not None else build_llm_gateway(settings)
            ),
            # Built lazily and allowed to be absent: no embeddings provider
            # never blocks the extraction itself.
            embeddings_factory=lambda: build_embeddings(settings),
            ids=runtime.ids,
        )


async def execute(request: ProfileRequest, deps: ProfileDeps) -> dict[str, Any]:
    """Extract the profile, then rebuild the retrieval surface.

    A failure is recorded on the resume before it propagates: the
    wizard polls for the profile the extraction was meant to produce,
    and a run that died server-side would otherwise look exactly like
    a run still in progress until the poll's timeout gave up.
    """
    llm = deps.llm_factory()
    try:
        async with deps.uow_factory() as uow:
            result = await extract_profile(
                uow=uow,
                llm=llm,
                candidate_id=request.candidate_id,
                resume_id=request.resume_id,
                user_id=request.user_id,
                id_factory=deps.ids,
            )
            facts = len(result.facts)
    except Exception as exc:
        await _record_extraction_failure(request, deps, exc)
        raise
    embedded = await _rebuild_knowledge_base(request, deps)
    return {
        "candidate_id": str(request.candidate_id),
        "resume_id": str(request.resume_id),
        "facts": facts,
        "embedded": embedded,
        "warnings": list(result.report.warnings),
    }


#: The record a poll reads cannot hold a stack trace; the exception's
#: own words, capped, are the honest summary of what went wrong.
_EXTRACTION_ERROR_MAX_LEN = 500


async def _record_extraction_failure(
    request: ProfileRequest, deps: ProfileDeps, exc: Exception
) -> None:
    """Persist why the extraction failed, in its own transaction.

    The failed use case's unit of work rolled back, so the record is
    written through a fresh one. A record that itself fails is logged,
    never raised: the original exception is the failure the run must
    report, and a bookkeeping error must not replace it.
    """
    message = (str(exc).strip() or type(exc).__name__)[:_EXTRACTION_ERROR_MAX_LEN]
    try:
        async with deps.uow_factory() as uow:
            await uow.repositories.resumes.record_extraction_error(
                request.resume_id,
                candidate_id=request.candidate_id,
                error=message,
                failed_at=datetime.now(UTC),
            )
            await uow.commit()
    except Exception:
        logger.warning(
            "extraction failure could not be recorded on the resume",
            exc_info=True,
            extra={"resume_id": str(request.resume_id)},
        )


async def _rebuild_knowledge_base(request: ProfileRequest, deps: ProfileDeps) -> int:
    """Best-effort embedding assembly; never fails the extraction."""
    if deps.embeddings_factory is None:
        return 0
    try:
        embeddings = deps.embeddings_factory()
    except Exception:
        logger.warning("embedding provider could not be built", exc_info=True)
        return 0
    if embeddings is None:
        return 0
    try:
        async with deps.uow_factory() as uow:
            rebuilt = await rebuild_knowledge_base(
                uow=uow,
                embeddings=embeddings,
                candidate_id=request.candidate_id,
            )
            return rebuilt.embedded
    except Exception:
        logger.warning(
            "knowledge base rebuild failed after extraction; retrieval can be rebuilt later",
            exc_info=True,
        )
        return 0


def _extract_profile(_self: Any, payload: Any = None) -> dict[str, Any]:
    """The Celery entry point. Registered on the `profiles` queue by name.

    The payload travels under a single `payload` key, the shape every task in
    this app publishes (`kwargs={"payload": request.to_payload()}`), so the
    delivery's flat kwargs are never mistaken for the request's fields.
    """
    body: Mapping[str, Any] = payload or {}
    return asyncio.run(execute(ProfileRequest.from_payload(body), ProfileDeps.of(get_runtime())))


#: The Celery task object. Typed by hand because `celery_app.task` is untyped
#: and `mypy --strict` refuses an untyped decorator.
extract_profile_task: Any = celery_app.task(bind=True, name=TASK_NAME, ignore_result=False)(
    _extract_profile
)


__all__ = [
    "QUEUE",
    "TASK_NAME",
    "ProfileDeps",
    "ProfileRequest",
    "execute",
    "extract_profile_task",
]
