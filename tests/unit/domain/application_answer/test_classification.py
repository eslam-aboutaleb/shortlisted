"""Question classification (spec §19, §20).

Every question an ATS form asks is classified before anything else
happens: the category decides which strategy may answer it, and the
EEO and LEGAL categories decide that *no* strategy may. The
deterministic cascade handles the obvious cases so the classification
model is only paid for the genuinely ambiguous remainder (cost
cascade).
"""

from __future__ import annotations

import pytest

from app.domain.application_answer.classification import (
    ApplicationQuestion,
    ClassificationPrompt,
    QuestionCategory,
    QuestionClassifier,
    classify_question,
    question_from_field,
)
from app.domain.common.errors import TransientError
from app.domain.ports import ApplicationField, FieldKind
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit


def _classifier(fake_llm: FakeLLMProvider) -> QuestionClassifier:
    return QuestionClassifier(
        fake_llm,
        ClassificationPrompt(
            content="classify",
            output_schema={"type": "object"},
            version_label="answer_classification@v1",
        ),
    )


class TestDeterministicCascade:
    def test_first_name_is_personal(self) -> None:
        assert classify_question("First name?") is QuestionCategory.PERSONAL

    def test_years_of_python_is_numeric(self) -> None:
        assert classify_question("Years of Python?") is QuestionCategory.NUMERIC

    def test_how_many_years_is_numeric(self) -> None:
        assert (
            classify_question("How many years of experience do you have?")
            is QuestionCategory.NUMERIC
        )

    def test_authorized_to_work_is_work_authorization(self) -> None:
        assert (
            classify_question("Are you authorized to work?")
            is QuestionCategory.WORK_AUTHORIZATION
        )

    def test_have_you_worked_with_is_yes_no(self) -> None:
        assert (
            classify_question("Have you worked with Kubernetes?")
            is QuestionCategory.YES_NO
        )

    def test_why_this_role_is_open_ended(self) -> None:
        assert classify_question("Why this role?") is QuestionCategory.OPEN_ENDED

    def test_salary_expectations_is_salary(self) -> None:
        assert classify_question("Salary expectations?") is QuestionCategory.SALARY

    def test_unclassifiable_is_unknown(self) -> None:
        assert classify_question("xyzzy plugh?") is QuestionCategory.UNKNOWN

    @pytest.mark.parametrize(
        ("label", "expected"),
        [
            ("First name?", QuestionCategory.PERSONAL),
            ("Highest level of education?", QuestionCategory.EDUCATION),
            ("What technologies do you use?", QuestionCategory.TECHNICAL),
            ("Years of Python?", QuestionCategory.NUMERIC),
            ("Have you worked with Kubernetes?", QuestionCategory.YES_NO),
            ("Why this role?", QuestionCategory.OPEN_ENDED),
            ("Salary expectations?", QuestionCategory.SALARY),
            ("Are you authorized to work?", QuestionCategory.WORK_AUTHORIZATION),
            ("Do you require sponsorship?", QuestionCategory.SPONSORSHIP),
            ("Are you willing to relocate?", QuestionCategory.RELOCATION),
            ("Are you willing to work remotely?", QuestionCategory.REMOTE),
            ("What is your race?", QuestionCategory.EEO),
            ("Have you ever been convicted of a felony?", QuestionCategory.LEGAL),
            ("xyzzy plugh?", QuestionCategory.UNKNOWN),
        ],
    )
    def test_every_category_is_reachable(
        self, label: str, expected: QuestionCategory
    ) -> None:
        assert classify_question(label) is expected

    def test_yes_no_options_make_a_field_yes_no(self) -> None:
        assert (
            classify_question("Will you relocate?", options=("Yes", "No", "Maybe"))
            is QuestionCategory.RELOCATION
        )
        assert (
            classify_question("Is this correct?", options=("Yes", "No"))
            is QuestionCategory.YES_NO
        )

    def test_checkbox_fields_are_yes_no(self) -> None:
        assert (
            classify_question(
                "Is this your current address?", field_type=FieldKind.CHECKBOX
            )
            is QuestionCategory.YES_NO
        )

    def test_textarea_fields_are_open_ended(self) -> None:
        assert (
            classify_question("Tell us about yourself.", field_type=FieldKind.TEXTAREA)
            is QuestionCategory.OPEN_ENDED
        )


class TestEeoClassification:
    @pytest.mark.parametrize(
        "label",
        [
            "What is your race?",
            "What is your ethnicity?",
            "What is your religion?",
            "What is your gender?",
            "What is your sex?",
            "What is your age?",
            "How old are you?",
            "Are you over 40?",
            "What is your date of birth?",
            "Do you have a disability?",
            "Are you a veteran?",
            "What is your marital status?",
            "What is your sexual orientation?",
            "What is your nationality?",
            "What is your native language?",
            "Are you pregnant?",
        ],
    )
    def test_demographic_questions_are_eeo(self, label: str) -> None:
        assert classify_question(label) is QuestionCategory.EEO

    def test_demographic_prose_is_eeo_even_without_a_keyword(self) -> None:
        assert classify_question("Are you black?") is QuestionCategory.EEO

    def test_technical_terms_are_not_demographic(self) -> None:
        assert (
            classify_question("What is your technical background?")
            is QuestionCategory.TECHNICAL
        )


class TestApplicationQuestion:
    def test_defaults(self) -> None:
        question = ApplicationQuestion(id="q1", label="First name?")
        assert question.category is QuestionCategory.UNKNOWN
        assert question.required is False
        assert question.options == ()
        assert question.field_type is FieldKind.UNKNOWN

    def test_a_form_field_becomes_a_question(self) -> None:
        field = ApplicationField(
            field_id="f1",
            label="Have you worked with Kubernetes?",
            kind=FieldKind.RADIO,
            required=True,
            options=("Yes", "No"),
        )
        question = question_from_field(field)
        assert question.id == "f1"
        assert question.label == "Have you worked with Kubernetes?"
        assert question.category is QuestionCategory.YES_NO
        assert question.required is True
        assert question.options == ("Yes", "No")
        assert question.field_type is FieldKind.RADIO


class TestLlmFallback:
    async def test_an_unknown_question_uses_the_classification_model_role(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="classification").returns(
            {"category": "open_ended", "confidence": 0.9}
        )
        classifier = QuestionClassifier(
            fake_llm,
            ClassificationPrompt(
                content="classify",
                output_schema={"type": "object"},
                version_label="answer_classification@v1",
            ),
        )
        question = ApplicationQuestion(id="q1", label="xyzzy plugh?")
        classified = await classifier.classify(question)
        assert classified.category is QuestionCategory.OPEN_ENDED
        calls = fake_llm.calls_for("classification")
        assert len(calls) == 1
        assert calls[0].prompt_version == "answer_classification@v1"
        assert "xyzzy plugh?" in calls[0].rendered

    async def test_a_deterministic_match_never_calls_the_llm(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        classifier = QuestionClassifier(
            fake_llm,
            ClassificationPrompt(
                content="classify",
                output_schema={"type": "object"},
                version_label="answer_classification@v1",
            ),
        )
        question = ApplicationQuestion(id="q1", label="First name?")
        classified = await classifier.classify(question)
        assert classified.category is QuestionCategory.PERSONAL
        assert fake_llm.call_count == 0

    async def test_an_unknown_llm_category_stays_unknown(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="classification").returns(
            {"category": "demographic", "confidence": 0.9}
        )
        classifier = QuestionClassifier(
            fake_llm,
            ClassificationPrompt(
                content="classify",
                output_schema={"type": "object"},
                version_label="answer_classification@v1",
            ),
        )
        classified = await classifier.classify(
            ApplicationQuestion(id="q1", label="xyzzy plugh?")
        )
        assert classified.category is QuestionCategory.UNKNOWN

    async def test_an_unparsable_llm_response_is_a_transient_error(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="classification").returns("not json at all")
        classifier = QuestionClassifier(
            fake_llm,
            ClassificationPrompt(
                content="classify",
                output_schema={"type": "object"},
                version_label="answer_classification@v1",
            ),
        )
        with pytest.raises(TransientError):
            await classifier.classify(
                ApplicationQuestion(id="q1", label="xyzzy plugh?")
            )

    async def test_the_versioned_classification_prompt_loads(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        from app.prompts.registry import get_prompt

        prompt = get_prompt("answer_classification")
        assert prompt.version_label == "answer_classification@v1"
        fake_llm.when(purpose="classification").returns(
            {"category": "numeric", "confidence": 0.8}
        )
        classifier = QuestionClassifier(
            fake_llm,
            ClassificationPrompt(
                content=prompt.content,
                output_schema=prompt.output_schema,
                version_label=prompt.version_label,
            ),
        )
        classified = await classifier.classify(
            ApplicationQuestion(id="q1", label="xyzzy plugh?")
        )
        assert classified.category is QuestionCategory.NUMERIC


class TestCostCascade:
    """The documented cascade is deterministic rules → cache → model.

    The deterministic rules are free, the cache makes a repeated question
    free, and the model is paid only for a genuinely ambiguous question it
    has not seen before.
    """

    async def test_a_repeated_unknown_question_pays_the_model_once(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        fake_llm.when(purpose="classification").returns({"category": "open_ended"})
        classifier = _classifier(fake_llm)

        first = await classifier.classify(
            ApplicationQuestion(id="q1", label="xyzzy plugh?")
        )
        second = await classifier.classify(
            ApplicationQuestion(id="q1", label="xyzzy plugh?")
        )

        assert first.category is QuestionCategory.OPEN_ENDED
        assert second.category is QuestionCategory.OPEN_ENDED
        assert len(fake_llm.calls_for("classification")) == 1

    async def test_a_repeated_unknown_keeps_the_fail_closed_verdict_without_a_second_call(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """A question the model cannot name is UNKNOWN, and UNKNOWN is cached:
        paying again to relearn the same ambiguity would be waste, not
        caution."""
        fake_llm.when(purpose="classification").returns({"category": "demographic"})
        classifier = _classifier(fake_llm)

        first = await classifier.classify(
            ApplicationQuestion(id="q1", label="xyzzy plugh?")
        )
        second = await classifier.classify(
            ApplicationQuestion(id="q1", label="xyzzy plugh?")
        )

        assert first.category is QuestionCategory.UNKNOWN
        assert second.category is QuestionCategory.UNKNOWN
        assert len(fake_llm.calls_for("classification")) == 1

    async def test_a_deterministic_rule_is_cached_too(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        classifier = _classifier(fake_llm)

        first = await classifier.classify(
            ApplicationQuestion(id="q1", label="First name?")
        )
        second = await classifier.classify(
            ApplicationQuestion(id="q2", label="First name?")
        )

        assert first.category is QuestionCategory.PERSONAL
        assert second.category is QuestionCategory.PERSONAL
        assert fake_llm.call_count == 0

    async def test_the_cache_is_keyed_by_the_whole_question_not_only_the_label(
        self, fake_llm: FakeLLMProvider
    ) -> None:
        """The same wording with different options or a different control kind
        is a different question, and must be decided on its own."""
        fake_llm.when(purpose="classification").returns({"category": "open_ended"})
        classifier = _classifier(fake_llm)

        await classifier.classify(ApplicationQuestion(id="q1", label="xyzzy plugh?"))
        await classifier.classify(
            ApplicationQuestion(id="q1", label="xyzzy plugh?", options=("Maybe",))
        )

        assert len(fake_llm.calls_for("classification")) == 2
