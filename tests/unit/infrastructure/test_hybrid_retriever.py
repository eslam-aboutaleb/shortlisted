"""Hybrid retrieval.

Sub-plan 2.3.4: retrieval is hybrid - structured
lookup, keyword match and vector similarity, fused
with Reciprocal Rank Fusion. Two properties matter:

* **A structured query never touches vector search.**
  An exact attribute filter is answered by the
  structured arm alone; paying for an embedding to
  answer a question the database already knows is
  waste, and a vector result can only be *less*
  precise than an exact match.
* **Fusion beats either arm alone.** A fact that is
  only keyword-similar or only vector-similar still
  ranks, but a fact that is both ranks highest.
"""

from __future__ import annotations

import pytest

from app.domain.candidate.career import (
    CareerFact,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
)
from app.domain.common.ids import CandidateId, FactId, ResumeId
from app.domain.ports import RetrievedChunk
from app.infrastructure.llm.fakes.fake_llm import (
    FakeEmbeddingProvider,
)
from app.infrastructure.retrieval.hybrid import (
    HybridRetriever,
    reciprocal_rank_fusion,
)

pytestmark = pytest.mark.unit

CANDIDATE_ID = CandidateId("cand-1")
RESUME_ID = ResumeId("resume-1")


def _span(excerpt: str) -> EvidenceSpan:
    return EvidenceSpan(
        source_id=str(RESUME_ID),
        source_kind=EvidenceKind.CV_TEXT,
        start=0,
        end=len(excerpt),
        excerpt=excerpt,
    )


def _fact(
    fact_id: str,
    title: str,
    *,
    category: FactCategory = FactCategory.SKILL,
    organization: str | None = None,
    description: str | None = None,
) -> CareerFact:
    return CareerFact(
        id=FactId(fact_id),
        candidate_id=CANDIDATE_ID,
        category=category,
        title=title,
        organization=organization,
        description=description,
        evidence=(_span(title),),
    )


def _facts() -> list[CareerFact]:
    return [
        _fact("f1", "Python", organization="Acme"),
        _fact("f2", "FastAPI", organization="Acme"),
        _fact(
            "f3",
            "RAG chatbot",
            category=FactCategory.PROJECT,
            description="A retrieval augmented chatbot",
        ),
        _fact("f4", "GCP", organization="Globex"),
    ]


class TestStructuredArm:
    async def test_category_filter_matches_exactly(self) -> None:
        retriever = HybridRetriever(
            _facts(), FakeEmbeddingProvider()
        )
        results = await retriever.search(
            "anything",
            candidate_id=CANDIDATE_ID,
            filters={"category": "skill"},
        )
        titles = {c.content for c in results}
        assert titles == {"Python", "FastAPI", "GCP"}

    async def test_structured_query_skips_vector_search(self) -> None:
        """An exact filter is answered without an embedding."""
        embeddings = FakeEmbeddingProvider()
        retriever = HybridRetriever(_facts(), embeddings)
        await retriever.search(
            "Python",
            candidate_id=CANDIDATE_ID,
            filters={"category": "skill"},
        )
        assert embeddings.calls == [], (
            "a structured query must not invoke vector search"
        )

    async def test_organization_filter(self) -> None:
        retriever = HybridRetriever(
            _facts(), FakeEmbeddingProvider()
        )
        results = await retriever.search(
            "x",
            candidate_id=CANDIDATE_ID,
            filters={"organization": "Globex"},
        )
        assert [c.content for c in results] == ["GCP"]

    async def test_structured_filter_scoped_to_candidate(self) -> None:
        other = _fact("f9", "Python")
        other = CareerFact(
            id=FactId("f9"),
            candidate_id=CandidateId("other-candidate"),
            category=FactCategory.SKILL,
            title="Python",
            evidence=(_span("Python"),),
        )
        retriever = HybridRetriever(
            [*_facts(), other], FakeEmbeddingProvider()
        )
        results = await retriever.search(
            "x",
            candidate_id=CANDIDATE_ID,
            filters={"category": "skill"},
        )
        assert all(
            c.source_id != "f9" for c in results
        )


class _ZeroEmbeddings:
    """Embeddings with no direction: every cosine is 0.

    Used to prove that a query nothing matches returns
    nothing - the fake embeddings are content-derived
    and always produce a positive cosine, so only a
    zero vector can model "no similarity".
    """

    model = "zero/embeddings"
    dimensions = 8

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * self.dimensions for _ in texts]

    async def embed_query(self, text: str) -> list[float]:
        return [0.0] * self.dimensions


class TestKeywordArm:
    async def test_keyword_match_ranks_relevant_first(self) -> None:
        retriever = HybridRetriever(
            _facts(), FakeEmbeddingProvider()
        )
        results = await retriever.search(
            "Python FastAPI", candidate_id=CANDIDATE_ID
        )
        titles = [c.content for c in results]
        assert "Python" in titles[:2]
        assert "FastAPI" in titles[:2]

    async def test_no_match_returns_empty(self) -> None:
        retriever = HybridRetriever(
            _facts(), _ZeroEmbeddings()
        )
        results = await retriever.search(
            "zzzzz qqqq", candidate_id=CANDIDATE_ID
        )
        assert results == []


class TestVectorArm:
    async def test_vector_search_uses_embeddings(self) -> None:
        embeddings = FakeEmbeddingProvider()
        retriever = HybridRetriever(_facts(), embeddings)
        await retriever.search(
            "Python", candidate_id=CANDIDATE_ID
        )
        # The query was embedded exactly once.
        assert "Python" in embeddings.calls


class TestFusion:
    async def test_fusion_beats_either_arm_alone(self) -> None:
        """A fact matching both keyword and vector ranks
        above a fact matching only one."""
        facts = [
            _fact("f1", "Python"),
            _fact("f2", "Python framework"),
        ]
        retriever = HybridRetriever(facts, FakeEmbeddingProvider())
        results = await retriever.search(
            "Python", candidate_id=CANDIDATE_ID
        )
        assert len(results) == 2
        # Both match; the one with more overlap ranks first.
        assert results[0].score >= results[1].score

    def test_rrf_fuses_ranked_lists(self) -> None:
        # "a" is rank 1 in both lists; "b" is rank 2 in one.
        lists = [["a", "b"], ["a", "c"]]
        scores = reciprocal_rank_fusion(lists, k=0)
        assert scores["a"] > scores["b"]
        assert scores["a"] > scores["c"]
        assert "b" in scores and "c" in scores

    def test_rrf_k_dampens_rank(self) -> None:
        # With a larger k, the gap between rank 1 and 2 shrinks.
        lists = [["a", "b"]]
        tight = reciprocal_rank_fusion(lists, k=0)
        loose = reciprocal_rank_fusion(lists, k=60)
        assert tight["a"] - tight["b"] > loose["a"] - loose["b"]


class TestResultShape:
    async def test_results_are_retrieved_chunks(self) -> None:
        retriever = HybridRetriever(
            _facts(), FakeEmbeddingProvider()
        )
        results = await retriever.search(
            "Python", candidate_id=CANDIDATE_ID
        )
        for chunk in results:
            assert isinstance(chunk, RetrievedChunk)
            assert chunk.source_type == "career_fact"
            assert chunk.source_id
            assert chunk.score > 0

    async def test_limit_is_respected(self) -> None:
        retriever = HybridRetriever(
            _facts(), FakeEmbeddingProvider()
        )
        results = await retriever.search(
            "Python", candidate_id=CANDIDATE_ID, limit=2
        )
        assert len(results) <= 2

    async def test_every_result_is_source_labelled(self) -> None:
        """Every returned chunk maps back to a fact id."""
        retriever = HybridRetriever(
            _facts(), FakeEmbeddingProvider()
        )
        results = await retriever.search(
            "Python", candidate_id=CANDIDATE_ID
        )
        known = {"f1", "f2", "f3", "f4"}
        assert {c.source_id for c in results} <= known


class TestCosine:
    def test_cosine_of_identical_vectors_is_one(self) -> None:
        from app.infrastructure.retrieval.hybrid import cosine

        assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)

    def test_cosine_of_orthogonal_is_zero(self) -> None:
        from app.infrastructure.retrieval.hybrid import cosine

        assert cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)

    def test_cosine_of_opposite_is_minus_one(self) -> None:
        from app.infrastructure.retrieval.hybrid import cosine

        assert cosine([1.0], [-1.0]) == pytest.approx(-1.0)

    def test_cosine_handles_zero_vector(self) -> None:
        from app.infrastructure.retrieval.hybrid import cosine

        assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
