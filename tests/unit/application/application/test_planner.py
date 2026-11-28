"""The application planner (spec §26, §30).

The planner's output is reviewable data, so the tests assert on its contents:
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
    PlannedField,
    assert_plan_may_submit,
)
from app.domain.application_answer.answer import AnswerOrigin, GeneratedAnswer
from app.domain.application_answer.classification import ApplicationQuestion, QuestionCategory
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
DRAFT_ANSWER = "This posting emphasises its billing work; [add the project where you did this]."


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

    # Every extracted field appears in the planner's output, with an origin
    # drawn from the closed vocabulary and nothing invented.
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
    so none of the generated text survives into the output as an
    answer. It survives as a draft: the screen shows the candidate
    what was written, whole, and says why it cannot be sent.
    """
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM, UNSUPPORTED_CLAIM])

    plan = await _planner(fake_llm).plan(_job(), _form(), resumes=(BACKEND_RESUME, DATA_RESUME))

    cover = plan.field("cover")
    assert cover.origin is FieldOrigin.NEEDS_USER
    assert cover.answer == ""
    assert cover.evidence_ids == ()
    assert UNSUPPORTED_CLAIM in (cover.note or "")
    assert cover.draft == GENERATED_ANSWER
    assert not cover.is_submittable


async def test_a_plan_with_no_answer_service_flags_every_answerable_field(
    fake_llm: FakeLLMProvider,
) -> None:
    planner = ApplicationPlanner(
        validator=TruthfulnessValidator(fake_llm, _knowledge()),
        resume_selection=GeneralStrategy(),
    )

    plan = await planner.plan(_job(), _form(), resumes=(BACKEND_RESUME,))

    # Planning without an answer engine produces a review list, never
    # an invented one: even the profile fields are flagged, because
    # reading the profile is the answer engine's job.
    assert plan.field("first_name").origin is FieldOrigin.NEEDS_USER
    assert plan.needs_review
    assert plan.field("resume").resume_id == ResumeId("resume-backend")


# ---------------------------------------------------------------------------
# The validator is not optional
# ---------------------------------------------------------------------------


def test_a_planner_without_a_validator_refuses_to_be_built() -> None:
    """The truthfulness validator is the security boundary, so it is structural.

    A planner that could be built without one would mark generated text
    `GENERATED_FROM_CV_AND_JD` unchecked, and the guarantee would rest on
    every call site remembering to pass it. The constructor refuses instead.
    """
    with pytest.raises(PermanentError, match="validator"):
        ApplicationPlanner()

    with pytest.raises(PermanentError, match="validator"):
        ApplicationPlanner(validator=None)


class _WriterThatWantsItsTextAccepted:
    """An answer engine that always returns generated text with no evidence.

    Stands in for a writer that "knows" its own answer is fine: the planner
    must not take its word for it, because a generated sentence with no
    evidence id is a sentence no reviewer can check.
    """

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer=GENERATED_ANSWER,
            grounded=True,
            evidence_ids=(),
            confidence=0.95,
            origin=AnswerOrigin.GENERATED,
        )


class _Drafter:
    """An answer engine that drafts text it cannot ground, and says so.

    The shape a real engine returns once it has run out of career facts:
    model-written, flagged for the human, carrying no evidence at all.
    """

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer=DRAFT_ANSWER,
            grounded=False,
            evidence_ids=(),
            confidence=0.4,
            needs_user_review=True,
            origin=AnswerOrigin.GENERATED,
        )


async def test_a_generated_answer_that_names_no_evidence_is_routed_to_the_user(
    fake_llm: FakeLLMProvider,
) -> None:
    """An ungrounded generated field is the candidate's decision, never a send.

    The text the writer wanted auto-accepted does not survive into the
    prepared application:
    a reviewer who cannot trace a sentence cannot check it, and an
    uncheckable sentence is an invented one. It rides along as a draft,
    which is the most the screen may do with it.
    """
    planner = ApplicationPlanner(
        answers=_WriterThatWantsItsTextAccepted(),
        validator=TruthfulnessValidator(fake_llm, _knowledge()),
        resume_selection=GeneralStrategy(),
    )

    plan = await planner.plan(_job(), _form(), resumes=(BACKEND_RESUME,))

    cover = plan.field("cover")
    assert cover.origin is FieldOrigin.NEEDS_USER
    assert cover.answer == ""
    assert cover.evidence_ids == ()
    assert cover.note is not None
    assert "evidence" in cover.note
    assert not cover.is_submittable
    assert cover in plan.unsubmittable
    # The text is offered as a draft, never as the answer.
    assert cover.draft == GENERATED_ANSWER
    assert cover.is_draft


def test_a_generated_field_needs_its_evidence_to_be_submittable() -> None:
    """The checklist rule: origin `GENERATED_FROM_CV_AND_JD` with no evidence
    is never submittable, whatever else the field carries."""
    grounded = PlannedField(
        field_id="cover",
        label="Describe your experience",
        kind=FieldKind.TEXTAREA,
        required=True,
        category=QuestionCategory.OPEN_ENDED,
        answer=GENERATED_ANSWER,
        origin=FieldOrigin.GENERATED_FROM_CV_AND_JD,
        evidence_ids=("fact-python",),
    )
    ungrounded = PlannedField(
        field_id="cover",
        label="Describe your experience",
        kind=FieldKind.TEXTAREA,
        required=True,
        category=QuestionCategory.OPEN_ENDED,
        answer=GENERATED_ANSWER,
        origin=FieldOrigin.GENERATED_FROM_CV_AND_JD,
    )

    assert grounded.is_submittable
    assert not ungrounded.is_submittable


# ---------------------------------------------------------------------------
# A draft is not an answer
# ---------------------------------------------------------------------------


async def test_a_draft_rides_beside_the_answer_and_never_counts_as_one(
    fake_llm: FakeLLMProvider,
) -> None:
    """The agent writes for a question the documents could not answer.

    The review screen has something to show, and every gate that decides
    what may be sent keeps deciding no: `answer` stays empty, so the field
    is still required-and-unanswered, still the candidate's decision, and
    still unsubmittable. A draft in `answer` would be text the system was
    willing to send.
    """
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])
    form = _form(
        _field(
            "motivation",
            "Why do you want to work at Acme?",
            FieldKind.TEXTAREA,
            required=True,
        )
    )
    planner = ApplicationPlanner(
        answers=_Drafter(),
        validator=TruthfulnessValidator(fake_llm, _knowledge()),
        resume_selection=GeneralStrategy(),
    )

    plan = await planner.plan(_job(), form, resumes=(BACKEND_RESUME,))

    motivation = plan.field("motivation")
    assert motivation.is_draft
    assert motivation.draft == DRAFT_ANSWER
    assert motivation.answer == ""
    assert motivation.origin is FieldOrigin.NEEDS_USER
    # Answered? No - not by the planner's own definition, and not by the
    # checklist's, and not by the run's own pause.
    assert not motivation.is_answered
    assert motivation.is_required_unanswered
    assert motivation in plan.required_unanswered
    assert motivation in plan.needs_user
    assert motivation in plan.drafts
    assert motivation in plan.unsubmittable
    assert plan.needs_review
    assert motivation.note is not None
    assert "drafted" in motivation.note


def test_a_draft_leaves_every_gate_that_reads_the_plan_answering_no() -> None:
    """The same field through the three readers that decide what may be sent.

    Stated as data, because the three readers are three modules: the
    submission checklist reads `required_unanswered`, the run's pause
    reads `is_required_unanswered and needs_user`, and the review
    screen's readiness rules read `origin` and `answer`.
    """
    drafted = PlannedField(
        field_id="motivation",
        label="Why do you want to work at Acme?",
        kind=FieldKind.TEXTAREA,
        required=True,
        category=QuestionCategory.OPEN_ENDED,
        draft=DRAFT_ANSWER,
        origin=FieldOrigin.NEEDS_USER,
    )

    assert drafted.is_required_unanswered
    assert drafted.needs_user
    assert not drafted.is_submittable
    assert not drafted.is_answered
    assert drafted.is_draft


def test_every_other_origin_stays_submittable() -> None:
    """A profile value, a career fact and the candidate's own answer are each
    checkable by the reviewer, so the rule narrows only to ungrounded
    generation - it never widens what may be sent."""
    profile = PlannedField(
        field_id="email",
        label="Email address",
        kind=FieldKind.EMAIL,
        required=True,
        category=QuestionCategory.PERSONAL,
        answer="eslam@example.com",
        origin=FieldOrigin.PROFILE,
    )
    fact = PlannedField(
        field_id="python",
        label="Have you worked with Python?",
        kind=FieldKind.CHECKBOX,
        required=False,
        category=QuestionCategory.YES_NO,
        answer="Yes",
        origin=FieldOrigin.CV_FACT,
    )
    user = PlannedField(
        field_id="salary",
        label="Expected salary",
        kind=FieldKind.TEXT,
        required=True,
        category=QuestionCategory.SALARY,
        answer="45000 EGP per month",
        origin=FieldOrigin.USER_PROVIDED,
    )

    assert profile.is_submittable
    assert fact.is_submittable
    assert user.is_submittable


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
    # The stored object is attached by id; a path in the prepared
    # application would be the wrong file's way into an employer's inbox.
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
# The prepared application is data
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
    # Preparing is inert: it holds values and identifiers, so
    # rendering, storing or discarding it applied nothing.
    assert set(ApplicationPlan.__dataclass_fields__) == {
        "job_id",
        "fields",
        "resume_id",
        "application_id",
        "mode",
        "complexity",
        "warnings",
        "listing_content_hash",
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


async def test_a_cover_letter_upload_slot_never_gets_the_cv(fake_llm: FakeLLMProvider) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])
    form = ApplicationForm(
        step_index=0,
        fields=(
            _field("resume", "Attach", FieldKind.FILE),
            _field("cover_letter", "Attach", FieldKind.FILE),
        ),
        submit_label="Submit",
    )

    plan = await _planner(fake_llm).plan(_job(), form, resumes=(BACKEND_RESUME,), user_answers={})

    assert plan.field("resume").resume_id == BACKEND_RESUME.id
    assert plan.field("cover_letter").resume_id is None
    assert plan.field("cover_letter").origin is FieldOrigin.NEEDS_USER


async def test_an_optional_unlabelled_upload_is_not_given_the_cv(
    fake_llm: FakeLLMProvider,
) -> None:
    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])
    form = _form(_field("field-0", "", FieldKind.FILE))

    plan = await _planner(fake_llm).plan(_job(), form, resumes=(BACKEND_RESUME, DATA_RESUME))

    assert plan.field("field-0").resume_id is None
    assert plan.field("resume").resume_id is not None


async def test_standing_answers_settle_eligibility_and_consent_without_asking(
    fake_llm: FakeLLMProvider,
) -> None:
    from app.application.answers.standing_rules import StandingRules

    _scripted_llm(fake_llm, claims=[SUPPORTED_CLAIM])
    form = _form(
        _field(
            "auth",
            "Are you legally authorized to work in the country where you currently live?",
            FieldKind.RADIO,
            required=True,
            options=("Yes", "No"),
            radio_options=("Yes", "No"),
        ),
        _field(
            "spons",
            "Will you now or in the future require employer sponsorship for a work visa?",
            FieldKind.RADIO,
            required=True,
            options=("Yes", "No"),
            radio_options=("Yes", "No"),
        ),
        _field("consent", "I agree", FieldKind.CHECKBOX, required=True),
        _field("nda", "I agree to a non-compete for 24 months", FieldKind.CHECKBOX, required=True),
    )
    planner = _planner(fake_llm, standing=StandingRules.from_record(location="Cairo, Egypt"))

    plan = await planner.plan(_job(), form, resumes=(BACKEND_RESUME,))

    assert plan.field("auth").answer == "Yes"
    assert plan.field("spons").answer == "No"
    assert plan.field("consent").answer == "Yes"
    assert plan.field("consent").origin is FieldOrigin.USER_PROVIDED
    assert plan.field("nda").origin is not FieldOrigin.USER_PROVIDED
