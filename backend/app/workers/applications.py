"""The application execution task (spec §29, §31, §44, §52).

One leg of an application: navigate to where the run stopped, fill the form to
the review page, checkpoint every step, and stop. It runs through
`StartApplicationUseCase` and `FillApplicationUseCase` — the same two use cases
`POST /api/applications/{id}/start` calls — so a queued run and a requested run
cannot diverge on the mode gate, the checkpoint or the transition table.

**Submission is not here, deliberately.** `RunRegistry` holds the live browser
session in the API process, between the call that opened it and the call that
clicked submit; a session cannot cross a queue. More importantly, submission is
gated on a human pressing Submit and on that request carrying its own approval
decision, and a queued task has no human in it. The review gate is absolute, so
`/submit` stays on the request path and this task stops at the review page.

**Two limits apply, and they are why this work was ever worth queueing.** A
browser slot, because two runs against the same vendor profile is the behaviour
the compliance policy forbids; and the candidate's daily quota, spent when the
browser opens and returned when the run never got that far.

**The resume is a return, not a restart.** The engine's own rule applies: a
carried checkpoint navigates to its URL only when the browser is elsewhere, so a
pause on step 2 never sends the candidate back to step 1.

**The stop check comes before every one of those.** A delivery is refused
*before* it takes a browser slot and *before* it spends a quota slot, because
a stopped system must not consume anything: the two triggers (an operator's
STOP file, or the settings-page toggle) are read fresh from the filesystem on
every delivery, so a stop that lands while this queue is backed up stops the
next attempt rather than the next deploy.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from app.application.application.execute import (
    ExecutionRequest,
    FillApplicationUseCase,
    StartApplicationUseCase,
)
from app.application.application.interrupts import ResumeInput
from app.application.llm_scope import budgeted_worker
from app.application.system.stop_policy import StopPolicy
from app.config.settings import Settings
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import NeedsUserActionError
from app.domain.common.ids import ApplicationId, CandidateId, SessionId
from app.domain.ports import BrowserSession
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.observability.metrics import SYSTEM_STOPS
from app.infrastructure.queue.celery_app import celery_app
from app.workers.checkpoints import (
    STATUS_PAUSED,
    STATUS_SUCCEEDED,
    WorkflowRunWriter,
    record_failure,
)
from app.workers.limits import BrowserSessionLimiter, DailyApplicationQuota
from app.workers.names import APPLICATIONS_QUEUE, APPLICATIONS_TASK
from app.workers.runtime import WorkerRuntime, get_runtime

if TYPE_CHECKING:
    from app.domain.ports import EventBus

TASK_NAME = APPLICATIONS_TASK
QUEUE = APPLICATIONS_QUEUE

_PAUSE_REASON: str = "needs_user_action"


@dataclass(frozen=True, slots=True)
class ApplicationRequest:
    """One application to fill, and the candidate's input for it.

    `resume_token` and `answers` travel with the request because a resume is
    authorised by the token of the pause being answered. A request with neither
    resumes nothing: the engine treats the run as fresh, which is correct for a
    first run and is refused for a real resume.
    """

    application_id: ApplicationId
    candidate_id: CandidateId
    resume_token: str = ""
    answers: dict[str, str] = field(default_factory=dict)
    trace_id: str | None = None

    def to_payload(self) -> dict[str, Any]:
        """The JSON body this task accepts back."""
        return {
            "application_id": str(self.application_id),
            "candidate_id": str(self.candidate_id),
            "resume_token": self.resume_token,
            "answers": dict(self.answers),
            "trace_id": self.trace_id,
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ApplicationRequest:
        """Read a task argument. Raises rather than defaulting a missing key."""
        try:
            answers = payload.get("answers") or {}
            if not isinstance(answers, Mapping):
                raise TypeError("answers must be an object")
            return cls(
                application_id=ApplicationId(str(payload["application_id"])),
                candidate_id=CandidateId(str(payload["candidate_id"])),
                resume_token=str(payload.get("resume_token") or ""),
                answers={str(key): str(value) for key, value in answers.items()},
                trace_id=(str(payload["trace_id"]) if payload.get("trace_id") else None),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"unusable application task payload: {exc}") from exc

    @property
    def resume(self) -> ResumeInput | None:
        """The resume input, or `None` for a run that is not resuming one."""
        if not self.resume_token and not self.answers:
            return None
        return ResumeInput(token=self.resume_token, answers=dict(self.answers))


@dataclass(frozen=True, slots=True)
class ApplicationResult:
    """Where the run stopped, and how much of the form it filled."""

    application_id: str
    status: str
    opened_browser: bool
    step_index: int
    url: str
    steps_filled: tuple[int, ...] = ()
    fields_filled: tuple[str, ...] = ()
    attachments: tuple[str, ...] = ()
    paused_reason: str = ""
    workflow_run_id: str = ""

    @property
    def is_paused(self) -> bool:
        """Whether the run stopped for the candidate rather than at review."""
        return bool(self.paused_reason)

    def to_payload(self) -> dict[str, Any]:
        """The JSON body of a completed task.

        Ids, counts, positions and reasons only. Never an answer and never a page:
        this travels through the result backend, which is not the review screen's
        private store.
        """
        return {
            "application_id": self.application_id,
            "status": self.status,
            "opened_browser": self.opened_browser,
            "step_index": self.step_index,
            "url": self.url,
            "steps_filled": list(self.steps_filled),
            "fields_filled": list(self.fields_filled),
            "attachments": list(self.attachments),
            "paused_reason": self.paused_reason,
            "workflow_run_id": self.workflow_run_id,
        }


@runtime_checkable
class ApplicationWorkspace(Protocol):
    """One transaction, with the execution engine bound to it.

    The API opens its unit of work and builds its engine inside the same block,
    because the engine's checkpoint store writes through that transaction. A
    worker has no request to hang the engine off, so the workspace is the same
    idea with a different owner — and it is built by `runtime.application_
    workspace`, which calls the API's own builder rather than copying it.
    """

    @property
    def record(self) -> Any:
        """The `ApplicationRecord` the run is for."""
        ...

    @property
    def job(self) -> Any:
        """The posting being applied to."""
        ...

    @property
    def resumes(self) -> tuple[Any, ...]:
        """The candidate's selectable resumes."""
        ...

    @property
    def answers(self) -> Mapping[str, str]:
        """The candidate's own answers, by field id."""
        ...

    @property
    def engine(self) -> Any:
        """The engine both application use cases are handed to."""
        ...


#: Opens the workspace one application run needs. A plain callable type rather
#: than a protocol: the workspace is a context manager over a unit of work, and
#: naming that shape with `Callable` keeps the factory assignable from the
#: `@contextlib.asynccontextmanager` function `runtime` builds.
WorkspaceFactory = Callable[[ApplicationRequest], AbstractAsyncContextManager[Any]]


@dataclass(frozen=True, slots=True)
class ApplicationDeps:
    """The collaborators the task uses."""

    uow_factory: Callable[[], SqlAlchemyUnitOfWork]
    run_writer: Callable[[SqlAlchemyUnitOfWork], WorkflowRunWriter]
    workspace: WorkspaceFactory
    settings: Settings
    clock: Clock
    ids: IdGenerator
    browsers: BrowserSessionLimiter | None = None
    quota: DailyApplicationQuota | None = None
    #: Where a refused attempt is published. The stop refusal is audited even
    #: though nothing ran, and the event stream is where a candidate finds out
    #: why their queued application never moved.
    events: EventBus | None = None

    @classmethod
    def of(cls, runtime: WorkerRuntime) -> ApplicationDeps:
        """The production wiring, from the worker runtime."""
        from app.workers.runtime import application_workspace

        return cls(
            uow_factory=runtime.uow_factory,
            run_writer=runtime.run_writer,
            workspace=application_workspace(runtime),
            settings=runtime.settings,
            clock=runtime.clock,
            ids=runtime.ids,
            browsers=runtime.browser_limiter(),
            quota=runtime.daily_quota(),
            events=runtime.events,
        )

    @property
    def max_attempts(self) -> int:
        """How many deliveries this task gets."""
        return self.settings.applications.max_retries + 1


@budgeted_worker
async def execute_application(
    request: ApplicationRequest,
    deps: ApplicationDeps,
    *,
    run_id: str,
) -> ApplicationResult:
    """Fill one application to the review page, or to the pause that stopped it."""
    # The stop check comes before the slot and before the quota: a stopped
    # system spends nothing and opens nothing, so a blocked delivery is
    # indistinguishable from a delivery that never happened - except on the
    # event stream, which records the refusal with its trigger. The policy
    # stats the filesystem on every call, so a STOP file dropped while this
    # task was sitting in the queue stops it now, not at its next deploy.
    await StopPolicy.from_settings(deps.settings).refuse_if_stopped(
        candidate_id=request.candidate_id,
        clock=deps.clock,
        events=deps.events,
        counter=SYSTEM_STOPS,
        trace_id=request.trace_id,
        application_id=request.application_id,
    )
    # The mode ladder first: a prepare-only run is told exactly what it may not
    # do, before a quota slot is spent and before a browser is opened.
    async with _hold(deps.browsers) as _:
        slot = False
        if deps.quota is not None:
            await deps.quota.consume(request.candidate_id)
            slot = True
        try:
            return await _fill(request, deps, run_id=run_id)
        except NeedsUserActionError:
            if slot and deps.quota is not None:
                await deps.quota.release(request.candidate_id)
            raise
        except Exception:
            if slot and deps.quota is not None:
                await deps.quota.release(request.candidate_id)
            raise


async def _fill(
    request: ApplicationRequest,
    deps: ApplicationDeps,
    *,
    run_id: str,
) -> ApplicationResult:
    """Start if the run has not started, fill, and checkpoint the position."""
    async with deps.workspace(request) as workspace:
        _assert_may_browse(workspace.record.mode)
        execution = ExecutionRequest(
            application_id=request.application_id,
            candidate_id=request.candidate_id,
            job_id=workspace.record.job_id,
            session_id=SessionId(deps.ids.new_id()),
            job=workspace.job,
            url=workspace.job.apply_url or "",
            mode=workspace.record.mode,
            status=workspace.record.status,
            resumes=workspace.resumes,
            user_answers={
                **workspace.answers,
                **(request.resume.answers if request.resume is not None else {}),
            },
            resume=request.resume,
            trace_id=request.trace_id,
        )
        started = await StartApplicationUseCase(workspace.engine).execute(execution)
        run = started.run
        if run is None:
            return _result_of_started(started, run_id)
        async with _closing(run.session):
            filled = await FillApplicationUseCase(workspace.engine).execute(execution, run=run)
        async with deps.uow_factory() as uow:
            await deps.run_writer(uow).checkpoint(run_id, filled.checkpoint)
            await uow.commit()
        return ApplicationResult(
            application_id=str(filled.application_id),
            status=filled.status.value,
            opened_browser=True,
            step_index=filled.checkpoint.step_index,
            url=filled.checkpoint.url,
            steps_filled=filled.steps_filled,
            fields_filled=tuple(filled.fields_filled),
            attachments=tuple(str(resume_id) for resume_id in filled.attachments),
            paused_reason=(filled.pause.reason.value if filled.pause is not None else ""),
            workflow_run_id=run_id,
        )


def _assert_may_browse(mode: Any) -> None:
    """Refuse the modes that must never open a browser.

    Called before the session factory is touched, so `SEARCH_ONLY` and
    `PREPARE_ONLY` are structurally unable to start a browser here rather than
    merely choosing not to.
    """
    from app.application.application.execute import assert_mode_may_browse

    assert_mode_may_browse(mode)


def _result_of_started(started: Any, run_id: str) -> ApplicationResult:
    """A prepare-only run: a plan and no browser."""
    return ApplicationResult(
        application_id=str(started.application_id),
        status=started.status.value,
        opened_browser=False,
        step_index=0,
        url="",
        paused_reason=(started.pause.reason.value if started.pause is not None else ""),
        workflow_run_id=run_id,
    )


@contextlib.asynccontextmanager
async def _hold(limiter: BrowserSessionLimiter | None) -> AsyncIterator[None]:
    """A browser slot, or nothing when no limiter is configured."""
    if limiter is None:
        yield
        return
    async with limiter.hold():
        yield


@contextlib.asynccontextmanager
async def _closing(session: BrowserSession) -> AsyncIterator[BrowserSession]:
    """Close a browser this task opened, whatever happens inside the block."""
    try:
        yield session
    finally:
        with contextlib.suppress(Exception):
            await session.close()


async def run_task(
    request: ApplicationRequest,
    deps: ApplicationDeps,
    *,
    attempt: int,
    task: Any | None = None,
) -> ApplicationResult:
    """One delivery of the task, with the run bookkeeping around it.

    The run row is committed before the browser opens, which is what leaves a
    recoverable trace when the worker dies mid-form.
    """
    async with deps.uow_factory() as uow:
        run = await deps.run_writer(uow).open(
            candidate_id=request.candidate_id,
            kind="application",
            application_id=request.application_id,
            celery_task_id=getattr(getattr(task, "request", None), "id", None),
        )
        await uow.commit()
    try:
        result = await execute_application(request, deps, run_id=run.id)
    except NeedsUserActionError as error:
        async with deps.uow_factory() as uow:
            runs = deps.run_writer(uow)
            await runs.attempt(run.id, attempt=attempt, retry=False, error_code=error.code)
            await runs.mark_paused(run.id, reason=str(error.details.get("reason") or _PAUSE_REASON))
            await uow.commit()
        raise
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
        runs = deps.run_writer(uow)
        if result.is_paused:
            await runs.mark_paused(run.id, reason=result.paused_reason)
        await runs.attempt(run.id, attempt=attempt, retry=False)
        await runs.finish(
            run.id,
            status=STATUS_PAUSED if result.is_paused else STATUS_SUCCEEDED,
            payload=result.to_payload(),
        )
        await uow.commit()
    return result


def _fill_application(self: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    """The Celery entry point. Registered on the `applications` queue by name."""
    return asyncio.run(
        run_task(
            ApplicationRequest.from_payload(payload),
            ApplicationDeps.of(get_runtime()),
            attempt=int(getattr(self.request, "retries", 0)) + 1,
            task=self,
        )
    ).to_payload()


#: The Celery task object. Typed by hand because `celery_app.task` is
#: untyped and `mypy --strict` refuses an untyped decorator.
fill_application: Callable[[Any, Mapping[str, Any]], dict[str, Any]] = celery_app.task(
    bind=True, name=TASK_NAME, ignore_result=False
)(_fill_application)


__all__ = [
    "QUEUE",
    "TASK_NAME",
    "ApplicationDeps",
    "ApplicationRequest",
    "ApplicationResult",
    "ApplicationWorkspace",
    "WorkspaceFactory",
    "execute_application",
    "fill_application",
    "run_task",
]
