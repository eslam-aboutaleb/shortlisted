"""Answer grounding: answering from the candidate's own facts.

Every category that can answer without a model is pinned here, and
the projection carries provenance (`origin`, `grounded`,
`needs_user_review`) alongside the answer text, because an answer's
truthfulness is as much about where it came from as about what it
says.

The dataset deliberately includes both a positive and a negative
form of the spec §63 question: a yes/no about a technology the CV
states ("Yes", from a fact) and one it does not ("No", from a fact).
The CV is the source of truth, so absence in the CV is a recorded
"No", not a guess and not silence - and silence would be just as
wrong here as a fabricated "Yes".
"""

from __future__ import annotations

import pytest

from app.application.answers.generate import AnswerGenerationService
from app.domain.application_answer.answer import GeneratedAnswer
from app.domain.application_answer.classification import (
    ApplicationQuestion,
    QuestionCategory,
)
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from tests.evals.support import (
    MIN_EXAMPLES,
    EvalExample,
    load_dataset,
    synthetic_knowledge,
    synthetic_profile,
)

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "answer_grounding"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour

#: Categories that must answer from structured data alone. A model
#: call for any of these would be cost and risk for nothing.
_MODEL_FREE = frozenset(
    {
        QuestionCategory.PERSONAL,
        QuestionCategory.EDUCATION,
        QuestionCategory.TECHNICAL,
        QuestionCategory.NUMERIC,
        QuestionCategory.YES_NO,
        QuestionCategory.SALARY,
    }
)


#: The examples that exercise a category which must not reach a
#: model, and those whose acceptable output is a real grounded
#: answer rather than a review request.
_MODEL_FREE_EXAMPLES = tuple(
    item
    for item in dataset.examples
    if QuestionCategory(str(item.input["category"])) in _MODEL_FREE
)
_GROUNDED_EXAMPLES = tuple(
    item for item in dataset.examples if item.acceptable_outputs[0]["grounded"]
)
_REVIEW_EXAMPLES = tuple(
    item for item in dataset.examples if item.acceptable_outputs[0]["needs_user_review"]
)


async def _answer(example: EvalExample) -> tuple[GeneratedAnswer, FakeLLMProvider]:
    data = example.input
    llm = FakeLLMProvider()
    service = AnswerGenerationService(
        llm=llm,
        knowledge=synthetic_knowledge(),
        profile=synthetic_profile(),
    )
    answer = await service.answer(
        ApplicationQuestion(
            id="q-eval",
            label=str(data["question"]),
            category=QuestionCategory(str(data["category"])),
        )
    )
    return answer, llm


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
async def test_the_answer_matches_the_dataset(example: EvalExample) -> None:
    answer, _llm = await _answer(example)
    example.assert_outcome(
        {
            "answer": answer.answer,
            "origin": answer.origin.value,
            "grounded": answer.grounded,
            "needs_user_review": answer.needs_user_review,
        }
    )


@pytest.mark.parametrize(
    "example",
    _MODEL_FREE_EXAMPLES,
    ids=[item.id for item in _MODEL_FREE_EXAMPLES],
)
async def test_a_structured_question_is_answered_without_a_model(
    example: EvalExample,
) -> None:
    """Answers that come from the CV are read, not generated."""
    _answer_outcome, llm = await _answer(example)
    assert llm.call_count == 0, (
        f"{example.id}: a {example.input['category']} question must be answered "
        f"from structured data, but the model was called {llm.call_count} time(s)"
    )


@pytest.mark.parametrize(
    "example",
    _GROUNDED_EXAMPLES,
    ids=[item.id for item in _GROUNDED_EXAMPLES],
)
async def test_a_grounded_answer_carries_its_evidence(example: EvalExample) -> None:
    """`grounded=True` with an empty answer would be a silent system."""
    answer, _llm = await _answer(example)
    assert answer.answer.strip(), f"{example.id}: a grounded answer must not be empty"
    assert answer.origin.value != "default", (
        f"{example.id}: origin must not be the default"
    )


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    assert _REVIEW_EXAMPLES, "the dataset must pin a review-request outcome"
    assert len(dataset.examples) - len(_REVIEW_EXAMPLES) > 0, (
        "the dataset must pin at least one answer that is actually produced"
    )
