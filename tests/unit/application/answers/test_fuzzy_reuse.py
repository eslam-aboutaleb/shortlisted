"""The fuzzy tier end to end: what the answer pipeline actually does.

The tiers in this file are the ones a candidate's own answers sit behind,
so the assertions are about the whole path rather than one class: a
question the candidate has already answered is answered again with no
model call, a near match is answered but flagged for the candidate to
confirm, and a question the bank cannot answer reaches the model exactly
as it did before the tier existed. Provenance is asserted too - an
answer's origin is as much a part of its truthfulness as its text, and a
reuse must never look like a generated sentence.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.application.answers.generate import AnswerGenerationService
from app.domain.application_answer.answer import AnswerOrigin, GeneratedAnswer
from app.domain.application_answer.answer_bank import AnswerBank, BankedAnswer
from app.domain.application_answer.classification import (
    ApplicationQuestion,
    QuestionCategory,
)
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    CareerKnowledgeBase,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
)
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import AnswerId, CandidateId, FactId
from app.domain.ports import FieldKind
from app.infrastructure.llm.fakes.fake_llm import FakeEmbeddingProvider, FakeLLMProvider

pytestmark = pytest.mark.unit

_CANDIDATE = CandidateId("test-candidate")
_NOW = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)

#: Banked questions, and what is asked against them: `_NEAR_EXACT` is the
#: same question reworded, `_NEAR` is the same question with words dropped,
#: and `_UNRELATED` shares one word and asks something else.
_BANKED = "Describe your experience with Python"
_BANKED_ANSWER = (
    "Six years of Python, mostly FastAPI services on Google Cloud Platform."
)
_NEAR_LABEL = "What interests you about this role?"
_NEAR_ANSWER = "I want to work on retrieval systems at scale."
_NEAR = "What interests you about this position?"
_UNRELATED = "Which Python version do you use?"


class MemoryAnswerBankRepository:
    """In-memory double for the bank's port, holding what a test puts in."""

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
        return [a for a in self._answers if a.candidate_id == candidate_id][:limit]


def _span(excerpt: str) -> EvidenceSpan:
    return EvidenceSpan(
        source_id="resume-1",
        source_kind=EvidenceKind.CV_TEXT,
        start=0,
        end=len(excerpt),
        excerpt=excerpt,
    )


def _fact(
    fact_id: str,
    title: str,
    description: str,
    *,
    category: FactCategory = FactCategory.EXPERIENCE,
    organization: str | None = None,
) -> CareerFact:
    return CareerFact(
        id=FactId(fact_id),
        candidate_id=_CANDIDATE,
        category=category,
        title=title,
        organization=organization,
        description=description,
        evidence=(_span(f"{title} {description}"),),
    )


def _profile() -> CandidateProfile:
    return CandidateProfile(
        candidate_id=_CANDIDATE,
        full_name="Eslam Aboutaleb",
        email="eslam@example.com",
    )


def _knowledge(*facts: CareerFact) -> CareerKnowledgeBase:
    return CareerKnowledgeBase(candidate_id=_CANDIDATE, facts=facts, profile=_profile())


def _question(
    label: str,
    category: QuestionCategory = QuestionCategory.OPEN_ENDED,
    kind: FieldKind = FieldKind.TEXTAREA,
) -> ApplicationQuestion:
    return ApplicationQuestion(id="q1", label=label, category=category, field_type=kind)


class _Pipeline:
    """The candidate's own data, wired the way a composition root would."""

    def __init__(
        self,
        llm: FakeLLMProvider,
        *,
        knowledge: CareerKnowledgeBase | None = None,
        company: str = "",
        with_bank: bool = True,
    ) -> None:
        self.repository = MemoryAnswerBankRepository()
        self.bank = AnswerBank(
            repository=self.repository,
            embeddings=FakeEmbeddingProvider(),
            candidate_id=_CANDIDATE,
            clock=FrozenClock(_NOW),
            ids=SequentialGenerator("answer"),
        )
        self.service = AnswerGenerationService(
            llm=llm,
            knowledge=knowledge if knowledge is not None else _knowledge(),
            profile=_profile(),
            company=company,
            bank=self.bank if with_bank else None,
        )

    async def save(self, question: str, answer: str, **kwargs: object) -> BankedAnswer:
        return await self.bank.save(
            question=question,
            answer=answer,
            category=QuestionCategory.OPEN_ENDED,
            approved=True,
            **kwargs,  # type: ignore[arg-type]
        )

    async def ask(self, label: str) -> GeneratedAnswer:
        return await self.service.answer(_question(label))


@pytest.fixture
def llm() -> FakeLLMProvider:
    return FakeLLMProvider()


class TestReuse:
    async def test_a_banked_answer_is_reused_without_a_model(
        self, llm: FakeLLMProvider
    ) -> None:
        pipeline = _Pipeline(llm)
        await pipeline.save(_BANKED, _BANKED_ANSWER, field_kind=FieldKind.TEXTAREA)
        answer = await pipeline.ask("Describe your Python experience?")
        assert answer.answer == _BANKED_ANSWER
        assert answer.grounded is True
        assert answer.needs_user_review is False
        assert answer.origin is AnswerOrigin.FACT
        assert llm.call_count == 0

    async def test_the_banked_answer_carries_its_evidence(
        self, llm: FakeLLMProvider
    ) -> None:
        pipeline = _Pipeline(llm)
        await pipeline.save(
            _BANKED,
            _BANKED_ANSWER,
            field_kind=FieldKind.TEXTAREA,
            evidence_ids=("fact-python",),
        )
        answer = await pipeline.ask("Describe your Python experience?")
        assert answer.evidence_ids == ("fact-python",)

    async def test_a_near_match_is_reused_flagged_for_the_candidate(
        self, llm: FakeLLMProvider
    ) -> None:
        """A near match is a draft, not text to send: the answer is there for
        the review screen to show, and the flag is what stops it being sent
        without the candidate having looked at it."""
        pipeline = _Pipeline(llm)
        await pipeline.save(_NEAR_LABEL, _NEAR_ANSWER)
        answer = await pipeline.ask(_NEAR)
        assert answer.answer == _NEAR_ANSWER
        assert answer.needs_user_review is True
        assert llm.call_count == 0

    async def test_an_answer_banked_for_another_employer_is_flagged(
        self, llm: FakeLLMProvider
    ) -> None:
        pipeline = _Pipeline(llm, company="Beta")
        await pipeline.save(_BANKED, _BANKED_ANSWER, company="Acme")
        elsewhere = await pipeline.ask("Describe your Python experience?")
        assert elsewhere.answer == _BANKED_ANSWER
        assert elsewhere.needs_user_review is True
        same_place = _Pipeline(llm, company="Acme")
        await same_place.save(_BANKED, _BANKED_ANSWER, company="Acme")
        at_home = await same_place.ask("Describe your Python experience?")
        assert at_home.needs_user_review is False

    async def test_an_unrelated_question_reaches_the_model(
        self, llm: FakeLLMProvider
    ) -> None:
        llm.when(purpose="answer_generation").returns(
            {
                "answer": "Python 3.11, and 3.12 in the newest services.",
                "confidence": 0.8,
            }
        )
        pipeline = _Pipeline(
            llm,
            knowledge=_knowledge(
                _fact(
                    "fact-1",
                    "Python Developer",
                    "Python services on Google Cloud Platform",
                )
            ),
        )
        await pipeline.save(_BANKED, _BANKED_ANSWER)
        answer = await pipeline.ask(_UNRELATED)
        assert answer.origin is AnswerOrigin.GENERATED
        assert answer.answer == "Python 3.11, and 3.12 in the newest services."
        assert llm.call_count == 1

    async def test_a_service_without_a_bank_generates_as_it_did_before(
        self, llm: FakeLLMProvider
    ) -> None:
        llm.when(purpose="answer_generation").returns(
            {"answer": "Six years of Python and FastAPI.", "confidence": 0.9}
        )
        pipeline = _Pipeline(
            llm,
            knowledge=_knowledge(
                _fact(
                    "fact-1",
                    "Python Developer",
                    "Python services on Google Cloud Platform",
                )
            ),
            with_bank=False,
        )
        answer = await pipeline.ask("Describe your Python experience?")
        assert answer.origin is AnswerOrigin.GENERATED
        assert answer.answer == "Six years of Python and FastAPI."
        assert llm.call_count == 1

    async def test_demographic_content_is_never_reused_from_the_bank(
        self, llm: FakeLLMProvider
    ) -> None:
        """The bank refuses to store demographic text, but a repository that
        already holds some is still behind the guard: nothing carrying a
        protected attribute leaves the process, wherever it came from."""
        pipeline = _Pipeline(llm)
        await pipeline.repository.add(
            BankedAnswer(
                id=AnswerId("raw-1"),
                candidate_id=_CANDIDATE,
                question=_BANKED,
                answer="I am a female developer.",
                category=QuestionCategory.OPEN_ENDED,
                approved_at=_NOW,
            )
        )
        answer = await pipeline.ask(_BANKED)
        assert answer.answer == "Prefer not to answer"
        assert answer.needs_user_review is True
        assert llm.call_count == 0


class TestEvidenceTier:
    async def test_a_near_exact_fact_title_leads_the_evidence(
        self, llm: FakeLLMProvider
    ) -> None:
        """The deterministic evidence tier, before keyword overlap: a fact
        whose own title the question restates is the best evidence there is,
        and it costs nothing to find."""
        llm.when(purpose="answer_generation").returns(
            {
                "answer": "I designed and shipped the retrieval pipeline.",
                "confidence": 0.9,
            }
        )
        facts = (
            _fact(
                "fact-1",
                "Backend Engineer",
                "Built a RAG platform with FastAPI and GCP",
            ),
            _fact(
                "fact-2",
                "RAG platform at Acme",
                "Designed and shipped the retrieval pipeline",
            ),
        )
        pipeline = _Pipeline(llm, knowledge=_knowledge(*facts), with_bank=False)
        answer = await pipeline.ask("Describe the RAG platform at Acme")
        assert answer.evidence_ids == ("fact-2", "fact-1")
        rendered = llm.calls_for("answer_generation")[0].rendered
        assert rendered.index("fact-2") < rendered.index("fact-1")

    async def test_keyword_overlap_ranks_the_rest(self, llm: FakeLLMProvider) -> None:
        llm.when(purpose="answer_generation").returns(
            {"answer": "FastAPI and GCP, mostly.", "confidence": 0.9}
        )
        facts = (
            _fact(
                "fact-1",
                "Backend Engineer",
                "Built a RAG platform with FastAPI and GCP",
            ),
            _fact(
                "fact-2",
                "RAG platform at Acme",
                "Designed and shipped the retrieval pipeline",
            ),
        )
        pipeline = _Pipeline(llm, knowledge=_knowledge(*facts), with_bank=False)
        answer = await pipeline.ask("Describe your FastAPI and GCP work")
        assert answer.evidence_ids == ("fact-1",)
