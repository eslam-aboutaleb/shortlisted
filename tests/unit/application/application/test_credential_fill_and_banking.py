"""Resume side effects: typing a stored credential and banking answers.

A password is the one value that must reach the page and nothing else, so
the credential fill runs over the real encrypted store and a recording
browser session, and the tests look for the secret everywhere it must not
be. Banking runs over the real `AnswerBank`: only approved, non-attachment,
non-blank answers are saved, and a restricted category is refused by the
bank itself.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime

import pytest

from app.application.application.interrupts import (
    CredentialFill,
    fill_stored_credential,
    save_banked_answers,
)
from app.application.application.planner import (
    ApplicationPlan,
    FieldOrigin,
    OperationMode,
    PlannedField,
)
from app.domain.application_answer.answer_bank import AnswerBank
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import ApplicationField, ApplicationForm, FieldKind
from app.infrastructure.credentials.store import (
    EncryptedCredentialStore,
    InMemoryCredentialEnvelopeStore,
)
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.repositories.in_memory.answer_bank import (
    InMemoryAnswerBankRepository,
)
from app.infrastructure.llm.fakes.fake_llm import FakeEmbeddingProvider

pytestmark = pytest.mark.unit

KEY = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
CANDIDATE = CandidateId("fill-candidate")
HOST = "jobs.example.test"
SECRET = "correct-horse-battery-staple"


class _Session:
    """A browser session that records what is typed where."""

    def __init__(self) -> None:
        self.typed: list[tuple[str, str]] = []

    async def fill_field(self, field_id: str, value: str) -> None:
        self.typed.append((field_id, value))


def _field(field_id: str, kind: FieldKind, input_type: str = "text") -> ApplicationField:
    return ApplicationField(
        field_id=field_id,
        label=field_id,
        kind=kind,
        required=True,
        input_type=input_type,
    )


def _login_form() -> ApplicationForm:
    return ApplicationForm(
        fields=(
            _field("email", FieldKind.EMAIL, "email"),
            _field("password", FieldKind.TEXT, "password"),
        ),
        submit_label="Sign in",
    )


@pytest.fixture
def store() -> EncryptedCredentialStore:
    return EncryptedCredentialStore(
        cipher=AesGcmCipher(EnvMasterKeyProvider(KEY)),
        envelopes=InMemoryCredentialEnvelopeStore(),
    )


async def _store(store: EncryptedCredentialStore, username: str = "ada@example.com") -> None:
    await store.store(candidate_id=CANDIDATE, url_or_host=HOST, username=username, secret=SECRET)


async def test_the_password_and_username_reach_only_their_own_controls(
    store: EncryptedCredentialStore,
) -> None:
    await _store(store)
    session = _Session()

    fill = await fill_stored_credential(
        session,  # type: ignore[arg-type]
        form=_login_form(),
        store=store,
        candidate_id=CANDIDATE,
        host=HOST,
        username="ada@example.com",
    )

    assert session.typed == [("password", SECRET), ("email", "ada@example.com")]
    assert fill == CredentialFill(
        username="ada@example.com",
        field_ids=("password", "email"),
        source="credential_store",
    )


async def test_the_fill_summary_and_payload_never_carry_the_secret(
    store: EncryptedCredentialStore,
) -> None:
    await _store(store)
    fill = await fill_stored_credential(
        _Session(),  # type: ignore[arg-type]
        form=_login_form(),
        store=store,
        candidate_id=CANDIDATE,
        host=HOST,
        username="ada@example.com",
    )
    assert fill.to_payload() == {
        "username": "ada@example.com",
        "fields": ["password", "email"],
        "source": "credential_store",
    }
    assert SECRET not in repr(fill)
    assert SECRET not in str(fill.to_payload())


async def test_a_form_with_no_password_control_pauses_for_the_candidate(
    store: EncryptedCredentialStore,
) -> None:
    await _store(store)
    session = _Session()
    form = ApplicationForm(fields=(_field("email", FieldKind.EMAIL, "email"),))
    with pytest.raises(NeedsUserActionError) as caught:
        await fill_stored_credential(
            session,  # type: ignore[arg-type]
            form=form,
            store=store,
            candidate_id=CANDIDATE,
            host=HOST,
            username="ada@example.com",
        )
    assert "no password control" in str(caught.value)
    assert session.typed == []
    assert SECRET not in str(caught.value)


async def test_an_unknown_credential_pauses_instead_of_guessing(
    store: EncryptedCredentialStore,
) -> None:
    session = _Session()
    with pytest.raises(NeedsUserActionError) as caught:
        await fill_stored_credential(
            session,  # type: ignore[arg-type]
            form=_login_form(),
            store=store,
            candidate_id=CANDIDATE,
            host=HOST,
            username="nobody@example.com",
        )
    assert "no stored credential" in str(caught.value)
    assert session.typed == []


class _ExistsOnlyStore:
    """A store that can answer `exists` but cannot resolve a triple."""

    def __init__(self, present: bool) -> None:
        self.present = present
        self.asked: list[str] = []

    async def exists(self, *, candidate_id: CandidateId, host: str, username: str) -> bool:
        return self.present

    async def get(self, ref_id: str) -> str:
        self.asked.append(ref_id)
        return SECRET


async def test_a_store_without_reference_lookup_is_asked_by_reference_only() -> None:
    store = _ExistsOnlyStore(present=True)
    session = _Session()
    await fill_stored_credential(
        session,  # type: ignore[arg-type]
        form=_login_form(),
        store=store,
        candidate_id=CANDIDATE,
        host=HOST,
        username="ada@example.com",
    )
    assert store.asked == [f"{CANDIDATE}:{HOST}:ada@example.com"]
    assert ("password", SECRET) in session.typed


async def test_a_store_without_reference_lookup_pauses_when_nothing_is_stored() -> None:
    with pytest.raises(NeedsUserActionError):
        await fill_stored_credential(
            _Session(),  # type: ignore[arg-type]
            form=_login_form(),
            store=_ExistsOnlyStore(present=False),
            candidate_id=CANDIDATE,
            host=HOST,
            username="ada@example.com",
        )


# -- banking ----------------------------------------------------------------


def _planned(
    field_id: str,
    *,
    answer: str = "",
    category: QuestionCategory = QuestionCategory.OPEN_ENDED,
    resume_id: str | None = None,
) -> PlannedField:
    return PlannedField(
        field_id=field_id,
        label=f"Question {field_id}",
        kind=FieldKind.TEXT,
        required=False,
        category=category,
        answer=answer,
        origin=FieldOrigin.NEEDS_USER,
        resume_id=resume_id,
    )


def _plan(*fields: PlannedField) -> ApplicationPlan:
    return ApplicationPlan(
        job_id=JobId("job-1"),
        application_id=ApplicationId("app-1"),
        mode=OperationMode.FILL_ONLY,
        fields=fields,
    )


@pytest.fixture
def bank() -> AnswerBank:
    return AnswerBank(
        repository=InMemoryAnswerBankRepository(),
        embeddings=FakeEmbeddingProvider(),
        candidate_id=CANDIDATE,
        clock=FrozenClock(datetime(2026, 11, 1, 9, 0, tzinfo=UTC)),
        ids=SequentialGenerator("a"),
    )


async def test_only_approved_non_blank_text_answers_are_banked(bank: AnswerBank) -> None:
    plan = _plan(
        _planned("notice", answer="Two months."),
        _planned("typed", answer="planned text"),
        _planned("blank", answer="   "),
        _planned("cv", resume_id="resume-1"),
    )
    saved = await save_banked_answers(
        bank,
        plan,
        answers={"typed": "The candidate's own words."},
        approved=True,
        company="Acme",
    )
    assert saved == ("notice", "typed")
    stored = await bank.find_by_question("Question typed")
    assert stored is not None
    assert stored.answer == "The candidate's own words."
    assert stored.company == "Acme"
    assert await bank.find_by_question("Question cv") is None
    assert await bank.find_by_question("Question blank") is None


async def test_nothing_is_banked_without_explicit_approval(bank: AnswerBank) -> None:
    with pytest.raises(PermanentError, match="explicit approval"):
        await save_banked_answers(
            bank, _plan(_planned("notice", answer="Two months.")), answers={}, approved=False
        )
    assert await bank.find_by_question("Question notice") is None


async def test_banking_needs_a_configured_bank() -> None:
    with pytest.raises(PermanentError, match="no answer bank"):
        await save_banked_answers(
            None, _plan(_planned("notice", answer="x")), answers={}, approved=True
        )


async def test_a_restricted_category_is_refused_by_the_bank_itself(bank: AnswerBank) -> None:
    plan = _plan(_planned("eeo", answer="Prefer not to say", category=QuestionCategory.EEO))
    with pytest.raises(PermanentError, match="never banked"):
        await save_banked_answers(bank, plan, answers={}, approved=True)
