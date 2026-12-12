"""Review metadata survives losing the process's live browser registry."""

import pytest
from tests.unit.interfaces.test_applications_router_paths import CANDIDATE, _record

from app.application.application.planner import ApplicationPlan, PlannedField
from app.application.application.plans import persist_application_plan
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import UuidGenerator
from app.domain.common.ids import ResumeId
from app.domain.ports import ApplicationStatus, FieldKind
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.interfaces.api.routers.applications import _plan_from_rows

pytestmark = pytest.mark.unit


async def test_required_fields_and_chosen_cv_survive_registry_loss():
    record = _record("snapshot", status=ApplicationStatus.PREPARING)
    async with InMemoryUnitOfWork() as uow:
        await uow.repositories.applications.create(record)
        await uow.commit()
        plan = ApplicationPlan(
            job_id=record.job_id,
            application_id=record.id,
            resume_id=ResumeId("tailored-cv"),
            warnings=("Answer authorization",),
            fields=(
                PlannedField(
                    field_id="auth",
                    label="Work authorization",
                    kind=FieldKind.RADIO,
                    required=True,
                    category=QuestionCategory.WORK_AUTHORIZATION,
                    options=("Yes", "No"),
                ),
            ),
        )
        await persist_application_plan(uow, record=record, plan=plan, ids=UuidGenerator())
        await uow.commit()
        stored = await uow.repositories.applications.get(record.id, candidate_id=CANDIDATE)
        rows = await uow.repositories.answers.list_for_application(
            candidate_id=CANDIDATE, application_id=record.id
        )
        restored = _plan_from_rows(stored, tuple(rows))
        assert stored.status is ApplicationStatus.PREPARING
        assert restored.resume_id == "tailored-cv"
        assert restored.fields[0].required
        assert restored.fields[0].options == ["Yes", "No"]
        assert restored.warnings == ["Answer authorization"]
