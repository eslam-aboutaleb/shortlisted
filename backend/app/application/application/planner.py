"""The application planner (spec §26, §30).

Planning is the step between "a form was extracted" and "a human
reviews what will be sent". It answers one question per field - what
value goes here, and where did it come from - and it answers it as
data: an `ApplicationPlan` is a value object the review screen
renders and the candidate corrects. The planner never fills a page,
never writes to storage and never submits, because a plan that had
already been applied could not be reviewed.

Every answer therefore carries its origin, and the origin vocabulary
is deliberately closed (`FieldOrigin`): six labels, no "probably".
A reviewer who cannot tell whether a sentence came from their CV or
from a model cannot check it, and an uncheckable sentence is an
invented one.

Four rules shape the composition:

* **Nothing is filled to be filled.** A required field with no
  grounded answer is flagged, never padded with a plausible value.
* **Generation is not enough.** A generated answer goes through
  the truthfulness validator before it is planned, and an
  answer carrying an unsupported claim is routed to the user whole -
  it is never trimmed, because a trimmed answer is still an answer
  the candidate never approved.
* **The validator is not optional.** The planner refuses to be built
  without one, because a safety property that depends on every call
  site remembering to pass the validator is not a safety property.
  A generated answer that names no evidence is routed to the user
  for the same reason: a sentence a reviewer cannot trace is a
  sentence nobody approved.
* **A draft is not an answer.** When the agent writes text for a
  question the documents could not answer, the text travels as
  `draft` and never as `answer`, so every gate that decides what
  may be sent keeps deciding no.
* **Attachments are identifiers.** A FILE field carries the selected
  `ResumeId` and never a path: the browser attaches a stored object,
  and the planner has no business knowing where it lives.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.application.answers.generate import AnswerGenerationService
from app.application.answers.standing_rules import StandingRules
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.complexity import (
    ATSSignals,
    ComplexityEstimate,
    estimate_complexity,
)
from app.application.capabilities.external import ErrorCode, ToolError
from app.application.llm_scope import budgeted_application
from app.domain.application.state_machine import (
    SUBMITTING_MODES as _SUBMITTING_MODES,
)
from app.domain.application_answer.answer import AnswerOrigin, GeneratedAnswer
from app.domain.application_answer.answer_bank import normalize_question
from app.domain.application_answer.classification import (
    ApplicationQuestion,
    QuestionCategory,
    question_from_field,
)
from app.domain.application_answer.sensitive import is_restricted, placeholder_answer
from app.domain.candidate.sensitive_data import SensitiveDataScan
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, JobId, ResumeId
from app.domain.common.text_norm import stable_hash
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    FieldKind,
    OperationMode,
    ResumeSelectionStrategy,
)
from app.domain.resume.resume import Resume


class FieldOrigin(StrEnum):
    """Where a planned answer came from, for the review screen.

    The vocabulary is closed on purpose. "Model said so" is not a
    provenance: a reviewer can only challenge a sentence whose source
    they can check, so a generated answer names its evidence and the
    CV and JD that shaped it, and anything unaccounted for is
    `NEEDS_USER`.
    """

    #: Read from the structured profile.
    PROFILE = "PROFILE"
    #: Read from a career fact the CV states.
    CV_FACT = "CV_FACT"
    #: Written by the model from CV evidence and the job description.
    GENERATED_FROM_CV_AND_JD = "GENERATED_FROM_CV_AND_JD"
    #: Typed by the candidate for this application.
    USER_PROVIDED = "USER_PROVIDED"
    #: Reused from the candidate's exact previous answer for this employer.
    PREVIOUS_ANSWER = "PREVIOUS_ANSWER"
    #: No answer the system is willing to send; the candidate decides.
    NEEDS_USER = "NEEDS_USER"


#: The only mode that may ever reach `SUBMITTED`.
#:
#: Re-exported from the state machine rather than redeclared: the
#: submission gate must have exactly one authority, or a mode
#: added to one list and not the other would pass a use case's
#: pre-flight check and then be refused - or worse, the reverse.
#: A use case needs to ask the question *before* it starts work,
#: which is what this alias is for.
SUBMITTING_MODES: Final[frozenset[OperationMode]] = _SUBMITTING_MODES
_sensitive_data_scan = SensitiveDataScan()
_SENSITIVE_ANSWER_QUESTION_TERMS = (
    "password",
    "passcode",
    "verification code",
    "one time code",
    "otp",
    "secret",
    "token",
    "social security",
    "ssn",
    "bank account",
    "credit card",
)


@dataclass(frozen=True, slots=True)
class PreviousUserAnswer:
    """A candidate-edited answer scoped to the current employer."""

    question: str
    answer: str


#: How an answer's own provenance maps onto the review vocabulary.
#: `DEFAULT` is the answer engine's placeholder, which by
#: construction carries no claim about the candidate, so it is a user
#: decision rather than an answer.
_ORIGIN_BY_ANSWER: Final[dict[AnswerOrigin, FieldOrigin]] = {
    AnswerOrigin.PROFILE: FieldOrigin.PROFILE,
    AnswerOrigin.FACT: FieldOrigin.CV_FACT,
    AnswerOrigin.GENERATED: FieldOrigin.GENERATED_FROM_CV_AND_JD,
    AnswerOrigin.DEFAULT: FieldOrigin.NEEDS_USER,
}


def mode_allows_submission(mode: OperationMode) -> bool:
    """Whether a run in `mode` may ever reach `SUBMITTED`."""
    return mode in SUBMITTING_MODES


@dataclass(frozen=True, slots=True)
class PlannedField:
    """One field, the value planned for it, and where that value came from.

    `answer` is empty for a FILE field: an attachment is identified
    by `resume_id`, and a CV filename written into `answer` would be
    filled into a text control the moment a form and a plan met.
    `note` carries the reason a field needs the user, so the review
    screen can say *why* rather than only *what*.

    `draft` is the agent's own text for a question the documents
    could not answer, and it is deliberately *not* an answer: it
    lives beside `answer` rather than in it, so every rule that
    asks "is this field answered?" - `is_answered`, the submission
    checklist, the pause a run takes for an unanswered question -
    keeps answering no. A draft is something the candidate reads,
    edits and confirms; a draft in `answer` would be text the
    system was willing to send.
    """

    field_id: str
    label: str
    kind: FieldKind
    required: bool
    category: QuestionCategory
    answer: str = ""
    origin: FieldOrigin = FieldOrigin.NEEDS_USER
    confidence: float = 0.0
    evidence_ids: tuple[str, ...] = ()
    resume_id: ResumeId | None = None
    options: tuple[str, ...] = ()
    step_index: int = 0
    section: str | None = None
    note: str | None = None
    draft: str = ""

    @property
    def is_answered(self) -> bool:
        """Whether the field carries a value the engine could send."""
        return bool(self.answer.strip()) or self.resume_id is not None

    @property
    def is_draft(self) -> bool:
        """Whether the agent drafted text the candidate has not confirmed."""
        return bool(self.draft.strip())

    @property
    def needs_user(self) -> bool:
        """Whether this field is a decision the candidate must make."""
        return self.origin is FieldOrigin.NEEDS_USER

    @property
    def is_required_unanswered(self) -> bool:
        """A required field the plan could not fill."""
        return self.required and not self.is_answered

    @property
    def is_attachment(self) -> bool:
        """Whether the value is a stored resume rather than text."""
        return self.resume_id is not None

    @property
    def is_submittable(self) -> bool:
        """Whether a submission checklist may fill this field from the plan.

        The one structural rule of planned generation: a field whose origin
        is `GENERATED_FROM_CV_AND_JD` and whose `evidence_ids` are empty is
        never submittable, however confident its text looks. Every other
        origin is checkable by the reviewer - a profile value, a career
        fact, the candidate's own answer - so the rule narrows only to
        ungrounded generation and never widens what may be sent.
        """
        if self.origin is FieldOrigin.GENERATED_FROM_CV_AND_JD:
            return bool(self.evidence_ids)
        return self.origin is not FieldOrigin.NEEDS_USER


@dataclass(frozen=True, slots=True)
class ApplicationPlan:
    """A reviewable plan: every field, its value, and its origin.

    The plan is the *only* output of planning. It holds no browser,
    no page and no persistence handle, so it can be rendered, stored,
    compared against another plan, or discarded without any of that
    having happened.
    """

    job_id: JobId
    fields: tuple[PlannedField, ...] = ()
    resume_id: ResumeId | None = None
    application_id: ApplicationId | None = None
    mode: OperationMode = OperationMode.PREPARE_ONLY
    complexity: ComplexityEstimate | None = None
    warnings: tuple[str, ...] = ()
    listing_content_hash: str | None = None

    def field(self, field_id: str) -> PlannedField | None:
        """The planned field with this id, or None."""
        for planned in self.fields:
            if planned.field_id == field_id:
                return planned
        return None

    @property
    def required_unanswered(self) -> tuple[PlannedField, ...]:
        """Required fields the plan could not fill."""
        return tuple(planned for planned in self.fields if planned.is_required_unanswered)

    @property
    def needs_user(self) -> tuple[PlannedField, ...]:
        """Fields that are the candidate's decision, answered or not."""
        return tuple(planned for planned in self.fields if planned.needs_user)

    @property
    def drafts(self) -> tuple[PlannedField, ...]:
        """Fields carrying the agent's unconfirmed draft.

        Every one of them is also in `needs_user` and, when required, in
        `required_unanswered`: a draft answers nothing, which is why the
        submission checklist and the run's own pause both still treat it
        as missing. The separate view exists for the review screen, which
        has to show the text rather than only the fact that it is absent.
        """
        return tuple(planned for planned in self.fields if planned.is_draft)

    @property
    def origins(self) -> Mapping[str, FieldOrigin]:
        """Field id -> origin, the provenance view the review screen renders."""
        return {planned.field_id: planned.origin for planned in self.fields}

    @property
    def needs_review(self) -> bool:
        """Whether the plan is not ready to be approved as it stands.

        True when anything is unanswered, ungrounded or unresolved.
        The submission checklist re-derives this rather than trusting
        a stored flag, so it is a property of the data, not a step
        somebody remembered to run.
        """
        return bool(self.required_unanswered or self.needs_user)

    @property
    def may_submit(self) -> bool:
        """Whether this plan's mode could ever reach `SUBMITTED`."""
        return mode_allows_submission(self.mode)

    @property
    def unanswered(self) -> tuple[PlannedField, ...]:
        """Every field with no value, required or not."""
        return tuple(planned for planned in self.fields if not planned.is_answered)

    @property
    def unsubmittable(self) -> tuple[PlannedField, ...]:
        """Fields a submission checklist must never fill from this plan.

        The checklist re-derives this from the data rather than trusting a
        stored flag, so an ungrounded generated field cannot reach an
        employer by being forgotten.
        """
        return tuple(planned for planned in self.fields if not planned.is_submittable)


class ApplicationPlanner:
    """Turns a job and an extracted form into a reviewable plan.

    Composes answer generation and truthfulness validation
    per field, and selects the attachment through the domain's
    resume-selection strategies rather than choosing a file itself.
    Deterministic: the same job, form and dependencies yield the same
    plan, so a re-run cannot quietly send a different CV.

    The truthfulness validator is required, not optional: without it
    `_unsupported_claims` would have to assume generated text is
    grounded, and the plan would mark it `GENERATED_FROM_CV_AND_JD`
    with no check behind it. Construction refuses instead.
    """

    def __init__(
        self,
        *,
        answers: AnswerGenerationService | None = None,
        validator: TruthfulnessValidator | None = None,
        resume_selection: ResumeSelectionStrategy | None = None,
        user_answers: Mapping[str, str] | None = None,
        previous_user_answers: Sequence[PreviousUserAnswer] = (),
        standing: StandingRules | None = None,
    ) -> None:
        if validator is None:
            raise PermanentError(
                "the application planner requires a truthfulness validator; "
                "a planner without one would plan generated text unchecked",
            )
        self._answers = answers
        self._standing = standing
        self._validator = validator
        self._resume_selection = resume_selection
        self._user_answers = dict(user_answers or {})
        self._previous_user_answers: dict[str, str] = {}
        for previous in previous_user_answers:
            key = normalize_question(previous.question)
            value = previous.answer.strip()
            asks_for_secret = any(term in key for term in _SENSITIVE_ANSWER_QUESTION_TERMS)
            if key and value and not asks_for_secret and not _sensitive_data_scan.scan(value):
                self._previous_user_answers.setdefault(key, value)

    @property
    def user_answers(self) -> Mapping[str, str]:
        """Answers the candidate typed for this application, by field id."""
        return dict(self._user_answers)

    @budgeted_application
    async def plan(
        self,
        job: Job,
        form: ApplicationForm,
        *,
        resumes: Sequence[Resume] = (),
        mode: OperationMode = OperationMode.PREPARE_ONLY,
        signals: ATSSignals | None = None,
        application_id: ApplicationId | None = None,
        user_answers: Mapping[str, str] | None = None,
    ) -> ApplicationPlan:
        """Plan one application from a job and its extracted form.

        `mode` is recorded, never widened: a plan built in
        `PREPARE_ONLY` stays prepare-only however it is later used.
        `user_answers` extends the answers the planner was constructed
        with, so a review session may set defaults once and an
        application may override them.
        """
        resume_id = await self.select_resume(job, resumes) if _needs_attachment(form) else None
        answers = {**self._user_answers, **(user_answers or {})}
        planned = tuple(
            [
                await self._plan_field(field, resume_id=resume_id, user_answers=answers)
                for field in form.fields
            ]
        )
        return ApplicationPlan(
            job_id=job.id,
            fields=planned,
            resume_id=resume_id,
            application_id=application_id,
            mode=mode,
            complexity=estimate_complexity(form, signals),
            warnings=_warnings(planned, resume_id=resume_id, form=form),
            listing_content_hash=stable_hash(job.description),
        )

    async def select_resume(
        self,
        job: Job,
        resumes: Sequence[Resume] = (),
    ) -> ResumeId | None:
        """The attachment to send, chosen by the configured strategy.

        Returns None when the candidate has no resume or no strategy
        is configured. A form with an upload control and no selected
        resume is a flagged plan, never a plan with a guess attached.
        """
        if self._resume_selection is None or not resumes:
            return None
        selected = await self._resume_selection.select(_job_text(job), tuple(resumes))
        return selected.id if selected is not None else None

    async def _plan_field(
        self,
        field: ApplicationField,
        *,
        resume_id: ResumeId | None,
        user_answers: Mapping[str, str],
    ) -> PlannedField:
        """Plan one field, choosing the one route its provenance allows."""
        question = question_from_field(field)
        if field.kind is FieldKind.FILE:
            return _attachment(field, question, resume_id)
        provided = _provided(user_answers, field.field_id)
        if provided is not None:
            return _planned(
                field,
                question,
                answer=provided,
                origin=FieldOrigin.USER_PROVIDED,
                confidence=1.0,
            )
        if self._standing is not None:
            decided = self._standing.answer_for(question, kind=field.kind, label=field.label)
            if decided is not None:
                answer, why = decided
                return _planned(
                    field,
                    question,
                    answer=answer,
                    origin=FieldOrigin.USER_PROVIDED,
                    confidence=1.0,
                    note=f"standing answer: {why}",
                )
        if field.needs_user_review:
            return _needs_user(
                field,
                question,
                note="the extractor could not resolve this field confidently",
            )
        if is_restricted(question.category):
            return _restricted(field, question)
        return await self._reuse_or_generate(field, question)

    async def _reuse_or_generate(
        self,
        field: ApplicationField,
        question: ApplicationQuestion,
    ) -> PlannedField:
        """Reuse a matching previous answer, else generate one."""
        if field.kind is not FieldKind.CHECKBOX and question.category not in {
            QuestionCategory.NUMERIC,
            QuestionCategory.SALARY,
            QuestionCategory.WORK_AUTHORIZATION,
            QuestionCategory.SPONSORSHIP,
            QuestionCategory.REMOTE,
            QuestionCategory.RELOCATION,
            QuestionCategory.UNKNOWN,
        }:
            previous = self._previous_user_answers.get(normalize_question(question.label))
            if previous is not None:
                return _planned(
                    field,
                    question,
                    answer=previous,
                    origin=FieldOrigin.PREVIOUS_ANSWER,
                    confidence=1.0,
                    note=(
                        "Reused your exact previous answer for this employer; "
                        "review it for this role."
                    ),
                )
        if self._answers is None:
            return _needs_user(field, question, note="no answer service is configured")
        try:
            generated = await self._answers.answer(question)
        except ToolError as exc:
            if exc.code is not ErrorCode.UNAVAILABLE:
                raise
            # An unreachable provider is the same planning fact as no answer
            # service: the question goes to the candidate, not to a crashed
            # run. Deterministic callers (MCP) always land here.
            return _needs_user(field, question, note="no model provider is reachable")
        return await self._adjudicate(field, question, generated)

    async def _adjudicate(
        self,
        field: ApplicationField,
        question: ApplicationQuestion,
        generated: GeneratedAnswer,
    ) -> PlannedField:
        """Turn a generated answer into a planned field, or route it to the user."""
        if generated.needs_user_review:
            if _is_draft(generated):
                return _draft_user(field, question, generated.answer)
            return _needs_user(
                field,
                question,
                answer=generated.answer,
                note="the answer engine could not ground an answer",
            )
        if generated.origin is AnswerOrigin.GENERATED and not generated.evidence_ids:
            # A generated sentence that names no evidence is one no reviewer
            # can check, so it is the candidate's decision however confident
            # its text looks. The text rides along as a draft: it is never an
            # answer, and it is never trimmed, because a trimmed draft is
            # still a draft the candidate never read.
            return _draft_user(
                field,
                question,
                generated.answer,
                note="a generated answer must name the evidence it drew on",
            )
        unsupported = await self._unsupported_claims(generated)
        if unsupported:
            return _draft_user(
                field,
                question,
                generated.answer,
                note=f"unsupported claims: {'; '.join(unsupported)}",
            )
        return _planned(
            field,
            question,
            answer=generated.answer,
            origin=_ORIGIN_BY_ANSWER.get(generated.origin, FieldOrigin.NEEDS_USER),
            confidence=generated.confidence,
            evidence_ids=generated.evidence_ids,
        )

    async def _unsupported_claims(self, generated: GeneratedAnswer) -> tuple[str, ...]:
        """The claims of a generated answer the CV does not support.

        Only generated text is validated: a profile value or a career
        fact is not a claim *about the CV*, it is a reading of the
        profile or the fact, and checking those against the evidence
        that produced them would reject every correct answer.
        """
        if generated.origin is not AnswerOrigin.GENERATED:
            return ()
        report = await self._validator.validate(generated)
        return report.unsupported_claims


# ---------------------------------------------------------------------------
# Field construction
# ---------------------------------------------------------------------------


def _planned(
    field: ApplicationField,
    question: ApplicationQuestion,
    *,
    answer: str,
    origin: FieldOrigin,
    confidence: float,
    evidence_ids: tuple[str, ...] = (),
    note: str | None = None,
) -> PlannedField:
    """A field with a value the system is willing to send."""
    return PlannedField(
        field_id=field.field_id,
        label=field.label,
        kind=field.kind,
        required=field.required,
        category=question.category,
        answer=answer,
        origin=origin,
        confidence=confidence,
        evidence_ids=evidence_ids,
        options=field.options,
        step_index=field.page_step,
        section=field.section,
        note=note,
    )


def _needs_user(
    field: ApplicationField,
    question: ApplicationQuestion,
    *,
    answer: str = "",
    note: str = "",
) -> PlannedField:
    """A field the candidate must decide, with the reason why."""
    return PlannedField(
        field_id=field.field_id,
        label=field.label,
        kind=field.kind,
        required=field.required,
        category=question.category,
        answer=answer,
        origin=FieldOrigin.NEEDS_USER,
        confidence=0.0,
        options=field.options,
        step_index=field.page_step,
        section=field.section,
        note=note or None,
    )


def _is_draft(generated: GeneratedAnswer) -> bool:
    """Whether a flagged answer is model-written text for the candidate.

    A draft is the one shape a `needs_user_review` answer can take that
    still says something: model-written (`GENERATED`), and carrying text.
    Everything else flagged for review is a request, not a proposal - a
    banked answer below the exact band is the candidate's own words and
    stays in `answer`, and an empty flag has nothing to propose at all.
    """
    return generated.origin is AnswerOrigin.GENERATED and bool(generated.answer.strip())


def _draft_user(
    field: ApplicationField,
    question: ApplicationQuestion,
    draft: str,
    *,
    note: str = "",
) -> PlannedField:
    """A field the agent drafted for, with the reason it is not an answer.

    `answer` stays empty on purpose: the draft is a proposal, and every
    gate that asks whether a field may be sent still has to answer no.
    What the candidate does with it is theirs - editing the row stores
    their words as `USER_PROVIDED`, and the field stops being a draft
    because a person is standing behind it.
    """
    return PlannedField(
        field_id=field.field_id,
        label=field.label,
        kind=field.kind,
        required=field.required,
        category=question.category,
        origin=FieldOrigin.NEEDS_USER,
        confidence=0.0,
        options=field.options,
        step_index=field.page_step,
        section=field.section,
        note=note
        or "the agent drafted this because your documents could not answer it; "
        "confirm, correct or replace it before submitting",
        draft=draft,
    )


def _restricted(
    field: ApplicationField,
    question: ApplicationQuestion,
) -> PlannedField:
    """A demographic or legal question: never answered, only defaulted.

    The placeholder is the user's to keep or replace, so it is
    planned as `NEEDS_USER` with the placeholder text attached - the
    review checklist then demands an explicit approval for it.
    """
    placeholder = placeholder_answer(question)
    return PlannedField(
        field_id=field.field_id,
        label=field.label,
        kind=field.kind,
        required=field.required,
        category=question.category,
        answer=placeholder.answer,
        origin=FieldOrigin.NEEDS_USER,
        confidence=0.0,
        options=field.options,
        step_index=field.page_step,
        section=field.section,
        note="a demographic or legal question is always the candidate's own answer",
    )


def _is_cover_letter(field: ApplicationField) -> bool:
    """Whether a FILE control is the cover-letter slot, by id, name or label."""
    identity = " ".join(
        part for part in (field.field_id, field.name or "", field.label) if part
    ).lower()
    return "cover" in identity


def _attachment(
    field: ApplicationField,
    question: ApplicationQuestion,
    resume_id: ResumeId | None,
) -> PlannedField:
    """A FILE field: the selected resume, or a flagged decision.

    The answer stays empty on purpose. The browser attaches the
    stored object by id, so a path in the plan would be both useless
    and a place for the wrong file to leak through.

    A cover-letter slot never gets the CV: the CV is not a cover letter, and
    the plugin writes no cover letter of its own. An optional slot stays
    empty; a required one is a decision for the candidate.
    """
    unlabelled_helper = not field.required and not field.label.strip()
    if _is_cover_letter(field) or unlabelled_helper:
        return PlannedField(
            field_id=field.field_id,
            label=field.label,
            kind=field.kind,
            required=field.required,
            category=question.category,
            origin=FieldOrigin.NEEDS_USER,
            resume_id=None,
            options=field.options,
            step_index=field.page_step,
            section=field.section,
            note=(
                "a cover letter slot: the CV is not attached here"
                if _is_cover_letter(field)
                else "an optional upload with no label (an autofill helper): nothing is attached"
            ),
        )
    return PlannedField(
        field_id=field.field_id,
        label=field.label,
        kind=field.kind,
        required=field.required,
        category=question.category,
        origin=FieldOrigin.USER_PROVIDED if resume_id is not None else FieldOrigin.NEEDS_USER,
        resume_id=resume_id,
        options=field.options,
        step_index=field.page_step,
        section=field.section,
        note=None if resume_id is not None else "no resume was selected for this application",
    )


# ---------------------------------------------------------------------------
# Plan-level helpers
# ---------------------------------------------------------------------------


def _needs_attachment(form: ApplicationForm) -> bool:
    """Whether the form asks for a document at all."""
    return any(field.kind is FieldKind.FILE for field in form.fields)


def _provided(user_answers: Mapping[str, str], field_id: str) -> str | None:
    """The candidate's own answer for a field, when they gave one.

    An empty answer is no answer: a form submitted with a blank the
    user typed over a value the system could have computed is a worse
    outcome than the computed one, so blank input falls through to the
    answer engine.
    """
    provided = user_answers.get(field_id)
    if provided is None:
        return None
    stripped = provided.strip()
    return stripped or None


def _warnings(
    fields: Sequence[PlannedField],
    *,
    resume_id: ResumeId | None,
    form: ApplicationForm,
) -> tuple[str, ...]:
    """What the review screen must say about this plan."""
    warnings: list[str] = []
    if _needs_attachment(form) and resume_id is None:
        warnings.append("the form asks for a CV but no resume was selected")
    unanswered = sum(1 for planned in fields if planned.is_required_unanswered)
    if unanswered:
        warnings.append(f"{unanswered} required questions are unanswered")
    unresolved = sum(1 for planned in fields if planned.needs_user)
    if unresolved:
        warnings.append(f"{unresolved} questions need the candidate's own answer")
    return tuple(warnings)


def _job_text(job: Job) -> str:
    """The posting text resume selection scores against."""
    return " ".join(
        part
        for part in (job.title, job.company, job.description, *job.requirements)
        if part.strip()
    )


def assert_plan_may_submit(plan: ApplicationPlan) -> ApplicationPlan:
    """Return the plan when its mode permits submission, raise when it does not.

    The plan-level gate, ahead of the state machine's own: a use case
    that is about to ask for approval must not offer it for a run whose
    mode forbids submitting. The state machine remains the authority, so
    this raises the same error type it would.

    The message names the plan's *own* mode rather than a fixed one. A
    hardcoded `PREPARE_ONLY` told a `FILL_ONLY` caller it had built a
    prepare-only plan, which is a different failure and sends the user
    looking in the wrong place.
    """
    if not plan.may_submit:
        raise PermanentError(
            f"this plan was built in {plan.mode.value} mode, so it can never be "
            "submitted; the application must be planned again in "
            "REVIEW_AND_SUBMIT mode",
            details={"mode": plan.mode.value, "job_id": str(plan.job_id)},
        )
    return plan


__all__ = [
    "SUBMITTING_MODES",
    "ApplicationPlan",
    "ApplicationPlanner",
    "FieldOrigin",
    "PlannedField",
    "assert_plan_may_submit",
    "mode_allows_submission",
]
