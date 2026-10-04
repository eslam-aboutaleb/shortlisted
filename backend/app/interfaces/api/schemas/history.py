"""Response models for interview intelligence (spec §35).

These are the wire form of `application/application/history.py`'s snapshots.
The shape that matters is the pairing of a value with its **provenance**:
every answer carries the origin column that produced it and whether the human
edited it, so a generated answer can never be read back as something the
candidate personally wrote - which is the whole risk in letting an agent
answer a form.

The three spec §35 questions each get one object, and each of those objects
can carry `null` together with a `note` naming the column that would have held
the value. That is not defensive padding: it is the difference between "we do
not know which CV you sent" and a plausible wrong answer a candidate repeats
in an interview.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class AnswerView(BaseModel):
    """One field, as it stood, with the provenance of its value."""

    field_id: str
    question: str
    #: `null` when the field was never filled. Never "" and never a placeholder.
    value: str | None = None
    question_type: str
    #: The persisted origin column. An `INFERRED` value is candidate-generated.
    origin: str
    edited_by_user: bool
    needs_user_input: bool


class ResumeView(BaseModel):
    """Which CV was sent, as far as the database records it."""

    version_id: str | None = None
    resume_id: str | None = None
    filename: str | None = None
    version_number: int | None = None
    #: The tailored text that was rendered. The stored original blob is never
    #: returned: a snapshot is what was sent.
    tailored_text: str | None = None
    note: str | None = None


class SalaryView(BaseModel):
    """What the candidate entered for pay. Never the posting's advertised range."""

    stated: str | None = None
    source: str | None = None
    field_id: str | None = None
    note: str | None = None


class JobView(BaseModel):
    """The posting, quoted back as it was when the application was made."""

    id: str
    title: str | None = None
    company: str | None = None
    url: str | None = None
    location: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    description_text: str = ""


class SubmissionView(BaseModel):
    """What the submission produced."""

    confirmed: bool
    submitted_at: datetime | None = None
    confirmation_reference: str | None = None
    confirmation_evidence: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None


class ApplicationStateView(BaseModel):
    """The lifecycle facts the snapshot is anchored to."""

    id: str
    job_id: str
    status: str
    mode: str
    created_at: datetime
    updated_at: datetime
    submitted_at: datetime | None = None


class SnapshotResponse(BaseModel):
    """One application's record of what was sent."""

    application: ApplicationStateView
    job: JobView | None = None
    answers: list[AnswerView] = Field(default_factory=list)
    resume: ResumeView = Field(default_factory=ResumeView)
    salary: SalaryView = Field(default_factory=SalaryView)
    submission: SubmissionView = Field(default_factory=lambda: SubmissionView(confirmed=False))


class SnapshotListResponse(BaseModel):
    """One page of snapshots. The cursor is opaque, as everywhere else."""

    items: list[SnapshotResponse] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


__all__ = [
    "AnswerView",
    "ApplicationStateView",
    "JobView",
    "ResumeView",
    "SalaryView",
    "SnapshotListResponse",
    "SnapshotResponse",
    "SubmissionView",
]
