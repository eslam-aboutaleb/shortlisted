"""Interview intelligence: what was actually sent (spec §35).

Spec §35 asks a candidate three questions *after* the submit button:

* "What did I tell Company X?"
* "Which CV version did I submit?"
* "What salary did I enter?"

The trap in all three is reconstructing the answer from current state. The
candidate has since edited the profile, deleted a resume, changed a career
fact and retitled a role, so an answer derived from the present would be a
reconstruction dressed up as a record. **This module only ever reads what was
persisted**, and the repository loads it in one transaction so the snapshot is
a single consistent view.

That leaves a second obligation, and it is the one this codebase cares about
most: **what was not recorded is reported as not recorded.** Three of the
things a snapshot is asked for are, today, columns nothing writes:

* the CV version - `application_answers.resume_version_id` exists and is read,
  but the planner's chosen resume is not persisted into it;
* the salary - present only when the vendor's form had a `SALARY`-typed field
  and the candidate answered it;
* the confirmation - `confirmation_reference` / `confirmation_evidence` are
  written by the submission use case, so an application that was never
  submitted has none.

For each of those the snapshot carries `None` **and** the name of the column
that would have carried it. Filling any of them from "the posting advertised
it" or "the most recent tailored version looks right" would be the invention
the product rules forbid: a snapshot that guesses is worse than one that says
it does not know, because a candidate relies on it in an interview.

Everything here is pure: no session, no repository, no framework. The router
loads rows and calls these functions, which is what lets the matching rules be
tested without a database.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.domain.common.text_norm import DEFAULT_NORMALIZER

#: The `application_answers.question_type` the ATS check constraint allows for a
#: salary field. It is the only trustworthy signal that a *stated* salary was
#: captured rather than inferred.
SALARY_QUESTION_TYPE: str = "SALARY"

#: The `question_type` the constraint allows for an attachment.
FILE_QUESTION_TYPE: str = "FILE"

#: Why the CV version is absent when it is.
CV_VERSION_UNRECORDED: str = (
    "no CV version is recorded for this application: "
    "application_answers.resume_version_id is null. The column exists and is "
    "read here, but no write path populates it, so the version that was "
    "attached cannot be named. The most recently tailored version is NOT a "
    "substitute - it may not be the one that was sent."
)

#: Why there is no CV version when the form never had an attachment field.
CV_ATTACHMENT_ABSENT: str = (
    "this application has no answer row of question_type = FILE, so the vendor's "
    "form had no attachment field and no CV version can be attached to it. "
    "This is not the same as the attachment existing but going unrecorded."
)

#: Why no salary is stated when none is.
SALARY_UNSTATED: str = (
    "no stated salary on this application: no answer row has "
    "question_type = SALARY, so either the vendor's form had no salary field "
    "or none was answered. The posting's advertised range is deliberately not "
    "used here - what the employer printed is not what the candidate entered."
)


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AnswerSnapshot:
    """One field as it stood: the value *and* where that value came from."""

    field_id: str
    question: str
    #: `None` when the field was never filled. Never "" and never a placeholder.
    value: str | None
    question_type: str
    #: The persisted provenance column: `PROFILE`, `RESUME`, `INFERRED`,
    #: `MANUAL`, `DEFAULT` or `UNKNOWN`. A value with `INFERRED` origin is a
    #: candidate-generated answer and the snapshot says so rather than
    #: presenting it as something the candidate wrote.
    origin: str
    edited_by_user: bool
    needs_user_input: bool

    def searchable(self) -> str:
        """The text a search term is matched against."""
        return " ".join(part for part in (self.question, self.value) if part)


@dataclass(frozen=True, slots=True)
class ResumeSnapshot:
    """Which CV was sent, as far as the database can say."""

    version_id: str | None = None
    resume_id: str | None = None
    filename: str | None = None
    version_number: int | None = None
    #: The tailored text that was rendered into the PDF. The *stored original
    #: blob* is deliberately absent: a snapshot is what was sent, and reading
    #: the candidate's uploaded document here would both widen the blast radius
    #: of a read and put an artefact in the payload that was never sent.
    tailored_text: str | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class SalarySnapshot:
    """What the candidate entered for pay."""

    stated: str | None = None
    #: The table the value came from, when there is one.
    source: str | None = None
    field_id: str | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    """The posting the application was made against."""

    job_id: str
    title: str | None = None
    company: str | None = None
    url: str | None = None
    location: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    description_text: str = ""

    def searchable(self) -> str:
        """The posting text a search term is matched against."""
        return " ".join(
            part
            for part in (self.company, self.title, " ".join(self.skills), self.description_text)
            if part
        )


@dataclass(frozen=True, slots=True)
class SubmissionSnapshot:
    """What the submission produced, if it produced anything."""

    #: `False` when nothing confirmed the application went out - which is not
    #: the same as `SUBMISSION_UNCERTAIN` being a failure.
    confirmed: bool = False
    submitted_at: datetime | None = None
    confirmation_reference: str | None = None
    confirmation_evidence: Mapping[str, Any] = field(default_factory=dict)
    note: str | None = None


@dataclass(frozen=True, slots=True)
class ApplicationSnapshot:
    """Everything spec §35 asks for, for one application."""

    application_id: str
    candidate_id: str
    #: The lifecycle status at read time.
    status: str
    #: The operation mode the application ran under (spec §43). It is part of
    #: the record because it decides whether a submission could have happened
    #: at all: `PREPARE_ONLY` never can, and a snapshot that omitted it would
    #: leave "was this sent?" unanswerable from the snapshot alone.
    mode: str
    #: `created_at` is the sort key the cursor resumes on.
    created_at: datetime
    updated_at: datetime
    job: JobSnapshot | None
    answers: tuple[AnswerSnapshot, ...] = ()
    resume: ResumeSnapshot = field(default_factory=ResumeSnapshot)
    salary: SalarySnapshot = field(default_factory=SalarySnapshot)
    submission: SubmissionSnapshot = field(default_factory=SubmissionSnapshot)

    def searchable(self) -> str:
        """Everything a free-text term may match, normalized once."""
        parts = [answer.searchable() for answer in self.answers]
        if self.job is not None:
            parts.append(self.job.searchable())
        if self.resume.filename:
            parts.append(self.resume.filename)
        if self.salary.stated:
            parts.append(self.salary.stated)
        return DEFAULT_NORMALIZER.normalize(" ".join(part for part in parts if part))


# ---------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------


def answer_snapshots(rows: Iterable[Any]) -> tuple[AnswerSnapshot, ...]:
    """The persisted answers, as snapshots, in field order.

    Only the columns `ApplicationAnswerRecord` carries are read, so the answer
    cannot depend on a mapper detail that persistence does not guarantee.
    """
    return tuple(
        AnswerSnapshot(
            field_id=str(row.field_id),
            question=str(row.question_text),
            value=row.value if row.value not in (None, "") else None,
            question_type=str(row.question_type),
            origin=str(row.origin),
            edited_by_user=bool(row.edited_by_user),
            needs_user_input=bool(row.needs_user_input),
        )
        for row in sorted(rows, key=lambda row: str(row.field_id))
    )


def resume_snapshot(
    answers: Sequence[AnswerSnapshot],
    version: Mapping[str, Any] | None,
) -> ResumeSnapshot:
    """Which CV was attached, and what is knowable about it.

    The version is found through the answers: a `FILE`-typed answer is the
    attachment field, and its `resume_version_id` is the link. Two different
    absences are reported differently, because they are different facts:

    * the form had no attachment field at all - nothing was attached to it;
    * the form had one and `resume_version_id` is null - which is the state
      today's write path produces, so it is the common case rather than an edge
      case, and it must read as an honest absence rather than an error.
    """
    if version is None:
        attached = any(answer.question_type == FILE_QUESTION_TYPE for answer in answers)
        return ResumeSnapshot(note=CV_VERSION_UNRECORDED if attached else CV_ATTACHMENT_ABSENT)
    return ResumeSnapshot(
        version_id=_text(version.get("version_id")),
        resume_id=_text(version.get("resume_id")),
        filename=_text(version.get("filename")),
        version_number=_number(version.get("version_number")),
        tailored_text=_text(version.get("tailored_text")),
        note=None,
    )


def salary_snapshot(answers: Sequence[AnswerSnapshot]) -> SalarySnapshot:
    """The stated salary, from the one answer row that can be one.

    `question_type = SALARY` is the only signal that a value was *entered*.
    A salary-looking question typed as `TEXT` is still the candidate's own
    words, so it is used as a fallback and the `source` says which row it was.

    **Why both branches stay.** This pair was called dead
    and a deletion was prepared: `question_type` is written from the
    planner's `FieldKind`, which has no `SALARY` member, so the planner
    cannot produce a SALARY-typed row and the primary branch cannot be
    reached through it. The deletion was reverted on evidence. The ATS check
    constraint permits the value, the persistence layer will store a row
    typed with it, and the interview-intelligence suite seeds exactly such a
    row to document what the payload reports for one - so the branch is live
    wherever that layer is, and deleting it silently stopped reporting
    those rows. The alternative propping it up with a `FieldKind.SALARY`
    member is not this module's to take either: the enum is shared with the
    planner and the field kinds, and a member nothing classifies with is
    the same dead code one level down.

    What the branch is *not* is an inference. The value is whatever the row
    carries - the answers payload in the same snapshot carries the `origin`
    that produced it, `INFERRED` included - and nothing here reads the
    posting: a function handed the answers and nothing else has no way to.
    """
    stated = [answer for answer in answers if answer.question_type == SALARY_QUESTION_TYPE]
    if not stated:
        fallback = [
            answer
            for answer in answers
            if "salary" in DEFAULT_NORMALIZER.normalize(answer.question)
        ]
        if not fallback:
            return SalarySnapshot(note=SALARY_UNSTATED)
        chosen = fallback[0]
    else:
        chosen = stated[0]
    return SalarySnapshot(
        stated=chosen.value,
        source="application_answers",
        field_id=chosen.field_id,
        note=None if chosen.value else SALARY_UNSTATED,
    )


def submission_snapshot(
    *,
    submitted_at: datetime | None,
    confirmation_reference: str | None,
    confirmation_evidence: Mapping[str, Any] | None,
) -> SubmissionSnapshot:
    """What the submission produced, without upgrading a click into a receipt.

    `confirmed` is true only when a confirmation reference or evidence exists.
    `SUBMITTED` without either is a state the engine reached on evidence it
    stored, so a row with neither is reported as unconfirmed rather than as a
    successful send: the difference is what the candidate is asked to rely on.
    """
    evidence = dict(confirmation_evidence or {})
    confirmed = bool(confirmation_reference) or bool(evidence)
    if confirmed:
        return SubmissionSnapshot(
            confirmed=True,
            submitted_at=submitted_at,
            confirmation_reference=confirmation_reference,
            confirmation_evidence=evidence,
            note=None,
        )
    return SubmissionSnapshot(
        confirmed=False,
        submitted_at=submitted_at,
        confirmation_reference=None,
        confirmation_evidence={},
        note=(
            "this application has no confirmation reference and no confirmation "
            "evidence, so nothing recorded that it reached the employer. "
            "applications.confirmation_reference and "
            "applications.confirmation_evidence are the columns that carry it."
        ),
    )


def build_snapshot(
    *,
    application_id: str,
    candidate_id: str,
    status: str,
    mode: str,
    created_at: datetime,
    updated_at: datetime,
    job: JobSnapshot | None,
    answers: Sequence[AnswerSnapshot],
    version: Mapping[str, Any] | None = None,
    submitted_at: datetime | None = None,
    confirmation_reference: str | None = None,
    confirmation_evidence: Mapping[str, Any] | None = None,
) -> ApplicationSnapshot:
    """Assemble one snapshot from rows already read in this transaction."""
    return ApplicationSnapshot(
        application_id=application_id,
        candidate_id=candidate_id,
        status=status,
        mode=mode,
        created_at=created_at,
        updated_at=updated_at,
        job=job,
        answers=tuple(answers),
        resume=resume_snapshot(answers, version),
        salary=salary_snapshot(answers),
        submission=submission_snapshot(
            submitted_at=submitted_at,
            confirmation_reference=confirmation_reference,
            confirmation_evidence=confirmation_evidence,
        ),
    )


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SnapshotQuery:
    """What a caller is looking for.

    Both terms are matched with the project's own `normalize`, so a search for
    `northwind` finds `Northwind Traders` and a query with a different case,
    width or invisible mark finds the same rows. An empty term matches
    everything; there is no term that can widen the *candidate* scope, because
    the candidate is not part of this query at all.
    """

    term: str | None = None
    company: str | None = None

    @property
    def normalized_term(self) -> str:
        return DEFAULT_NORMALIZER.normalize(self.term or "")

    @property
    def normalized_company(self) -> str:
        return DEFAULT_NORMALIZER.normalize(self.company or "")


def snapshot_matches(snapshot: ApplicationSnapshot, query: SnapshotQuery) -> bool:
    """Whether one snapshot answers the query.

    A company filter is a *substring of the posting's company*, not an exact
    match: a candidate remembers "Northwind", not
    "Northwind Traders International". A free-text term is matched against the
    posting text, the questions and the values together, because "what did I
    say about Kubernetes" is a question about the answers and the job.
    """
    company = query.normalized_company
    if company:
        actual = (
            DEFAULT_NORMALIZER.normalize(snapshot.job.company or "")
            if snapshot.job is not None
            else ""
        )
        if company not in actual:
            return False
    term = query.normalized_term
    return not (term and term not in snapshot.searchable())


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _number(value: Any) -> int | None:
    return None if value is None else int(value)


__all__ = [
    "CV_ATTACHMENT_ABSENT",
    "CV_VERSION_UNRECORDED",
    "FILE_QUESTION_TYPE",
    "SALARY_QUESTION_TYPE",
    "SALARY_UNSTATED",
    "AnswerSnapshot",
    "ApplicationSnapshot",
    "JobSnapshot",
    "ResumeSnapshot",
    "SalarySnapshot",
    "SnapshotQuery",
    "SubmissionSnapshot",
    "answer_snapshots",
    "build_snapshot",
    "resume_snapshot",
    "salary_snapshot",
    "snapshot_matches",
    "submission_snapshot",
]
