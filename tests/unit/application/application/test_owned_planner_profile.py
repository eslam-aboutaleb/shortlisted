"""Application preparation must accept saved profiles and prefer user edits."""

import pytest
from tests.unit.application.answers.test_host_answers_derived import (
    _CANDIDATE,
    _job,
    _seed,
)

from app.application.answers.standing_facts import set_standing_fact
from app.application.application.owned_planner import build_owned_planner
from app.application.job.records import record_to_job
from app.domain.candidate.career import CandidateProfile
from app.domain.ports import ApplicationField, ApplicationForm, FieldKind
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("user_location", [None, "Alexandria, Egypt"])
async def test_saved_profile_can_prepare_a_location_answer(user_location):
    job = _job()
    async with _seed(job) as uow:
        await uow.repositories.candidate_profiles.upsert(
            CandidateProfile(
                candidate_id=_CANDIDATE,
                full_name="Test Candidate",
                email="test@example.test",
                location_city="Cairo",
                location_country="Egypt",
            )
        )
        if user_location:
            await set_standing_fact(uow, _CANDIDATE, "location", user_location)
        await uow.commit()
        planner = await build_owned_planner(
            uow=uow,
            job=record_to_job(job),
            candidate_id=_CANDIDATE,
            llm=FakeLLMProvider(),
        )
        form = ApplicationForm(
            fields=(
                ApplicationField(
                    field_id="location",
                    label="Where are you currently located?",
                    kind=FieldKind.TEXT,
                    required=True,
                ),
            )
        )
        plan = await planner.plan(record_to_job(job), form)
        assert plan.fields[0].answer == (user_location or "Cairo, Egypt")


@pytest.mark.parametrize(
    "label", ["Passport Country", "Nationality", "Country of birth", "Citizenship"]
)
async def test_residence_never_answers_citizenship(label):
    from app.application.answers.generate import ProfileStrategy
    from app.domain.application_answer.classification import (
        ApplicationQuestion,
        QuestionCategory,
    )

    profile = CandidateProfile(
        candidate_id=_CANDIDATE,
        full_name="Test",
        email="test@example.test",
        location_city="Cairo",
        location_country="Egypt",
    )
    question = ApplicationQuestion(id="legal", label=label, category=QuestionCategory.PERSONAL)
    answer = await ProfileStrategy(profile).answer(question)
    assert not answer.answer


async def test_explicit_resume_selection_is_owned_and_never_falls_back():
    from fastapi import HTTPException
    from tests.unit.application.answers.test_host_answers_derived import _document

    from app.interfaces.api.routers.applications import _resumes

    async with _seed(_job()) as uow:
        document = _document()
        selected = await _resumes(uow, _CANDIDATE, str(document.id))
        assert [item.id for item in selected] == [document.id]
        with pytest.raises(HTTPException) as caught:
            await _resumes(uow, _CANDIDATE, "somebody-elses-resume")
        assert caught.value.status_code == 404
