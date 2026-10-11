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
"""

from __future__ import annotations

from typing import Any

import pytest

from app.application.matching.fit_analysis import FitAnalysisAgent
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.job.job import Job, JobId
from app.domain.matching.fit_score import FitScore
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
}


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
    assert call.prompt_version == "job_matching@v1"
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
    invalid = {key: value for key, value in VALID_ANALYSIS.items() if key != "confidence"}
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


async def test_no_retrieved_facts_yields_no_strengths_or_evidence(fake_llm: Any) -> None:
    agent, _ = _agent(fake_llm, [])
    fake_llm.when(purpose="job_matching").returns(dict(VALID_ANALYSIS))

    score = await agent.analyze(_job())

    # With no evidence, every claim is unsupported: nothing survives.
    assert score.strengths == ()
    assert score.evidence_fact_ids == ()
    assert score.confidence == pytest.approx(0.81 - 0.25 * 2)


# ---------------------------------------------------------------------------
# The prompt and schema are the registered, versioned ones
# ---------------------------------------------------------------------------


def test_job_matching_prompt_is_registered_with_a_strict_schema() -> None:
    # v1 is the version the analysis pipeline pins; v2 (the registry
    # default) carries the optional dimension_scores rubric.
    prompt = get_prompt("job_matching", version=1)
    assert prompt.version_label == "job_matching@v1"
    schema = prompt.output_schema
    assert schema["additionalProperties"] is False
    # The schema is a superset across versions: every property is
    # required except the optional v2 dimension_scores rubric.
    assert set(schema["required"]) == set(schema["properties"]) - {"dimension_scores"}
    assert schema["properties"]["dimension_scores"]["items"]["additionalProperties"] is False
    assert schema["properties"]["fit_score"] == {
        "type": "integer",
        "minimum": 0,
        "maximum": 100,
    }
    assert schema["properties"]["confidence"]["minimum"] == 0
    assert schema["properties"]["confidence"]["maximum"] == 1
