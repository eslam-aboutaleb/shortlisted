"""The application planner (spec §26, §30).

The plan is reviewable data, so the tests assert on its contents:
which value each field carries, which of the five provenance labels
it was given, and that a required field the system cannot ground is
flagged rather than filled. The provenance mapping is the part that
matters most: an answer a reviewer cannot trace is an answer they
cannot check.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from app.application.answers.generate import AnswerGenerationService
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.planner import (
    ApplicationPlan,
    ApplicationPlanner,
    FieldOrigin,
    assert_plan_may_submit,
)
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    CareerKnowledgeBase,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, FactId, JobId, ResumeId
from app.domain.job.job import Job
from app.domain.ports import ApplicationField, ApplicationForm, FieldKind, OperationMode
from app.domain.resume.resume import Resume, ResumeKind
from app.domain.resume.selection import GeneralStrategy
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")

GENERATED_ANSWER = "Built Python services for Acme."
SUPPORTED_CLAIM = "built python services"
UNSUPPORTED_CLAIM = "managed kubernetes clusters"


def _fact() -> CareerFact:
    """The one verified thing the CV says about the candidate."""
    excerpt = "Built Python services"
    return CareerFact(
        id=FactId("fact-python"),
        candidate_id=CANDIDATE,
        category=FactCategory.EXPERIENCE,
        title="Python Developer",
        organization="Acme",
        description=excerpt,
        evidence=(
            EvidenceSpan(
                source_id="resume-1",
                source_kind=EvidenceKind.CV_TEXT,
                start=0,
                end=len(excerpt),
                excerpt=excerpt,
            ),
        ),
    )


def _profile() -> CandidateProfile:
    return CandidateProfile(
        candidate_id=CANDIDATE,
        full_name="Eslam Aboutaleb",
        email="eslam@example.com",
        phone="+201000000000",
    )


def _knowledge() -> CareerKnowledgeBase:
    return CareerKnowledgeBase(
        candidate_id=CANDIDATE,
        facts=(_fact(),),
        profile=_profile(),
    )


def _resume(resume_id: str, label: str) -> Resume:
    return Resume(
        id=ResumeId(resume_id),
        candidate_id=CANDIDATE,
        label=label,
        kind=ResumeKind.ORIGINAL,
        file_ref=f"object://{resume_id}.pdf",
        content_hash=f"hash-{resume_id}",
    )


BACKEND_RESUME = _resume("resume-backend", "Backend Engineer CV")
DATA_RESUME = _resume("resume-data", "Data Analyst CV")


def _job(**overrides: Any) -> Job:
    fields: dict[str, Any] = {
        "id": JobId("job-1"),
        "source": "test",
        "source_job_id": "ext-1",
        "title": "Backend Engineer",
        "company": "Acme",
        "company_normalized": "acme",
        "description": "You will build Python services with FastAPI.",
        "requirements": ("3+ years of Python",),
        "fingerprint": "fp-1",
    }
    fields.update(overrides)
    return Job(**fields)


def _field(
    field_id: str,
    label: str,
    kind: FieldKind = FieldKind.TEXT,
    *,
    required: bool = False,
    confidence: float = 1.0,
    **extra: Any,
) -> ApplicationField:
    return ApplicationField(
        field_id=field_id,
        label=label,
        kind=kind,
        required=required,
        confidence=confidence,
        **extra,
    )


def _form(*fields: ApplicationField) -> ApplicationForm:
    """The form every planner test starts from.

    One field per provenance the planner can produce, plus the three it
    must refuse to invent: a salary the candidate has not stated, a
    demographic attribute, and a control the extractor could not
    resolve.
    """
    return ApplicationForm(
        step_index=0,
        fields=(
            _field("first_name", "First name", required=True),
            _field("email", "Email address", FieldKind.EMAIL, required=True),
            _field("resume", "Upload your CV", FieldKind.FILE, required=True),
            _field("python", "Have you worked with Python?", FieldKind.CHECKBOX),
            _field("cover", "Describe your Python services experience", FieldKind.TEXTAREA),
            _field("salary", "Expected salary", required=True),
            _field("ethnicity", "Ethnicity", FieldKind.SELECT),
            _field(
                "mystery",
                "Reference code",
                FieldKind.UNKNOWN,
                required=True,
                confidence=0.2,
            ),
            *fields,
        ),
        submit_label="Submit",
        is_final_step=True,
    )


def _planner(fake_llm: FakeLLMProvider, **overrides: Any) -> ApplicationPlanner:
    knowledge = _knowledge()
    answers = AnswerGenerationService(
        llm=fake_llm,
        knowledge=knowledge,
        profile=_profile(),
        job_title="Backend Engineer",
        job_description="You will build Python services with FastAPI.",
    )
    fields: dict[str, Any] = {
        "answers": answers,
        "validator": TruthfulnessValidator(fake_llm, knowledge),
        "resume_selection": GeneralStrategy(),
    }
    fields.update(overrides)
    return ApplicationPlanner(**fields)


def _scripted_llm(fake_llm: FakeLLMProvider, *, claims: list[str]) -> FakeLLMProvider:
    fake_llm.when(purpose="answer_generation").returns(
        {"answer": GENERATED_ANSWER, "confidence": 0.8}
    )
    fake_llm.when(purpose="validation").returns({"claims": claims})
    return fake_llm


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------


async def test_every_field_is_planned_with_an_answer_and_an_origin(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    # Every extracted field appears in the plan, with an origin drawn
    # from the closed vocabulary and nothing invented.
    assert [planned.field_id for planned in plan.fields] == [
        "first_name",
        "email",
        "resume",
        "python",
        "cover",
        "salary",
        "ethnicity",
        "mystery",
    ]
    assert set(plan.origins.values()) <= set(FieldOrigin)


async def test_the_profile_the_cv_the_model_and_the_user_each_get_their_own_origin(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(
        _job(),
        _form(),
        resumes=(BACKEND_RESUME, DATA_RESUME),
        user_answers={"salary": "45000 EGP per month"},
    )

    assert plan.field("first_name").origin is FieldOrigin.PROFILE
    assert plan.field("first_name").answer == "Eslam"
    assert plan.field("python").origin is FieldOrigin.CV_FACT
    assert plan.field("python").answer == "Yes"
    assert plan.field("cover").origin is FieldOrigin.GENERATED_FROM_CV_AND_JD
    assert plan.field("cover").answer == GENERATED_ANSWER
    assert plan.field("salary").origin is FieldOrigin.USER_PROVIDED
    assert plan.field("salary").answer == "45000 EGP per month"


async def test_a_demographic_question_is_never_answered_only_defaulted(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    ethnicity = plan.field("ethnicity")
    assert ethnicity.origin is FieldOrigin.NEEDS_USER
    assert ethnicity.category.value == "eeo"
    # The placeholder is the candidate's to keep or replace, and it is
    # never presented as a claim about them.
    assert ethnicity.answer == "Prefer not to answer"
    assert ethnicity.confidence == 0.0


# ---------------------------------------------------------------------------
# Nothing is filled to be filled
# ---------------------------------------------------------------------------


async def test_a_required_field_with_no_answer_is_flagged_not_filled(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    salary = plan.field("salary")
    assert salary.origin is FieldOrigin.NEEDS_USER
    assert salary.answer == ""
    assert salary.is_required_unanswered
    assert salary in plan.required_unanswered
    assert plan.needs_review
    assert any("unanswered" in warning for warning in plan.warnings)


async def test_a_low_confidence_field_routes_to_the_user_even_when_answerable(
    fake_llm: FakeLLMProvider,
) -> None:
    """A field the extractor was unsure about is the user's to fill.

    The engine may well know a sensible answer here, but a field it
    could not resolve is a field it does not understand, and guessing
    is how the wrong answer reaches an employer.
    """
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    mystery = plan.field("mystery")
    assert mystery.required
    assert mystery.origin is FieldOrigin.NEEDS_USER
    assert mystery.answer == ""
    assert mystery in plan.required_unanswered
    assert mystery.note is not None


async def test_a_generated_answer_the_cv_does_not_support_routes_to_the_user(
    fake_llm: FakeLLMProvider,
) -> None:
    """The validator is the security boundary, and it blocks whole.

    A trimmed answer is still an answer the candidate never approved,
    so none of the generated text survives into the plan.
    """
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM, UNSUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    cover = plan.field("cover")
    assert cover.origin is FieldOrigin.NEEDS_USER
    assert cover.answer == ""
    assert cover.evidence_ids == ()
    assert UNSUPPORTED_CLAIM in (cover.note or "")


async def test_a_plan_with_no_answer_service_flags_every_answerable_field() -> None:
    plan = await ApplicationPlanner(resume_selection=GeneralStrategy()).plan(
        _job(), _form(), resumes=(BACKEND_RESUME,)
    )

    # Planning without an answer engine produces a review list, never
    # an invented one: even the profile fields are flagged, because
    # reading the profile is the answer engine's job.
    assert plan.field("first_name").origin is FieldOrigin.NEEDS_USER
    assert plan.needs_review
    assert plan.field("resume").resume_id == ResumeId("resume-backend")


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------


async def test_a_file_field_carries_the_selected_resume_id_and_never_a_path(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    attachment = plan.field("resume")
    assert attachment.resume_id == ResumeId("resume-backend")
    assert attachment.origin is FieldOrigin.USER_PROVIDED
    # The stored object is attached by id; a path in the plan would be
    # the wrong file's way into an employer's inbox.
    assert attachment.answer == ""
    assert not any(BACKEND_RESUME.file_ref in planned.answer for planned in plan.fields)
    assert plan.resume_id == ResumeId("resume-backend")


async def test_resume_selection_follows_the_configured_strategy(
    fake_llm: FakeLLMProvider,
) -> None:
    """Selection is a domain decision, and the planner does not second-guess it."""
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])
    planner = _planner(fake_llm)
    resumes = (DATA_RESUME, BACKEND_RESUME)

    backend_plan = await planner.plan(_job(), _form(), resumes=resumes)
    data_plan = await planner.plan(_job(title="Data Analyst"), _form(), resumes=resumes)

    assert backend_plan.resume_id == ResumeId("resume-backend")
    assert data_plan.resume_id == ResumeId("resume-data")


async def test_a_form_with_an_upload_and_no_candidate_resume_is_flagged(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=())

    attachment = plan.field("resume")
    assert attachment.origin is FieldOrigin.NEEDS_USER
    assert attachment.resume_id is None
    assert attachment.is_required_unanswered
    assert any("no resume" in warning for warning in plan.warnings)


async def test_a_form_without_an_upload_selects_no_resume(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])
    form = ApplicationForm(fields=(_field("email", "Email address", FieldKind.EMAIL),))

    plan = await _planner(fake_llm).plan(_job(), form, resumes=(BACKEND_RESUME, DATA_RESUME))

    assert plan.resume_id is None
    assert plan.warnings == ()


# ---------------------------------------------------------------------------
# The plan is data
# ---------------------------------------------------------------------------


async def test_the_plan_is_frozen_and_replanning_reproduces_it(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])
    planner = _planner(fake_llm)
    resumes = (BACKEND_RESUME, DATA_RESUME)

    first = await planner.plan(_job(), _form(), resumes=resumes)
    second = await planner.plan(_job(), _form(), resumes=resumes)

    assert first == second
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.mode = OperationMode.REVIEW_AND_SUBMIT  # type: ignore[misc]


async def test_the_plan_carries_the_complexity_estimate_and_only_values(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    assert plan.complexity is not None
    assert plan.complexity.score >= 1
    # Planning is inert: the plan holds values and identifiers, so
    # rendering, storing or discarding it applied nothing.
    assert set(ApplicationPlan.__dataclass_fields__) == {
        "job_id",
        "fields",
        "resume_id",
        "application_id",
        "mode",
        "complexity",
        "warnings",
    }
    assert not any(callable(getattr(plan, entry.name)) for entry in dataclasses.fields(plan))


async def test_the_plan_defaults_to_prepare_only_and_never_widens_its_mode(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])
    planner = _planner(fake_llm)
    resumes = (BACKEND_RESUME, DATA_RESUME)

    default_plan = await planner.plan(_job(), _form(), resumes=resumes)
    explicit_plan = await planner.plan(
        _job(), _form(), resumes=resumes, mode=OperationMode.PREPARE_ONLY
    )

    assert default_plan.mode is OperationMode.PREPARE_ONLY
    assert default_plan == explicit_plan
    assert not default_plan.may_submit
    with pytest.raises(PermanentError, match="PREPARE_ONLY"):
        assert_plan_may_submit(default_plan)


async def test_a_review_and_submit_plan_passes_the_plan_level_gate(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(
        _job(),
        _form(),
        resumes=(BACKEND_RESUME, DATA_RESUME),
        mode=OperationMode.REVIEW_AND_SUBMIT,
    )

    assert plan.may_submit
    assert assert_plan_may_submit(plan) is plan


async def test_the_plan_exposes_its_lookup_and_gaps_for_the_review_screen(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    assert plan.field("email").answer == "eslam@example.com"
    assert plan.field("does-not-exist") is None
    assert {planned.field_id for planned in plan.needs_user} >= {
        "salary",
        "ethnicity",
        "mystery",
    }
    assert {planned.field_id for planned in plan.unanswered} >= {"salary", "mystery"}
    assert plan.field("cover").evidence_ids == (FactId("fact-python"),)
