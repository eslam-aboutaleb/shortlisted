"""`salary_snapshot`: the candidate's own pay answer, or an honest absence.

The `SALARY` question type was believed unreachable: a
`question_type = "SALARY"` row appears to be impossible to write, because the
planner's `FieldKind` has no `SALARY` member. Two fixes were offered - add
the enum member, or delete the branch - and neither was taken, because the
evidence contradicted the premise: the ATS check constraint permits the
value, and a seeded row documents what the payload reports for one.
Deleting the branch silently stopped reporting those rows, and an
enum member nothing classifies with is the same dead code one level down.

What these tests pin is therefore the behaviour as it stands and *why*:

* a row typed `SALARY` is read even when its question never says "pay",
  because the type is the stronger signal;
* a salary-looking question typed as `TEXT` is the candidate's own words
  and is used as the fallback, with `field_id` naming the row;
* both carry the value the row carries - the answers payload in the same
  snapshot carries the `origin` that produced it - and an unanswered one is
  an absence, not a zero and not a guess.

The posting's advertised range is not even reachable from here: this
function is handed the answers and nothing else, which is the strongest
form of "never infer salary".
"""

from __future__ import annotations

import pytest

from app.application.application.history import (
    SALARY_QUESTION_TYPE,
    SALARY_UNSTATED,
    AnswerSnapshot,
    salary_snapshot,
)
from app.domain.ports import FieldKind

pytestmark = pytest.mark.unit


def _answer(
    *,
    field_id: str = "salary",
    question: str = "What are your salary expectations?",
    value: str | None = "EGP 45,000 per month",
    question_type: str = "TEXT",
    origin: str = "MANUAL",
) -> AnswerSnapshot:
    """One answer row as persistence carries it.

    `origin=MANUAL` is the user-provided provenance column: the candidate
    typed this themselves, which is the strongest kind of value a salary
    snapshot can carry.
    """
    return AnswerSnapshot(
        field_id=field_id,
        question=question,
        value=value,
        question_type=question_type,
        origin=origin,
        edited_by_user=True,
        needs_user_input=False,
    )


def test_the_planner_cannot_classify_a_field_as_salary() -> None:
    """Why a `SALARY` row is unusual, as a test.

    `question_type` is written from the planner's `FieldKind`, so this enum
    is the reason the branch's premise was believed: the planner has no way
    to produce a SALARY-typed row. The value still exists - see the next
    test - because the check constraint permits it and the persistence
    layer stores what the API hands it.
    """
    assert {kind.value for kind in FieldKind}.isdisjoint({SALARY_QUESTION_TYPE})


def test_a_row_typed_salary_is_read_even_when_the_question_never_says_pay() -> None:
    """The primary branch wins, and that is the point of it.

    "What are you expecting?" says nothing about pay, but the row's own
    type does - which is exactly what the seeded example documents with a
    row like this. Deleting the branch stopped reporting it.
    """
    answers = (_answer(question="What are you expecting?", question_type="SALARY"),)

    snapshot = salary_snapshot(answers)

    assert snapshot.stated == "EGP 45,000 per month"
    assert snapshot.field_id == "salary"
    assert snapshot.source == "application_answers"
    assert snapshot.note is None


def test_the_candidates_own_answer_is_the_stated_salary() -> None:
    """The fallback: a salary-looking question the candidate answered."""
    answers = (_answer(),)

    snapshot = salary_snapshot(answers)

    assert snapshot.stated == "EGP 45,000 per month"
    assert snapshot.field_id == "salary"
    assert snapshot.source == "application_answers"
    assert snapshot.note is None


def test_an_unanswered_salary_question_is_an_absence_not_a_guess() -> None:
    answers = (_answer(value=None),)

    snapshot = salary_snapshot(answers)

    assert snapshot.stated is None
    assert snapshot.note == SALARY_UNSTATED


def test_an_application_with_no_salary_question_states_none() -> None:
    answers = (
        _answer(
            field_id="notice", question="What is your notice period?", value="30 days"
        ),
    )

    snapshot = salary_snapshot(answers)

    assert snapshot.stated is None
    assert snapshot.note == SALARY_UNSTATED


def test_a_value_in_another_field_is_never_read_as_pay() -> None:
    """Only a salary-looking *question* is pay; an amount elsewhere is not."""
    answers = (
        _answer(field_id="bonus", question="Bonus expectations", value="EGP 100,000"),
    )

    snapshot = salary_snapshot(answers)

    assert snapshot.stated is None
    assert snapshot.note == SALARY_UNSTATED


def test_the_first_salary_question_by_field_id_is_the_one_used() -> None:
    """Deterministic: `answer_snapshots` orders rows by field id."""
    answers = (
        _answer(field_id="a_expected", question="Expected salary", value="EGP 40,000"),
        _answer(field_id="b_current", question="Current salary", value="EGP 30,000"),
    )

    snapshot = salary_snapshot(answers)

    assert snapshot.field_id == "a_expected"
    assert snapshot.stated == "EGP 40,000"
