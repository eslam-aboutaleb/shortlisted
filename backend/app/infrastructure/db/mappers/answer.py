"""The application-answer record, as persistence sees it.

One row of `application_answers`: a form field, the value
the run planned for it, and where that value came from.
The origin vocabulary here is the *persistence* one - the
column's check constraint predates the planner's review
vocabulary, so the mapper translates between the two
rather than widening the constraint.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ApplicationAnswerRecord:
    """One planned or user-supplied answer, persisted."""

    id: str
    candidate_id: str
    application_id: str
    field_id: str
    question_text: str
    question_type: str
    value: str | None
    origin: str
    confidence: float | None
    needs_user_input: bool
    edited_by_user: bool


@dataclass(frozen=True, slots=True)
class PriorUserAnswerRecord:
    """A candidate-edited answer eligible for exact-question reuse."""

    question_text: str
    question_type: str
    value: str


#: The planner's review vocabulary -> the column's constraint.
ORIGIN_TO_COLUMN: dict[str, str] = {
    "PROFILE": "PROFILE",
    "CV_FACT": "RESUME",
    "GENERATED_FROM_CV_AND_JD": "INFERRED",
    "USER_PROVIDED": "MANUAL",
    "PREVIOUS_ANSWER": "ANSWER_BANK",
    "NEEDS_USER": "UNKNOWN",
}


def origin_to_column(origin: str) -> str:
    """The column value for a planner origin."""
    return ORIGIN_TO_COLUMN.get(origin, "UNKNOWN")


def restored_review_origin(origin: str) -> str:
    """Restore only provenance this row can attest to after a process restart.

    CV/model evidence IDs are not persisted in answer rows. Without that
    evidence a reconstructed plan must ask for review rather than invent it.
    """
    return {"PROFILE": "PROFILE", "MANUAL": "USER_PROVIDED", "ANSWER_BANK": "PREVIOUS_ANSWER"}.get(
        origin, "NEEDS_USER"
    )


__all__ = [
    "ApplicationAnswerRecord",
    "PriorUserAnswerRecord",
    "origin_to_column",
    "restored_review_origin",
]
