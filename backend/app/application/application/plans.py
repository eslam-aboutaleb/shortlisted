"""Persist the shared planner output without importing an HTTP or SQL adapter."""

from app.application.answers.records import ApplicationAnswerRecord, origin_to_column
from app.application.application.planner import ApplicationPlan
from app.domain.common.clock import IdGenerator
from app.domain.ports import ApplicationRecord, UnitOfWork


async def persist_application_plan(
    uow: UnitOfWork, *, record: ApplicationRecord, plan: ApplicationPlan, ids: IdGenerator
) -> None:
    answers = uow.repositories.answers
    for planned in plan.fields:
        await answers.upsert(
            ApplicationAnswerRecord(
                id=ids.new_id(),
                candidate_id=str(record.candidate_id),
                application_id=str(record.id),
                field_id=planned.field_id,
                question_text=planned.label,
                question_type=planned.kind.value,
                value=planned.answer or None,
                origin=origin_to_column(planned.origin.value),
                confidence=planned.confidence or None,
                needs_user_input=planned.needs_user,
                edited_by_user=(
                    planned.origin.value == "USER_PROVIDED" and not planned.is_attachment
                ),
            )
        )
