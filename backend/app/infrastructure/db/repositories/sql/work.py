"""One owned SQL snapshot of applications, unanswered fields and latest checkpoints."""

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.application.listing import confirmation_time
from app.domain.work import WorkContext
from app.infrastructure.db.models import (
    Application,
    ApplicationAnswer,
    BrowserSession,
    Job,
    WorkflowRun,
)


class SqlWorkContextRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def snapshot(self, candidate_id: str) -> list[WorkContext]:
        unanswered = (
            select(
                ApplicationAnswer.application_id,
                func.array_agg(ApplicationAnswer.field_id).label("fields"),
                func.max(ApplicationAnswer.updated_at).label("changed_at"),
            )
            .where(
                ApplicationAnswer.candidate_id == candidate_id,
                ApplicationAnswer.needs_user_input.is_(True),
                or_(
                    ApplicationAnswer.edited_by_user.is_(False),
                    func.length(func.trim(func.coalesce(ApplicationAnswer.value, ""))) == 0,
                ),
            )
            .group_by(ApplicationAnswer.application_id)
            .subquery()
        )
        sessions = (
            select(
                BrowserSession.application_id,
                BrowserSession.id,
                BrowserSession.checkpoint,
                BrowserSession.interrupt_reason,
                BrowserSession.updated_at,
            )
            .where(BrowserSession.candidate_id == candidate_id)
            .ext(distinct_on(BrowserSession.application_id))
            .order_by(
                BrowserSession.application_id,
                BrowserSession.updated_at.desc(),
                BrowserSession.id.desc(),
            )
            .subquery()
        )
        runs = (
            select(
                WorkflowRun.application_id,
                WorkflowRun.id,
            )
            .where(WorkflowRun.candidate_id == candidate_id)
            .ext(
                distinct_on(WorkflowRun.application_id),
            )
            .order_by(
                WorkflowRun.application_id, WorkflowRun.updated_at.desc(), WorkflowRun.id.desc()
            )
            .subquery()
        )
        rows = (
            await self.session.execute(
                select(
                    Application,
                    Job.title,
                    Job.company,
                    unanswered.c.fields,
                    unanswered.c.changed_at,
                    runs.c.id,
                    sessions.c.checkpoint,
                    sessions.c.interrupt_reason,
                    sessions.c.updated_at,
                )
                .outerjoin(
                    Job, and_(Job.id == Application.job_id, Job.candidate_id == candidate_id)
                )
                .outerjoin(unanswered, unanswered.c.application_id == Application.id)
                .outerjoin(sessions, sessions.c.application_id == Application.id)
                .outerjoin(runs, runs.c.application_id == Application.id)
                .where(Application.candidate_id == candidate_id)
            )
        ).all()
        result = []
        for (
            application,
            title,
            company,
            fields,
            answer_time,
            run_id,
            checkpoint,
            reason,
            session_time,
        ) in rows:
            changed = max(
                value
                for value in (
                    application.status_changed_at,
                    application.updated_at,
                    answer_time,
                    session_time,
                )
                if value is not None
            )
            result.append(
                WorkContext(
                    candidate_id=candidate_id,
                    application_id=str(application.id),
                    job_id=str(application.job_id),
                    status=application.status,
                    mode=application.mode,
                    observed_at=changed,
                    company=company,
                    job_title=title,
                    run_id=str(run_id) if run_id else None,
                    unanswered_fields=tuple(fields or ()),
                    checkpoint_phase=(checkpoint or {}).get("phase"),
                    interrupt_reason=reason or (checkpoint or {}).get("intervention_reason"),
                    confirmation_verified=confirmation_time(application.confirmation_evidence)
                    is not None,
                )
            )
        return result
