"""Unit tests for the `answer_bank` repositories (plan 27).

The bank domain had no repository before this plan, and the two
implementations must agree with each other: where the in-memory
double and the SQL one diverge, a unit test passes and an
integration test fails. The properties pinned here are the ones
both must satisfy.

* listing is candidate-scoped, newest first;
* `update_fields` changes the editable columns and nothing else,
  keeps the approval moment a first approval recorded, and
  reports a foreign id as if it never existed;
* `delete` removes one row of the candidate's own and reports
  whether anything went;
* the similarity search ranks by cosine distance over the rows
  that carry a vector, and degrades to nothing rather than
  ranking by `NULL`.

Everything runs on `MemorySession`, so no database is involved.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.application_answer.answer_bank import BankedAnswer
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.ids import CandidateId
from app.domain.ports import FieldKind
from app.infrastructure.db.repositories.in_memory.answer_bank import (
    InMemoryAnswerBankRepository,
    cosine,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("bank-unit")
OTHER = CandidateId("bank-other")
T0 = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)


def _answer(
    *,
    question: str,
    answer: str = "One calendar month.",
    candidate_id: CandidateId = CANDIDATE,
    category: QuestionCategory = QuestionCategory.OPEN_ENDED,
    approved: bool = False,
    company: str | None = None,
    field_kind: FieldKind | None = None,
    variants: tuple[str, ...] = (),
    index: int = 0,
) -> BankedAnswer:
    return BankedAnswer(
        id=f"{index:032x}",
        candidate_id=candidate_id,
        question=question,
        answer=answer,
        category=category,
        field_kind=field_kind,
        variants=variants,
        approved_at=T0 if approved else None,
        company=company,
    )


def _repository() -> InMemoryAnswerBankRepository:
    return InMemoryAnswerBankRepository()


async def test_a_written_answer_round_trips_every_column() -> None:
    repository = _repository()
    saved = _answer(
        question="Notice period?",
        approved=True,
        company="Acme",
        field_kind=FieldKind.TEXT,
        variants=("How much notice do you give?",),
    )

    await repository.add(saved)
    stored = await repository.list_for(CANDIDATE)

    assert len(stored) == 1
    row = stored[0]
    assert row.id == saved.id
    assert row.question == "Notice period?"
    assert row.answer == "One calendar month."
    assert row.category is QuestionCategory.OPEN_ENDED
    assert row.is_approved is True
    assert row.company == "Acme"
    assert row.field_kind is FieldKind.TEXT
    assert row.variants == ("How much notice do you give?",)
    # A column-less field kind comes back as None, not as TEXT.
    assert _answer(question="Visa?", index=1).field_kind is None


async def test_a_missing_kind_round_trips_as_none_not_as_text() -> None:
    """The one mapping decision, pinned: `UNKNOWN` means no kind recorded."""
    repository = _repository()
    recorded = _answer(question="Employment type?", field_kind=None)
    explicit = _answer(question="Notice period?", index=1, field_kind=FieldKind.UNKNOWN)

    await repository.add(recorded)
    await repository.add(explicit)

    stored = await repository.list_for(CANDIDATE)
    kinds = {row.question: row.field_kind for row in stored}

    assert kinds["Employment type?"] is None
    assert kinds["Notice period?"] is None


async def test_listing_is_candidate_scoped_newest_first() -> None:
    repository = _repository()
    first = _answer(question="First asked", index=1)
    second = _answer(question="Second asked", index=2)
    foreign = _answer(question="Their question", candidate_id=OTHER, index=3)

    await repository.add(foreign)
    await repository.add(first)
    await repository.add(second)

    mine = await repository.list_for(CANDIDATE)
    theirs = await repository.list_for(OTHER)

    assert [row.question for row in mine] == ["Second asked", "First asked"]
    assert [row.question for row in theirs] == ["Their question"]


async def test_updating_records_the_first_approval_and_keeps_it() -> None:
    repository = _repository()
    saved = _answer(question="Notice period?", index=4)
    await repository.add(saved)

    first = await repository.update_fields(
        saved.id, candidate_id=CANDIDATE, approve_at=T0
    )
    again = await repository.update_fields(
        saved.id, candidate_id=CANDIDATE, approve_at=T0 + timedelta(days=1)
    )
    withdrawn = await repository.update_fields(
        saved.id, candidate_id=CANDIDATE, withdraw_approval=True
    )

    assert first is not None and first.is_approved is True
    # The first approval stands: a re-approval is not a new approval.
    assert again is not None and again.approved_at == T0
    assert withdrawn is not None and withdrawn.approved_at is None
    assert withdrawn.is_approved is False


async def test_updating_changes_the_answer_and_nothing_else() -> None:
    repository = _repository()
    saved = _answer(question="Notice period?", approved=True, company="Acme", index=5)
    await repository.add(saved)

    updated = await repository.update_fields(
        saved.id, candidate_id=CANDIDATE, answer="Two weeks."
    )

    assert updated is not None
    assert updated.answer == "Two weeks."
    assert updated.question == "Notice period?"
    assert updated.company == "Acme"
    assert updated.is_approved is True
    assert updated.approved_at == T0


async def test_updating_a_foreign_answer_reports_nothing() -> None:
    repository = _repository()
    foreign = _answer(question="Their question", candidate_id=OTHER, index=6)
    await repository.add(foreign)

    assert (
        await repository.update_fields(
            foreign.id, candidate_id=CANDIDATE, answer="Gone."
        )
        is None
    )
    assert (await repository.list_for(OTHER))[0].answer == "One calendar month."


async def test_deleting_removes_one_row_and_reports_whether_it_went() -> None:
    repository = _repository()
    doomed = _answer(question="Notice period?", index=7)
    kept = _answer(question="Visa status?", index=8)
    await repository.add(doomed)
    await repository.add(kept)

    assert await repository.delete(doomed.id, candidate_id=CANDIDATE) is True
    assert await repository.delete(doomed.id, candidate_id=CANDIDATE) is False
    remaining = await repository.list_for(CANDIDATE)

    assert [row.question for row in remaining] == ["Visa status?"]


async def test_deleting_a_foreign_answer_reports_nothing() -> None:
    repository = _repository()
    foreign = _answer(question="Their question", candidate_id=OTHER, index=9)
    await repository.add(foreign)

    assert await repository.delete(foreign.id, candidate_id=CANDIDATE) is False
    assert len(await repository.list_for(OTHER)) == 1


async def test_a_write_is_visible_to_the_next_read() -> None:
    """The double writes through, the way the other doubles do.

    `MemoryRepository._replace` appends to the session's committed rows,
    so a test that writes through the bank and reads through it sees the
    write without an explicit commit - which is exactly how the seed in
    the API integration suite works.
    """
    repository = _repository()
    saved = _answer(question="Notice period?", index=10)

    await repository.add(saved)

    assert await repository.list_for(CANDIDATE) == [saved]


async def test_the_similarity_search_ranks_by_cosine_distance() -> None:
    repository = _repository()
    near = _answer(question="Notice period?", index=11)
    far = _answer(question="Visa status?", index=12)
    closest = _answer(question="How much notice?", index=13)
    await repository.add(near)
    await repository.add(far)
    await repository.add(closest)
    # Vectors the map row would carry, seeded the way a retrieval test
    # seeds them: directly, because no writer embeds on the save path.
    rows = repository._session.committed.setdefault("answer_bank", [])
    vectors = {
        str(near.id): [1.0, 0.0, 0.0],
        str(far.id): [0.0, 1.0, 0.0],
        str(closest.id): [0.9, 0.1, 0.0],
    }
    for row in rows:
        row["embedding"] = vectors[str(row["id"])]

    ranked = await repository.search_similar(CANDIDATE, [1.0, 0.0, 0.0], limit=2)

    assert [row.question for row in ranked] == ["Notice period?", "How much notice?"]


async def test_the_similarity_search_ignores_rows_without_a_vector() -> None:
    """A row nobody embedded is not ranked by `NULL`."""
    repository = _repository()
    unembedded = _answer(question="Notice period?", index=14)
    embedded = _answer(question="Visa status?", index=15)
    await repository.add(unembedded)
    await repository.add(embedded)
    for row in repository._session.committed.setdefault("answer_bank", []):
        if str(row["id"]) == str(embedded.id):
            row["embedding"] = [1.0, 0.0]

    ranked = await repository.search_similar(CANDIDATE, [1.0, 0.0], limit=5)

    assert [row.question for row in ranked] == ["Visa status?"]


def test_cosine_degrades_to_zero_instead_of_dividing_by_zero() -> None:
    assert cosine([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert cosine([], [1.0]) == 0.0
    assert cosine([1.0], [1.0, 2.0]) == 0.0
