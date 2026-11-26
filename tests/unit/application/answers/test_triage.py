"""Unit tests for the unanswered-question triage use case (plan 27).

Banking a queued question is the one write this queue makes,
and the tests here pin what it is and is not:

* it goes through `AnswerBank.save` with `approved=True`, so
  the saved answer is servable the moment it exists;
* the bank's gates are the gates: an EEO question and an
  answer the sensitive-data scan refuses are both answered
  with a `PermanentError`, and in both cases the question
  stays in the queue - a refusal is a reason to try again;
* banking marks the question rather than deleting it, and
  marking it twice is refused rather than answered twice;
* nothing here calls a model or an embedding provider.
"""

from __future__ import annotations

import base64
import itertools
from datetime import UTC, datetime

import pytest

from app.application.answers.triage import UnansweredQuestionTriage
from app.domain.application_answer.answer_bank import AnswerBank
from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.unmatched import UnmatchedQuestion
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import FieldKind
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.repositories.in_memory.answer_bank import (
    InMemoryAnswerBankRepository,
)
from app.infrastructure.db.repositories.in_memory.unmatched import (
    InMemoryUnmatchedQuestionRepository,
)
from app.infrastructure.embeddings.fake_embeddings import FakeEmbeddingProvider

pytestmark = pytest.mark.unit

KEY = bytes(range(32))
KEY_B64 = base64.urlsafe_b64encode(KEY).decode().rstrip("=")

CANDIDATE = CandidateId("triage-bank")
APPLICATION = ApplicationId("app-33333333-3333-3333-3333-333333333333")
T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def embeddings() -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider()


@pytest.fixture
def repository() -> InMemoryAnswerBankRepository:
    return InMemoryAnswerBankRepository()


@pytest.fixture
def bank(
    repository: InMemoryAnswerBankRepository, embeddings: FakeEmbeddingProvider
) -> AnswerBank:
    return AnswerBank(
        repository=repository,
        embeddings=embeddings,
        candidate_id=CANDIDATE,
        clock=FrozenClock(T0),
        ids=SequentialGenerator("answer"),
    )


def _cipher() -> AesGcmCipher:
    return AesGcmCipher(EnvMasterKeyProvider(KEY_B64))


_QUESTION_IDS = itertools.count(1)


def _queue(
    *,
    text: str = "What is your notice period?",
    category: QuestionCategory = QuestionCategory.OPEN_ENDED,
    field_type: FieldKind = FieldKind.TEXTAREA,
) -> UnmatchedQuestion:
    return UnmatchedQuestion(
        id=f"q-{next(_QUESTION_IDS)}",
        candidate_id=CANDIDATE,
        application_id=APPLICATION,
        question_text=text,
        field_type=field_type,
        category=category,
        created_at=T0,
    )


def _triage(
    bank: AnswerBank,
) -> tuple[UnansweredQuestionTriage, InMemoryUnmatchedQuestionRepository]:
    store = InMemoryUnmatchedQuestionRepository(cipher=_cipher())
    triage = UnansweredQuestionTriage(
        store=store, bank=bank, clock=FrozenClock(T0), candidate_id=CANDIDATE
    )
    return triage, store


async def test_the_pending_list_is_the_candidates_own(bank: AnswerBank) -> None:
    triage, store = _triage(bank)
    await store.record(_queue(text="Notice period?"))
    await store.record(_queue(text="Desired salary?", category=QuestionCategory.SALARY))
    banked = await store.record(_queue(text="Visa status?"))
    await store.mark_banked(banked.id, candidate_id=CANDIDATE, banked_at=T0)

    pending = await triage.list_pending()

    assert [entry.question_text for entry in pending] == [
        "Notice period?",
        "Desired salary?",
    ]


async def test_banking_one_writes_an_approved_answer_and_marks_the_entry(
    bank: AnswerBank,
) -> None:
    triage, store = _triage(bank)
    entry = await store.record(_queue())

    saved, marked = await triage.bank_one(entry.id, answer="One calendar month.")

    assert saved.is_approved is True
    assert saved.question == "What is your notice period?"
    assert saved.answer == "One calendar month."
    assert saved.category is QuestionCategory.OPEN_ENDED
    assert saved.field_kind is FieldKind.TEXTAREA
    assert marked.banked_at == T0
    # The bank's own view agrees: the answer would now be served.
    assert await bank.find_by_question("What is your notice period?") is not None
    assert await triage.list_pending() == []


async def test_banking_carries_the_candidates_own_variants(bank: AnswerBank) -> None:
    triage, store = _triage(bank)
    entry = await store.record(_queue())

    saved, _marked = await triage.bank_one(
        entry.id,
        answer="One calendar month.",
        variants=("How much notice do you give?",),
    )

    assert set(saved.normalized_variants()) == {
        "what is your notice period",
        "how much notice do you give",
    }


async def test_an_eeo_question_is_refused_and_stays_in_the_queue(
    bank: AnswerBank,
) -> None:
    """The restricted-category gate, on the queue's own write path.

    The refusal is the bank's: `AnswerBank.save` refuses EEO before
    anything is written, so the entry's `banked_at` is untouched and
    the question is still waiting for an answer.
    """
    triage, store = _triage(bank)
    entry = await store.record(
        _queue(
            text="Which racial group do you identify with?",
            category=QuestionCategory.EEO,
        )
    )

    with pytest.raises(PermanentError) as exc:
        await triage.bank_one(entry.id, answer="Prefer not to answer")

    assert "EEO and LEGAL" in str(exc.value)
    assert exc.value.details["category"] == "eeo"
    still = await store.find(entry.id, candidate_id=CANDIDATE)
    assert still is not None and still.banked_at is None
    assert (
        await bank.find_by_question("Which racial group do you identify with?") is None
    )


async def test_an_answer_carrying_demographic_content_is_refused(
    bank: AnswerBank,
) -> None:
    """The sensitive-data gate, on the queue's own write path.

    Same shape as the restricted category: nothing is written, the
    entry stays pending, and the reason travels with the error.
    """
    triage, store = _triage(bank)
    entry = await store.record(_queue())

    with pytest.raises(PermanentError) as exc:
        await triage.bank_one(entry.id, answer="I am a 45 year old African man.")

    assert "demographic content" in str(exc.value)
    still = await store.find(entry.id, candidate_id=CANDIDATE)
    assert still is not None and still.banked_at is None
    assert await bank.find_by_question("What is your notice period?") is None


async def test_an_empty_answer_is_refused_and_stays_in_the_queue(
    bank: AnswerBank,
) -> None:
    """The candidate's words, or nothing: a blank answer is not an answer."""
    triage, store = _triage(bank)
    entry = await store.record(_queue())

    with pytest.raises(PermanentError):
        await triage.bank_one(entry.id, answer="   ")

    assert len(await triage.list_pending()) == 1


async def test_banking_the_same_question_twice_is_refused(
    bank: AnswerBank, repository: InMemoryAnswerBankRepository
) -> None:
    """One question, one answer.

    The second call would write a second copy of the same answer and
    move the entry's `banked_at`; both are refused by name.
    """
    triage, store = _triage(bank)
    entry = await store.record(_queue())

    await triage.bank_one(entry.id, answer="One calendar month.")
    with pytest.raises(PermanentError) as exc:
        await triage.bank_one(entry.id, answer="Two weeks instead.")

    assert "waiting in the queue" in str(exc.value)
    assert await triage.list_pending() == []
    # One answer, not two: the bank holds the first one only, and the
    # second wording never reached it.
    banked = await repository.list_for(CANDIDATE)
    assert [answer.answer for answer in banked] == ["One calendar month."]


async def test_an_id_that_is_not_in_the_queue_is_refused(bank: AnswerBank) -> None:
    """A foreign id is not a pending question, and must not read as one."""
    triage, _store = _triage(bank)

    with pytest.raises(PermanentError):
        await triage.bank_one("q-someone-elses", answer="One calendar month.")

    assert await bank.find_by_question("What is your notice period?") is None


async def test_nothing_embedded_on_the_write_path(
    bank: AnswerBank, embeddings: FakeEmbeddingProvider
) -> None:
    """No embedding call and no model call: the queue never inferred text."""
    triage, store = _triage(bank)
    entry = await store.record(_queue())

    await triage.bank_one(entry.id, answer="One calendar month.")

    assert embeddings.calls == []
