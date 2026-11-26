"""Unit tests for the unanswered-question triage queue (plan 27).

The queue's whole promise is four rules, and each of them is
asserted here rather than assumed:

* a question is recorded once, however many ways it is asked -
  through the answer bank's own normalizer, so the queue and the
  bank agree on what "the same question" means;
* the question text is encrypted at rest and comes back whole -
  the row holds an envelope, and only the store can open it;
* a banked question leaves the pending list without its row
  disappearing;
* one candidate's question is never another candidate's.

Everything here is in-memory: the queue is a fact about a form,
and a database would only add a way for the assertions to fail
for reasons that are not the rules'.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta

import pytest

from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.unmatched import (
    UnmatchedQuestion,
    UnmatchedQuestionStore,
)
from app.domain.common.errors import BlockedError
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import FieldKind
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.repositories.in_memory.unmatched import (
    InMemoryUnmatchedQuestionRepository,
)

pytestmark = pytest.mark.unit

KEY = bytes(range(32))
KEY_B64 = base64.urlsafe_b64encode(KEY).decode().rstrip("=")

CANDIDATE = CandidateId("triage-unit")
APPLICATION = ApplicationId("app-11111111-1111-1111-1111-111111111111")
T0 = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def _cipher() -> AesGcmCipher:
    return AesGcmCipher(EnvMasterKeyProvider(KEY_B64))


def _store() -> InMemoryUnmatchedQuestionRepository:
    return InMemoryUnmatchedQuestionRepository(cipher=_cipher())


def _question(
    text: str,
    *,
    index: int = 0,
    candidate_id: CandidateId = CANDIDATE,
    application_id: ApplicationId = APPLICATION,
    category: QuestionCategory = QuestionCategory.OPEN_ENDED,
    field_type: FieldKind = FieldKind.TEXTAREA,
) -> UnmatchedQuestion:
    return UnmatchedQuestion(
        id=f"q-{index}-{text[:6]}",
        candidate_id=candidate_id,
        application_id=application_id,
        question_text=text,
        field_type=field_type,
        category=category,
        created_at=T0 + timedelta(seconds=index),
    )


def _stored_row(store: InMemoryUnmatchedQuestionRepository) -> dict:
    """The one row the store wrote, as the storage holds it."""
    rows = store._session.committed_rows("unmatched_questions")
    assert len(rows) == 1
    return rows[0]


# ---------------------------------------------------------------------------
# The value object
# ---------------------------------------------------------------------------


def test_the_normalized_question_is_the_dedupe_key() -> None:
    """Two spellings of one question are one lesson.

    The normalizer is the answer bank's, reused: a question the bank
    can match is a question this queue should not keep collecting.
    """
    first = _question("Years of Python?")
    second = _question("  years of   PYTHON  ")

    assert first.normalized_question == second.normalized_question
    assert "?" not in first.normalized_question


def test_a_banked_question_is_not_pending() -> None:
    assert _question("Visa status?").is_banked is False

    banked = UnmatchedQuestion(
        id="q-1",
        candidate_id=CANDIDATE,
        application_id=APPLICATION,
        question_text="Visa status?",
        field_type=FieldKind.SELECT,
        category=QuestionCategory.WORK_AUTHORIZATION,
        created_at=T0,
        banked_at=T0 + timedelta(hours=1),
    )

    assert banked.is_banked is True


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


async def test_recording_one_question_round_trips_it() -> None:
    store = _store()
    question = await store.record(_question("What is your notice period?"))

    stored = await store.find(question.id, candidate_id=CANDIDATE)

    assert stored is not None
    assert stored.question_text == "What is your notice period?"
    assert stored.field_type is FieldKind.TEXTAREA
    assert stored.category is QuestionCategory.OPEN_ENDED
    assert stored.application_id == APPLICATION
    assert stored.banked_at is None


async def test_the_same_question_asked_again_adds_nothing() -> None:
    """The dedupe: one queue entry per question, whoever asks it.

    Both spellings collapse to one row, and the row that survives is
    the one that was already there - the first application that asked
    keeps its place in history.
    """
    store = _store()
    first = await store.record(_question("Desired salary?", index=0))
    second = await store.record(
        UnmatchedQuestion(
            id="q-second",
            candidate_id=CANDIDATE,
            application_id=ApplicationId("app-22222222-2222-2222-2222-222222222222"),
            question_text="desired salary",
            field_type=FieldKind.TEXT,
            category=QuestionCategory.SALARY,
            created_at=T0 + timedelta(minutes=5),
        )
    )

    assert second.id == first.id
    assert second.application_id == APPLICATION
    assert second.created_at == T0
    assert len(await store.list_pending(CANDIDATE)) == 1


async def test_a_different_candidate_may_be_asked_the_same_question() -> None:
    """The dedupe is per candidate: a shared question is not a shared answer."""
    store = _store()
    other = CandidateId("triage-unit-other")
    await store.record(_question("Notice period?", index=0))
    await store.record(_question("Notice period?", index=1, candidate_id=other))

    assert len(await store.list_pending(CANDIDATE)) == 1
    assert len(await store.list_pending(other)) == 1


async def test_the_stored_question_is_an_envelope_not_the_text() -> None:
    """Candidate data at rest: the row holds ciphertext.

    The proof is the row itself rather than a mock: the store wrote
    the question, and what it wrote cannot be read without the key.
    The one plaintext column is the dedupe key, which is the question
    in canonical form - lowercase, no punctuation - because that is
    what the unique constraint matches on, and rewriting it would
    destroy exactly what makes it a key.
    """
    store = _store()
    await store.record(_question("Are you a member of a union?"))

    row = _stored_row(store)

    assert row["question_text"].startswith("v1.")
    assert "Are you a member of a union?" not in row["question_text"]
    assert row["normalized_question"] == "are you a member of a union"


async def test_the_envelope_decrypts_only_under_its_own_context() -> None:
    """AAD is the row's id: an envelope cannot be replayed as another row."""
    store = _store()
    stored = await store.record(_question("Visa status?"))
    row = _stored_row(store)

    assert (
        _cipher().decrypt(
            row["question_text"], context=f"unmatched_question:{stored.id}"
        )
        == "Visa status?"
    )
    with pytest.raises(BlockedError):
        _cipher().decrypt(row["question_text"], context="unmatched_question:another-id")


async def test_pending_excludes_a_banked_question_but_keeps_its_row() -> None:
    store = _store()
    answered = await store.record(_question("Notice period?", index=0))
    await store.record(_question("Desired salary?", index=1))

    marked = await store.mark_banked(
        answered.id, candidate_id=CANDIDATE, banked_at=T0 + timedelta(hours=2)
    )

    assert marked is not None and marked.banked_at is not None
    assert [entry.question_text for entry in await store.list_pending(CANDIDATE)] == [
        "Desired salary?"
    ]
    # The row is still there: banking marks a question, it does not erase it.
    assert await store.find(answered.id, candidate_id=CANDIDATE) is not None


async def test_marking_a_foreign_candidates_question_marks_nothing() -> None:
    store = _store()
    question = await store.record(_question("Notice period?"))

    assert (
        await store.mark_banked(
            question.id, candidate_id=CandidateId("someone-else"), banked_at=T0
        )
        is None
    )
    assert len(await store.list_pending(CANDIDATE)) == 1


async def test_pending_is_ordered_oldest_first() -> None:
    store = _store()
    await store.record(_question("Second asked", index=1))
    await store.record(_question("First asked", index=0))

    pending = await store.list_pending(CANDIDATE)

    assert [entry.question_text for entry in pending] == ["First asked", "Second asked"]


def test_the_store_is_the_shape_the_engine_writes_through() -> None:
    """The engine's only coupling to persistence is this protocol."""
    assert isinstance(_store(), UnmatchedQuestionStore)
