"""Sensitive-demographic guard (spec §20, §21).

EEO and LEGAL questions are never auto-answered: they
bypass generation entirely and produce a user-decision
placeholder. Nothing is inferred from name, photo,
education, nationality or language - the only thing the
system may do with a demographic question is ask the
candidate what to say.
"""

from __future__ import annotations

import pytest

from app.domain.application_answer.answer import (
    AnswerOrigin,
    GeneratedAnswer,
)
from app.domain.application_answer.classification import (
    ApplicationQuestion,
    QuestionCategory,
    classify_question,
)
from app.domain.application_answer.sensitive import (
    SensitiveAnswerGuard,
    is_restricted,
    placeholder_answer,
)

pytestmark = pytest.mark.unit


class TestRestrictedCategories:
    def test_eeo_and_legal_are_restricted(self) -> None:
        assert is_restricted(QuestionCategory.EEO)
        assert is_restricted(QuestionCategory.LEGAL)

    def test_no_other_category_is_restricted(self) -> None:
        for category in QuestionCategory:
            if category not in (QuestionCategory.EEO, QuestionCategory.LEGAL):
                assert not is_restricted(category)


class TestPlaceholder:
    def test_the_placeholder_is_prefer_not_to_answer(self) -> None:
        question = ApplicationQuestion(
            id="q1", label="What is your race?", category=QuestionCategory.EEO
        )
        placeholder = placeholder_answer(question)
        assert placeholder.answer == "Prefer not to answer"
        assert placeholder.needs_user_review is True
        assert placeholder.grounded is False
        assert placeholder.confidence == 0.0
        assert placeholder.category is QuestionCategory.EEO
        assert placeholder.origin is AnswerOrigin.DEFAULT


class TestGuard:
    async def test_restricted_questions_never_reach_generation(self) -> None:
        class _ExplodingStrategy:
            async def answer(
                self, question: ApplicationQuestion
            ) -> GeneratedAnswer:
                raise AssertionError(
                    "restricted questions must not reach generation"
                )

        guard = SensitiveAnswerGuard(inner=_ExplodingStrategy())
        question = ApplicationQuestion(
            id="q1", label="What is your religion?", category=QuestionCategory.EEO
        )
        result = await guard.answer(question)
        assert result.answer == "Prefer not to answer"
        assert result.needs_user_review is True

    async def test_legal_questions_never_reach_generation(self) -> None:
        class _ExplodingStrategy:
            async def answer(
                self, question: ApplicationQuestion
            ) -> GeneratedAnswer:
                raise AssertionError(
                    "restricted questions must not reach generation"
                )

        guard = SensitiveAnswerGuard(inner=_ExplodingStrategy())
        question = ApplicationQuestion(
            id="q1",
            label="Have you ever been convicted?",
            category=QuestionCategory.LEGAL,
        )
        result = await guard.answer(question)
        assert result.answer == "Prefer not to answer"

    async def test_demographic_content_is_replaced_by_the_placeholder(
        self,
    ) -> None:
        class _LeakyStrategy:
            async def answer(
                self, question: ApplicationQuestion
            ) -> GeneratedAnswer:
                return GeneratedAnswer(
                    question_id=question.id,
                    question=question.label,
                    category=question.category,
                    answer="I am a female developer with FastAPI experience.",
                    grounded=True,
                )

        guard = SensitiveAnswerGuard(inner=_LeakyStrategy())
        question = ApplicationQuestion(
            id="q1", label="Why this role?", category=QuestionCategory.OPEN_ENDED
        )
        result = await guard.answer(question)
        assert result.answer == "Prefer not to answer"
        assert result.needs_user_review is True

    async def test_clean_answers_pass_through(self) -> None:
        class _CleanStrategy:
            async def answer(
                self, question: ApplicationQuestion
            ) -> GeneratedAnswer:
                return GeneratedAnswer(
                    question_id=question.id,
                    question=question.label,
                    category=question.category,
                    answer="I built a RAG platform with FastAPI and GCP.",
                    grounded=True,
                    evidence_ids=("fact-1",),
                )

        guard = SensitiveAnswerGuard(inner=_CleanStrategy())
        question = ApplicationQuestion(
            id="q1",
            label="Describe your experience?",
            category=QuestionCategory.OPEN_ENDED,
        )
        result = await guard.answer(question)
        assert result.answer == "I built a RAG platform with FastAPI and GCP."
        assert result.needs_user_review is False


class TestNoDemographicInference:
    @pytest.mark.parametrize(
        "label",
        [
            "What is your race?",
            "What is your religion?",
            "What is your gender?",
            "Do you have a disability?",
            "Are you a veteran?",
            "What is your marital status?",
            "What is your age?",
            "What is your sexual orientation?",
            "What is your nationality?",
            "Are you black?",
            "Are you over 40?",
        ],
    )
    def test_demographic_questions_are_eeo(self, label: str) -> None:
        assert classify_question(label) is QuestionCategory.EEO

    def test_name_education_and_language_are_not_demographic(self) -> None:
        assert (
            classify_question("What is your full name?")
            is QuestionCategory.PERSONAL
        )
        assert (
            classify_question("What is your highest level of education?")
            is QuestionCategory.EDUCATION
        )
        assert (
            classify_question("What languages do you speak?")
            is QuestionCategory.TECHNICAL
        )
