"""The fit-scoring cascade (spec §15, §65).

The cascade is the pipeline's `JobScorer` hook. Three
stages, cheapest first:

1. **Rule filter** — a deterministic check of the
   posting's parsed requirements against the candidate
   profile. A job that fails here never reaches an
   embedding or the model.
2. **Embedding pre-screen** — the posting's semantic
   similarity to the candidate profile. An obvious
   mismatch is pruned before the model is consulted.
3. **LLM analysis** — only finalists reach the model.

Job embeddings and analyses are cached, content-hash
keyed and LRU-bounded, exactly like the embeddings
provider: a second run of the same posting is free.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from app.application.matching.cascade import (
    DEFAULT_SIMILARITY_THRESHOLD,
    FitScoringCascade,
)
from app.application.matching.fit_analysis import FitAnalysisAgent
from app.domain.candidate.career import (
    CareerFact,
    FactCategory,
    FactOrigin,
)
from app.domain.common.clock import FrozenClock
from app.domain.common.ids import CandidateId, FactId, JobId
from app.domain.job.events import JobScorer, ScoreOutcome
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.matching.fit_score import FitScore
from app.domain.matching.ports import FitScorer
from app.domain.ports import RetrievedChunk
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")
NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

#: The job text the cascade embeds: title plus description.
JOB_TEXT = "Backend Engineer Build Python services with FastAPI."


def _fact(
    title: str,
    *,
    description: str = "",
    months: int | None = None,
    category: FactCategory = FactCategory.EXPERIENCE,
) -> CareerFact:
    """A user-stated career fact (no evidence required)."""
    return CareerFact(
        id=FactId(f"fact-{title}-{category.value}"),
        candidate_id=CANDIDATE,
        category=category,
        title=title,
        description=description or None,
        months_duration=months,
        origin=FactOrigin.USER,
    )


#: The candidate: two years of Python backend experience.
BACKEND_FACT = _fact("Python Developer", description="Built Python services", months=24)
SKILL_FACT = _fact("Python", category=FactCategory.SKILL)
FACTS = (BACKEND_FACT, SKILL_FACT)

#: The candidate profile text, exactly as the cascade embeds it.
PROFILE_TEXT = "Python Developer Built Python services Python"

#: The retrieved evidence window the analyzer sees.
RETRIEVED = [
    RetrievedChunk(
        content=f"{fact.title}"
        + (f" - {fact.description}" if fact.description else ""),
        source_type="career_fact",
        source_id=str(fact.id),
        score=1.0,
    )
    for fact in FACTS
]

ANALYSIS: dict[str, Any] = {
    "fit_score": 72,
    "confidence": 0.8,
    "strengths": ["Python experience"],
    "gaps": [],
    "hard_failures": [],
    "required_match": 0.75,
    "preferred_match": 0.5,
    "explanations": ["good match"],
    "evidence_fact_ids": [],
    # The analyzer pins job_matching@v2, whose answer carries the
    # five-dimension rubric. Without it the answer is a schema
    # violation, not a score.
    "dimension_scores": [
        {
            "dimension": dimension,
            "score": 4,
            "evidence_tier": "supported",
            "evidence": [str(BACKEND_FACT.id)],
            "gaps": [],
        }
        for dimension in (
            "cv_match",
            "target_alignment",
            "compensation",
            "cultural_signals",
            "red_flags",
        )
    ],
}


class FakeRetriever:
    """A scripted `Retriever` returning fixed chunks."""

    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        self._chunks = chunks

    async def search(
        self,
        query: str,
        *,
        candidate_id: CandidateId,
        limit: int = 20,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        return list(self._chunks[:limit])


class ScriptedEmbeddings:
    """An `EmbeddingProvider` returning controlled vectors.

    Unknown texts fall back to `default`, so a test only
    names the texts whose similarity it wants to control.
    """

    #: The protocol's identity attributes. The cascade never reads them:
    #: the vectors are scripted, so there is no model to name.
    model = "scripted-embeddings"
    dimensions = 2

    def __init__(
        self,
        vectors: dict[str, list[float]] | None = None,
        *,
        default: list[float] | None = None,
    ) -> None:
        self._vectors = vectors or {}
        self._default = default
        self.document_calls: list[str] = []
        self.query_calls: list[str] = []

    async def embed_documents(
        self, texts: list[str], *, purpose: str = "embeddings"
    ) -> list[list[float]]:
        self.document_calls.extend(texts)
        return [self._vector(text) for text in texts]

    async def embed_query(
        self, text: str, *, purpose: str = "embeddings"
    ) -> list[float]:
        self.query_calls.append(text)
        return self._vector(text)

    def _vector(self, text: str) -> list[float]:
        if text in self._vectors:
            return list(self._vectors[text])
        if self._default is not None:
            return list(self._default)
        return [0.0, 0.0]


def _job(**overrides: Any) -> Job:
    """A posting the candidate is a plausible match for."""
    fields: dict[str, Any] = {
        "id": JobId("job-1"),
        "source": "test",
        "source_job_id": "ext-1",
        "title": "Backend Engineer",
        "company": "Acme",
        "company_normalized": "acme",
        "description": "Build Python services with FastAPI.",
        "requirements": ("2+ years Python required",),
        "skills": ("python", "fastapi"),
        "location": ("Berlin",),
        "fingerprint": "fp-1",
    }
    fields.update(overrides)
    return Job(**fields)


def _cascade(
    fake_llm: FakeLLMProvider,
    embeddings: ScriptedEmbeddings,
    *,
    facts: Sequence[CareerFact] = FACTS,
    threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> FitScoringCascade:
    analyzer = FitAnalysisAgent(
        fake_llm, FakeRetriever(RETRIEVED), candidate_id=CANDIDATE
    )
    return FitScoringCascade(
        analyzer=analyzer,
        embeddings=embeddings,
        candidate_id=CANDIDATE,
        facts=facts,
        clock=FrozenClock(NOW),
        similarity_threshold=threshold,
    )


def _preferences(**overrides: Any) -> SearchPreferences:
    fields: dict[str, Any] = {}
    fields.update(overrides)
    return SearchPreferences(**fields)


# ---------------------------------------------------------------------------
# Stage 1: the deterministic rule filter
# ---------------------------------------------------------------------------


async def test_a_job_failing_the_rule_filter_never_reaches_an_embedding_or_the_model(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(
        _job(requirements=("10+ years Python required",)),
        preferences=_preferences(),
    )

    # The candidate has two years; the posting demands ten.
    assert fit.fit_score == 0
    assert any("shortfall" in failure for failure in fit.hard_failures)
    # Neither an embedding nor a model call was made.
    assert fake_llm.call_count == 0
    assert embeddings.document_calls == []
    assert embeddings.query_calls == []


async def test_a_required_technology_the_candidate_lacks_is_a_hard_failure(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(
        _job(requirements=("Kubernetes required",)),
        preferences=_preferences(),
    )

    assert any("kubernetes" in failure for failure in fit.hard_failures)
    assert fake_llm.call_count == 0


async def test_a_leadership_requirement_the_candidate_lacks_is_a_hard_failure(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(
        _job(requirements=("leadership experience required",)),
        preferences=_preferences(),
    )

    assert any("leadership" in failure for failure in fit.hard_failures)


async def test_a_leadership_requirement_the_candidate_has_is_not_a_failure(
    fake_llm: FakeLLMProvider,
) -> None:
    facts = (
        *FACTS,
        _fact("Tech Lead", description="Led a team of engineers", months=12),
    )
    retrieved = [
        RetrievedChunk(
            content=f"{fact.title}"
            + (f" - {fact.description}" if fact.description else ""),
            source_type="career_fact",
            source_id=str(fact.id),
            score=1.0,
        )
        for fact in facts
    ]
    analyzer = FitAnalysisAgent(
        fake_llm, FakeRetriever(retrieved), candidate_id=CANDIDATE
    )
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = FitScoringCascade(
        analyzer=analyzer,
        embeddings=embeddings,
        candidate_id=CANDIDATE,
        facts=facts,
        clock=FrozenClock(NOW),
    )
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(
        _job(requirements=("leadership experience required",)),
        preferences=_preferences(),
    )

    assert fit.hard_failures == ()
    assert fake_llm.call_count == 1


async def test_stated_preferences_count_as_candidate_technologies(
    fake_llm: FakeLLMProvider,
) -> None:
    """The candidate states Kubernetes in their preferences.

    `SearchPreferences.technologies` is documented as "the
    candidate's technologies (for matching)", so a stated
    technology satisfies a required one in the rule filter,
    even before any skill fact verifies it.
    """
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(
        _job(requirements=("Kubernetes required",)),
        preferences=_preferences(technologies=("kubernetes",)),
    )

    assert fit.hard_failures == ()


# ---------------------------------------------------------------------------
# Stage 2: the embedding pre-screen
# ---------------------------------------------------------------------------


async def test_a_below_threshold_similarity_is_pruned_before_the_model(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings({JOB_TEXT: [0.0, 1.0]}, default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(_job(), preferences=_preferences())

    # Orthogonal vectors: an obvious mismatch, pruned.
    assert fit.fit_score == 0
    assert fit.hard_failures == ()
    assert any("threshold" in item for item in fit.explanations)
    assert fake_llm.call_count == 0


async def test_the_threshold_is_a_parameter_with_a_sensible_default(
    fake_llm: FakeLLMProvider,
) -> None:
    # A threshold of 1.0 prunes everything short of an
    # identical vector: near-miss similarity is not identity.
    embeddings = ScriptedEmbeddings({JOB_TEXT: [0.9, 0.1]}, default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings, threshold=1.0)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(_job(), preferences=_preferences())

    assert fit.fit_score == 0
    assert fake_llm.call_count == 0
    assert DEFAULT_SIMILARITY_THRESHOLD < 1.0


async def test_a_candidate_without_facts_is_pruned_before_the_model(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings, facts=())
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(_job(), preferences=_preferences())

    # No profile to match against: nothing to score semantically.
    assert fit.fit_score == 0
    assert fake_llm.call_count == 0


# ---------------------------------------------------------------------------
# Stage 3: finalists reach the model
# ---------------------------------------------------------------------------


async def test_a_finalist_reaches_the_model_exactly_once(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(_job(), preferences=_preferences())

    assert fake_llm.call_count == 1
    assert isinstance(fit, FitScore)
    assert fit.fit_score == 72
    assert fit.strengths == ("Python experience",)
    assert fit.hard_failures == ()


async def test_a_requirement_stated_only_in_the_posting_is_a_hard_failure(
    fake_llm: FakeLLMProvider,
) -> None:
    """The requirement the posting states, not the one a UI typed.

    `normalize_raw_job` now populates `Job.requirements` from the
    description's requirement sentences, so the deterministic guard
    fires on a posting that states "5+ years of Python required" and
    the posting never reaches an embedding or the model — which is what
    made the guard dead code while normalization left the field empty.

    The requirements below are exactly what normalization extracts from
    that sentence.
    """
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(
        _job(requirements=("5+ years of Python required",)),
        preferences=_preferences(),
    )

    assert fit.fit_score == 0
    assert any("shortfall" in failure for failure in fit.hard_failures)
    assert fake_llm.call_count == 0
    assert embeddings.document_calls == []
    assert embeddings.query_calls == []


async def test_a_required_technology_stated_only_in_the_posting_is_a_hard_failure(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(
        _job(requirements=("Kubernetes required",), skills=()),
        preferences=_preferences(),
    )

    assert any("kubernetes" in failure for failure in fit.hard_failures)
    assert fake_llm.call_count == 0


async def test_a_posting_that_states_no_requirement_is_not_vetoed(
    fake_llm: FakeLLMProvider,
) -> None:
    """Nothing stated is not a requirement unmet.

    A listing whose description says nothing about years or
    technologies must not be dropped at stage 1: the guard has nothing
    to enforce, so the posting proceeds to the embedding and the model.
    """
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    fit = await cascade.analyze(
        _job(requirements=(), preferred_requirements=(), description="Join us."),
        preferences=_preferences(),
    )

    assert fit.hard_failures == ()
    assert fake_llm.call_count == 1


# ---------------------------------------------------------------------------
# Caching: content-hash keyed, LRU-bounded
# ---------------------------------------------------------------------------


async def test_the_same_posting_content_is_analyzed_once(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    first = await cascade.analyze(_job(), preferences=_preferences())
    # The same posting content under a different id and fingerprint.
    second = await cascade.analyze(
        _job(id=JobId("job-2"), source_job_id="ext-2", fingerprint="fp-2"),
        preferences=_preferences(),
    )

    assert fake_llm.call_count == 1
    assert embeddings.query_calls == [JOB_TEXT]
    assert first == second


async def test_the_candidate_profile_is_embedded_once(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    await cascade.analyze(_job(), preferences=_preferences())
    await cascade.analyze(
        _job(id=JobId("job-2"), title="Data Engineer", fingerprint="fp-2"),
        preferences=_preferences(),
    )

    # The profile is embedded once and reused for every posting.
    assert embeddings.document_calls == [PROFILE_TEXT]


async def test_a_changed_preference_profile_is_reanalyzed(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    await cascade.analyze(_job(), preferences=_preferences())
    # A different stated technology set is a different profile.
    await cascade.analyze(_job(), preferences=_preferences(technologies=("go",)))

    assert fake_llm.call_count == 2


# ---------------------------------------------------------------------------
# The pipeline hook
# ---------------------------------------------------------------------------


async def test_score_projects_onto_the_pipeline_outcome(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    outcome = await cascade.score(_job(), preferences=_preferences())

    assert isinstance(outcome, ScoreOutcome)
    assert outcome.score == 72
    assert outcome.details["fit_score"] == 72
    assert outcome.details["strengths"] == ["Python experience"]


async def test_a_vetoed_posting_scores_zero_through_the_hook(
    fake_llm: FakeLLMProvider,
) -> None:
    embeddings = ScriptedEmbeddings(default=[1.0, 0.0])
    cascade = _cascade(fake_llm, embeddings)
    fake_llm.when(purpose="job_matching").returns(dict(ANALYSIS))

    outcome = await cascade.score(
        _job(requirements=("10+ years Python required",)),
        preferences=_preferences(),
    )

    assert outcome.score == 0
    assert outcome.details["hard_failures"]


def test_the_cascade_satisfies_the_pipeline_scorer_protocols(
    fake_llm: FakeLLMProvider,
) -> None:
    cascade = _cascade(fake_llm, ScriptedEmbeddings(default=[1.0, 0.0]))
    assert isinstance(cascade, JobScorer)
    assert isinstance(cascade, FitScorer)


async def test_repeated_analysis_is_deterministic() -> None:
    """Two cascades over the same inputs agree exactly."""
    first_llm = FakeLLMProvider()
    second_llm = FakeLLMProvider()
    for llm in (first_llm, second_llm):
        llm.when(purpose="job_matching").returns(dict(ANALYSIS))
    first = _cascade(first_llm, ScriptedEmbeddings(default=[1.0, 0.0]))
    second = _cascade(second_llm, ScriptedEmbeddings(default=[1.0, 0.0]))

    left = await first.analyze(_job(), preferences=_preferences())
    right = await second.analyze(_job(), preferences=_preferences())

    assert left == right
