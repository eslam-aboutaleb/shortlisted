"""API round-trip for the answer bank and the triage queue (plan 27).

The router replaced four 501 scaffolds (`GET`/`POST`
`/api/answer-bank`, `PATCH`/`DELETE`
`/api/answer-bank/{answer_id}`), and these tests are the proof
that the replacement is real rather than a shadow: they drive
the actual endpoints over a real Postgres through the real
composition root, with the candidate header standing in for a
signed-in candidate.

What is pinned here rather than anywhere else:

* the wire shapes the frontend's `AnswerBankPage` compiles
  against - `answers`, `approved`, `needs_adaptation`,
  `variants` - round-trip through the bank's own domain write;
* the question text is encrypted at rest. The proof is a raw
  column read: the stored bytes are an AES-256-GCM envelope,
  and the plaintext appears only in the API's response;
* banking a queued question goes through the bank's gates, so
  an EEO question is refused and the entry stays in the queue;
* a refusal is a 422 problem detail naming the rule, and a
  foreign candidate's row is a 404, indistinguishable from an
  id that never existed.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.application.answers.triage import UnansweredQuestionTriage
from app.config.settings import Settings
from app.domain.application_answer.answer_bank import AnswerBank, BankedAnswer
from app.domain.application_answer.classification import QuestionCategory
from app.domain.application_answer.unmatched import UnmatchedQuestion
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import FieldKind
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.repositories.in_memory.answer_bank import (
    InMemoryAnswerBankRepository,
)
from app.infrastructure.db.repositories.in_memory.unmatched import (
    InMemoryUnmatchedQuestionRepository,
)
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import answer_bank

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated_db")]

APPLICATION = ApplicationId("aaaaaaaa-27a4-4210-8111-27aaaaaaaaaa")
SEEDED_AT = datetime(2026, 8, 1, 9, 0, tzinfo=UTC)

#: A fixed 32-byte key, the same one the other API suites use. The router
#: builds its own cipher from `settings.security.master_key`, whose test
#: value is a placeholder no base64 decoder takes, so the dependency is
#: overridden here exactly as the resume suite overrides its storage: the
#: assertions are about the queue, not about the key.
TEST_MASTER_KEY = "0123456789abcdef0123456789abcdef"


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as the other API suites: a subprocess, because
    `env.py` calls `asyncio.run()`. Twice, so a revision that is
    not idempotent fails here rather than in the next run.
    """
    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={**os.environ, "APP_ENVIRONMENT": "test"},
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield settings.database.url


@dataclass(slots=True)
class Harness:
    """One test's world: a candidate, their rows, and a client."""

    app: FastAPI
    client: TestClient
    candidate: CandidateId
    cipher: AesGcmCipher

    def bank(self) -> dict[str, Any]:
        response = self.client.get("/api/answer-bank")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def triage(self) -> dict[str, Any]:
        response = self.client.get("/api/answer-bank/triage")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def answers(self) -> list[dict[str, Any]]:
        return list(self.bank()["answers"])

    def entries(self) -> list[dict[str, Any]]:
        return list(self.triage()["entries"])

    def act_as(self, candidate: CandidateId) -> None:
        """Become another candidate: the auth layer reads it per request."""
        self.app.state.auth = LocalSingleUserAuth(candidate_id=str(candidate))


def _candidate() -> CandidateId:
    """A unique candidate per test: the shared schema holds every test's rows."""
    return CandidateId(f"answer-bank-{uuid.uuid4().hex[:12]}")


def _cipher() -> AesGcmCipher:
    """The installation cipher, from a key the decode accepts.

    The router builds its own from `settings.security.master_key`; the
    test overrides the dependency with this one, exactly as the resume
    suite overrides its storage, so the seed and the API agree on the key
    without either reaching for the session fixture's placeholder.
    """
    return AesGcmCipher(EnvMasterKeyProvider(TEST_MASTER_KEY))


def _answer(
    candidate: CandidateId,
    *,
    question: str = "What is your notice period?",
    answer: str = "One calendar month.",
    category: QuestionCategory = QuestionCategory.OPEN_ENDED,
    approved: bool = False,
    company: str | None = None,
    variants: tuple[str, ...] = (),
) -> BankedAnswer:
    """A banked answer. The id is a real UUID: the column is one."""
    return BankedAnswer(
        id=str(uuid.uuid4()),
        candidate_id=candidate,
        question=question,
        answer=answer,
        category=category,
        variants=variants,
        approved_at=SEEDED_AT if approved else None,
        company=company,
    )


def _queued(
    candidate: CandidateId,
    *,
    text_: str = "What is your notice period?",
    category: QuestionCategory = QuestionCategory.OPEN_ENDED,
    field_type: FieldKind = FieldKind.TEXTAREA,
    age_seconds: int = 0,
) -> UnmatchedQuestion:
    """A queued question. The id is a real UUID: the column is one.

    `age_seconds` moves `created_at` so an ordering assertion has two
    distinguishable rows rather than two rows the database orders by
    tie-break.
    """
    return UnmatchedQuestion(
        id=str(uuid.uuid4()),
        candidate_id=candidate,
        application_id=APPLICATION,
        question_text=text_,
        field_type=field_type,
        category=category,
        created_at=SEEDED_AT + timedelta(seconds=age_seconds),
    )


@contextlib.contextmanager
def _world(
    settings: Settings,
    *,
    candidate: CandidateId,
    answers: tuple[BankedAnswer, ...] = (),
    queue: tuple[UnmatchedQuestion, ...] = (),
) -> Iterator[Harness]:
    """The real factory over a real database, with this test's rows in it.

    The answers and the queue are seeded through the repositories the
    router uses, not by hand-written SQL: a seed that bypasses the mapper
    would pass even if the mapper were wrong.
    """
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
            if engine is not None:
                await engine.dispose()

    async def _seed() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                from app.infrastructure.db.repositories.sql.answer_bank import (
                    SqlAnswerBankRepository,
                )
                from app.infrastructure.db.repositories.sql.unmatched import (
                    SqlUnmatchedQuestionRepository,
                )

                bank = SqlAnswerBankRepository(uow.session)
                store = SqlUnmatchedQuestionRepository(uow.session, cipher=_cipher())
                for answer in answers:
                    await bank.add(answer)
                for question in queue:
                    await store.record(question)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_seed())

    app = create_app(
        settings,
        auth_provider=LocalSingleUserAuth(candidate_id=str(candidate)),
        lifespan=_lifespan,
    )

    def _uow() -> SqlAlchemyUnitOfWork:
        """Built on first use, so the pool lives in the loop TestClient owns."""
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[answer_bank.get_uow] = _uow
    app.dependency_overrides[answer_bank.get_cipher] = _cipher
    state["cipher"] = _cipher()
    with TestClient(app) as client:
        yield Harness(
            app=app, client=client, candidate=candidate, cipher=state["cipher"]
        )


# ---------------------------------------------------------------------------
# The bank listing
# ---------------------------------------------------------------------------


def test_the_bank_lists_every_answer_with_the_fields_the_page_rends(
    settings: Settings,
) -> None:
    candidate = _candidate()
    approved = _answer(
        candidate,
        question="Notice period?",
        approved=True,
        variants=("How much notice do you give?",),
    )
    pending = _answer(candidate, question="Visa status?", answer="I have a visa.")

    with _world(settings, candidate=candidate, answers=(approved, pending)) as state:
        rows = {row["canonical_question"]: row for row in state.answers()}

    assert len(rows) == 2
    notice = rows["Notice period?"]
    assert notice["id"] == str(approved.id)
    assert notice["approved"] is True
    assert notice["variants"] == ["How much notice do you give?"]
    assert notice["category"] == "open_ended"
    # Derived, not stored: a generic answer is not an adaptation.
    assert notice["needs_adaptation"] is False
    assert notice["company"] is None
    assert notice["source_application_id"] is None
    visa = rows["Visa status?"]
    assert visa["approved"] is False
    assert visa["answer"] == "I have a visa."


def test_another_candidates_answers_never_appear(settings: Settings) -> None:
    mine = _candidate()
    theirs = _candidate()
    foreign = _answer(theirs, question="Their notice period?")

    with _world(settings, candidate=mine, answers=(foreign,)) as state:
        assert state.answers() == []


def test_a_company_specific_answer_marks_itself_for_adaptation(
    settings: Settings,
) -> None:
    candidate = _candidate()
    bespoke = _answer(candidate, question="Why Acme?", approved=True, company="Acme")

    with _world(settings, candidate=candidate, answers=(bespoke,)) as state:
        row = state.answers()[0]

    assert row["needs_adaptation"] is True
    assert row["company"] == "Acme"


# ---------------------------------------------------------------------------
# Writing through the bank's gates
# ---------------------------------------------------------------------------


def test_posting_an_answer_banks_it_approved(settings: Settings) -> None:
    candidate = _candidate()

    with _world(settings, candidate=candidate) as state:
        created = state.client.post(
            "/api/answer-bank",
            json={
                "question": "What is your notice period?",
                "answer": "One calendar month.",
                "category": "open_ended",
                "variants": ["How much notice do you give?"],
                "approved": True,
            },
        )
        assert created.status_code == 201, created.text
        listed = state.answers()

    assert created.json()["approved"] is True
    assert len(listed) == 1
    assert listed[0]["canonical_question"] == "What is your notice period?"
    assert listed[0]["variants"] == ["How much notice do you give?"]


def test_posting_an_unapproved_answer_is_refused_by_the_bank(
    settings: Settings,
) -> None:
    """Spec §32: nothing becomes reusable without an explicit approval."""
    candidate = _candidate()

    with _world(settings, candidate=candidate) as state:
        response = state.client.post(
            "/api/answer-bank",
            json={
                "question": "What is your notice period?",
                "answer": "One calendar month.",
                "category": "open_ended",
                "approved": False,
            },
        )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "permanent"
    assert "approval" in body["detail"].lower()
    assert state.answers() == []


def test_posting_an_eeo_answer_is_refused_with_the_rule_named(
    settings: Settings,
) -> None:
    candidate = _candidate()

    with _world(settings, candidate=candidate) as state:
        response = state.client.post(
            "/api/answer-bank",
            json={
                "question": "Which racial group do you identify with?",
                "answer": "Prefer not to answer.",
                "category": "eeo",
                "approved": True,
            },
        )

    assert response.status_code == 422
    assert "EEO" in response.json()["detail"]
    assert state.answers() == []


def test_posting_demographic_text_is_refused(settings: Settings) -> None:
    candidate = _candidate()

    with _world(settings, candidate=candidate) as state:
        response = state.client.post(
            "/api/answer-bank",
            json={
                "question": "Anything else we should know?",
                "answer": "I am a 45 year old man.",
                "category": "open_ended",
                "approved": True,
            },
        )

    assert response.status_code == 422
    assert "demographic" in response.json()["detail"]
    assert state.answers() == []


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------


def test_patching_an_answer_records_the_approval_once(settings: Settings) -> None:
    candidate = _candidate()
    pending = _answer(candidate, question="Notice period?")

    with _world(settings, candidate=candidate, answers=(pending,)) as state:
        first = state.client.patch(
            f"/api/answer-bank/{pending.id}", json={"approved": True}
        )
        second = state.client.patch(
            f"/api/answer-bank/{pending.id}", json={"approved": True}
        )
        withdrawn = state.client.patch(
            f"/api/answer-bank/{pending.id}", json={"approved": False}
        )

    assert first.status_code == 200
    assert first.json()["approved"] is True
    # A re-approval is not a new approval: the answer was already servable,
    # and the stored moment still stands (pinned in the repository tests).
    assert second.json()["approved"] is True
    assert withdrawn.json()["approved"] is False


def test_patching_an_edits_the_answer_through_the_sensitive_scan(
    settings: Settings,
) -> None:
    candidate = _candidate()
    saved = _answer(candidate, question="Notice period?", approved=True)

    with _world(settings, candidate=candidate, answers=(saved,)) as state:
        edited = state.client.patch(
            f"/api/answer-bank/{saved.id}", json={"answer": "Two weeks."}
        )
        refused = state.client.patch(
            f"/api/answer-bank/{saved.id}", json={"answer": "I am 45 years old."}
        )

    assert edited.status_code == 200
    assert edited.json()["answer"] == "Two weeks."
    # Editing is re-banking: the scan runs again on the new text.
    assert refused.status_code == 422
    assert "demographic" in refused.json()["detail"]


def test_patching_needs_adaptation_is_refused_because_nothing_stores_it(
    settings: Settings,
) -> None:
    candidate = _candidate()
    saved = _answer(candidate, question="Notice period?", approved=True)

    with _world(settings, candidate=candidate, answers=(saved,)) as state:
        response = state.client.patch(
            f"/api/answer-bank/{saved.id}", json={"needs_adaptation": True}
        )

    assert response.status_code == 422
    assert "derived" in response.json()["detail"]


def test_patching_a_foreign_answer_is_a_404_not_a_leak(settings: Settings) -> None:
    mine = _candidate()
    theirs = _candidate()
    foreign = _answer(theirs, question="Their notice period?")

    with _world(settings, candidate=mine, answers=(foreign,)) as state:
        response = state.client.patch(
            f"/api/answer-bank/{foreign.id}", json={"approved": True}
        )

    assert response.status_code == 404
    assert response.json()["code"] == "answer_bank"


def test_deleting_an_answer_removes_it_and_only_it(settings: Settings) -> None:
    candidate = _candidate()
    doomed = _answer(candidate, question="Notice period?")
    kept = _answer(candidate, question="Visa status?")

    with _world(settings, candidate=candidate, answers=(doomed, kept)) as state:
        deleted = state.client.delete(f"/api/answer-bank/{doomed.id}")
        again = state.client.delete(f"/api/answer-bank/{doomed.id}")
        remaining = state.answers()

    assert deleted.status_code == 204
    assert again.status_code == 404
    assert [row["id"] for row in remaining] == [str(kept.id)]


# ---------------------------------------------------------------------------
# The triage queue
# ---------------------------------------------------------------------------


def test_the_queue_lists_the_questions_nobody_has_answered(settings: Settings) -> None:
    candidate = _candidate()
    first = _queued(candidate, text_="Notice period?", age_seconds=1)
    second = _queued(
        candidate,
        text_="Desired salary?",
        category=QuestionCategory.SALARY,
        field_type=FieldKind.TEXT,
        age_seconds=2,
    )

    with _world(settings, candidate=candidate, queue=(first, second)) as state:
        entries = state.entries()

    assert [entry["question"] for entry in entries] == [
        "Notice period?",
        "Desired salary?",
    ]
    assert entries[0]["category"] == "open_ended"
    assert entries[0]["field_type"] == "TEXTAREA"
    assert entries[0]["application_id"] == str(APPLICATION)
    assert datetime.fromisoformat(entries[0]["created_at"]) == first.created_at


def test_the_stored_question_is_an_envelope_and_the_answer_is_not(
    settings: Settings,
) -> None:
    """Candidate data at rest, proven by reading the column raw.

    The proof is deliberately the row as storage holds it, read through
    a plain SQL statement on the same engine: the stored text is a
    versioned envelope, the phrase is nowhere in it, and the API hands
    the same phrase back through the only key that opens it.
    """
    candidate = _candidate()
    phrase = "Do you belong to a union?"
    queued = _queued(candidate, text_=phrase)

    async def _read_raw() -> str | None:
        engine = build_engine(settings)
        try:
            async with engine.connect() as connection:
                row = (
                    await connection.execute(
                        text(
                            "SELECT question_text FROM unmatched_questions "
                            "WHERE candidate_id = :candidate "
                            "AND normalized_question = 'do you belong to a union'"
                        ),
                        {"candidate": str(candidate)},
                    )
                ).scalar_one_or_none()
                return None if row is None else str(row)
        finally:
            await engine.dispose()

    with _world(settings, candidate=candidate, queue=(queued,)) as state:
        entries = state.entries()

        stored = asyncio.run(_read_raw())

    assert stored is not None
    assert stored.startswith("v1.")
    assert phrase not in stored
    assert entries[0]["question"] == phrase


def test_banking_a_queued_question_closes_it(settings: Settings) -> None:
    candidate = _candidate()
    queued = _queued(candidate, text_="What is your notice period?")

    with _world(settings, candidate=candidate, queue=(queued,)) as state:
        banked = state.client.post(
            f"/api/answer-bank/triage/{queued.id}/bank",
            json={"answer": "One calendar month."},
        )
        assert banked.status_code == 200, banked.text
        after = state.entries()
        answers = state.answers()

    payload = banked.json()
    assert payload["answer"]["approved"] is True
    assert payload["answer"]["canonical_question"] == "What is your notice period?"
    assert payload["entry"]["question"] == "What is your notice period?"
    # The entry left the queue, and the answer arrived in the bank.
    assert after == []
    assert [row["canonical_question"] for row in answers] == [
        "What is your notice period?"
    ]


def test_banking_an_eeo_question_is_refused_and_it_stays_in_the_queue(
    settings: Settings,
) -> None:
    candidate = _candidate()
    queued = _queued(
        candidate,
        text_="Which racial group do you identify with?",
        category=QuestionCategory.EEO,
    )

    with _world(settings, candidate=candidate, queue=(queued,)) as state:
        response = state.client.post(
            f"/api/answer-bank/triage/{queued.id}/bank",
            json={"answer": "Prefer not to answer."},
        )
        entries = state.entries()
        answers = state.answers()

    assert response.status_code == 422
    assert "EEO" in response.json()["detail"]
    # A refusal is a reason to try again, not a reason to forget.
    assert [entry["question"] for entry in entries] == [
        "Which racial group do you identify with?"
    ]
    assert answers == []


def test_banking_a_question_twice_is_refused(settings: Settings) -> None:
    candidate = _candidate()
    queued = _queued(candidate, text_="What is your notice period?")

    with _world(settings, candidate=candidate, queue=(queued,)) as state:
        first = state.client.post(
            f"/api/answer-bank/triage/{queued.id}/bank", json={"answer": "One month."}
        )
        second = state.client.post(
            f"/api/answer-bank/triage/{queued.id}/bank", json={"answer": "Two months."}
        )

    assert first.status_code == 200
    assert second.status_code == 422
    assert "waiting in the queue" in second.json()["detail"]


def test_banking_an_answer_the_scan_refuses_stays_in_the_queue(
    settings: Settings,
) -> None:
    candidate = _candidate()
    queued = _queued(candidate, text_="What is your notice period?")

    with _world(settings, candidate=candidate, queue=(queued,)) as state:
        response = state.client.post(
            f"/api/answer-bank/triage/{queued.id}/bank",
            json={"answer": "I am a 52 year old man."},
        )
        entries = state.entries()
        answers = state.answers()

    assert response.status_code == 422
    assert "demographic" in response.json()["detail"]
    assert [entry["question"] for entry in entries] == ["What is your notice period?"]
    assert answers == []


def test_banking_a_foreign_entry_is_refused(settings: Settings) -> None:
    mine = _candidate()
    theirs = _candidate()
    foreign = _queued(theirs, text_="Their notice period?")

    with _world(settings, candidate=mine, queue=(foreign,)) as state:
        response = state.client.post(
            f"/api/answer-bank/triage/{foreign.id}/bank", json={"answer": "One month."}
        )

    assert response.status_code == 422
    assert state.answers() == []


def test_banking_an_entry_id_that_is_not_a_uuid_is_refused(settings: Settings) -> None:
    """An id no column could hold is the same refusal, not a crash.

    The column is a UUID, so a path segment that is not one names no row;
    the answer is the queue's own 422 rather than a driver error nobody
    translated, which is what the in-memory store already does by
    comparing the strings.
    """
    candidate = _candidate()

    with _world(settings, candidate=candidate) as state:
        response = state.client.post(
            "/api/answer-bank/triage/not-a-uuid/bank", json={"answer": "One month."}
        )

    assert response.status_code == 422
    assert "waiting in the queue" in response.json()["detail"]


# ---------------------------------------------------------------------------
# The scaffold replacement
# ---------------------------------------------------------------------------


def test_the_answer_bank_paths_are_served_not_scaffolded(settings: Settings) -> None:
    """The four removed scaffold paths answer for real.

    A 501 would mean the scaffold shadowed the router; the point of
    removing the entries rather than outranking them is that the
    OpenAPI document a client generates from is honest.
    """
    candidate = _candidate()
    saved = _answer(candidate, question="Notice period?")

    with _world(settings, candidate=candidate, answers=(saved,)) as state:
        listed = state.client.get("/api/answer-bank")
        patched = state.client.patch(
            f"/api/answer-bank/{saved.id}", json={"approved": True}
        )
        posted = state.client.post(
            "/api/answer-bank",
            json={
                "question": "Visa status?",
                "answer": "I hold a work permit.",
                "category": "work_authorization",
                "approved": True,
            },
        )
        deleted = state.client.delete(f"/api/answer-bank/{saved.id}")
        spec = state.app.openapi()

    assert listed.status_code == 200
    assert patched.status_code == 200
    assert posted.status_code == 201
    assert deleted.status_code == 204
    for path in ("/api/answer-bank", "/api/answer-bank/{answer_id}"):
        assert path in spec["paths"], path
        for operation in spec["paths"][path].values():
            assert operation.get("responses", {}).get("501") is None, path


def test_the_triage_routes_are_documented(settings: Settings) -> None:
    candidate = _candidate()
    queued = _queued(candidate, text_="What is your notice period?")

    with _world(settings, candidate=candidate, queue=(queued,)) as state:
        spec = state.app.openapi()
        entries = state.entries()

    assert "/api/answer-bank/triage" in spec["paths"]
    assert "/api/answer-bank/triage/{entry_id}/bank" in spec["paths"]
    # The OpenAPI document lists what the queue actually serves.
    assert [entry["question"] for entry in entries] == ["What is your notice period?"]


def test_a_duplicate_question_is_queued_once(settings: Settings) -> None:
    """The dedupe at the layer the API writes through.

    The same question from two applications is one queue entry, and the
    row keeps the first application that asked - which is the whole
    reason the queue can say where a question came from.
    """
    candidate = _candidate()
    first = _queued(candidate, text_="Desired salary?")
    again = UnmatchedQuestion(
        id=str(uuid.uuid4()),
        candidate_id=candidate,
        application_id=ApplicationId("bbbbbbbb-27a4-4210-8111-27bbbbbbbbbb"),
        question_text="  desired SALARY  ",
        field_type=FieldKind.TEXT,
        category=QuestionCategory.SALARY,
        created_at=SEEDED_AT + timedelta(hours=1),
    )

    with _world(settings, candidate=candidate, queue=(first, again)) as state:
        entries = state.entries()

    assert len(entries) == 1
    assert entries[0]["application_id"] == str(APPLICATION)


def test_the_use_case_over_fakes_deduplicates_by_normalized_text(
    settings: Settings,
) -> None:
    """The same rule one layer down, where no HTTP is involved.

    Driven through the in-memory doubles so the dedupe is pinned as a
    domain rule rather than as something the SQL constraint does.
    """
    candidate = CandidateId("triage-fakes")
    bank = AnswerBank(
        repository=InMemoryAnswerBankRepository(),
        embeddings=_RefusingEmbeddings(),
        candidate_id=candidate,
        clock=FrozenClock(SEEDED_AT),
        ids=SequentialGenerator("answer"),
    )
    store = InMemoryUnmatchedQuestionRepository(cipher=_cipher())
    triage = UnansweredQuestionTriage(
        store=store,
        bank=bank,
        clock=FrozenClock(SEEDED_AT),
        candidate_id=candidate,
    )
    queued = _queued(candidate, text_="Desired salary?")
    repeat = _queued(candidate, text_="desired salary")

    async def _run() -> tuple[list[UnmatchedQuestion], BankedAnswer]:
        await store.record(queued)
        await store.record(repeat)
        saved, _marked = await triage.bank_one(queued.id, answer="100k EGP.")
        return await triage.list_pending(), saved

    pending, saved = asyncio.run(_run())

    assert pending == []
    assert saved.is_approved is True
    assert saved.question == "Desired salary?"


class _RefusingEmbeddings:
    """No embedding provider: the write path never embeds."""

    model = "refusing"
    dimensions = 0

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise AssertionError("the triage write path must not embed")

    async def embed_query(self, text: str) -> list[float]:
        raise AssertionError("the triage write path must not embed")
