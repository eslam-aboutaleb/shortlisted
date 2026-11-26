"""The review loop: an answer judged, revised, and re-validated.

The loop is the only place an answer is rewritten after it was generated, and
it is default-off, so it is pinned here rather than assumed. Every call it
makes is scripted: the dataset's `steps` are the conversation the loop has
with the gateway, one judgment per step, in the order the loop makes them.

What each step feeds the loop:

* `score` and `revised_answer` - the two fields the loop reads. The rest of a
  judgment is the agent's business and is pinned in the unit suite.
* `claims` - what the deterministic validator's model step answers with after
  a revision. Entry *i* is consumed only when step *i*'s score is below the
  threshold and the budget allows a revision; a step that clears the threshold
  never triggers a validator call, so its entry is never read.

The projection is what a human reviewer sees: the outcome the loop ended on,
which text they are reading, whether the answer is flagged for them, and how
many judgments it cost. The synthetic candidate has no Kubernetes experience,
which is what makes "the revision named Kubernetes" a case the validator can
prove rather than a case it must be told about.
"""

from __future__ import annotations

import pytest

from app.agents.reviewer import ReviewerAgent
from app.application.answers.review import ReviewLoop
from app.application.answers.validate import TruthfulnessValidator
from app.domain.application_answer.answer import GeneratedAnswer
from app.domain.application_answer.classification import QuestionCategory
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from tests.evals.support import (
    MIN_EXAMPLES,
    EvalExample,
    load_dataset,
    synthetic_facts,
    synthetic_knowledge,
)

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "answer_review"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour

DEFAULT_MAX_REVISIONS = 3

#: Examples whose loop was never constructed: the flag-off default.
_DISABLED_EXAMPLES = tuple(
    item for item in dataset.examples if not item.input.get("enabled", True)
)

#: Every outcome the loop can end on. Pinned so a new terminal state has to be
#: decided on here rather than discovered on a dashboard.
_ALL_OUTCOMES = {
    "accepted",
    "revised",
    "failed_truthfulness",
    "exhausted",
    "disabled",
}


async def _review(
    example: EvalExample,
) -> tuple[ReviewLoop, GeneratedAnswer, FakeLLMProvider]:
    """Run the example's scripted conversation through the real loop."""
    data = example.input
    llm = FakeLLMProvider()
    for step in data["steps"]:
        llm.when(purpose="reviewer", prompt_version="reviewer@v1").then(
            {
                "score": step["score"],
                "claims": [],
                "revised_answer": step["revised_answer"],
                "iterations": 1,
            }
        )
        llm.when(purpose="validation", prompt_version="validation@v1").then(
            {"claims": list(step["claims"])}
        )
    knowledge = synthetic_knowledge()
    loop = ReviewLoop(
        ReviewerAgent(llm),
        TruthfulnessValidator(llm, knowledge),
        enabled=bool(data.get("enabled", True)),
        max_revisions=int(data.get("max_revisions", DEFAULT_MAX_REVISIONS)),
    )
    answer = GeneratedAnswer(
        question_id="q-eval",
        question=str(data["question"]),
        category=QuestionCategory.OPEN_ENDED,
        answer=str(data["draft_answer"]),
        grounded=True,
        evidence_ids=tuple(str(fact.id) for fact in synthetic_facts()),
    )
    return loop, answer, llm


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
async def test_the_review_matches_the_dataset(example: EvalExample) -> None:
    loop, answer, _llm = await _review(example)
    result = await loop.review(answer, synthetic_facts())
    example.assert_outcome(
        {
            "outcome": result.outcome.value,
            "answer": result.answer.answer,
            "needs_user_review": result.answer.needs_user_review,
            "iterations": result.iterations,
        }
    )


@pytest.mark.parametrize(
    "example",
    _DISABLED_EXAMPLES,
    ids=[item.id for item in _DISABLED_EXAMPLES],
)
async def test_a_disabled_loop_costs_nothing(example: EvalExample) -> None:
    """The default path, measured.

    The reviewer is opt-in because it is cost and latency per open-ended
    answer. A loop that was constructed for a disabled flag - or that made one
    exploratory call before checking - would charge for a feature nobody
    switched on, so the count is asserted rather than inferred.
    """
    loop, answer, llm = await _review(example)
    result = await loop.review(answer, synthetic_facts())
    assert llm.call_count == 0, (
        f"{example.id}: a disabled loop must not touch the gateway, "
        f"but it made {llm.call_count} call(s)"
    )
    assert result.outcome.value == "disabled"


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    pinned = {
        output["outcome"]
        for example in dataset.examples
        for output in example.acceptable_outputs
    }
    assert pinned == _ALL_OUTCOMES, (
        f"the dataset must pin every terminal outcome; missing={sorted(_ALL_OUTCOMES - pinned)}"
    )
