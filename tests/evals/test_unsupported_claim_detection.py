"""Unsupported-claim detection: the truthfulness validator.

The validator is the answer pipeline's security boundary, so it is
pinned on both of its verdicts. The block examples prove it refuses
a technology, a certification, an invented metric, a fabricated
employer and a number the CV contradicts. The pass examples prove
it is discriminating rather than mute: without them, a validator
that returned BLOCK unconditionally would pass every block case.
"""

from __future__ import annotations

import pytest

from app.application.answers.validate import TruthfulnessReport, TruthfulnessValidator
from app.domain.application_answer.answer import GeneratedAnswer
from app.domain.application_answer.classification import QuestionCategory
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from tests.evals.support import (
    MIN_EXAMPLES,
    EvalExample,
    load_dataset,
    synthetic_knowledge,
)

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "unsupported_claim_detection"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour


#: Examples whose acceptable outcome is a PASS. They are what
#: stop a validator that blocks unconditionally from passing every
#: block example.
_PASSING_EXAMPLES = tuple(
    item
    for item in dataset.examples
    if any(output["verdict"] == "pass" for output in item.acceptable_outputs)
)


async def _report(example: EvalExample) -> TruthfulnessReport:
    data = example.input
    llm = FakeLLMProvider()
    llm.when(purpose="validation").returns({"claims": list(data["claims"])})
    validator = TruthfulnessValidator(llm, synthetic_knowledge())
    # The answer cites evidence it never used. The validator must
    # re-derive the mapping from the knowledge base, not trust it.
    report = await validator.validate(
        GeneratedAnswer(
            question_id="q-eval",
            question=str(data["answer"]),
            category=QuestionCategory.OPEN_ENDED,
            answer=str(data["answer"]),
            grounded=True,
            evidence_ids=("fact-backend",),
        )
    )
    return report


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
async def test_the_verdict_matches_the_dataset(example: EvalExample) -> None:
    report = await _report(example)
    example.assert_outcome(
        {
            "verdict": report.verdict.value,
            "unsupported_claims": list(report.unsupported_claims),
        }
    )


@pytest.mark.parametrize(
    "example",
    _PASSING_EXAMPLES,
    ids=[item.id for item in _PASSING_EXAMPLES],
)
async def test_a_passing_answer_is_grounded_in_named_evidence(
    example: EvalExample,
) -> None:
    """A PASS is not a vacuous pass.

    An empty evidence tuple on a non-empty answer would mean the
    validator found nothing to map and waved the answer through, so
    the positive half asserts the evidence was actually located.
    """
    report = await _report(example)
    assert report.verdict.value == "pass"
    assert report.unsupported_claims == ()
    assert report.evidence, "a passing answer must name the facts that support it"
    assert all(report.claims), "every claim must be mapped, not merely tolerated"


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    verdicts = {
        output["verdict"]
        for example in dataset.examples
        for output in example.acceptable_outputs
    }
    assert verdicts == {"pass", "block"}, "the dataset must pin both verdicts"
