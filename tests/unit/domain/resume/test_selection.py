"""Resume selection strategies (master plan §2.4.3).

Every strategy here is deterministic: the same job
description and the same resumes must always select the
same resume, because a re-run of an application must not
send a different CV. The embedding strategy is tested
against a stub provider with fixed, orthogonal vectors, so
"closest" is a fact about the vectors, not about a model.
"""

from __future__ import annotations

import pytest

from app.domain.common.ids import CandidateId, ResumeId
from app.domain.resume.resume import Resume, ResumeKind
from app.domain.resume.selection import (
    BestMatchStrategy,
    GeneralStrategy,
    RoleFamilyStrategy,
)

pytestmark = pytest.mark.unit

_CANDIDATE_ID = CandidateId("local-candidate")

#: The job description every "closest" test runs against.
_JD = "Senior AI backend engineer building machine learning infrastructure"


class StubEmbeddingProvider:
    """Fixed vector per known text, so similarity is fully deterministic.

    Unknown text maps to the zero vector, which is orthogonal
    to everything and can never win a cosine comparison.
    """

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self._vectors = {text.casefold(): vector for text, vector in vectors.items()}
        self.model = "stub/embeddings"
        self.dimensions = len(next(iter(vectors.values()))) if vectors else 0
        self.queries: list[str] = []
        self.documents: list[str] = []

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.documents.extend(texts)
        return [self._vector(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return self._vector(text)

    def _vector(self, text: str) -> list[float]:
        return self._vectors.get(text.casefold(), [0.0] * self.dimensions)


def _resume(resume_id: str, label: str, *, kind: ResumeKind = ResumeKind.ORIGINAL) -> Resume:
    return Resume(
        id=ResumeId(resume_id),
        candidate_id=_CANDIDATE_ID,
        label=label,
        kind=kind,
        file_ref=f"obj-{resume_id}",
        content_hash=f"hash-{resume_id}",
    )


def _resumes() -> tuple[Resume, ...]:
    """Three resumes in a fixed, non-sorted order."""
    return (
        _resume("resume-frontend", "Frontend Designer"),
        _resume("resume-ai-backend", "AI Backend Engineer"),
        _resume("resume-data", "Data Analyst"),
    )


#: Orthogonal vectors: the JD vector sits almost on the
#: AI-backend axis, so the AI-backend resume is genuinely
#: the closest.
_VECTORS: dict[str, list[float]] = {
    _JD: [1.0, 0.05, 0.0],
    "AI Backend Engineer": [1.0, 0.0, 0.0],
    "Frontend Designer": [0.0, 1.0, 0.0],
    "Data Analyst": [0.0, 0.0, 1.0],
}


class TestBestMatchStrategy:
    async def test_picks_the_ai_backend_resume_for_an_ai_backend_job(self) -> None:
        strategy = BestMatchStrategy(StubEmbeddingProvider(_VECTORS))
        selected = await strategy.select(_JD, _resumes())
        assert selected is not None
        assert selected.id == ResumeId("resume-ai-backend")

    async def test_a_tailored_resume_can_win_over_the_original(self) -> None:
        original = _resume("resume-original", "Original CV")
        tailored = original.derive(
            id=ResumeId("resume-tailored"),
            label="AI Backend Engineer",
            kind=ResumeKind.TAILORED,
            file_ref="obj-tailored",
            content_hash="hash-tailored",
        )
        strategy = BestMatchStrategy(StubEmbeddingProvider(_VECTORS))
        selected = await strategy.select(_JD, (original, tailored))
        assert selected is not None
        assert selected.id == ResumeId("resume-tailored")

    async def test_same_inputs_select_the_same_resume(self) -> None:
        strategy = BestMatchStrategy(StubEmbeddingProvider(_VECTORS))
        first = await strategy.select(_JD, _resumes())
        second = await strategy.select(_JD, _resumes())
        assert first is not None and second is not None
        assert first.id == second.id

    async def test_embeds_the_job_and_each_resume_label_once(self) -> None:
        provider = StubEmbeddingProvider(_VECTORS)
        strategy = BestMatchStrategy(provider)
        resumes = _resumes()
        await strategy.select(_JD, resumes)
        assert provider.queries == [_JD]
        assert provider.documents == [resume.label for resume in resumes]

    async def test_empty_resumes_return_none(self) -> None:
        strategy = BestMatchStrategy(StubEmbeddingProvider(_VECTORS))
        assert await strategy.select(_JD, ()) is None

    async def test_a_single_resume_is_returned(self) -> None:
        strategy = BestMatchStrategy(StubEmbeddingProvider(_VECTORS))
        only = _resume("resume-only", "Data Analyst")
        selected = await strategy.select(_JD, (only,))
        assert selected == only


class TestGeneralStrategy:
    async def test_picks_the_resume_with_the_most_keyword_overlap(self) -> None:
        strategy = GeneralStrategy()
        resumes = (
            _resume("resume-frontend", "Creative frontend designer"),
            _resume("resume-backend", "Senior python backend engineer"),
        )
        selected = await strategy.select("python backend engineer", resumes)
        assert selected is not None
        assert selected.id == ResumeId("resume-backend")

    async def test_a_tie_selects_the_first_resume(self) -> None:
        strategy = GeneralStrategy()
        resumes = (
            _resume("resume-first", "backend engineer"),
            _resume("resume-second", "backend engineer"),
        )
        selected = await strategy.select("backend engineer", resumes)
        assert selected is not None
        assert selected.id == ResumeId("resume-first")

    async def test_no_overlap_still_selects_the_first_resume(self) -> None:
        strategy = GeneralStrategy()
        resumes = (
            _resume("resume-first", "gardening newsletter editor"),
            _resume("resume-second", "marine basket weaving"),
        )
        selected = await strategy.select("quantum astrophysics", resumes)
        assert selected is not None
        assert selected.id == ResumeId("resume-first")

    async def test_same_inputs_select_the_same_resume(self) -> None:
        strategy = GeneralStrategy()
        resumes = _resumes()
        first = await strategy.select("backend engineer", resumes)
        second = await strategy.select("backend engineer", resumes)
        assert first is not None and second is not None
        assert first.id == second.id

    async def test_empty_resumes_return_none(self) -> None:
        assert await GeneralStrategy().select("anything", ()) is None


class TestRoleFamilyStrategy:
    async def test_picks_the_backend_resume_for_a_backend_job(self) -> None:
        strategy = RoleFamilyStrategy()
        resumes = (
            _resume("resume-frontend", "Frontend developer React CSS"),
            _resume("resume-backend", "Backend API database Python"),
            _resume("resume-data", "Data analyst statistics"),
        )
        selected = await strategy.select("backend API database", resumes)
        assert selected is not None
        assert selected.id == ResumeId("resume-backend")

    async def test_picks_the_frontend_resume_for_a_frontend_job(self) -> None:
        strategy = RoleFamilyStrategy()
        resumes = (
            _resume("resume-frontend", "Frontend developer React CSS"),
            _resume("resume-backend", "Backend API database Python"),
        )
        selected = await strategy.select("frontend react css", resumes)
        assert selected is not None
        assert selected.id == ResumeId("resume-frontend")

    async def test_picks_the_data_resume_for_a_data_job(self) -> None:
        strategy = RoleFamilyStrategy()
        resumes = (
            _resume("resume-backend", "Backend API database Python"),
            _resume("resume-data", "Data analyst statistics ML"),
        )
        selected = await strategy.select("data analyst statistics", resumes)
        assert selected is not None
        assert selected.id == ResumeId("resume-data")

    async def test_an_unknown_family_selects_the_first_resume(self) -> None:
        strategy = RoleFamilyStrategy()
        resumes = (
            _resume("resume-first", "Backend API database Python"),
            _resume("resume-second", "Frontend developer React"),
        )
        selected = await strategy.select("legal contract review", resumes)
        assert selected is not None
        assert selected.id == ResumeId("resume-first")

    async def test_same_inputs_select_the_same_resume(self) -> None:
        strategy = RoleFamilyStrategy()
        resumes = _resumes()
        first = await strategy.select("backend API database", resumes)
        second = await strategy.select("backend API database", resumes)
        assert first is not None and second is not None
        assert first.id == second.id

    async def test_empty_resumes_return_none(self) -> None:
        assert await RoleFamilyStrategy().select("backend", ()) is None
