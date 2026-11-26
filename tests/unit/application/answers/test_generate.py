"""Answer generation: numeric precision and the classification fallback.

Two properties of the answer engine that the truthfulness rules (spec §16,
§19, §21) care about:

* **`NumericStrategy` re-expresses exactly what the CV stated.** 18 months
  is "1.5 years", never "1": flooring would state a shorter experience than
  the candidate's own CV does, and no answer may contradict the CV's own
  precision.
* **The classification fallback is opt-in and fail-closed.** With no
  classifier configured an `UNKNOWN` question is routed to the candidate;
  with one wired, a question the model cannot name stays `UNKNOWN` and is
  routed the same way. The category decides which strategy may answer, so an
  unclassifiable question must never reach one.
"""

from __future__ import annotations

import pytest

from app.application.answers.generate import (
    AnswerGenerationService,
    classification_fallback,
)
from app.domain.application_answer.answer import AnswerOrigin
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
from app.domain.common.ids import CandidateId, FactId
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("test-candidate")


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
    months: int | None = None,
    category: FactCategory = FactCategory.EXPERIENCE,
) -> CareerFact:
    return CareerFact(
        id=FactId(fact_id),
        candidate_id=_CANDIDATE,
        category=category,
        title=title,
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


def _knowledge(*facts: CareerFact) -> CareerKnowledgeBase:
    return CareerKnowledgeBase(candidate_id=_CANDIDATE, facts=facts, profile=_profile())


def _question(label: str, category: QuestionCategory) -> ApplicationQuestion:
    return ApplicationQuestion(id="q1", label=label, category=category)


class TestNumericPrecision:
    """The CV's own precision, re-expressed and never floored."""

    async def test_eighteen_months_is_answered_with_the_precision_the_cv_states(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact("fact-1", "Python Developer", "Wrote Python services", months=18)
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )

        answer = await service.answer(
            _question("Years of Python?", QuestionCategory.NUMERIC)
        )

        assert answer.answer == "1.5 years"
        assert answer.grounded is True
        assert answer.evidence_ids == ("fact-1",)

    async def test_a_whole_number_of_years_is_answered_as_a_number(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """A numeric form field wants the bare number, and three years is three
        years - nothing is gained by writing it out."""
        knowledge = _knowledge(
            _fact("fact-1", "Python Developer", "Wrote Python services", months=36)
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )

        answer = await service.answer(
            _question("Years of Python?", QuestionCategory.NUMERIC)
        )

        assert answer.answer == "3"

    async def test_a_half_year_remainder_is_expressed_exactly(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact("fact-1", "Python Developer", "Wrote Python services", months=30)
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )

        answer = await service.answer(
            _question("Years of Python?", QuestionCategory.NUMERIC)
        )

        assert answer.answer == "2.5 years"

    async def test_a_remainder_that_would_be_rounded_is_answered_in_the_cvs_own_unit(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """17 months is not 1.4 years. Rounding would state a figure the CV
        never did, so the answer keeps the unit the CV used."""
        knowledge = _knowledge(
            _fact("fact-1", "Python Developer", "Wrote Python services", months=17)
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )

        answer = await service.answer(
            _question("Years of Python?", QuestionCategory.NUMERIC)
        )

        assert answer.answer == "17 months"

    async def test_under_a_year_is_answered_in_months(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact("fact-1", "Python Developer", "Wrote Python services", months=6)
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )

        answer = await service.answer(
            _question("Years of Python?", QuestionCategory.NUMERIC)
        )

        assert answer.answer == "6 months"

    async def test_an_undated_fact_is_still_routed_to_the_user(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        knowledge = _knowledge(
            _fact("fact-1", "Python Developer", "Wrote Python services")
        )
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=knowledge, profile=_profile()
        )

        answer = await service.answer(
            _question("Years of Python?", QuestionCategory.NUMERIC)
        )

        assert answer.needs_user_review is True
        assert answer.origin is AnswerOrigin.DEFAULT


class TestClassificationFallback:
    """The cost cascade, wired and still fail-closed."""

    async def test_an_unknown_question_without_a_classifier_is_routed_to_the_user(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        service = AnswerGenerationService(
            llm=fake_llm, knowledge=_knowledge(), profile=_profile()
        )

        answer = await service.answer(
            _question("xyzzy plugh?", QuestionCategory.UNKNOWN)
        )

        assert answer.needs_user_review is True
        assert answer.origin is AnswerOrigin.DEFAULT
        assert fake_llm.call_count == 0

    async def test_an_unknown_question_with_a_classifier_is_answered_by_the_model(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="classification").returns({"category": "technical"})
        knowledge = _knowledge(
            _fact(
                "fact-1", "Python", "Wrote Python services", category=FactCategory.SKILL
            )
        )
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=knowledge,
            profile=_profile(),
            classifier=classification_fallback(fake_llm),
        )

        answer = await service.answer(
            _question("xyzzy plugh?", QuestionCategory.UNKNOWN)
        )

        # The model named a category, so the matching strategy answered from
        # the CV alone - the classifier only routes, it never writes.
        assert answer.answer == "Python"
        assert answer.origin is AnswerOrigin.FACT
        assert answer.evidence_ids == ("fact-1",)
        assert len(fake_llm.calls_for("classification")) == 1

    async def test_an_unknown_the_model_cannot_name_stays_with_the_user(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """The fail-closed invariant: a category the model does not name is
        `UNKNOWN`, and no strategy answers an `UNKNOWN` question."""
        fake_llm.when(purpose="classification").returns({"category": "demographic"})
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=_knowledge(),
            profile=_profile(),
            classifier=classification_fallback(fake_llm),
        )

        answer = await service.answer(
            _question("xyzzy plugh?", QuestionCategory.UNKNOWN)
        )

        assert answer.category is QuestionCategory.UNKNOWN
        assert answer.needs_user_review is True

    async def test_a_deterministic_category_never_pays_the_classification_model(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """The cascade is a cost cascade: a question the rules already classify
        never reaches the model."""
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=_knowledge(),
            profile=_profile(),
            classifier=classification_fallback(fake_llm),
        )

        answer = await service.answer(
            _question("First name?", QuestionCategory.PERSONAL)
        )

        assert answer.answer == "Eslam"
        assert fake_llm.call_count == 0

    async def test_a_restricted_category_from_the_fallback_still_gets_the_placeholder(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """A model that classifies a question as EEO produces the same
        placeholder the deterministic rule would: the guard sits after the
        classification, never before it."""
        fake_llm.when(purpose="classification").returns({"category": "eeo"})
        service = AnswerGenerationService(
            llm=fake_llm,
            knowledge=_knowledge(),
            profile=_profile(),
            classifier=classification_fallback(fake_llm),
        )

        answer = await service.answer(
            _question("xyzzy plugh?", QuestionCategory.UNKNOWN)
        )

        assert answer.answer == "Prefer not to answer"
        assert answer.needs_user_review is True
