"""Shared browser execution requests and signed human-interrupt state."""

from collections.abc import Mapping
from dataclasses import replace

from app.application.application.execute import ExecutionRequest
from app.application.application.interrupts import (
    ExecutionCheckpoint,
    ExecutionPhase,
    Pause,
    PauseKind,
    ResumeInput,
    TokenSigner,
    mint_resume_token,
)
from app.application.application.runs import RunEntry
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.ids import CandidateId, SessionId
from app.domain.job.job import Job
from app.domain.ports import ApplicationRecord, ApplicationStatus, InterruptReason
from app.domain.resume.resume import Resume


def execution_request(
    *,
    record: ApplicationRecord,
    job: Job,
    ids: IdGenerator,
    resumes: tuple[Resume, ...],
    user_answers: Mapping[str, str],
    url: str,
    resume: ResumeInput | None = None,
    dry_run: bool = False,
    status: ApplicationStatus | None = None,
) -> ExecutionRequest:
    """The engine's request for one run.

    `status` defaults to the row's: a status is re-read before every use case
    runs (`?spec=29`), and a request that disagreed with the table would be
    refused by it. `start_application` passes the status `start` actually
    reached instead, because the two use cases in one request are one run: the
    second would otherwise re-assert the row's status from before the first
    one planned, and ask the table for events that have already been applied.

    `dry_run` travels through unchanged rather than being defaulted here:
    it is the candidate's switch for this run, and the engine is the only
    code that knows what to stop doing when it is set. Nothing else in the
    request depends on it, so a caller that says nothing gets exactly the
    run it always got.
    """
    return ExecutionRequest(
        application_id=record.id,
        candidate_id=record.candidate_id,
        job_id=record.job_id,
        session_id=SessionId(ids.new_id()),
        job=job,
        url=url,
        mode=record.mode,
        status=record.status if status is None else status,
        resumes=resumes,
        user_answers=dict(user_answers),
        resume=resume,
        dry_run=dry_run,
    )


def pause_of(entry: RunEntry) -> Pause | None:
    """The pause a resume would be answering, if the run is stopped.

    A pause the candidate asked for outranks one the engine detected: its
    token is the token `/resume` was handed, and the engine verifies the
    token against the pause it is given, so the two have to be the same
    object or an honest resume is refused. A detected pause from a later
    fill outranks the one the start reported, because it is the later
    position.
    """
    if entry.pause is not None:
        return entry.pause
    outcome = entry.outcome
    if outcome is not None and outcome.pause is not None:
        return outcome.pause
    return entry.run.pause


#: What a manual `/pause` is, in the vocabulary the rest of the system speaks.
#:
#: Surfacing the window asks the candidate to do by hand the one thing
#: automation may not: sign in to the site the run is standing on. That is
#: `LOGIN_REQUIRED`, whose prompt already says "in the browser window, then
#: resume" - the window is exactly what this endpoint promoted. It is
#: `NEEDS_INPUT` rather than `ACCOUNT_CREATION_REQUIRED` because nothing is
#: being created: a value only the candidate has is being given. `interrupts`
#: states the rule - there is no third vocabulary - so these are the two
#: members that are true, not the two that read nicest.
MANUAL_PAUSE_KIND = PauseKind.NEEDS_INPUT
MANUAL_PAUSE_REASON = InterruptReason.LOGIN_REQUIRED

MANUAL_PAUSE_PROMPT = (
    "The run is waiting on you in the browser window: sign in to the site, or "
    "clear whatever it is asking for, then resume this application."
)


def manual_pause(
    record: ApplicationRecord,
    entry: RunEntry,
    *,
    candidate_id: CandidateId,
    signer: TokenSigner,
    ids: IdGenerator,
    clock: Clock,
) -> Pause:
    """The pause a `/pause` call mints, with a token `/resume` will accept.

    The token comes from `interrupts.mint_resume_token`, the same mint every
    engine-detected pause uses, so there is one signature scheme and one
    verification: a manual pause is not a weaker kind of pause.
    """
    checkpoint: ExecutionCheckpoint = replace(
        entry.run.checkpoint,
        phase=ExecutionPhase.PAUSED,
    )
    return Pause(
        kind=MANUAL_PAUSE_KIND,
        reason=MANUAL_PAUSE_REASON,
        application_id=record.id,
        candidate_id=candidate_id,
        job_id=record.job_id,
        prompt=MANUAL_PAUSE_PROMPT,
        checkpoint=checkpoint,
        token=mint_resume_token(
            application_id=record.id,
            session_id=checkpoint.session_id,
            step_index=checkpoint.step_index,
            reason=MANUAL_PAUSE_REASON,
            signer=signer,
            ids=ids,
            clock=clock,
        ),
        created_at=clock.now(),
        field_ids=tuple(control.field_id for control in entry.run.form.fields),
    )
