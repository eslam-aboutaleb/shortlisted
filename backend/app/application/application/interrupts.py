"""Interrupts: the pauses a run cannot get past alone (spec §22, §31, §32).

Every application flow has at least one moment the automation is not
entitled to get past on its own: an account only the candidate may
create, a one-time code only they can read, a question nobody can
answer without inventing something. This module is where those moments
become data.

The shape of the decision is the whole design:

* **A pause is a checkpoint plus a reason.** `Pause` carries the exact
  position the run must continue from - step, URL, phase, the fields
  already filled - so resuming is a *return*, never a restart. Restarting
  is not merely wasteful: re-navigating to the first step of a form the
  candidate has already partly answered asks them the same questions
  again, and on a form that carries a session it can duplicate what they
  already sent.
* **The vocabulary is the port's.** `InterruptReason` says *what* the page
  demanded (`OTP_REQUIRED`, `LOGIN_REQUIRED`, `UNKNOWN_QUESTION`, ...);
  `PauseKind` says *what the run does about it*. There is no third
  vocabulary, because a pause reason invented here would not be the same
  word the ATS adapter, the complexity estimator and the review screen
  already use.
* **Nothing is invented to get past a wall.** A wrong one-time code stays
  on the verification page, a missing credential stays a pause, and an
  unresolvable question stays a question. Filling something plausible
  instead is how a wrong answer reaches an employer.
* **A secret is a value, never a message.** Credentials come from the
  `CredentialStore` port, are typed into the page and are not returned,
  logged, put in an event payload or written into an error. What comes
  back is what is safe to say: which control was filled, for which
  username, from which store.
* **Banking an answer is a user decision.** `save_banked_answers` refuses
  anything the candidate did not approve, and leaves EEO/LEGAL answers
  alone, because those are not reusable text (spec §32).
* **An unanswered question is a lesson.** `detect_unresolved_questions`
  writes every question that pauses a run into the triage queue,
  deduplicated by the answer bank's own normalizer, so the answers worth
  writing next are a list rather than a pile of logs (plan 27).
"""

from __future__ import annotations

import hmac
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Protocol, runtime_checkable
from urllib.parse import urlparse

from app.application.application.complexity import ATSSignals
from app.application.application.planner import ApplicationPlan
from app.domain.application_answer.answer_bank import AnswerBank
from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.unmatched import (
    UnmatchedQuestion,
    UnmatchedQuestionStore,
)
from app.domain.common.clock import Clock, IdGenerator
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, SessionId
from app.domain.ports import (
    ApplicationForm,
    BrowserSession,
    CredentialStore,
    FieldKind,
    InterruptReason,
)

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------


class PauseKind(StrEnum):
    """What the run does about an interrupt.

    Two kinds, because there are exactly two things that can be true of a
    paused application: something must be *created* that only the
    candidate can create, or something must be *told* to us that only
    the candidate knows.
    """

    #: An account must exist before the form is reachable (spec §22).
    ACCOUNT_CREATION_REQUIRED = "ACCOUNT_CREATION_REQUIRED"
    #: A value only the candidate has: a code, a credential, an answer.
    NEEDS_INPUT = "NEEDS_INPUT"


class ExecutionPhase(StrEnum):
    """Where in a step the run is.

    The phase is what makes a checkpoint resumable: `FILLED` on step 2 and
    `OPENED` on step 2 are different positions, and only the first may
    skip re-filling the page.
    """

    #: Navigated to the page; nothing extracted yet.
    OPENED = "OPENED"
    #: The form was extracted and planned.
    PLANNED = "PLANNED"
    #: Every answerable field of this page carries a value.
    FILLED = "FILLED"
    #: The page was submitted as a step; the next one is loading.
    NAVIGATED = "NAVIGATED"
    #: The review page is on screen and the run stops here.
    AT_REVIEW = "AT_REVIEW"
    #: The run stopped for the candidate.
    PAUSED = "PAUSED"


#: Phases after which a page's fields are already filled and must not be
#: filled again. Re-filling is not idempotent on a real form: a control
#: the candidate cleared by hand would be silently overwritten by the
#: system on resume.
_FILLED_PHASES: Final[frozenset[ExecutionPhase]] = frozenset(
    {ExecutionPhase.FILLED, ExecutionPhase.NAVIGATED, ExecutionPhase.AT_REVIEW}
)

_REASON_PROMPTS: Final[dict[InterruptReason, str]] = {
    InterruptReason.OTP_REQUIRED: "Enter the verification code the site sent you, then resume.",
    InterruptReason.MFA_REQUIRED: "Complete the second factor, then resume.",
    InterruptReason.CAPTCHA: "Solve the challenge in the browser window, then resume.",
    InterruptReason.CONSENT_REQUIRED: "Accept or decline the terms yourself, then resume.",
    InterruptReason.RATE_LIMITED: "This site is rate limiting the account; try again later.",
    InterruptReason.APPROVAL_REQUIRED: "Review and approve this application before it is sent.",
    InterruptReason.LOGIN_REQUIRED: "Sign in to the site in the browser window, then resume.",
    InterruptReason.UNKNOWN_QUESTION: "Answer the question the site asked, then resume.",
    InterruptReason.EMAIL_VERIFICATION_REQUIRED: (
        "The site emailed a verification link or code; confirm it, then resume."
    ),
    InterruptReason.PAYMENT_REQUIRED: (
        "The site is asking for payment; the application stops here."
    ),
    InterruptReason.ID_UPLOAD_REQUIRED: (
        "The site is asking for an identity document; upload it yourself, then resume."
    ),
}


# ---------------------------------------------------------------------------
# Checkpoint
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExecutionCheckpoint:
    """The durable position of a run: `browser_sessions.checkpoint`.

    Recorded after *every* step, so a crash resumes where it happened and
    not at the start. `filled_field_ids` is what makes a resumed step
    idempotent, and `phase` is what makes it possible to know that.
    """

    application_id: ApplicationId
    session_id: SessionId
    step_index: int
    url: str
    phase: ExecutionPhase
    ats_name: str
    occurred_at: datetime
    filled_field_ids: tuple[str, ...] = ()
    field_journal: tuple[dict[str, Any], ...] = ()
    intervention_reason: str | None = None

    def with_field(self, field_id: str) -> ExecutionCheckpoint:
        """The same position with one more field recorded as filled."""
        if field_id in self.filled_field_ids:
            return self
        return replace(self, filled_field_ids=(*self.filled_field_ids, field_id))

    def with_fields(self, field_ids: Iterable[str]) -> ExecutionCheckpoint:
        """The same position with several fields recorded as filled."""
        additions = tuple(
            field_id for field_id in field_ids if field_id not in self.filled_field_ids
        )
        if not additions:
            return self
        return replace(self, filled_field_ids=(*self.filled_field_ids, *additions))

    def advanced(self, *, step_index: int, url: str, phase: ExecutionPhase) -> ExecutionCheckpoint:
        """A new position: another page, or another phase of this one.

        The filled set is dropped, because it belongs to the page that was
        left behind. Carrying it forward would make the engine skip fields
        on the next page that happen to share a field id with the old one.
        """
        return replace(
            self,
            step_index=step_index,
            url=url,
            phase=phase,
            filled_field_ids=(),
            intervention_reason=None,
        )

    @property
    def is_step_filled(self) -> bool:
        """Whether this page's fields are already filled."""
        return self.phase in _FILLED_PHASES

    @property
    def host(self) -> str:
        """The host this checkpoint is bound to."""
        return urlparse(self.url).hostname or ""

    def to_payload(self) -> dict[str, Any]:
        """The JSONB shape of `browser_sessions.checkpoint`."""
        return {
            "application_id": str(self.application_id),
            "session_id": str(self.session_id),
            "step_index": self.step_index,
            "url": self.url,
            "phase": self.phase.value,
            "ats_name": self.ats_name,
            "occurred_at": self.occurred_at.isoformat(),
            "filled_field_ids": list(self.filled_field_ids),
            **({"field_journal": list(self.field_journal)} if self.field_journal else {}),
            **(
                {"intervention_reason": self.intervention_reason}
                if self.intervention_reason
                else {}
            ),
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ExecutionCheckpoint:
        """Rebuild a checkpoint from a stored row.

        Raises rather than defaulting any field: a checkpoint that silently
        lost its step index would resume an application on the wrong page,
        which is worse than refusing to resume it at all.
        """
        try:
            return cls(
                application_id=ApplicationId(str(payload["application_id"])),
                session_id=SessionId(str(payload["session_id"])),
                step_index=int(payload["step_index"]),
                url=str(payload["url"]),
                phase=ExecutionPhase(str(payload["phase"])),
                ats_name=str(payload["ats_name"]),
                occurred_at=datetime.fromisoformat(str(payload["occurred_at"])),
                filled_field_ids=tuple(str(item) for item in payload.get("filled_field_ids", ())),
                field_journal=tuple(dict(item) for item in payload.get("field_journal", ())),
                intervention_reason=payload.get("intervention_reason"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise PermanentError(
                "the stored browser checkpoint is unusable",
                details={"keys": sorted(str(key) for key in payload)},
            ) from exc


# ---------------------------------------------------------------------------
# Resume token
# ---------------------------------------------------------------------------


@runtime_checkable
class TokenSigner(Protocol):
    """Signs a resume token, so a token is valid only where it was minted.

    Symmetric by design: the process that mints the token is the process
    that must honour it, and a single-candidate local install has no key
    distribution problem to solve.
    """

    def sign(self, payload: bytes) -> str:
        """Return a signature over `payload`."""
        ...

    def verify(self, payload: bytes, signature: str) -> bool:
        """Whether `signature` matches `payload`. Constant-time."""
        ...


class HmacTokenSigner:
    """`TokenSigner` over HMAC-SHA256 with an injected key.

    The key comes from the composition root - the master key, on the same
    rotation schedule as every other secret. Comparison is constant-time:
    a token is attacker-supplied input, and a timing-variable comparison
    would leak the signature a byte at a time.
    """

    def __init__(self, secret: bytes) -> None:
        if not secret:
            raise PermanentError("a resume-token signing key must not be empty")
        self._secret = secret

    def sign(self, payload: bytes) -> str:
        return hmac.new(self._secret, payload, "sha256").hexdigest()

    def verify(self, payload: bytes, signature: str) -> bool:
        return hmac.compare_digest(self.sign(payload), signature)


@dataclass(frozen=True, slots=True)
class ResumeToken:
    """An opaque handle for one pause.

    It names no application, no step and no host: everything it authorises
    is inside the signature, so a token that leaks into a log line or a
    URL bar reveals nothing and grants nothing on its own.
    """

    nonce: str
    signature: str
    application_id: ApplicationId
    session_id: SessionId
    step_index: int
    reason: InterruptReason
    issued_at: datetime

    @property
    def value(self) -> str:
        """The token as it travels: random nonce plus signature."""
        return f"rt_{self.nonce}.{self.signature}"

    def signed_payload(self) -> bytes:
        """The bytes the signature covers: the whole grant, not a summary."""
        return "|".join(
            (
                str(self.application_id),
                str(self.session_id),
                str(self.step_index),
                self.reason.value,
                self.issued_at.isoformat(),
                self.nonce,
            )
        ).encode()

    def verify(self, signer: TokenSigner) -> None:
        """Raise unless this token was minted for exactly this pause."""
        if not self.signature or not signer.verify(self.signed_payload(), self.signature):
            raise PermanentError(
                "the resume token does not belong to this pause",
                details={"step_index": self.step_index, "reason": self.reason.value},
            )


def mint_resume_token(
    *,
    application_id: ApplicationId,
    session_id: SessionId,
    step_index: int,
    reason: InterruptReason,
    signer: TokenSigner,
    ids: IdGenerator,
    clock: Clock,
) -> ResumeToken:
    """Mint the token that authorises one resume.

    The random nonce is what makes two tokens for the same pause differ,
    so a replayed token is distinguishable from the live one in an audit
    trail even though both verify structurally.
    """
    issued_at = clock.now()
    nonce = ids.new_id().replace("-", "")[:16]
    unsigned = ResumeToken(
        nonce=nonce,
        signature="",
        application_id=application_id,
        session_id=session_id,
        step_index=step_index,
        reason=reason,
        issued_at=issued_at,
    )
    return replace(unsigned, signature=signer.sign(unsigned.signed_payload()))


# ---------------------------------------------------------------------------
# Pause payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UserQuestion:
    """A question the run refuses to answer on the candidate's behalf.

    `field_type` is the control the extractor saw, carried so the
    triage queue can record the question's shape alongside its
    category: a `SELECT` and a `TEXTAREA` are different lessons to
    bank an answer for, and the shape is the part of the question
    a candidate re-typing it would otherwise have to describe.

    `draft` is the agent's own text for the question, when it wrote
    one it could not ground in the candidate's documents. It is a
    proposal and nothing more: the pause exists because the field is
    still unanswered, and the draft is carried only so the candidate
    confirms or corrects it instead of writing from a blank.
    """

    field_id: str
    label: str
    category: QuestionCategory
    required: bool
    options: tuple[str, ...] = ()
    field_type: FieldKind = FieldKind.UNKNOWN
    draft: str = ""


@dataclass(frozen=True, slots=True)
class OTPChallenge:
    """A one-time-code page: which control, and what the candidate must read.

    The code is never part of this. It is read by the candidate from
    wherever the vendor sent it and reaches the run only through the resume
    input, which is never logged.
    """

    field_id: str
    label: str
    delivery_hint: str


@dataclass(frozen=True, slots=True)
class AccountCreationStep:
    """One thing the candidate does by hand to get past an account wall."""

    order: int
    instruction: str
    field_id: str | None = None


@dataclass(frozen=True, slots=True)
class AccountCreationPlan:
    """How to get an account created without the system doing it (spec §22).

    Creating an account on someone's behalf is creating an identity for
    them: it needs a password only they should choose, and it creates a
    relationship with the vendor under their name. So the plan *describes*
    the controls the wall showed and stops there.
    """

    host: str
    username_field_id: str | None
    password_field_id: str | None
    confirm_field_id: str | None = None
    steps: tuple[AccountCreationStep, ...] = ()

    @property
    def is_actionable_by_hand(self) -> bool:
        """Whether the plan names the controls the wall actually showed."""
        return self.password_field_id is not None


@dataclass(frozen=True, slots=True)
class Pause:
    """A run stopped for the candidate, with everything needed to resume."""

    kind: PauseKind
    reason: InterruptReason
    application_id: ApplicationId
    candidate_id: CandidateId
    job_id: JobId
    prompt: str
    checkpoint: ExecutionCheckpoint
    token: ResumeToken
    created_at: datetime
    questions: tuple[UserQuestion, ...] = ()
    otp: OTPChallenge | None = None
    account_plan: AccountCreationPlan | None = None
    field_ids: tuple[str, ...] = ()

    @property
    def step_index(self) -> int:
        """The step the run will continue from."""
        return self.checkpoint.step_index

    @property
    def url(self) -> str:
        """The page the run will continue from."""
        return self.checkpoint.url

    @property
    def resume_token(self) -> str:
        """The token a resume call must carry."""
        return self.token.value

    @property
    def context(self) -> dict[str, Any]:
        """What a review screen renders, and what may be logged.

        Field ids and question labels only. No answer, no code, no
        password: this dictionary is safe to put in an event payload,
        because nothing sensitive can reach it.
        """
        return {
            "kind": self.kind.value,
            "reason": self.reason.value,
            "step_index": self.step_index,
            "url": self.url,
            "field_ids": list(self.field_ids),
            "questions": [question.label for question in self.questions],
            "has_otp": self.otp is not None,
            "has_account_plan": self.account_plan is not None,
        }


@dataclass(frozen=True, slots=True)
class ResumeInput:
    """What the candidate supplied for a pause.

    `token` is the pause's own token and is verified before anything else
    in here is used. `answers` are keyed by field id, so a one-time code,
    a typed answer and a reference all travel the same way.
    """

    token: str
    answers: Mapping[str, str] = field(default_factory=dict)
    credential_ref: str | None = None

    def answer_for(self, field_id: str) -> str | None:
        """The candidate's value for one field, or None.

        Blank input counts as no input, so the pause stays a pause instead
        of the run typing an empty control and calling the wall satisfied.
        """
        value = self.answers.get(field_id)
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InterruptContext:
    """Where the run is, for building a pause."""

    application_id: ApplicationId
    candidate_id: CandidateId
    job_id: JobId
    session_id: SessionId
    step_index: int
    url: str
    ats_name: str
    clock: Clock


def detect_page_interrupt(
    *,
    reason: InterruptReason | None,
    signals: ATSSignals | None,
    form: ApplicationForm,
    context: InterruptContext,
    ids: IdGenerator,
    signer: TokenSigner,
) -> Pause | None:
    """Turn the interrupt a page demanded into a pause, or None.

    `reason` is what the ATS adapter declared about this page; `signals`
    are the flow-level facts it declared alongside. Account *creation* is
    told apart from a plain login wall by `requires_account`: signing in
    is the candidate's own credential, while creating an account is an
    identity and a decision this system must not make for them.
    """
    if reason is None:
        return None
    if reason is InterruptReason.OTP_REQUIRED:
        return _otp_pause(form, context, ids, signer)
    if reason is InterruptReason.LOGIN_REQUIRED:
        if signals is not None and signals.requires_account:
            return _account_pause(form, context, ids, signer)
        return _login_pause(form, context, ids, signer)
    return _generic_pause(reason, form, context, ids, signer)


async def detect_unresolved_questions(
    plan: ApplicationPlan,
    form: ApplicationForm,
    *,
    context: InterruptContext,
    ids: IdGenerator,
    signer: TokenSigner,
    unmatched: UnmatchedQuestionStore | None = None,
) -> Pause | None:
    """Pause when a *required* question is the candidate's to answer.

    Only required questions pause a run. An optional question the system
    could not ground is left empty and named in the plan's warnings: an
    empty optional field is a smaller problem than a run that can never
    finish because of a question the vendor did not insist on.

    A question the agent drafted still pauses the run: a draft is a
    proposal, not an answer, so the field is unanswered exactly as it
    was. The draft rides along on the question so the candidate has
    something to confirm or correct rather than a blank control.

    Every question here also becomes a row in the triage queue, when a
    store is supplied - one `UnmatchedQuestion` per question, deduplicated
    by the store on `(candidate_id, normalized question text)`, so the
    same vendor asking the same question on the next application adds
    nothing. The pause and the queue are written from the same list on
    purpose: a question that pauses a run is exactly a question worth
    tallying, and a queue entry that no run ever paused on would be a
    lesson with no failure behind it.
    """
    unanswered = [
        planned for planned in plan.fields if planned.is_required_unanswered and planned.needs_user
    ]
    if not unanswered:
        return None
    options_by_id = {control.field_id: control.options for control in form.fields}
    questions = tuple(
        UserQuestion(
            field_id=planned.field_id,
            label=planned.label or planned.field_id,
            category=planned.category,
            required=planned.required,
            options=planned.options or options_by_id.get(planned.field_id, ()),
            field_type=planned.kind,
            draft=planned.draft,
        )
        for planned in unanswered
    )
    if unmatched is not None:
        for question in questions:
            await unmatched.record(
                UnmatchedQuestion(
                    id=ids.new_id(),
                    candidate_id=context.candidate_id,
                    application_id=context.application_id,
                    question_text=question.label,
                    field_type=question.field_type,
                    category=question.category,
                    created_at=context.clock.now(),
                )
            )
    return Pause(
        kind=PauseKind.NEEDS_INPUT,
        reason=InterruptReason.UNKNOWN_QUESTION,
        application_id=context.application_id,
        candidate_id=context.candidate_id,
        job_id=context.job_id,
        prompt=_questions_prompt(questions),
        checkpoint=_paused_checkpoint(context),
        token=_token(context, InterruptReason.UNKNOWN_QUESTION, ids, signer),
        created_at=context.clock.now(),
        questions=questions,
        field_ids=tuple(question.field_id for question in questions),
    )


# ---------------------------------------------------------------------------
# Resume side effects
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CredentialFill:
    """What a credential was used for, and never what it was."""

    username: str
    field_ids: tuple[str, ...]
    source: str

    def to_payload(self) -> dict[str, Any]:
        """The event payload shape: no secret, and no field that could hold one."""
        return {"username": self.username, "fields": list(self.field_ids), "source": self.source}


async def fill_stored_credential(
    session: BrowserSession,
    *,
    form: ApplicationForm,
    store: CredentialStore,
    candidate_id: CandidateId,
    host: str,
    username: str,
) -> CredentialFill:
    """Type a stored credential into a login wall and say nothing about it.

    The secret goes from the `CredentialStore` into the page control and
    stops there: it is never returned, logged, put in an event payload or
    embedded in an error message, so it cannot leak through a log line or a
    stack trace, which is how secrets actually leak.

    The username is typed from the reference the candidate chose, so the
    browser never receives a username the system guessed.
    """
    reference = await _reference_for(store, candidate_id=candidate_id, host=host, username=username)
    secret = await store.get(reference)
    password_fields = [control for control in form.fields if _is_password(control)]
    if not password_fields:
        raise NeedsUserActionError(
            f"the login form on {host} shows no password control to fill",
            prompt=f"Sign in to {host} by hand, then resume the application.",
            details={"host": host},
        )
    filled = [control.field_id for control in password_fields]
    for field_id in filled:
        await session.fill_field(field_id, secret)
    username_field = _username_field(form, exclude=set(filled))
    if username_field is not None:
        await session.fill_field(username_field, username)
        filled.append(username_field)
    return CredentialFill(username=username, field_ids=tuple(filled), source="credential_store")


async def save_banked_answers(
    bank: AnswerBank | None,
    plan: ApplicationPlan,
    *,
    answers: Mapping[str, str],
    approved: bool,
    company: str | None = None,
) -> tuple[str, ...]:
    """Bank the answers the candidate approved, and only those.

    The gate is the `approved` flag, not the content: an answer that was not
    explicitly approved is not banked at all. EEO and LEGAL answers are
    refused by `AnswerBank` itself, because a demographic answer is the
    candidate's own business and not reusable text (spec §32).
    """
    if not approved:
        raise PermanentError(
            "banking an answer requires the candidate's explicit approval",
            details={"job_id": str(plan.job_id)},
        )
    if bank is None:
        raise PermanentError(
            "no answer bank is configured for this candidate",
            details={"job_id": str(plan.job_id)},
        )
    saved: list[str] = []
    for planned in plan.fields:
        if planned.is_attachment:
            continue
        value = answers.get(planned.field_id) or planned.answer
        if not value.strip():
            continue
        await bank.save(
            question=planned.label or planned.field_id,
            answer=value,
            category=planned.category,
            evidence_ids=planned.evidence_ids,
            approved=True,
            company=company,
        )
        saved.append(planned.field_id)
    return tuple(saved)


# ---------------------------------------------------------------------------
# Pause construction
# ---------------------------------------------------------------------------


def account_creation_steps(host: str) -> tuple[AccountCreationStep, ...]:
    """The plan the review screen renders for an account wall (spec §22)."""
    return (
        AccountCreationStep(1, f"Open {host} and create an account."),
        AccountCreationStep(2, "Use the email address on your profile as the username."),
        AccountCreationStep(3, "Choose a password and confirm it."),
        AccountCreationStep(4, "Verify the email address if the site sends a code."),
        AccountCreationStep(5, "Return here and resume this application."),
    )


def _account_pause(
    form: ApplicationForm,
    context: InterruptContext,
    ids: IdGenerator,
    signer: TokenSigner,
) -> Pause:
    """An account wall: a plan for the candidate, not an account."""
    host = urlparse(context.url).hostname or ""
    password_field = _first_password(form)
    username_field = _username_field(form, exclude={password_field} if password_field else set())
    reason = InterruptReason.LOGIN_REQUIRED
    return Pause(
        kind=PauseKind.ACCOUNT_CREATION_REQUIRED,
        reason=reason,
        application_id=context.application_id,
        candidate_id=context.candidate_id,
        job_id=context.job_id,
        prompt=(
            f"Create an account on {host} in the browser window, then resume this application. "
            "The account is yours: choose the password yourself."
        ),
        checkpoint=_paused_checkpoint(context),
        token=_token(context, reason, ids, signer),
        created_at=context.clock.now(),
        account_plan=AccountCreationPlan(
            host=host,
            username_field_id=username_field,
            password_field_id=password_field,
            confirm_field_id=_second_password(form, password_field),
            steps=account_creation_steps(host),
        ),
        field_ids=tuple(
            field_id
            for field_id in (username_field, password_field, _second_password(form, password_field))
            if field_id is not None
        ),
    )


def _otp_pause(
    form: ApplicationForm,
    context: InterruptContext,
    ids: IdGenerator,
    signer: TokenSigner,
) -> Pause:
    """An OTP wall: the control to fill, and a token to resume with the code."""
    field_id = _first_text_field(form) or _first_id(form)
    reason = InterruptReason.OTP_REQUIRED
    return Pause(
        kind=PauseKind.NEEDS_INPUT,
        reason=reason,
        application_id=context.application_id,
        candidate_id=context.candidate_id,
        job_id=context.job_id,
        prompt=_REASON_PROMPTS[reason],
        checkpoint=_paused_checkpoint(context),
        token=_token(context, reason, ids, signer),
        created_at=context.clock.now(),
        otp=OTPChallenge(
            field_id=field_id,
            label=_label_of(form, field_id),
            delivery_hint="the site sent the code; read it where it arrived",
        ),
        field_ids=(field_id,),
    )


def _login_pause(
    form: ApplicationForm,
    context: InterruptContext,
    ids: IdGenerator,
    signer: TokenSigner,
) -> Pause:
    """A login wall with no account to create: the candidate signs in."""
    host = urlparse(context.url).hostname or ""
    reason = InterruptReason.LOGIN_REQUIRED
    return Pause(
        kind=PauseKind.NEEDS_INPUT,
        reason=reason,
        application_id=context.application_id,
        candidate_id=context.candidate_id,
        job_id=context.job_id,
        prompt=f"Sign in to {host} in the browser window, then resume this application.",
        checkpoint=_paused_checkpoint(context),
        token=_token(context, reason, ids, signer),
        created_at=context.clock.now(),
        field_ids=tuple(control.field_id for control in form.fields),
    )


def _generic_pause(
    reason: InterruptReason,
    form: ApplicationForm,
    context: InterruptContext,
    ids: IdGenerator,
    signer: TokenSigner,
) -> Pause:
    """A pause the page forced and nothing else explains."""
    return Pause(
        kind=PauseKind.NEEDS_INPUT,
        reason=reason,
        application_id=context.application_id,
        candidate_id=context.candidate_id,
        job_id=context.job_id,
        prompt=_REASON_PROMPTS.get(
            reason, f"This page needs your attention ({reason.value}); then resume."
        ),
        checkpoint=_paused_checkpoint(context),
        token=_token(context, reason, ids, signer),
        created_at=context.clock.now(),
        field_ids=tuple(control.field_id for control in form.fields),
    )


def _paused_checkpoint(context: InterruptContext) -> ExecutionCheckpoint:
    """The position a paused run resumes from."""
    return ExecutionCheckpoint(
        application_id=context.application_id,
        session_id=context.session_id,
        step_index=context.step_index,
        url=context.url,
        phase=ExecutionPhase.PAUSED,
        ats_name=context.ats_name,
        occurred_at=context.clock.now(),
    )


def _token(
    context: InterruptContext,
    reason: InterruptReason,
    ids: IdGenerator,
    signer: TokenSigner,
) -> ResumeToken:
    return mint_resume_token(
        application_id=context.application_id,
        session_id=context.session_id,
        step_index=context.step_index,
        reason=reason,
        signer=signer,
        ids=ids,
        clock=context.clock,
    )


# ---------------------------------------------------------------------------
# A spent resume token
# ---------------------------------------------------------------------------

#: How a resume token travels: `rt_<nonce>.<signature>`.
#:
#: The `noqa` is for the bandit-shaped false positive this name earns: it
#: names a *format*, the prefix every minted token starts with, and not a
#: value anybody authenticates with. The secret half of the token is the
#: signature, and it is never stored here.
RESUME_TOKEN_PREFIX: str = "rt_"  # noqa: S105


def resume_token_nonce(value: str) -> str | None:
    """The nonce a travelling token names, or `None` when it names none.

    The nonce is the random half of the token, minted fresh for every
    pause, which is what makes a spent one recognisable. The signature half
    is deliberately dropped: it authorises nothing by itself, and a keyed
    value does not belong in a set that is compared and logged.
    """
    body = value.strip()
    if not body.startswith(RESUME_TOKEN_PREFIX):
        return None
    nonce, separator, _signature = body[len(RESUME_TOKEN_PREFIX) :].partition(".")
    if not separator or not nonce:
        return None
    return nonce


class SpentResumeTokens:
    """The resume tokens this process has already honoured.

    A pause's token authorises *one* resume - the code it carries was typed
    once, and a second resume would type it again, or walk a page the
    candidate has already answered. The engine verifies a token against the
    pause being resumed and says nothing about a token it has already
    honoured, so the spent set lives here, beside the mints: the interrupt
    module owns the token's whole life, and `runs.py` owns the run.

    The set is process memory, and that is on purpose. It is the same
    lifetime `RunRegistry` has, because it guards the same thing: a run
    this process is holding. A restart clears it, which costs a re-pause
    and never a replay - a token from before the restart belongs to a pause
    that process no longer has, and the engine refuses it for not matching.
    """

    def __init__(self) -> None:
        self._spent: set[str] = set()

    def guard(self, token: str) -> None:
        """Refuse a token this process has already spent.

        A question for the candidate rather than a refusal of the resume:
        the browser is still waiting on them, and "pause again for a fresh
        token" is the one action that can succeed next.
        """
        nonce = resume_token_nonce(token)
        if nonce is not None and nonce in self._spent:
            raise NeedsUserActionError(
                "this resume token has already been used for this application",
                prompt=(
                    "This application was already resumed with that token. "
                    "Pause the run again to get a fresh one, then resume with it."
                ),
                details={"nonce": nonce},
            )

    def spend(self, token: str) -> None:
        """Mark a token spent, so the next resume asks for a fresh one."""
        nonce = resume_token_nonce(token)
        if nonce is not None:
            self._spent.add(nonce)


# ---------------------------------------------------------------------------
# Field inspection
# ---------------------------------------------------------------------------


def _is_password(field: Any) -> bool:
    """Whether a control is a password box.

    Read off the raw `input_type` rather than the field kind: the
    extractor deliberately reports a password control as a text field,
    because the kind says how a value is filled, not what it means.
    """
    return str(getattr(field, "input_type", "") or "").lower() == "password"


def _first_password(form: ApplicationForm) -> str | None:
    return next((control.field_id for control in form.fields if _is_password(control)), None)


def _second_password(form: ApplicationForm, first: str | None) -> str | None:
    return next(
        (
            field.field_id
            for field in form.fields
            if _is_password(field) and field.field_id != first
        ),
        None,
    )


def _username_field(form: ApplicationForm, *, exclude: set[str]) -> str | None:
    """The control an account's username belongs in."""
    return next(
        (
            control.field_id
            for control in form.fields
            if control.kind is FieldKind.EMAIL and control.field_id not in exclude
        ),
        None,
    )


def _first_text_field(form: ApplicationForm) -> str | None:
    return next(
        (control.field_id for control in form.fields if control.kind is not FieldKind.FILE),
        None,
    )


def _first_id(form: ApplicationForm) -> str:
    return form.fields[0].field_id if form.fields else "code"


def _label_of(form: ApplicationForm, field_id: str) -> str:
    for control in form.fields:
        if control.field_id == field_id:
            return control.label or control.field_id
    return "Verification code"


def _questions_prompt(questions: Sequence[UserQuestion]) -> str:
    """The pause's own words: which questions, and any draft beside them.

    A draft is named as a draft. Saying only "this needs your answer"
    beside text the agent already wrote would invite the candidate to
    send the draft unread, and the pause exists precisely so that does
    not happen.
    """
    listed = "; ".join(
        f"{question.label} (the agent drafted: “{question.draft}”)"
        if question.draft
        else question.label
        for question in questions
    )
    return f"This application needs your own answer to: {listed}"


async def _reference_for(
    store: CredentialStore,
    *,
    candidate_id: CandidateId,
    host: str,
    username: str,
) -> str:
    """The reference id of the stored credential, or a pause.

    `CredentialStore` can resolve a reference and test for existence but
    cannot turn a (candidate, host, username) triple into a reference, so the
    implementation answers `reference()` when it has one. A store that does not
    is asked for the secret by reference only, which is the contract's own
    guarantee that plaintext never leaves the port.
    """
    lookup = getattr(store, "reference", None)
    if lookup is not None:
        reference = await lookup(candidate_id=candidate_id, host=host, username=username)
        if reference is not None:
            return str(reference)
        raise NeedsUserActionError(
            f"no stored credential for {host} as {username}",
            prompt=f"Sign in to {host} in the browser window, then resume the application.",
            details={"host": host, "username": username},
        )
    if not await store.exists(candidate_id=candidate_id, host=host, username=username):
        raise NeedsUserActionError(
            f"no stored credential for {host} as {username}",
            prompt=f"Sign in to {host} in the browser window, then resume the application.",
            details={"host": host, "username": username},
        )
    return f"{candidate_id}:{host}:{username}"


__all__ = [
    "RESUME_TOKEN_PREFIX",
    "AccountCreationPlan",
    "AccountCreationStep",
    "CredentialFill",
    "ExecutionCheckpoint",
    "ExecutionPhase",
    "HmacTokenSigner",
    "InterruptContext",
    "OTPChallenge",
    "Pause",
    "PauseKind",
    "ResumeInput",
    "ResumeToken",
    "SpentResumeTokens",
    "TokenSigner",
    "UserQuestion",
    "account_creation_steps",
    "detect_page_interrupt",
    "detect_unresolved_questions",
    "fill_stored_credential",
    "mint_resume_token",
    "resume_token_nonce",
    "save_banked_answers",
]
