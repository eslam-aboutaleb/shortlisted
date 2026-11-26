"""The fit-analysis agent (spec §15, §65).

The agent is the cascade's LLM stage. It retrieves the
candidate's relevant career facts — never the whole CV —
scores one posting against them, and maps the structured
response onto the domain `FitScore`.

The rules the tests pin down:

* **Evidence-bounded context**: the prompt carries only
  the retrieved facts, the job context and the output
  schema. A fact that was not retrieved must not reach
  the model.
* **Unsupported claims are absent**: a strength no
  retrieved fact supports, or an evidence id that was
  never retrieved, is dropped and flagged — never
  presented as a fit signal.
* **A schema violation triggers regeneration** on the
  same provider, never a provider fallback (eng.
  spec §22).
* **The rubric the prompt asks for is the rubric that
  arrives.** The agent pins `job_matching@v2`, which asks
  for the five dimensions; an answer that omits one,
  scores it outside [1, 5] or names an unknown tier is a
  schema violation — regenerated once, then refused.
* **A tier is a ceiling over the evidence a dimension
  cites.** `supported` asserts a conclusion traces to
  evidence, so it is cross-checked: a dimension citing a
  career fact the retriever never returned, or a quote
  the posting does not contain, is reported at the tier
  those citations support — and the tier-derived
  confidence falls with it.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.application.matching.fit_analysis import (
    DIMENSION_PROMPT_VERSION,
    UNSUPPORTED_CLAIM_PENALTY,
    FitAnalysis,
    FitAnalysisAgent,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.job.job import Job, JobId
from app.domain.matching.fit_score import (
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    EVIDENCE_PARTIAL,
    EVIDENCE_SUPPORTED,
    EVIDENCE_UNKNOWN,
    SCORING_DIMENSIONS,
    DimensionScore,
    FitScore,
)
from app.domain.ports import RetrievedChunk
from app.prompts.registry import get_prompt

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")

#: A fact the retriever returns.
RETRIEVED_FACT = RetrievedChunk(
    content="Senior Backend Engineer @ Acme - Python and FastAPI, 5 years",
    source_type="career_fact",
    source_id="fact-1",
    score=0.9,
)
#: A fact the candidate has, but which was not retrieved.
UNRETRIEVED_FACT = RetrievedChunk(
    content="Machine Learning Researcher @ Lab - TensorFlow",
    source_type="career_fact",
    source_id="fact-2",
    score=0.4,
)

#: A requirement the posting states verbatim, so a quote of it is one a
#: reviewer can find in the posting.
POSTING_QUOTE = "5+ years Python required"
#: A paraphrase of the posting: neither a fact id nor a quote of it.
PARAPHRASED_QUOTE = "the posting asks for Python"

#: The five dimensions of the v2 rubric, each supported and each
#: citing the one retrieved fact. A fully evidenced rubric maps to
#: `CONFIDENCE_HIGH`, so a stated confidence under it stands.
SUPPORTED_RUBRIC: list[dict[str, Any]] = [
    {
        "dimension": "cv_match",
        "score": 4,
        "evidence_tier": "supported",
        "evidence": ["fact-1"],
        "gaps": [],
    },
    {
        "dimension": "target_alignment",
        "score": 3,
        "evidence_tier": "supported",
        "evidence": ["fact-1"],
        "gaps": [],
    },
    {
        "dimension": "compensation",
        "score": 3,
        "evidence_tier": "supported",
        "evidence": ["fact-1"],
        "gaps": [],
    },
    {
        "dimension": "cultural_signals",
        "score": 4,
        "evidence_tier": "supported",
        "evidence": ["fact-1"],
        "gaps": [],
    },
    {
        "dimension": "red_flags",
        "score": 5,
        "evidence_tier": "supported",
        "evidence": ["fact-1"],
        "gaps": [],
    },
]

#: The same rubric with every tier represented, so the mapping is
#: pinned per dimension rather than only for the easy case.
#: `cv_match` cites a fact the retriever returned *and* a paraphrase
#: of the posting, which is neither a fact id nor a quote of it: under
#: the citation ceiling that dimension is reported `partial`, not
#: `supported`.
MIXED_RUBRIC: list[dict[str, Any]] = [
    {
        "dimension": "cv_match",
        "score": 4,
        "evidence_tier": "supported",
        "evidence": ["fact-1", PARAPHRASED_QUOTE],
        "gaps": [],
    },
    {
        "dimension": "target_alignment",
        "score": 3,
        "evidence_tier": "partial",
        "evidence": ["fact-1"],
        "gaps": ["the posting does not state its work model"],
    },
    {
        "dimension": "compensation",
        "score": 2,
        "evidence_tier": "unknown",
        "evidence": [],
        "gaps": [
            "the posting states no compensation",
            "the career facts state no expectation",
        ],
    },
    {
        "dimension": "cultural_signals",
        "score": 4,
        "evidence_tier": "partial",
        "evidence": ["fact-1"],
        "gaps": ["company growth is not stated"],
    },
    {
        "dimension": "red_flags",
        "score": 5,
        "evidence_tier": "supported",
        "evidence": ["fact-1"],
        "gaps": [],
    },
]

VALID_ANALYSIS: dict[str, Any] = {
    "fit_score": 72,
    "confidence": 0.81,
    "strengths": ["Python backend experience"],
    "gaps": ["Kubernetes"],
    "hard_failures": [],
    "required_match": 0.75,
    "preferred_match": 0.5,
    "explanations": ["7 of 9 required skills present"],
    "evidence_fact_ids": ["fact-1"],
    "dimension_scores": [dict(dimension) for dimension in SUPPORTED_RUBRIC],
}


def _without_rubric(analysis: dict[str, Any]) -> dict[str, Any]:
    """The same answer as a v1-shaped one: no rubric at all."""
    return {key: value for key, value in analysis.items() if key != "dimension_scores"}


class FakeRetriever:
    """A scripted `Retriever` returning fixed chunks."""

    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        self._chunks = chunks
        self.queries: list[str] = []
        self.candidate_ids: list[CandidateId] = []
        self.limits: list[int] = []

    async def search(
        self,
        query: str,
        *,
        candidate_id: CandidateId,
        limit: int = 20,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        self.queries.append(query)
        self.candidate_ids.append(candidate_id)
        self.limits.append(limit)
        return list(self._chunks[:limit])


def _job(**overrides: Any) -> Job:
    """A posting with a Python requirement and a Kubernetes preference."""
    fields: dict[str, Any] = {
        "id": JobId("job-1"),
        "source": "test",
        "source_job_id": "ext-1",
        "title": "Backend Engineer",
        "company": "Acme",
        "company_normalized": "acme",
        "description": "Build Python services with FastAPI.",
        "requirements": ("5+ years Python required",),
        "preferred_requirements": ("Kubernetes preferred",),
        "skills": ("python", "fastapi"),
        "location": ("Berlin",),
        "fingerprint": "fp-1",
    }
    fields.update(overrides)
    return Job(**fields)


def _agent(
    fake_llm: Any,
    chunks: list[RetrievedChunk],
    *,
    candidate_id: CandidateId = CANDIDATE,
) -> tuple[FitAnalysisAgent, FakeRetriever]:
    retriever = FakeRetriever(chunks)
    return FitAnalysisAgent(fake_llm, retriever, candidate_id=candidate_id), retriever


def _rubric_with(**overrides: Any) -> list[dict[str, Any]]:
    """The fully supported rubric, with `overrides` applied to one dimension.

    The default is the rubric that holds up: every dimension cites the
    one fact the retriever returned. A test names the dimension it
    breaks, so the rest of the rubric stays honest and the change in the
    outcome is the change under test.
    """
    dimension = overrides.pop("dimension", "cv_match")
    rubric = [dict(item) for item in SUPPORTED_RUBRIC]
    for index, item in enumerate(rubric):
        if item["dimension"] == dimension:
            rubric[index] = dict(item, **overrides)
    return rubric


def _dimension(score: FitScore, dimension: str) -> DimensionScore:
    """One dimension of a reported rubric, so a test can name it."""
    for entry in score.dimension_scores:
        if entry.dimension == dimension:
            return entry
    raise AssertionError(f"the rubric carries no {dimension} dimension")


# ---------------------------------------------------------------------------
# Prompt shape: evidence-bounded context
# ---------------------------------------------------------------------------


async def test_prompt_contains_only_retrieved_facts_job_context_and_schema(
    fake_llm: Any,
) -> None:
    agent, retriever = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))

    await agent.analyze(_job())

    assert len(fake_llm.calls) == 1
    call = fake_llm.calls[0]
    assert call.purpose == "job_matching"
    assert call.prompt_version == "job_matching@v2"
    rendered = call.rendered
    # The retrieved career fact is in the prompt...
    assert RETRIEVED_FACT.content in rendered
    # ...the job context is...
    assert "Job title: Backend Engineer" in rendered
    assert "Acme" in rendered
    assert "Build Python services with FastAPI." in rendered
    assert "5+ years Python required" in rendered
    assert "Kubernetes preferred" in rendered
    # ...and the output schema is.
    assert "additionalProperties" in rendered
    assert '"fit_score"' in rendered
    # A fact that was not retrieved must not reach the model.
    assert UNRETRIEVED_FACT.content not in rendered
    # Retrieval was queried with the job, for the right candidate.
    assert retriever.candidate_ids == [CANDIDATE]
    assert "Build Python services" in retriever.queries[0]


async def test_retrieval_uses_the_job_description_as_query(
    fake_llm: Any,
) -> None:
    agent, retriever = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))

    await agent.analyze(_job(description="Kubernetes platform engineer"))

    assert "Kubernetes platform engineer" in retriever.queries[0]


# ---------------------------------------------------------------------------
# Mapping onto the domain FitScore
# ---------------------------------------------------------------------------


async def test_response_maps_onto_the_domain_fit_score(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    assert isinstance(score, FitScore)
    assert score.fit_score == 72
    assert score.confidence == 0.81
    assert score.strengths == ("Python backend experience",)
    assert score.gaps == ("Kubernetes",)
    assert score.hard_failures == ()
    assert score.required_match == 0.75
    assert score.preferred_match == 0.5
    assert score.explanations == ("7 of 9 required skills present",)
    assert score.evidence_fact_ids == ("fact-1",)


# ---------------------------------------------------------------------------
# Schema violations: regeneration, never fallback
# ---------------------------------------------------------------------------


async def test_out_of_range_score_triggers_regeneration(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    invalid = dict(VALID_ANALYSIS, fit_score=150)
    fake_llm.when(purpose="job_matching").then(invalid)
    fake_llm.when(purpose="job_matching").then(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    # The violation was regenerated on the same provider, not fallen back.
    assert fake_llm.call_count == 2
    assert all(call.purpose == "job_matching" for call in fake_llm.calls)
    assert score.fit_score == 72


async def test_missing_required_key_triggers_regeneration(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    invalid = {
        key: value for key, value in VALID_ANALYSIS.items() if key != "confidence"
    }
    fake_llm.when(purpose="job_matching").then(invalid)
    fake_llm.when(purpose="job_matching").then(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    assert fake_llm.call_count == 2
    assert score.confidence == 0.81


async def test_gateway_schema_violation_triggers_regeneration(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    # The gateway raises PermanentError for a schema violation.
    fake_llm.fail_schema_violation(purpose="job_matching", times=1)
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    assert fake_llm.call_count == 2
    assert score.fit_score == 72


async def test_exhausted_regenerations_raise_a_permanent_error(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    invalid = dict(VALID_ANALYSIS, fit_score=-1)
    fake_llm.when(purpose="job_matching").then(invalid)
    fake_llm.when(purpose="job_matching").then(invalid)

    with pytest.raises(PermanentError):
        await agent.analyze(_job())

    assert fake_llm.call_count == 2


async def test_unparsable_response_triggers_regeneration(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").then("not json at all")
    fake_llm.when(purpose="job_matching").then(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    assert fake_llm.call_count == 2
    assert score.fit_score == 72


# ---------------------------------------------------------------------------
# Unsupported claims are absent (the adversarial Kubernetes scenario)
# ---------------------------------------------------------------------------


async def test_adversarial_kubernetes_claims_are_dropped(fake_llm: Any) -> None:
    """The model claims Kubernetes expertise the CV does not support.

    The candidate's only retrieved fact is Python backend experience;
    the posting demands Kubernetes. An adversarially scripted model
    returns a high score, a Kubernetes strength and a fabricated
    evidence id. None of that may reach the ranking: the strength is
    ungrounded, the citation was never retrieved, and the confidence
    is penalized for both.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    adversarial = {
        "fit_score": 95,
        "confidence": 0.9,
        "strengths": ["Kubernetes expertise"],
        "gaps": [],
        "hard_failures": [],
        "required_match": 0.9,
        "preferred_match": 0.8,
        "explanations": ["strong match"],
        "evidence_fact_ids": ["fact-1", "fact-999"],
        "dimension_scores": [dict(dimension) for dimension in SUPPORTED_RUBRIC],
    }
    fake_llm.when(purpose="job_matching").returns(adversarial)

    score = await agent.analyze(
        _job(
            title="DevOps Engineer",
            description="Run the Kubernetes platform.",
            requirements=("Kubernetes required",),
        )
    )

    # The ungrounded strength is absent from the fit signals...
    assert "Kubernetes expertise" not in score.strengths
    assert score.strengths == ()
    # ...the fabricated citation is dropped...
    assert score.evidence_fact_ids == ("fact-1",)
    # ...both drops are surfaced, never hidden...
    assert any("Kubernetes expertise" in item for item in score.explanations)
    assert any("fact-999" in item for item in score.explanations)
    # ...and the confidence is penalized for the unsupported claims.
    assert score.confidence == pytest.approx(0.4)


async def test_grounded_strengths_survive(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    analysis = dict(
        VALID_ANALYSIS,
        strengths=["Python backend experience", "FastAPI services"],
        evidence_fact_ids=["fact-1"],
    )
    fake_llm.when(purpose="job_matching").returns(analysis)

    score = await agent.analyze(_job())

    # "Python" and "backend" occur in the retrieved fact; both survive.
    assert score.strengths == ("Python backend experience", "FastAPI services")


async def test_no_retrieved_facts_yields_no_strengths_or_evidence(
    fake_llm: Any,
) -> None:
    agent, _ = _agent(fake_llm, [])
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    # With no evidence, every claim is unsupported: nothing survives.
    assert score.strengths == ()
    assert score.evidence_fact_ids == ()
    # The penalty deducts 0.25 for the one ungrounded strength and 0.25
    # for the fabricated top-level id, taking the stated 0.81 to 0.31.
    penalised = 0.81 - UNSUPPORTED_CLAIM_PENALTY * 2
    # A rubric that claims `supported` on a fact nobody retrieved is not
    # a supported rubric: with nothing retrieved, every dimension is
    # unchecked, and the aggregate reads LOW — below what the penalty
    # alone would have left.
    assert [dimension.evidence_tier for dimension in score.dimension_scores] == [
        EVIDENCE_UNKNOWN
    ] * 5
    assert score.confidence == min(penalised, CONFIDENCE_LOW)


# ---------------------------------------------------------------------------
# The v2 rubric reaches the domain FitScore
# ---------------------------------------------------------------------------


async def test_the_five_dimensions_land_on_the_fit_score(fake_llm: Any) -> None:
    """The rubric the v2 prompt asks for is the rubric the score carries.

    Every dimension, its 1-5 score, its evidence tier and its
    citations cross the boundary as reported — the audit trail
    behind `fit_score`, not a number the model also happened to
    state.

    `cv_match` is the interesting one: it cites the retrieved fact
    *and* a paraphrase of the posting, which is neither a fact id nor
    a verbatim quote. The paraphrase cannot be traced by a reviewer,
    so the tier is `partial`, not `supported` — the score still is
    the model's, and the citation that was not checkable still
    travels with the dimension.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    analysis = dict(VALID_ANALYSIS, dimension_scores=MIXED_RUBRIC)
    fake_llm.when(purpose="job_matching").returns(analysis)

    score = await agent.analyze(_job())

    assert score.dimension_scores == (
        DimensionScore(
            dimension="cv_match",
            score=4,
            evidence_tier=EVIDENCE_PARTIAL,
            evidence=("fact-1", PARAPHRASED_QUOTE),
        ),
        DimensionScore(
            dimension="target_alignment",
            score=3,
            evidence_tier="partial",
            evidence=("fact-1",),
            gaps=("the posting does not state its work model",),
        ),
        DimensionScore(
            dimension="compensation",
            score=2,
            evidence_tier="unknown",
            gaps=(
                "the posting states no compensation",
                "the career facts state no expectation",
            ),
        ),
        DimensionScore(
            dimension="cultural_signals",
            score=4,
            evidence_tier="partial",
            evidence=("fact-1",),
            gaps=("company growth is not stated",),
        ),
        DimensionScore(
            dimension="red_flags",
            score=5,
            evidence_tier="supported",
            evidence=("fact-1",),
        ),
    )
    # The breakdown survives the JSON boundary the analysis travels
    # in, so a reviewer can rebuild it from a stored payload.
    assert FitScore.from_dict(score.to_dict()) == score


async def test_the_prompt_version_sent_is_v2(fake_llm: Any) -> None:
    """The request names the version it speaks, explicitly.

    The registry's default is the newest version file, so a caller
    that omits the version would move the moment a v3 lands. The
    agent pins v2 — the version whose answer shape it validates —
    and the recorded request is the proof.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))

    await agent.analyze(_job())

    assert [call.prompt_version for call in fake_llm.calls] == ["job_matching@v2"]
    # The v2 prompt is the one that asks for the rubric.
    assert "Dimension scoring" in fake_llm.calls[0].rendered


async def test_a_v1_answer_still_validates(fake_llm: Any) -> None:
    """The optional rubric keeps v1's answer valid.

    The schema is shared across versions, so v1's required set is
    unchanged and an answer that returns no rubric is still the
    shape v1 always returned.
    """
    analysis = FitAnalysis.model_validate(_without_rubric(VALID_ANALYSIS))

    assert analysis.dimension_scores is None
    assert analysis.fit_score == 72
    assert analysis.confidence == pytest.approx(0.81)


# ---------------------------------------------------------------------------
# The tier is a ceiling over the evidence a dimension cites
# ---------------------------------------------------------------------------


async def test_a_dimension_citing_a_never_retrieved_fact_is_downgraded(
    fake_llm: Any,
) -> None:
    """A citation nobody retrieved cannot hold up a `supported` tier.

    The model asks for the strongest tier on a fact the retriever
    never returned — the exact failure the cross-check exists for.
    The dimension is not dropped and its score is not overridden:
    the judgment is the model's. What the citations cannot buy is the
    tier, and the tier is what the confidence ceiling reads.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    rubric = _rubric_with(dimension="cv_match", evidence=["fact-kubernetes-fabricated"])
    fake_llm.when(purpose="job_matching").returns(
        dict(VALID_ANALYSIS, dimension_scores=rubric)
    )

    score = await agent.analyze(_job())

    cv_match = _dimension(score, "cv_match")
    assert cv_match.evidence_tier == EVIDENCE_UNKNOWN
    assert cv_match.score == 4, "the 1-5 judgment is still the model's"
    assert cv_match.evidence == ("fact-kubernetes-fabricated",)
    # The dimension stays: five dimensions are still reported.
    assert len(score.dimension_scores) == 5
    assert score.fit_score == 72
    # An unchecked dimension reads as `unknown`, so the aggregate is LOW
    # and the stated 0.81 falls with it.
    assert score.confidence == CONFIDENCE_LOW
    assert any(
        "cv_match" in note and "fact-kubernetes-fabricated" in note
        for note in score.explanations
    )


async def test_the_downgrade_costs_the_confidence_the_tier_used_to_buy(
    fake_llm: Any,
) -> None:
    """The same answer, one citation swapped, loses the tier and the number.

    The first answer is honest: every dimension cites the one fact the
    retriever returned, so the high ceiling lets the stated 0.81
    stand. The second is identical except that `cv_match` rests on a
    fact nobody retrieved. Nothing about the fit changed — only what
    the citations can be checked against.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))
    held_up = await agent.analyze(_job())

    fabricated = dict(
        VALID_ANALYSIS,
        dimension_scores=_rubric_with(
            dimension="cv_match", evidence=["fact-kubernetes-fabricated"]
        ),
    )
    fake_llm.when(purpose="job_matching").returns(fabricated)
    downgraded = await agent.analyze(_job())

    assert held_up.confidence == pytest.approx(0.81)
    assert downgraded.confidence == CONFIDENCE_LOW
    assert downgraded.confidence < held_up.confidence
    assert downgraded.confidence < CONFIDENCE_HIGH


async def test_a_dimension_citing_retrieved_fact_ids_stays_supported(
    fake_llm: Any,
) -> None:
    """A grounded citation is left alone: the ceiling lowers, never raises.

    Every dimension cites the one fact the retriever returned, so all
    five hold up as `supported` and the tier aggregate is HIGH.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    assert all(
        dimension.evidence_tier == EVIDENCE_SUPPORTED
        for dimension in score.dimension_scores
    )
    assert score.confidence == pytest.approx(0.81)


async def test_a_verbatim_posting_quote_holds_a_supported_tier(fake_llm: Any) -> None:
    """The posting is the other half of the citation vocabulary.

    The prompt allows a dimension to cite a verbatim quote of the
    posting, and the posting states the requirement word for word —
    so a dimension quoting it is checkable and stays `supported`.
    Casing and the quotes a provider wraps around a quoted span are
    typography, not a different quote.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    rubric = _rubric_with(
        dimension="cv_match",
        evidence=[POSTING_QUOTE, '"build python services with fastapi."'],
    )
    fake_llm.when(purpose="job_matching").returns(
        dict(VALID_ANALYSIS, dimension_scores=rubric)
    )

    score = await agent.analyze(_job())

    assert _dimension(score, "cv_match").evidence_tier == EVIDENCE_SUPPORTED
    assert score.confidence == pytest.approx(0.81)


async def test_a_partly_grounded_citation_is_downgraded_to_partial(
    fake_llm: Any,
) -> None:
    """Half of the citations hold up, so the dimension is `partial`.

    One citation is the retrieved fact, the other is a fact nobody
    retrieved. Some direct evidence does exist and some of it was
    invented, which is the definition of the middle tier — and the
    aggregate is MEDIUM, not HIGH.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    rubric = _rubric_with(
        dimension="cv_match",
        evidence=["fact-1", "fact-kubernetes-fabricated"],
    )
    fake_llm.when(purpose="job_matching").returns(
        dict(VALID_ANALYSIS, dimension_scores=rubric)
    )

    score = await agent.analyze(_job())

    cv_match = _dimension(score, "cv_match")
    assert cv_match.evidence_tier == EVIDENCE_PARTIAL
    assert cv_match.evidence == ("fact-1", "fact-kubernetes-fabricated")
    assert score.confidence == CONFIDENCE_MEDIUM
    assert any("fact-kubernetes-fabricated" in note for note in score.explanations)


async def test_a_supported_dimension_that_cites_nothing_is_unknown(
    fake_llm: Any,
) -> None:
    """An empty citation list cannot support any tier at all.

    The domain says a dimension may only be `supported` when its
    evidence is non-empty; a `supported` dimension with nothing
    behind it is the purest form of the defect, and reads as
    unchecked for exactly the same reason.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    rubric = _rubric_with(dimension="cv_match", evidence=[])
    fake_llm.when(purpose="job_matching").returns(
        dict(VALID_ANALYSIS, dimension_scores=rubric)
    )

    score = await agent.analyze(_job())

    cv_match = _dimension(score, "cv_match")
    assert cv_match.evidence_tier == EVIDENCE_UNKNOWN
    assert cv_match.evidence == ()
    assert score.confidence == CONFIDENCE_LOW


async def test_a_quote_of_text_the_model_was_never_shown_is_unknown(
    fake_llm: Any,
) -> None:
    """A quote has to be a quote of the prompt, not of the posting object.

    `_render` shows the model the title, company, location,
    description and the two requirement lists. It does not show
    `skills`, so a dimension quoting a named skill is quoting
    something the agent never held - and a one-word skill is exactly
    what a model can arrive at by guessing. The search text is the
    rendered prompt, not the job's every field.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    rubric = _rubric_with(dimension="cv_match", evidence=["Terraform"])
    fake_llm.when(purpose="job_matching").returns(
        dict(VALID_ANALYSIS, dimension_scores=rubric)
    )

    score = await agent.analyze(_job(skills=("terraform",)))

    cv_match = _dimension(score, "cv_match")
    assert cv_match.evidence_tier == EVIDENCE_UNKNOWN
    assert "Terraform" in " ".join(score.explanations)


async def test_a_tier_the_model_stated_more_humbly_is_never_re_derived(
    fake_llm: Any,
) -> None:
    """The citation check is a ceiling, not a re-scoring of the rubric.

    This dimension states `partial` and cites a fact nobody
    retrieved. The citations are as untraceable as in the downgrade
    case, but the model already conceded incompleteness, which is
    something a citation check cannot see — so the tier stands and
    no note is emitted. What the check refuses to do is let a weaker
    tier be rewritten into a stronger one.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    rubric = _rubric_with(
        dimension="cv_match",
        evidence_tier="partial",
        evidence=["fact-kubernetes-fabricated"],
    )
    fake_llm.when(purpose="job_matching").returns(
        dict(VALID_ANALYSIS, dimension_scores=rubric)
    )

    score = await agent.analyze(_job())

    cv_match = _dimension(score, "cv_match")
    assert cv_match.evidence_tier == EVIDENCE_PARTIAL
    assert not any("cv_match" in note for note in score.explanations)


async def test_the_unsupported_claim_penalty_still_applies_to_strengths(
    fake_llm: Any,
) -> None:
    """A fabricated dimension citation and a fabricated strength are priced
    by different mechanisms, and neither replaces the other.

    Two strengths share no token with the retrieved fact, so the penalty
    takes 0.5 off the stated 0.81; the dimension's second citation is
    ungrounded, so the tier is `partial` and the aggregate is MEDIUM.
    The penalty is what binds here, which is the proof it still runs
    alongside the downgrade rather than being folded into it.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    analysis = dict(
        VALID_ANALYSIS,
        strengths=[
            "Python backend experience",
            "Kubernetes expertise",
            "Terraform expertise",
        ],
        dimension_scores=_rubric_with(
            dimension="cv_match", evidence=["fact-1", "fact-kubernetes-fabricated"]
        ),
    )
    fake_llm.when(purpose="job_matching").returns(analysis)

    score = await agent.analyze(_job())

    # Both ungrounded strengths are gone and both are flagged...
    assert score.strengths == ("Python backend experience",)
    assert (
        len([note for note in score.explanations if "Kubernetes expertise" in note])
        == 1
    )
    # ...the penalty is 0.25 each, deducted before the ceiling...
    penalised = 0.81 - UNSUPPORTED_CLAIM_PENALTY * 2
    # ...and the ceiling the downgraded tier sets is MEDIUM, so the
    # penalty is the lower of the two.
    assert score.confidence == pytest.approx(min(penalised, CONFIDENCE_MEDIUM))
    assert score.confidence < CONFIDENCE_MEDIUM
    assert _dimension(score, "cv_match").evidence_tier == EVIDENCE_PARTIAL


async def test_a_v1_answer_crosses_the_boundary_unchanged(fake_llm: Any) -> None:
    """A v1-shaped answer has no rubric, so there is no tier to cap.

    The cross-check reads `dimension_scores`; with none, the mapping
    is exactly what it was before the rubric existed, notes included.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    analysis = FitAnalysis.model_validate(_without_rubric(VALID_ANALYSIS))

    score = agent._to_fit_score(analysis, [RETRIEVED_FACT], _job())

    assert score.dimension_scores == ()
    assert score.confidence == pytest.approx(0.81)
    assert score.explanations == ("7 of 9 required skills present",)
    assert score.evidence_fact_ids == ("fact-1",)


# ---------------------------------------------------------------------------
# Confidence: the tiers are the ceiling, the claim penalty is the floor
# ---------------------------------------------------------------------------


async def test_the_tiers_cap_the_stated_confidence(fake_llm: Any) -> None:
    """The rubric may lower the model's number, never raise it.

    The model claims 0.9 and reports every dimension `unknown`:
    nothing behind the score is verifiable, so the analysis
    carries `CONFIDENCE_LOW`.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    rubric = [
        dict(dimension, evidence_tier="unknown", evidence=[])
        for dimension in SUPPORTED_RUBRIC
    ]
    analysis = dict(VALID_ANALYSIS, confidence=0.9, dimension_scores=rubric)
    fake_llm.when(purpose="job_matching").returns(analysis)

    score = await agent.analyze(_job())

    assert score.confidence == CONFIDENCE_LOW


async def test_a_stated_confidence_below_the_aggregate_stands(fake_llm: Any) -> None:
    """A fully evidenced rubric does not buy confidence the model withheld.

    The tiers say every dimension is `supported`, and the model
    still says the career facts are thin. The ceiling cannot raise
    it: 0.3 stands, because only the model knows how much the facts
    say about this posting.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    analysis = dict(VALID_ANALYSIS, confidence=0.3)
    fake_llm.when(purpose="job_matching").returns(analysis)

    score = await agent.analyze(_job())

    assert all(
        dimension.evidence_tier == "supported" for dimension in score.dimension_scores
    )
    assert score.confidence == pytest.approx(0.3)


async def test_the_unsupported_claim_penalty_reaches_the_derived_confidence(
    fake_llm: Any,
) -> None:
    """A fabrication costs the confidence the rubric would have earned.

    The rubric is fully supported, so the tier aggregate allows
    `CONFIDENCE_HIGH`. The same answer with one evidence id that was
    never retrieved still loses 0.25: the penalty is deducted before
    the ceiling is applied, so a derivation from the tiers cannot
    quietly launder an unsupported claim.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").then(dict(VALID_ANALYSIS))
    clean = await agent.analyze(_job())

    fabricated = dict(VALID_ANALYSIS, evidence_fact_ids=["fact-1", "fact-999"])
    fake_llm.when(purpose="job_matching").returns(fabricated)
    penalised = await agent.analyze(_job())

    # The fully supported rubric lets the stated 0.81 stand...
    assert clean.confidence == pytest.approx(0.81)
    assert clean.confidence <= CONFIDENCE_HIGH
    # ...and the fabrication costs it its 0.25 on top.
    assert penalised.evidence_fact_ids == ("fact-1",)
    assert "fact-999" not in penalised.evidence_fact_ids
    assert any("fact-999" in note for note in penalised.explanations)
    assert penalised.confidence == pytest.approx(clean.confidence - 0.25)


async def test_a_mixed_rubric_derives_medium_confidence(fake_llm: Any) -> None:
    """A partial or unknown dimension is never reported as high.

    One `unknown` dimension, no Low condition: the aggregate is
    `CONFIDENCE_MEDIUM`, and it caps a stated 0.81 the model would
    rather have claimed.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    analysis = dict(VALID_ANALYSIS, dimension_scores=MIXED_RUBRIC)
    fake_llm.when(purpose="job_matching").returns(analysis)

    score = await agent.analyze(_job())

    assert score.confidence == CONFIDENCE_MEDIUM


# ---------------------------------------------------------------------------
# The rubric is required: regenerate once, then refuse
# ---------------------------------------------------------------------------


async def test_an_answer_without_the_rubric_is_refused(fake_llm: Any) -> None:
    """A v2 answer that omits the dimensions is a schema violation.

    The rubric is what the confidence is derived from. Scoring
    without it would mean a confidence nobody can audit, so the
    violation is regenerated once on the same provider and then
    surfaced rather than absorbed.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    without_rubric = _without_rubric(VALID_ANALYSIS)
    fake_llm.when(purpose="job_matching").then(without_rubric)
    fake_llm.when(purpose="job_matching").then(without_rubric)

    with pytest.raises(PermanentError):
        await agent.analyze(_job())

    assert fake_llm.call_count == 2
    assert all(call.prompt_version == "job_matching@v2" for call in fake_llm.calls)


async def test_a_missing_rubric_is_regenerated_once(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    fake_llm.when(purpose="job_matching").then(_without_rubric(VALID_ANALYSIS))
    fake_llm.when(purpose="job_matching").then(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    assert fake_llm.call_count == 2
    assert len(score.dimension_scores) == 5


async def test_a_partial_rubric_is_refused(fake_llm: Any) -> None:
    """Four of five dimensions is not a score, it is a hole.

    `aggregate_confidence` reads an unscored dimension as
    unchecked, so a partial rubric would silently under-report
    the evidence support — the confidence would drop for a
    reason no dimension explains.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    partial = [
        dict(dimension)
        for dimension in SUPPORTED_RUBRIC
        if dimension["dimension"] != "red_flags"
    ]
    fake_llm.when(purpose="job_matching").then(
        dict(VALID_ANALYSIS, dimension_scores=partial)
    )
    fake_llm.when(purpose="job_matching").then(
        dict(VALID_ANALYSIS, dimension_scores=partial)
    )

    with pytest.raises(PermanentError):
        await agent.analyze(_job())

    assert fake_llm.call_count == 2


async def test_a_duplicated_dimension_is_refused(fake_llm: Any) -> None:
    """The same dimension twice is a contradiction, not a rubric.

    One dimension reported twice says nothing about the other four,
    and the two entries can disagree about the one it does say
    something about.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    duplicated = [
        *[dict(dimension) for dimension in SUPPORTED_RUBRIC],
        dict(SUPPORTED_RUBRIC[0], score=1),
    ]
    fake_llm.when(purpose="job_matching").then(
        dict(VALID_ANALYSIS, dimension_scores=duplicated)
    )
    fake_llm.when(purpose="job_matching").then(
        dict(VALID_ANALYSIS, dimension_scores=duplicated)
    )

    with pytest.raises(PermanentError):
        await agent.analyze(_job())

    assert fake_llm.call_count == 2


@pytest.mark.parametrize(
    "mutation, expected_field",
    [
        ({"score": 6}, "score"),
        ({"score": 0}, "score"),
        ({"evidence_tier": "probable"}, "evidence_tier"),
        ({"dimension": "salary_band"}, "dimension"),
        ({"unexpected": "note"}, "unexpected"),
    ],
)
async def test_an_unusable_dimension_is_refused(
    fake_llm: Any,
    mutation: dict[str, Any],
    expected_field: str,
) -> None:
    """A dimension outside the schema's bounds is a violation.

    Every mutation here is one the shared JSON schema already
    forbids, and the strict model check catches: the regeneration
    loop never sees a usable answer, so the analysis is refused
    rather than scored with a dimension nobody can read.
    """
    agent, _ = _agent(fake_llm, [RETRIEVED_FACT])
    broken = [dict(dimension, **mutation) for dimension in SUPPORTED_RUBRIC]
    fake_llm.when(purpose="job_matching").then(
        dict(VALID_ANALYSIS, dimension_scores=broken)
    )
    fake_llm.when(purpose="job_matching").then(
        dict(VALID_ANALYSIS, dimension_scores=broken)
    )

    with pytest.raises(PermanentError):
        await agent.analyze(_job())

    assert fake_llm.call_count == 2
    assert expected_field


# ---------------------------------------------------------------------------
# The prompt and schema are the registered, versioned ones
# ---------------------------------------------------------------------------


def test_job_matching_prompt_is_registered_with_a_strict_schema() -> None:
    # v1 is still loadable and unchanged; the analysis pipeline pins
    # v2, and both share the schema whose optional dimension_scores
    # the rubric rides in.
    prompt = get_prompt("job_matching", version=1)
    assert prompt.version_label == "job_matching@v1"
    schema = prompt.output_schema
    assert schema["additionalProperties"] is False
    # The schema is a superset across versions: every property is
    # required except the optional v2 dimension_scores rubric.
    assert set(schema["required"]) == set(schema["properties"]) - {"dimension_scores"}
    assert (
        schema["properties"]["dimension_scores"]["items"]["additionalProperties"]
        is False
    )
    assert schema["properties"]["fit_score"] == {
        "type": "integer",
        "minimum": 0,
        "maximum": 100,
    }
    assert schema["properties"]["confidence"]["minimum"] == 0
    assert schema["properties"]["confidence"]["maximum"] == 1


def test_the_v2_prompt_asks_for_the_rubric_its_schema_carries() -> None:
    """The prompt and the schema agree about the five dimensions."""
    prompt = get_prompt("job_matching", version=DIMENSION_PROMPT_VERSION)
    assert prompt.version_label == f"job_matching@v{DIMENSION_PROMPT_VERSION}"
    for dimension in SCORING_DIMENSIONS:
        assert dimension in prompt.content
    assert "evidence_tier" in prompt.content
    rubric = prompt.output_schema["properties"]["dimension_scores"]["items"]
    assert set(rubric["required"]) == {
        "dimension",
        "score",
        "evidence_tier",
        "evidence",
        "gaps",
    }
    assert rubric["properties"]["dimension"]["enum"] == [
        "cv_match",
        "target_alignment",
        "compensation",
        "cultural_signals",
        "red_flags",
    ]
    assert rubric["properties"]["score"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 5,
    }
    assert rubric["properties"]["evidence_tier"]["enum"] == [
        "supported",
        "partial",
        "unknown",
    ]
