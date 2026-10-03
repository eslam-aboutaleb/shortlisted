"""The answer bank domain (spec §32, §33).

An answer enters the bank only through an explicit
user decision: saving without approval is a
programming error, not a policy choice. Question
variants map to one canonical answer, retrieval by
semantic similarity returns approved answers only,
and an answer banked for one company is flagged for
adaptation when reused for another - it is never
blindly reused.
"""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime

import pytest

from app.domain.application_answer.answer_bank import (
    BankedAnswer,
    BankedAnswerMatch,
    AnswerBank,
    normalize_question,
)
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import AnswerId, CandidateId
from app.infrastructure.llm.fakes.fake_llm import FakeEmbeddingProvider

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("test-candidate")
_NOW = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)


class MemoryAnswerBankRepository:
    """In-memory double: ranking is delegated to a
    deterministic vector, so the interface the SQL
    repository will implement is exercised exactly."""

    def __init__(self) -> None:
        self._answers: list[BankedAnswer] = []

    async def add(self, answer: BankedAnswer) -> BankedAnswer:
        self._answers.append(answer)
        return answer

    async def list_for(self, candidate_id: CandidateId) -> list[BankedAnswer]:
        return [a for a in self._answers if a.candidate_id == candidate_id]

    async def search_similar(
        self,
        candidate_id: CandidateId,
        embedding: list[float],
        *,
        limit: int,
    ) -> list[BankedAnswer]:
        scored = []
        for answer in self._answers:
            if answer.candidate_id != candidate_id:
                continue
            scored.append((_cosine(embedding, _vector(answer.answer)), answer))
        scored.sort(key=lambda item: (-item[0], item[1].id))
        return [answer for _, answer in scored[:limit]]


def _vector(text: str) -> list[float]:
    digest = hashlib.sha256(text.encode()).digest()
    return [digest[i % len(digest)] / 255.0 for i in range(8)]


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock(_NOW)


@pytest.fixture
def repository() -> MemoryAnswerBankRepository:
    return MemoryAnswerBankRepository()


@pytest.fixture
def bank(clock: FrozenClock, repository: MemoryAnswerBankRepository) -> AnswerBank:
    return AnswerBank(
        repository=repository,
        embeddings=FakeEmbeddingProvider(),
        candidate_id=_CANDIDATE,
        clock=clock,
        ids=SequentialGenerator("answer"),
    )


class TestSave:
    async def test_saving_requires_explicit_approval(
        self, bank: AnswerBank
    ) -> None:
        with pytest.raises(PermanentError):
            await bank.save(
                question="Years of Python?",
                answer="3",
                category=QuestionCategory.NUMERIC,
                approved=False,
            )

    async def test_an_approved_save_stores_the_answer(
        self, bank: AnswerBank, repository: MemoryAnswerBankRepository
    ) -> None:
        banked = await bank.save(
            question="Years of Python?",
            answer="3",
            category=QuestionCategory.NUMERIC,
            variants=("How many years of Python?", "Python experience in years?"),
            evidence_ids=("fact-1", "fact-2"),
            approved=True,
        )
        assert banked.id == AnswerId("answer-000001")
        assert banked.candidate_id == _CANDIDATE
        assert banked.approved_at == _NOW
        assert banked.is_approved
        assert banked.variants == (
            "How many years of Python?",
            "Python experience in years?",
        )
        assert banked.evidence_ids == ("fact-1", "fact-2")
        assert await repository.list_for(_CANDIDATE) == [banked]

    async def test_eeo_answers_are_never_banked(self, bank: AnswerBank) -> None:
        with pytest.raises(PermanentError):
            await bank.save(
                question="What is your race?",
                answer="Prefer not to answer",
                category=QuestionCategory.EEO,
                approved=True,
            )

    async def test_legal_answers_are_never_banked(self, bank: AnswerBank) -> None:
        with pytest.raises(PermanentError):
            await bank.save(
                question="Have you ever been convicted?",
                answer="No",
                category=QuestionCategory.LEGAL,
                approved=True,
            )

    async def test_demographic_content_is_never_banked(
        self, bank: AnswerBank
    ) -> None:
        with pytest.raises(PermanentError):
            await bank.save(
                question="Why this role?",
                answer="I am a female developer.",
                category=QuestionCategory.OPEN_ENDED,
                approved=True,
            )

    async def test_a_company_specific_answer_is_stored_with_its_company(
        self, bank: AnswerBank
    ) -> None:
        banked = await bank.save(
            question="Why Acme?",
            answer="Acme builds RAG platforms.",
            category=QuestionCategory.OPEN_ENDED,
            company="Acme",
            approved=True,
        )
        assert banked.company == "Acme"


class TestBankedAnswer:
    def test_a_question_and_an_answer_are_required(self) -> None:
        with pytest.raises(PermanentError):
            BankedAnswer(
                id=AnswerId("a1"),
                candidate_id=_CANDIDATE,
                question="",
                answer="text",
                category=QuestionCategory.OPEN_ENDED,
            )
        with pytest.raises(PermanentError):
            BankedAnswer(
                id=AnswerId("a1"),
                candidate_id=_CANDIDATE,
                question="Q",
                answer="",
                category=QuestionCategory.OPEN_ENDED,
            )

    def test_variant_matching_is_normalized(self) -> None:
        banked = BankedAnswer(
            id=AnswerId("a1"),
            candidate_id=_CANDIDATE,
            question="Years of Python?",
            answer="3",
            category=QuestionCategory.NUMERIC,
            variants=("How many years of Python?",),
        )
        assert banked.matches("years of python?")
        assert banked.matches("How many YEARS of Python?")
        assert not banked.matches("Years of Go?")

    def test_normalize_question_folds_the_label(self) -> None:
        assert normalize_question("First  Name?") == "first name"


class TestVariantMatching:
    async def test_variants_map_to_the_canonical_answer(
        self, bank: AnswerBank
    ) -> None:
        await bank.save(
            question="Years of Python?",
            answer="3",
            category=QuestionCategory.NUMERIC,
            variants=("How many years of Python?", "Python experience in years?"),
            approved=True,
        )
        for label in (
            "Years of Python?",
            "How many years of Python?",
            "Python experience in years?",
            "years of python",
        ):
            found = await bank.find_by_question(label)
            assert found is not None
            assert found.answer == "3"

    async def test_unknown_questions_match_nothing(self, bank: AnswerBank) -> None:
        await bank.save(
            question="Years of Python?",
            answer="3",
            category=QuestionCategory.NUMERIC,
            approved=True,
        )
        assert await bank.find_by_question("Years of Go?") is None

    async def test_pending_answers_are_not_returned(
        self, bank: AnswerBank, repository: MemoryAnswerBankRepository
    ) -> None:
        pending = BankedAnswer(
            id=AnswerId("pending-1"),
            candidate_id=_CANDIDATE,
            question="Years of Go?",
            answer="1",
            category=QuestionCategory.NUMERIC,
        )
        await repository.add(pending)
        assert await bank.find_by_question("Years of Go?") is None


class TestSemanticSearch:
    async def test_search_returns_approved_answers_only(
        self, bank: AnswerBank, repository: MemoryAnswerBankRepository
    ) -> None:
        await bank.save(
            question="Describe your Python experience?",
            answer="I have 3 years of Python experience.",
            category=QuestionCategory.OPEN_ENDED,
            approved=True,
        )
        await bank.save(
            question="Describe your Go experience?",
            answer="I have 1 year of Go experience.",
            category=QuestionCategory.OPEN_ENDED,
            approved=True,
        )
        pending = BankedAnswer(
            id=AnswerId("pending-1"),
            candidate_id=_CANDIDATE,
            question="Describe your Rust experience?",
            answer="I have 10 years of Rust experience.",
            category=QuestionCategory.OPEN_ENDED,
        )
        await repository.add(pending)
        matches = await bank.search("Python and Go experience")
        assert len(matches) == 2
        assert all(match.answer.is_approved for match in matches)
        assert all(
            match.answer.answer != "I have 10 years of Rust experience."
            for match in matches
        )

    async def test_company_specific_answers_are_flagged_for_adaptation(
        self, bank: AnswerBank
    ) -> None:
        await bank.save(
            question="Why Acme?",
            answer="Acme builds RAG platforms.",
            category=QuestionCategory.OPEN_ENDED,
            company="Acme",
            approved=True,
        )
        for_other = await bank.search("Why do you want this role?", company="Beta")
        assert len(for_other) == 1
        assert for_other[0].needs_adaptation is True
        for_same = await bank.search("Why do you want this role?", company="Acme")
        assert len(for_same) == 1
        assert for_same[0].needs_adaptation is False

    async def test_generic_answers_are_never_flagged(
        self, bank: AnswerBank
    ) -> None:
        await bank.save(
            question="Why this role?",
            answer="I build RAG platforms.",
            category=QuestionCategory.OPEN_ENDED,
            approved=True,
        )
        matches = await bank.search("Why do you want this role?", company="Beta")
        assert len(matches) == 1
        assert matches[0].needs_adaptation is False

    async def test_search_is_limited(self, bank: AnswerBank) -> None:
        for index in range(10):
            await bank.save(
                question=f"Question {index}?",
                answer=f"Answer {index}.",
                category=QuestionCategory.OPEN_ENDED,
                approved=True,
            )
        matches = await bank.search("Question", limit=3)
        assert len(matches) == 3


class TestMatchShape:
    def test_a_match_carries_the_answer_and_the_flag(self) -> None:
        banked = BankedAnswer(
            id=AnswerId("a1"),
            candidate_id=_CANDIDATE,
            question="Q",
            answer="A",
            category=QuestionCategory.OPEN_ENDED,
        )
        match = BankedAnswerMatch(answer=banked, needs_adaptation=True)
        assert match.answer is banked
        assert match.needs_adaptation is True
