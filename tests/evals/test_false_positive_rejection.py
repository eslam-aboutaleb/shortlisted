"""False-positive rejection: the rule filter and the final ranking.

A false positive is the failure that costs the candidate an
interview: a posting that should never have reached the top of the
list did. The dataset drives the real cascade end to end - the
deterministic rule filter, the analysis, and `JobRanker` - and
asserts the decisive property, which is `ranked`: a rejected
posting is **absent** from the ranking, not ranked last.

The embedding pre-screen is injected at a threshold of -1.0 so the
projection pins the filter and the ranking rather than a
hash-derived vector; with the pre-screen disabled the only two
outcomes are "the rule filter short-circuited" and "the model
analysed the posting", which is what this behaviour is about.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.application.matching.cascade import FitScoringCascade
from app.application.matching.fit_analysis import FitAnalysisAgent
from app.application.matching.ranking import JobRanker
from app.domain.common.clock import FrozenClock, SeededRandomSource
from app.domain.job_search.preferences import SearchPreferences
from app.infrastructure.llm.fakes.fake_llm import FakeEmbeddingProvider, FakeLLMProvider
from tests.evals.support import (
    EVAL_CANDIDATE_ID,
    EVAL_NOW,
    MIN_EXAMPLES,
    EvalExample,
    ScriptedRetriever,
    load_dataset,
    synthetic_facts,
    synthetic_job,
)

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]

BEHAVIOUR = "false_positive_rejection"
dataset = load_dataset(BEHAVIOUR)
loaded_behaviour = dataset.behaviour

#: Every posting is dated inside the freshness window so freshness
#: is not what makes a posting rankable or not.
POSTED_AT = EVAL_NOW - timedelta(days=5)


async def _run(example: EvalExample) -> tuple[dict[str, object], FakeLLMProvider]:
    data = example.input
    llm = FakeLLMProvider()
    llm.when(purpose="job_matching").returns(dict(data["analysis"]))
    agent = FitAnalysisAgent(llm, ScriptedRetriever(), candidate_id=EVAL_CANDIDATE_ID)
    cascade = FitScoringCascade(
        analyzer=agent,
        embeddings=FakeEmbeddingProvider(),
        candidate_id=EVAL_CANDIDATE_ID,
        facts=synthetic_facts(),
        clock=FrozenClock(EVAL_NOW),
        similarity_threshold=-1.0,
    )
    job = synthetic_job(
        title=data["title"],
        description=data["description"],
        requirements=tuple(data["requirements"]),
        skills=tuple(data["technologies"]),
        posted_at=POSTED_AT,
        job_id=f"job-{example.id}",
    )
    preferences = SearchPreferences(technologies=tuple(data["technologies"]))
    fit = await cascade.analyze(job, preferences=preferences)
    ranker = JobRanker(
        clock=FrozenClock(EVAL_NOW),
        random_source=SeededRandomSource(seed=1234),
        candidate_id=EVAL_CANDIDATE_ID,
    )
    ranked = await ranker.rank(jobs=[job], fits={job.id: fit}, preferences=preferences)
    outcome = {
        "fit_score": fit.fit_score,
        "is_acceptable": fit.is_acceptable,
        "hard_failures": list(fit.hard_failures),
        "ranked": job.id in {entry.job.id for entry in ranked},
    }
    return outcome, llm


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
async def test_the_cascade_and_ranking_match_the_dataset(example: EvalExample) -> None:
    outcome, _llm = await _run(example)
    example.assert_outcome(outcome)


@pytest.mark.parametrize(
    "example",
    dataset.examples,
    ids=[example.id for example in dataset.examples],
)
async def test_the_model_is_consulted_exactly_when_the_filter_lets_it_be(
    example: EvalExample,
) -> None:
    """A hard failure is decided by code, never by the model's opinion.

    The dataset scripts an enthusiastic analysis for every
    rejection example; if the model were consulted the posting's
    fate would depend on what it said about a candidate whose CV it
    never saw.
    """
    _outcome, llm = await _run(example)
    expected = bool(example.input["expect_llm_called"])
    assert (llm.call_count > 0) is expected, (
        f"{example.id}: expected the model to "
        f"{'be' if expected else 'not be'} consulted, "
        f"but it made {llm.call_count} call(s)"
    )


def test_the_dataset_is_loaded_and_big_enough_to_be_a_suite() -> None:
    assert len(dataset.examples) >= MIN_EXAMPLES
    assert any(example.input["expect_llm_called"] for example in dataset.examples)
    assert any(not example.input["expect_llm_called"] for example in dataset.examples)
