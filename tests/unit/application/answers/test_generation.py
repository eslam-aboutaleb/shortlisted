"""Answer generation (spec §16, §18, §19, §20, §21).

Category-specific strategies answer each question kind:
profile lookup for personal questions, fact lookup for
yes/no, numeric and skill questions, and evidence-bounded
LLM generation for open-ended ones. The CV is the only
source of truth: a personal answer comes from the
structured profile without an LLM, a yes/no answer is
"Yes" only when a career fact supports the skill, and an
open-ended answer is generated from retrieved facts and
carries their evidence ids.

The one exception is the open-ended question with nothing
to retrieve: it gets a *draft* written from the posting
alone, flagged for the human and carrying no evidence,
because the candidate should have text to correct rather
than a blank.
"""

from __future__ import annotations

import pytest

from app.application.answers.generate import AnswerGenerationService
from app.domain.application_answer.answer import (
    AnswerOrigin,
    GeneratedAnswer,
)
from app.domain.application_answer.classification import (
    ApplicationQuestion,
    QuestionCategory,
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
from app.domain.common.ids import CandidateId, FactId
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("test-candidate")

DRAFT_ANSWER = (
    "This posting emphasises its billing work; [add the project where you did this]."
)


def _span(excerpt: str) -> EvidenceSpan:
    return EvidenceSpan(
        source_id="resume-1",
        source_kind=EvidenceKind.CV_TEXT,
        start=0,
        end=len(excerpt),
        excerpt=excerpt,
    )


def _fact(
    fact_id: str,
    title: str,
    description: str,
    *,
    category: FactCategory = FactCategory.EXPERIENCE,
    organization: str | None = None,
    months: int | None = None,
) -> CareerFact:
    return CareerFact(
        id=FactId(fact_id),
        candidate_id=_CANDIDATE,
        category=category,
        title=title,
        organization=organization,
        description=description,
        months_duration=months,
        evidence=(_span(f"{title} {description}"),),
    )


def _profile() -> CandidateProfile:
    return CandidateProfile(
        candidate_id=_CANDIDATE,
        full_name="Eslam Aboutaleb",
        email="eslam@example.com",
    )


def _knowledge(
    *facts: CareerFact,
    education: tuple = (),
) -> CareerKnowledgeBase:
    return CareerKnowledgeBase(
        candidate_id=_CANDIDATE,
        facts=facts,
        education=education,
        profile=_profile(),
    )


def _question(label: str, category: QuestionCategory) -> ApplicationQuestion:
    return ApplicationQuestion(id="q1", label=label, category=category)


class TestPersonalStrategy:
    async def test_first_name_comes_from_the_profile_without_an_llm(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=_knowledge(),
            profile=_profile(),
        )
        answer = await service.answer(
            _question("First name?", QuestionCategory.PERSONAL)
        )
        assert answer.answer == "Eslam"
        assert answer.grounded is True
        assert answer.origin is AnswerOrigin.PROFILE
        assert fake_llm.call_count == 0

    async def test_email_comes_from_the_profile(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=_knowledge(),
            profile=_profile(),
        )
        answer = await service.answer(
            _question("What is your email address?", QuestionCategory.PERSONAL)
        )
        assert answer.answer == "eslam@example.com"
        assert fake_llm.call_count == 0

    async def test_a_missing_profile_field_is_flagged_for_review(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        profile = CandidateProfile(
            candidate_id=_CANDIDATE,
            full_name="Eslam Aboutaleb",
            email="eslam@example.com",
        )
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=_knowledge(),
            profile=profile,
        )
        answer = await service.answer(
            _question("What is your phone number?", QuestionCategory.PERSONAL)
        )
        assert answer.needs_user_review is True
        assert answer.answer == ""
        assert fake_llm.call_count == 0


class TestYesNoStrategy:
    async def test_yes_when_a_career_fact_supports_the_skill(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact(
                "fact-1",
                "Backend Engineer",
                "Built a RAG platform with FastAPI and GCP",
                organization="Acme",
            ),
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )
        answer = await service.answer(
            _question("Have you worked with GCP?", QuestionCategory.YES_NO)
        )
        assert answer.answer == "Yes"
        assert answer.grounded is True
        assert answer.evidence_ids == ("fact-1",)
        assert answer.origin is AnswerOrigin.FACT
        assert fake_llm.call_count == 0

    async def test_no_when_facts_exist_but_none_support_the_skill(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact(
                "fact-1",
                "Backend Engineer",
                "Built a RAG platform with FastAPI and GCP",
                organization="Acme",
            ),
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )
        answer = await service.answer(
            _question("Have you worked with Kubernetes?", QuestionCategory.YES_NO)
        )
        assert answer.answer == "No"
        assert answer.grounded is True
        assert answer.evidence_ids == ()
        assert fake_llm.call_count == 0

    async def test_an_empty_knowledge_base_is_flagged_for_review(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=_knowledge(), profile=_profile()
        )
        answer = await service.answer(
            _question("Have you worked with GCP?", QuestionCategory.YES_NO)
        )
        assert answer.needs_user_review is True
        assert answer.answer == ""


class TestNumericStrategy:
    async def test_years_are_summed_from_matching_facts(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact("fact-1", "Python Developer", "Wrote Python services", months=24),
            _fact("fact-2", "Backend Engineer", "Built APIs in Python", months=12),
            _fact("fact-3", "Consultant", "Advised on Go migrations", months=48),
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )
        answer = await service.answer(
            _question("Years of Python?", QuestionCategory.NUMERIC)
        )
        assert answer.answer == "3"
        assert answer.evidence_ids == ("fact-1", "fact-2")
        assert fake_llm.call_count == 0

    async def test_undated_facts_are_flagged_for_review(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact("fact-1", "Python Developer", "Wrote Python services"),
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )
        answer = await service.answer(
            _question("Years of Python?", QuestionCategory.NUMERIC)
        )
        assert answer.needs_user_review is True


class TestTechnicalStrategy:
    async def test_skill_questions_list_the_stated_skills(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact(
                "fact-1",
                "FastAPI",
                "Built services with FastAPI",
                category=FactCategory.SKILL,
            ),
            _fact("fact-2", "GCP", "Deployed on GCP", category=FactCategory.SKILL),
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )
        answer = await service.answer(
            _question("What technologies do you use?", QuestionCategory.TECHNICAL)
        )
        assert answer.answer == "FastAPI, GCP"
        assert answer.evidence_ids == ("fact-1", "fact-2")
        assert fake_llm.call_count == 0


class TestEducationStrategy:
    async def test_education_questions_are_answered_from_records(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        from datetime import date

        from app.domain.candidate.career import EducationRecord

        record = EducationRecord(
            degree="BSc Computer Science",
            field_of_study="Computer Science",
            institution="University of Example",
            started_on=date(2012, 9, 1),
            ended_on=date(2016, 6, 1),
            evidence=(_span("BSc Computer Science, University of Example"),),
        )
        knowledge = _knowledge(education=(record,))
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )
        answer = await service.answer(
            _question("What is your education?", QuestionCategory.EDUCATION)
        )
        assert "BSc Computer Science" in answer.answer
        assert "University of Example" in answer.answer
        assert answer.grounded is True
        assert fake_llm.call_count == 0


class TestOpenEndedStrategy:
    async def test_open_ended_answers_are_generated_from_retrieved_facts(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact(
                "fact-1",
                "Backend Engineer",
                "Built a RAG platform with FastAPI and GCP",
                organization="Acme",
            ),
            _fact(
                "fact-2",
                "Certified Kubernetes Administrator",
                "Administered Kubernetes clusters",
                category=FactCategory.CERTIFICATION,
            ),
        )
        fake_llm.when(purpose="answer_generation").returns(
            {
                "answer": "I built a RAG platform with FastAPI and GCP.",
                "confidence": 0.9,
            }
        )
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=knowledge,
            profile=_profile(),
            job_title="Backend Engineer",
            job_description="Build RAG platforms.",
        )
        answer = await service.answer(
            _question(
                "Describe your experience with FastAPI and GCP?",
                QuestionCategory.OPEN_ENDED,
            )
        )
        assert answer.answer == "I built a RAG platform with FastAPI and GCP."
        assert answer.grounded is True
        assert answer.evidence_ids == ("fact-1",)
        assert answer.origin is AnswerOrigin.GENERATED
        assert answer.confidence == 0.9
        calls = fake_llm.calls_for("answer_generation")
        assert len(calls) == 1
        assert calls[0].prompt_version == "answer_generation@v1"
        rendered = calls[0].rendered
        assert "RAG platform" in rendered
        assert "Build RAG platforms." in rendered
        assert "Kubernetes" not in rendered

    async def test_a_question_with_no_evidence_gets_a_draft_for_the_candidate(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """The blank the candidate would have written from scratch, taken away.

        The question is still theirs - the answer says so, in every field
        that matters - but there is now text to correct instead of nothing.
        What the draft may not be is submittable, and it carries no
        evidence because there is none to carry.
        """
        knowledge = _knowledge(
            _fact(
                "fact-1",
                "Backend Engineer",
                "Built a RAG platform with FastAPI and GCP",
                organization="Acme",
            ),
        )
        fake_llm.when(purpose="answer_generation").returns(
            {"answer": DRAFT_ANSWER, "confidence": 0.3}
        )
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=knowledge,
            profile=_profile(),
            job_title="Backend Engineer",
            job_description="Build RAG platforms.",
            company="Acme",
        )
        answer = await service.answer(
            _question("Why this role?", QuestionCategory.OPEN_ENDED)
        )

        assert answer.answer == DRAFT_ANSWER
        assert answer.grounded is False
        assert answer.evidence_ids == ()
        assert answer.needs_user_review is True
        assert answer.origin is AnswerOrigin.GENERATED
        assert answer.confidence == 0.3

        calls = fake_llm.calls_for("answer_generation")
        assert len(calls) == 1
        assert calls[0].prompt_version == "answer_draft@v1"
        rendered = calls[0].rendered
        assert "Why this role?" in rendered
        assert "Build RAG platforms." in rendered
        assert "Acme" in rendered
        # No evidence block at all: a draft has no source of truth to
        # claim, and an empty one invites the model to fill it. The
        # career fact's own text is nowhere in the prompt.
        assert "Evidence" not in rendered
        assert "FastAPI" not in rendered

    async def test_a_draft_the_model_declines_leaves_the_question_where_it_was(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """A bonus that was not paid out is not a failure.

        The unscripted fake answers nothing usable, which is what a
        provider decline looks like: the question stays the candidate's,
        exactly as it was before drafts existed.
        """
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=_knowledge(), profile=_profile()
        )
        answer = await service.answer(
            _question("Why this role?", QuestionCategory.OPEN_ENDED)
        )
        assert answer.needs_user_review is True
        assert answer.answer == ""
        assert fake_llm.call_count == 1

    async def test_an_unparsable_generation_response_is_a_transient_error(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        from app.domain.common.errors import TransientError

        knowledge = _knowledge(
            _fact(
                "fact-1",
                "Backend Engineer",
                "Built a RAG platform with FastAPI and GCP",
                organization="Acme",
            ),
        )
        fake_llm.when(purpose="answer_generation").returns("not json")
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )
        with pytest.raises(TransientError):
            await service.answer(
                _question(
                    "Describe your FastAPI experience?",
                    QuestionCategory.OPEN_ENDED,
                )
            )


class TestSalaryAndUnknown:
    async def test_salary_questions_are_never_invented(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=_knowledge(), profile=_profile()
        )
        answer = await service.answer(
            _question("Salary expectations?", QuestionCategory.SALARY)
        )
        assert answer.needs_user_review is True
        assert answer.answer == ""
        assert fake_llm.call_count == 0

    async def test_unknown_questions_are_flagged_for_review(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=_knowledge(), profile=_profile()
        )
        answer = await service.answer(
            _question("xyzzy plugh?", QuestionCategory.UNKNOWN)
        )
        assert answer.needs_user_review is True
        assert fake_llm.call_count == 0


class TestSensitiveGuardInThePipeline:
    async def test_eeo_questions_bypass_generation(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=_knowledge(), profile=_profile()
        )
        answer = await service.answer(
            _question("What is your race?", QuestionCategory.EEO)
        )
        assert answer.answer == "Prefer not to answer"
        assert answer.needs_user_review is True
        assert fake_llm.call_count == 0

    async def test_legal_questions_bypass_generation(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=_knowledge(), profile=_profile()
        )
        answer = await service.answer(
            _question(
                "Have you ever been convicted of a felony?",
                QuestionCategory.LEGAL,
            )
        )
        assert answer.answer == "Prefer not to answer"
        assert answer.needs_user_review is True
        assert fake_llm.call_count == 0

    async def test_a_generated_answer_with_demographic_content_is_replaced(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact(
                "fact-1",
                "Backend Engineer",
                "Built a RAG platform with FastAPI and GCP",
                organization="Acme",
            ),
        )
        fake_llm.when(purpose="answer_generation").returns(
            {
                "answer": "I am a female developer with FastAPI experience.",
                "confidence": 0.9,
            }
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )
        answer = await service.answer(
            _question(
                "Describe your FastAPI experience?",
                QuestionCategory.OPEN_ENDED,
            )
        )
        assert answer.answer == "Prefer not to answer"
        assert answer.needs_user_review is True


class TestGeneratedAnswerSchema:
    def test_evidence_requires_grounded(self) -> None:
        with pytest.raises(PermanentError):
            GeneratedAnswer(
                question_id="q1",
                question="Q",
                category=QuestionCategory.OPEN_ENDED,
                answer="text",
                grounded=False,
                evidence_ids=("fact-1",),
            )

    def test_confidence_is_bounded(self) -> None:
        with pytest.raises(PermanentError):
            GeneratedAnswer(
                question_id="q1",
                question="Q",
                category=QuestionCategory.OPEN_ENDED,
                answer="text",
                grounded=True,
                confidence=1.5,
            )

    def test_an_empty_answer_requires_the_review_flag(self) -> None:
        with pytest.raises(PermanentError):
            GeneratedAnswer(
                question_id="q1",
                question="Q",
                category=QuestionCategory.OPEN_ENDED,
                answer="",
                grounded=False,
            )

    def test_a_review_flag_permits_an_empty_answer(self) -> None:
        answer = GeneratedAnswer(
            question_id="q1",
            question="Q",
            category=QuestionCategory.SALARY,
            answer="",
            grounded=False,
            needs_user_review=True,
        )
        assert answer.needs_user_review is True
