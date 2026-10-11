"""The answer bank and the unanswered-question triage queue (plan 27, §32).

Two surfaces on one prefix, because they are one story: the
answers a candidate has written, and the questions no answer
was ever written for.

**`/answer-bank`** serves the bank the frontend's answer-bank
page renders - every answer the candidate has, whether it is
approved, and what would have to change before it is sent
somewhere else. Writing goes through `AnswerBank.save`, so the
registration path is the same approval-gated, category-checked,
sensitvity-scanned write the application engine uses; editing
an answer re-runs the scan, because editing a banked answer is
re-banking it.

**`/answer-bank/triage`** serves the failure side: every
question a run paused on that the candidate has not yet
answered into the bank. `POST .../bank` takes the answer the
candidate writes and puts it through the same gates, so an EEO
question or an answer carrying demographic content is refused
with its reason and stays in the queue for another attempt.

Everything here is deterministic: no model call, no embedding
call, no paraphrase. The candidate's own words are the only
text that enters the bank from this router.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.application.answers.triage import UnansweredQuestionTriage
from app.domain.application_answer.answer_bank import AnswerBank, BankedAnswer
from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.unmatched import UnmatchedQuestion
from app.domain.candidate.sensitive_data import SensitiveDataScan
from app.domain.common.clock import Clock, IdGenerator, SystemClock, UuidGenerator
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.ports import SecretCipher, UnitOfWork
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.repositories.sql.answer_bank import SqlAnswerBankRepository
from app.infrastructure.db.repositories.sql.unmatched import SqlUnmatchedQuestionRepository
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.middleware.errors import (
    HTTP_422,
    PROBLEM_TYPE,
    problem,
    trace_id_of,
)
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/answer-bank", tags=["answer-bank"])

#: The bank's own demographic guard, on edits. Constructing one per
#: request would recompile a vocabulary nobody is changing; the domain
#: keeps a module-level scanner for exactly this reason, and an edit
#: that passed demographic text into the bank would be a gate the edit
#: path skipped.
_SCANNER = SensitiveDataScan()


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------


class BankedAnswerPayload(BaseModel):
    """One banked answer, as the answer-bank page renders it.

    `needs_adaptation` is derived, not stored: an answer written
    for one employer is a draft to adapt for every other, and the
    page says so. `source_application_id` is always null on this
    path - the bank does not record which application an answer
    came from, only which employer it was written for - so a
    client must not treat a null here as a missing field.

    `approved_at` is the moment the candidate approved this answer,
    and None while it waits: the bank serves an approved answer and
    nothing else (spec §32), and an approval is recorded once, so
    re-approving keeps the original moment rather than moving it.
    """

    id: str
    canonical_question: str
    category: str
    answer: str
    approved: bool
    approved_at: datetime | None
    needs_adaptation: bool
    source_application_id: str | None
    company: str | None
    variants: list[str]


class AnswerBankResponse(BaseModel):
    """The candidate's banked answers."""

    answers: list[BankedAnswerPayload]


class BankedAnswerCreate(BaseModel):
    """A new banked answer.

    `approved` is the candidate's decision and travels in the
    body: a request without it is refused by the bank rather
    than defaulted, because spec §32 has no default approval.
    """

    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    category: QuestionCategory = QuestionCategory.UNKNOWN
    variants: list[str] = Field(default_factory=list)
    approved: bool


class BankedAnswerUpdate(BaseModel):
    """An edit to one banked answer.

    `needs_adaptation` is accepted in the body only to be
    refused with its reason: it is derived from the answer's
    company at read time and stored nowhere, so a request that
    sets it is asking for something no column represents.
    """

    answer: str | None = Field(default=None, min_length=1)
    approved: bool | None = None
    needs_adaptation: bool | None = None


class TriageEntry(BaseModel):
    """One question the candidate still owes an answer to."""

    id: str
    question: str
    category: str
    field_type: str
    application_id: str
    created_at: datetime


class TriageListResponse(BaseModel):
    """The pending triage queue, oldest question first."""

    entries: list[TriageEntry]


class TriageBankRequest(BaseModel):
    """The candidate's answer for one queued question.

    The answer text is the whole payload: the question is the
    one the queue recorded, and the gates the bank applies are
    the gates every other banked answer meets.
    """

    answer: str = Field(min_length=1)
    variants: list[str] = Field(default_factory=list)


class TriageBankResponse(BaseModel):
    """The banked answer, and the queue entry it closed."""

    answer: BankedAnswerPayload
    entry: TriageEntry


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


def get_uow() -> UnitOfWork:
    """FastAPI dependency: a transaction boundary."""
    return SqlAlchemyUnitOfWork()


def get_cipher(request: Request) -> SecretCipher:
    """FastAPI dependency: the installation's AES-256-GCM cipher.

    The same construction the resume storage uses, because the
    triage queue holds candidate data for exactly the reason a
    stored document does.
    """
    settings = request.app.state.settings
    return AesGcmCipher(EnvMasterKeyProvider(settings.security.master_key))


def get_clock() -> Clock:
    return SystemClock()


def get_ids() -> IdGenerator:
    return UuidGenerator()


Depends_uow = Depends(get_uow)
Depends_cipher = Depends(get_cipher)
Depends_clock = Depends(get_clock)
Depends_ids = Depends(get_ids)


class UnavailableEmbeddings:
    """The embedding port with no provider behind it.

    `build_embeddings` returns None when no provider can be
    constructed, and the path this router serves never embeds:
    it writes the answer the candidate typed, and a banked
    answer's vector is written by the retrieval side, not here.
    Handing the bank a provider that refuses is honest in a way
    that fake vectors are not - if a future caller reaches the
    semantic tier without a configured provider, the refusal
    names the fault instead of ranking by an invented vector.
    """

    model = "unavailable"
    dimensions = 0

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise PermanentError(
            "no embedding provider is configured; the answer bank's semantic tier is unavailable",
            details={"texts": len(texts)},
        )

    async def embed_query(self, text: str) -> list[float]:
        raise PermanentError(
            "no embedding provider is configured; the answer bank's semantic tier is unavailable",
            details={"question": text},
        )


def _answer_bank(
    uow: SqlAlchemyUnitOfWork,
    *,
    clock: Clock,
    ids: IdGenerator,
    candidate_id: CandidateId,
) -> AnswerBank:
    """The candidate's bank, wired to this request's transaction."""
    return AnswerBank(
        repository=SqlAnswerBankRepository(uow.session),
        embeddings=UnavailableEmbeddings(),
        candidate_id=candidate_id,
        clock=clock,
        ids=ids,
    )


def _triage(
    uow: SqlAlchemyUnitOfWork,
    *,
    cipher: SecretCipher,
    clock: Clock,
    ids: IdGenerator,
    candidate_id: CandidateId,
) -> UnansweredQuestionTriage:
    """The candidate's triage queue, over this request's transaction."""
    return UnansweredQuestionTriage(
        store=SqlUnmatchedQuestionRepository(uow.session, cipher=cipher),
        bank=_answer_bank(uow, clock=clock, ids=ids, candidate_id=candidate_id),
        clock=clock,
        candidate_id=candidate_id,
    )


# ---------------------------------------------------------------------------
# The bank
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=AnswerBankResponse,
    summary="The candidate's banked answers",
)
async def list_answers(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> AnswerBankResponse:
    """Every answer the candidate has banked, approved or not.

    An unapproved answer is listed with `approved: false` rather
    than withheld: the candidate asked what is in the bank, and a
    bank that hid its own pending answers could not be corrected.
    """
    async with uow:
        repository = SqlAnswerBankRepository(uow.session)
        answers = await repository.list_for(principal.candidate_id)
    return AnswerBankResponse(answers=[_answer_payload(answer) for answer in answers])


@router.post(
    "",
    response_model=BankedAnswerPayload,
    status_code=status.HTTP_201_CREATED,
    summary="Bank one answer",
    responses={HTTP_422: {"description": "Refused by the bank's gates"}},
)
async def create_answer(
    payload: BankedAnswerCreate,
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    clock: Clock = Depends_clock,
    ids: IdGenerator = Depends_ids,
) -> BankedAnswerPayload:
    """Write an answer into the bank, if the bank will take it.

    The gates are `AnswerBank.save`'s own - explicit approval,
    no EEO/LEGAL category, no demographic content in the text -
    and a refusal arrives as a 422 whose detail is the reason.
    """
    async with uow:
        bank = _answer_bank(
            uow,
            clock=clock,
            ids=ids,
            candidate_id=principal.candidate_id,
        )
        saved = await bank.save(
            question=payload.question,
            answer=payload.answer,
            category=payload.category,
            variants=tuple(payload.variants),
            approved=payload.approved,
        )
        await uow.commit()
    return _answer_payload(saved)


# ---------------------------------------------------------------------------
# The triage queue
# ---------------------------------------------------------------------------


@router.get(
    "/triage",
    response_model=TriageListResponse,
    summary="The unanswered questions waiting for an answer",
)
async def list_triage(
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    cipher: SecretCipher = Depends_cipher,
) -> TriageListResponse:
    """Every question this candidate has been asked and not answered.

    The queue is the failure log as a to-do list: a question
    appears once, however many applications asked it, and
    disappears once the candidate has banked an answer for it.
    """
    async with uow:
        store = SqlUnmatchedQuestionRepository(uow.session, cipher=cipher)
        entries = await store.list_pending(principal.candidate_id)
    return TriageListResponse(entries=[_entry_payload(entry) for entry in entries])


@router.post(
    "/triage/{entry_id}/bank",
    response_model=TriageBankResponse,
    summary="Bank the candidate's answer for one queued question",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No such queued question"},
        HTTP_422: {"description": "Refused by the bank's gates"},
    },
)
async def bank_triage_entry(
    entry_id: str,
    payload: TriageBankRequest,
    *,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    cipher: SecretCipher = Depends_cipher,
    clock: Clock = Depends_clock,
    ids: IdGenerator = Depends_ids,
) -> Any:
    """Turn one queued question into a banked answer.

    The write goes through `AnswerBank.save` with `approved`,
    so an EEO or LEGAL question, or an answer the sensitive-data
    scan refuses, is answered with a 422 naming the rule - and
    the question stays in the queue, because a refusal is a
    reason to try again rather than a reason to forget it.
    """
    async with uow:
        triage = _triage(
            uow,
            cipher=cipher,
            clock=clock,
            ids=ids,
            candidate_id=principal.candidate_id,
        )
        saved, entry = await triage.bank_one(
            entry_id, answer=payload.answer, variants=payload.variants
        )
        await uow.commit()
    return TriageBankResponse(answer=_answer_payload(saved), entry=_entry_payload(entry))


# ---------------------------------------------------------------------------
# One answer
# ---------------------------------------------------------------------------


@router.patch(
    "/{answer_id}",
    response_model=BankedAnswerPayload,
    summary="Edit or approve one banked answer",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such answer"}},
)
async def update_answer(
    answer_id: str,
    payload: BankedAnswerUpdate,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
    clock: Clock = Depends_clock,
) -> Any:
    """Change one answer's text, or take back its approval.

    Approval is recorded once and withdrawn explicitly: approving
    an already-approved answer keeps the original approval
    moment, and `approved: false` clears it so the answer stops
    being served. An edit re-runs the bank's sensitive-data
    scan, because a changed answer is a new answer as far as the
    bank's gates are concerned.

    404 for an id that is not the principal's, identical to one
    that was never issued.
    """
    if payload.needs_adaptation is not None:
        raise PermanentError(
            "needs_adaptation is derived from the answer's company when it is read, "
            "and is not stored; send the answer's company instead."
        )
    if payload.answer is not None and not _SCANNER.is_clean(payload.answer):
        raise PermanentError(
            "an answer carrying demographic content cannot be banked",
            details={"answer_id": answer_id},
        )
    async with uow:
        repository = SqlAnswerBankRepository(uow.session)
        updated = await repository.update_fields(
            answer_id,
            candidate_id=principal.candidate_id,
            answer=payload.answer,
            approve_at=clock.now() if payload.approved else None,
            withdraw_approval=payload.approved is False,
        )
        await uow.commit()
    if updated is None:
        return _not_found(request, "answer_bank", _no_answer(answer_id))
    return _answer_payload(updated)


@router.delete(
    "/{answer_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    summary="Delete one banked answer",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such answer"}},
)
async def delete_answer(
    answer_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> Any:
    """Remove one of the candidate's own answers, and nothing else.

    A deleted answer stops being served - that is the point of
    asking for it. 404 for an id that is not the principal's, so
    a guessable id can neither confirm an answer exists nor
    remove somebody else's.
    """
    async with uow:
        repository = SqlAnswerBankRepository(uow.session)
        deleted = await repository.delete(answer_id, candidate_id=principal.candidate_id)
        await uow.commit()
    if not deleted:
        return _not_found(request, "answer_bank", _no_answer(answer_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _answer_payload(answer: BankedAnswer) -> BankedAnswerPayload:
    """A banked answer as the UI sees it.

    `needs_adaptation` is read off the answer's company: the bank
    recorded that this text was written for one employer, and any
    other application is a draft to adapt rather than a copy.
    `approved_at` is the approval's own moment, which is what makes
    "recorded once" visible to a client that may ask twice.
    """
    return BankedAnswerPayload(
        id=str(answer.id),
        canonical_question=answer.question,
        category=answer.category.value,
        answer=answer.answer,
        approved=answer.is_approved,
        approved_at=answer.approved_at,
        needs_adaptation=answer.company is not None,
        source_application_id=None,
        company=answer.company,
        variants=list(answer.variants),
    )


def _entry_payload(entry: UnmatchedQuestion) -> TriageEntry:
    return TriageEntry(
        id=entry.id,
        question=entry.question_text,
        category=entry.category.value,
        field_type=entry.field_type.value,
        application_id=str(entry.application_id),
        created_at=entry.created_at,
    )


def _no_answer(answer_id: str) -> str:
    return f"no banked answer with id {answer_id}"


def _not_found(request: Request, code: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content=problem(
            status_code=status.HTTP_404_NOT_FOUND,
            title="Not found",
            detail=detail,
            code=code,
            trace_id=trace_id_of(request),
        ),
        media_type=PROBLEM_TYPE,
    )


__all__ = ["Depends_cipher", "Depends_clock", "Depends_ids", "Depends_uow", "router"]
