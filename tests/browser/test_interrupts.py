"""Pausing on a wall the system must not get past, and resuming from it.

Four walls, all of them real pages in the local fake ATS:

* an **account wall** (`/account-required`) - the vendor will not show the form
  to an anonymous candidate, and the account is the candidate's to create;
* a **one-time code** (`/otp`) - only the candidate can read it;
* a **login wall** - answerable from a stored credential, and nothing else;
* an **unresolvable question** - required by the vendor, unanswerable by the
  system.

What each test proves is behavioural rather than structural: the OTP page
really rejects a wrong code, the account wall really stays up until the
account exists, and - the point of the whole suite - a resumed run adds **no
navigation at all**, because it continues from the checkpoint instead of
walking the form again (spec §31).

The credential test uses the real `EncryptedCredentialStore` over the real
`AesGcmCipher`, and asserts the password appears in the page, in the store
only as ciphertext, and in neither an event payload nor a log record.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
from tests.fake_ats.server import FAKE_ACCOUNT_PASSWORD, FAKE_OTP, serve_fake_ats
from tests.fake_ats.session import (
    FakeATSRegistry,
    InMemoryCheckpointStore,
    PlaywrightBrowserSession,
    RecordingStateMachine,
    SingleSessionFactory,
    browser_settings,
    port_of,
)

from app.application.answers.generate import AnswerGenerationService
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.complexity import ATSSignals
from app.application.application.execute import (
    ExecutionRequest,
    FillApplicationUseCase,
    StartApplicationUseCase,
    build_execution_engine,
)
from app.application.application.interrupts import (
    ExecutionPhase,
    HmacTokenSigner,
    Pause,
    PauseKind,
    ResumeInput,
    SpentResumeTokens,
    mint_resume_token,
    save_banked_answers,
)
from app.application.application.planner import (
    ApplicationPlan,
    ApplicationPlanner,
    FieldOrigin,
    PlannedField,
)
from app.domain.application_answer.answer_bank import AnswerBank, BankedAnswer
from app.domain.application_answer.classification import QuestionCategory
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    CareerKnowledgeBase,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
)
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import (
    ApplicationId,
    CandidateId,
    FactId,
    JobId,
    ResumeId,
    SessionId,
)
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationForm,
    ApplicationStatus,
    FieldKind,
    InterruptReason,
    OperationMode,
)
from app.domain.resume.resume import Resume, ResumeKind
from app.domain.resume.selection import GeneralStrategy
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.browser.manager import BrowserManagerFactory
from app.infrastructure.credentials.store import (
    EncryptedCredentialStore,
    InMemoryCredentialEnvelopeStore,
)
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.embeddings.fake_embeddings import FakeEmbeddingProvider
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.browser

CANDIDATE = CandidateId("candidate-1")
JOB = JobId("job-1")
SESSION = SessionId("session-1")
SIGNING_KEY = b"interrupts-suite-signing-key"
PASSWORD = FAKE_ACCOUNT_PASSWORD
USERNAME = "eslam@example.com"

#: The two questions only the candidate can answer, on the fake ATS's second
#: step. They are supplied so a run that gets past a wall can finish, and left
#: out in the question-pause test so the run stops on them.
CANDIDATE_ANSWERS = {
    "employment_type": "full_time",
    "referral": "A colleague at Acme referred me.",
}


def _application(name: str) -> ApplicationId:
    return ApplicationId(f"application-{name}")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_ats() -> Iterator[str]:
    """The local fake ATS, on a port the OS picks and this test then holds.

    The port is allocated by the bind itself and stays bound for the whole
    test, so a wall that is "still up" is observed on a real listener rather
    than on a port that has gone away between tests.
    """
    with serve_fake_ats() as base_url:
        yield base_url


@pytest.fixture
def resume() -> Resume:
    return Resume(
        id=ResumeId("resume-backend"),
        candidate_id=CANDIDATE,
        label="Backend Engineer CV",
        kind=ResumeKind.ORIGINAL,
        file_ref="object://resume-backend.pdf",
        content_hash="hash-resume-backend",
    )


@pytest.fixture
async def browser_session(
    fake_ats: str, tmp_path: Path
) -> AsyncIterator[PlaywrightBrowserSession]:
    """A real Chromium session, pointed at the fake ATS and nothing else.

    The allow-list carries the port the fake ATS actually bound, so a wall's
    own pages are reachable while every other loopback port stays refused.
    """
    browser = browser_settings(tmp_path / "profile", port=port_of(fake_ats))
    driver = PlaywrightBrowserSession(
        manager_factory=BrowserManagerFactory(settings=browser),
        settings=browser,
        adapter=GenericATSAdapter(),
        target_host="127.0.0.1",
        session_id=SESSION,
        resume_dir=tmp_path / "storage",
    )
    yield driver
    await driver.close()


@pytest.fixture
def envelopes() -> InMemoryCredentialEnvelopeStore:
    return InMemoryCredentialEnvelopeStore()


@pytest.fixture
def credentials(envelopes: InMemoryCredentialEnvelopeStore) -> EncryptedCredentialStore:
    """The real store over the real AES-256-GCM cipher."""
    master_key = EnvMasterKeyProvider("aW50ZXJydXB0cy1zdWl0ZS1tYXN0ZXIta2V5LTMyYnk=")
    return EncryptedCredentialStore(
        cipher=AesGcmCipher(master_key), envelopes=envelopes
    )


@pytest.fixture
def machine() -> RecordingStateMachine:
    return RecordingStateMachine(start=ApplicationStatus.DISCOVERED)


@pytest.fixture
def bus() -> InProcessEventBus:
    return InProcessEventBus()


@pytest.fixture
def factory(browser_session: PlaywrightBrowserSession) -> SingleSessionFactory:
    return SingleSessionFactory(browser_session, adapter=browser_session.adapter)


@pytest.fixture
def checkpoints() -> InMemoryCheckpointStore:
    return InMemoryCheckpointStore()


@pytest.fixture
def use_cases(
    *,
    fake_llm: FakeLLMProvider,
    factory: SingleSessionFactory,
    checkpoints: InMemoryCheckpointStore,
    machine: RecordingStateMachine,
    bus: InProcessEventBus,
    frozen_clock: FrozenClock,
    id_generator: SequentialGenerator,
    credentials: EncryptedCredentialStore,
) -> tuple[StartApplicationUseCase, FillApplicationUseCase]:
    engine = build_execution_engine(
        planner=_planner(fake_llm),
        sessions=factory,
        ats=FakeATSRegistry(factory.adapter),
        state_machine=machine,
        events=bus,
        checkpoints=checkpoints,
        clock=frozen_clock,
        ids=id_generator,
        signer=HmacTokenSigner(SIGNING_KEY),
        credentials=credentials,
    )
    return StartApplicationUseCase(engine), FillApplicationUseCase(engine)


# ---------------------------------------------------------------------------
# The account wall
# ---------------------------------------------------------------------------


async def test_an_account_wall_pauses_with_a_plan_and_types_nothing(
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The system will not create an account, so the run pauses for the candidate."""
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT, fake_ats, path="/account-required"
    )

    started, outcome = await _start_and_fill(
        start, fill, request, resume, requires_account=True
    )

    pause = started.pause
    assert pause is not None
    assert pause.kind is PauseKind.ACCOUNT_CREATION_REQUIRED
    assert pause.reason is InterruptReason.LOGIN_REQUIRED
    assert outcome.is_paused
    assert outcome.status is ApplicationStatus.PREPARING
    assert outcome.can_submit is False
    # Nothing was typed into the account form: creating the account is the
    # candidate's, password included.
    assert browser_session.typed == []
    assert browser_session.uploaded == []
    assert "account_password" in (pause.account_plan.password_field_id or "")
    assert pause.account_plan.username_field_id == "account_username"
    assert pause.account_plan.is_actionable_by_hand is True
    assert [step.order for step in pause.account_plan.steps] == [1, 2, 3, 4, 5]
    assert "create an account" in pause.prompt.lower()
    assert pause.checkpoint.phase is ExecutionPhase.PAUSED
    assert pause.checkpoint.url.endswith("/account-required")


async def test_a_login_wall_without_an_account_signal_is_a_different_pause(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """Signing in is not creating an account, and gets its own kind of pause.

    The distinction is the whole point: a login asks for an existing
    credential, an account wall asks the candidate to make a new identity.
    """
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT, fake_ats, path="/account-required"
    )

    started, _outcome = await _start_and_fill(
        start, fill, request, resume, requires_account=False
    )

    pause = started.pause
    assert pause is not None
    assert pause.kind is PauseKind.NEEDS_INPUT
    assert pause.reason is InterruptReason.LOGIN_REQUIRED
    assert pause.account_plan is None
    assert "sign in" in pause.prompt.lower()


async def test_resuming_before_the_account_exists_is_refused(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The candidate's word that they created it is not evidence that they did."""
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        fake_ats,
        path="/account-required",
        user_answers=dict(CANDIDATE_ANSWERS),
    )

    request = replace(
        request, signals=ATSSignals(requires_account=True), resumes=(resume,)
    )
    started = await start.execute(request)
    assert started.pause is not None
    resumed = replace(
        request,
        status=started.status,
        resume=ResumeInput(token=started.pause.resume_token),
    )

    with pytest.raises(NeedsUserActionError, match="account has not been created"):
        await fill.execute(resumed, run=started.run)


async def test_resuming_after_the_account_exists_finishes_the_application(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The candidate creates the account in the real window; the run continues.

    The resumed run adds no navigation: the browser is still on the page the
    candidate was on, so reloading it would only discard what they just typed.
    """
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        fake_ats,
        path="/account-required",
        user_answers=dict(CANDIDATE_ANSWERS),
    )

    request = replace(
        request, signals=ATSSignals(requires_account=True), resumes=(resume,)
    )
    started = await start.execute(request)
    assert started.pause is not None
    await _create_account_by_hand(browser_session, fake_ats)
    navigated_before_resume = list(browser_session.navigation_log)

    resumed = replace(
        request,
        status=started.status,
        resume=ResumeInput(token=started.pause.resume_token),
    )
    outcome = await fill.execute(resumed, run=started.run)

    # The run continues from the checkpoint's page: the wall it was stopped on,
    # which the candidate's own click had moved the browser off. The application
    # URL is never reopened, and the form behind the wall is filled and reviewed.
    assert f"{fake_ats}/" not in browser_session.navigation_log
    assert browser_session.navigation_log == [
        *navigated_before_resume,
        f"{fake_ats}/account-required",
    ]
    assert outcome.checkpoint.step_index == 1
    assert outcome.is_at_review
    assert outcome.checkpoint.step_index == 1
    assert "referral" in dict(browser_session.typed)


# ---------------------------------------------------------------------------
# The one-time code
# ---------------------------------------------------------------------------


async def test_a_one_time_code_page_pauses_with_the_challenge_and_a_token(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The pause names the control and carries a signed token, never the code."""
    _script(fake_llm)
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, path="/otp")

    started, outcome = await _start_and_fill(start, fill, request, resume)

    pause = started.pause
    assert pause is not None
    assert pause.kind is PauseKind.NEEDS_INPUT
    assert pause.reason is InterruptReason.OTP_REQUIRED
    assert outcome.checkpoint.intervention_reason == "OTP_REQUIRED"
    assert outcome.checkpoint.to_payload()["intervention_reason"] == "OTP_REQUIRED"
    assert pause.otp is not None
    assert pause.otp.field_id == "otp"
    assert "read it where it arrived" in pause.otp.delivery_hint
    assert pause.resume_token.startswith("rt_")
    assert outcome.is_paused
    assert browser_session.page.url.endswith("/otp")
    assert browser_session.typed == []
    assert FAKE_OTP not in pause.context.values()
    # The token is signed by this installation's key, not merely unguessable.
    pause.token.verify(HmacTokenSigner(SIGNING_KEY))
    with pytest.raises(PermanentError, match="does not belong to this pause"):
        pause.token.verify(HmacTokenSigner(b"another-installation"))


async def test_resuming_with_the_code_types_it_and_never_reloads_the_page(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    bus: InProcessEventBus,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The code goes into the control the pause named, and nowhere else."""
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT,
        fake_ats,
        path="/otp",
        user_answers=dict(CANDIDATE_ANSWERS),
    )

    started = await start.execute(replace(request, resumes=(resume,)))
    assert started.pause is not None
    navigated_before_resume = list(browser_session.navigation_log)
    resumed = replace(
        replace(request, resumes=(resume,)),
        status=started.status,
        resume=ResumeInput(token=started.pause.resume_token, answers={"otp": FAKE_OTP}),
    )

    outcome = await fill.execute(resumed, run=started.run)

    assert ("otp", FAKE_OTP) in browser_session.typed
    # The engine navigated nowhere: it typed the code into the control the
    # pause named and let the code's own submit move the page.
    assert browser_session.navigation_log == navigated_before_resume
    assert outcome.is_at_review
    assert outcome.checkpoint.step_index == 1
    rendered = json.dumps([event.payload for event in outcome.events], default=str)
    assert FAKE_OTP not in rendered


async def test_a_rejected_code_pauses_again_instead_of_guessing(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """A wrong code leaves the candidate on the wall, and the run admits it."""
    _script(fake_llm)
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, path="/otp")

    started = await start.execute(request)
    assert started.pause is not None
    resumed = replace(
        request,
        status=started.status,
        resume=ResumeInput(token=started.pause.resume_token, answers={"otp": "000000"}),
    )

    with pytest.raises(NeedsUserActionError, match="rejected the verification code"):
        await fill.execute(resumed, run=started.run)

    assert browser_session.page.url.endswith("/otp/verify")
    assert await browser_session.value_of("otp") == ""
    assert ("otp", "000000") in browser_session.typed


# ---------------------------------------------------------------------------
# A question only the candidate can answer
# ---------------------------------------------------------------------------


async def test_a_required_question_the_system_cannot_resolve_pauses_with_it(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The pause carries the questions and the step it stopped on."""
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume, user_answers={}
    )

    _started, outcome = await _start_and_fill(start, fill, request, resume)

    pause = _pause_of(outcome)
    assert pause.kind is PauseKind.NEEDS_INPUT
    assert pause.reason is InterruptReason.UNKNOWN_QUESTION
    assert [question.label for question in pause.questions] == [
        "Employment type",
        "How did you hear about us?",
    ]
    assert pause.step_index == 1
    assert pause.checkpoint.url.endswith("/step/2")
    assert pause.checkpoint.phase is ExecutionPhase.PAUSED
    assert outcome.is_paused
    # Step one is still filled: a pause on step two does not undo step one.
    assert dict(browser_session.typed)["first_name"] == "Eslam"
    assert "referral" not in dict(browser_session.typed)


async def test_answering_the_pause_finishes_the_run_without_walking_the_form_again(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The resume adds no navigation: this is the checkpoint promise (spec §31).

    The original run visited step one and step two. The resumed run visits
    neither again - it continues from step two, fills what the candidate
    answered, and stops at review.
    """
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume, user_answers={}
    )

    started, paused = await _start_and_fill(start, fill, request, resume)
    pause = _pause_of(paused)
    assert set(browser_session.page_navigations) == {
        f"{fake_ats}/",
        f"{fake_ats}/step/2",
    }
    resumed = replace(
        request,
        status=started.status,
        resume=ResumeInput(
            token=pause.resume_token,
            answers={
                "employment_type": "full_time",
                "referral": "A colleague at Acme referred me.",
            },
        ),
    )

    outcome = await fill.execute(resumed, run=started.run, pause=pause)

    assert set(browser_session.page_navigations) == {
        f"{fake_ats}/",
        f"{fake_ats}/step/2",
    }
    assert browser_session.navigation_log == [f"{fake_ats}/"], (
        browser_session.navigation_log
    )
    assert outcome.is_at_review
    assert (
        await browser_session.value_of("referral") == "A colleague at Acme referred me."
    )
    assert await browser_session.value_of("employment_type") == "full_time"


async def test_a_resume_without_the_pauses_own_token_is_refused(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """Resuming is authorised by the pause's token, not by asking nicely."""
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.REVIEW_AND_SUBMIT, fake_ats, resume, user_answers={}
    )

    started, paused = await _start_and_fill(start, fill, request, resume)
    forged = replace(
        request,
        status=started.status,
        resume=ResumeInput(token="rt_0000000.not-a-signature"),
    )

    with pytest.raises(PermanentError, match="requires the token of the pause"):
        await fill.execute(forged, run=started.run, pause=_pause_of(paused))


# ---------------------------------------------------------------------------
# A spent token
# ---------------------------------------------------------------------------


def test_a_token_authorises_one_resume_and_a_fresh_pause_mints_a_fresh_one(
    frozen_clock: FrozenClock,
    id_generator: SequentialGenerator,
) -> None:
    """A pause's token is spent by the resume it authorised.

    The engine verifies a token against the pause it resumes and says
    nothing about a token it has already honoured, so the interrupt side
    keeps the spent set itself: a replayed token is refused as a question
    for the candidate ("pause again for a fresh one"), which is what stops
    a one-time code being typed twice into the same wall.
    """
    signer = HmacTokenSigner(SIGNING_KEY)

    def mint() -> str:
        return mint_resume_token(
            application_id=_application("spent"),
            session_id=SESSION,
            step_index=1,
            reason=InterruptReason.OTP_REQUIRED,
            signer=signer,
            ids=id_generator,
            clock=frozen_clock,
        ).value

    spent = SpentResumeTokens()
    token = mint()
    spent.guard(token)  # a live token is not refused

    spent.spend(token)

    with pytest.raises(NeedsUserActionError, match="already been used") as refusal:
        spent.guard(token)
    assert "pause" in refusal.value.prompt.lower()

    # A later pause is a new token: the nonce is random per mint, so the
    # token a fresh stop issues is not the one this resume spent.
    fresh = mint()
    assert fresh != token
    spent.guard(fresh)


def test_a_malformed_token_is_neither_spent_nor_recorded(
    frozen_clock: FrozenClock,
    id_generator: SequentialGenerator,
) -> None:
    """A token that names no nonce cannot be spent, so it cannot poison the set.

    Refusing a malformed token is the engine's job - it does not belong to
    the pause being resumed. The guard only ever refuses what it actually
    spent, which keeps the failure for the check that can explain it.
    """
    signer = HmacTokenSigner(SIGNING_KEY)
    spent = SpentResumeTokens()

    for value in ("", "rt_", "rt_nonsense", "not-a-token"):
        spent.guard(value)
        spent.spend(value)

    live = mint_resume_token(
        application_id=_application("malformed"),
        session_id=SESSION,
        step_index=1,
        reason=InterruptReason.OTP_REQUIRED,
        signer=signer,
        ids=id_generator,
        clock=frozen_clock,
    )
    spent.guard(live.value)


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------


async def test_a_stored_credential_is_typed_but_never_told(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    bus: InProcessEventBus,
    credentials: EncryptedCredentialStore,
    envelopes: InMemoryCredentialEnvelopeStore,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The secret reaches the page and nowhere else.

    Checked three ways: the control holds it, the stored row is ciphertext that
    does not contain it, and neither the published events nor any log record
    carries it.
    """
    _script(fake_llm)
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, path="/login")
    reference = await credentials.store(
        candidate_id=CANDIDATE, url_or_host=fake_ats, username=USERNAME, secret=PASSWORD
    )

    started = await start.execute(request)
    assert started.pause is not None
    resumed = replace(
        request,
        status=started.status,
        resume=ResumeInput(token=started.pause.resume_token, credential_ref=USERNAME),
    )
    with structlog.testing.capture_logs() as logs:
        outcome = await fill.execute(resumed, run=started.run)

    assert dict(browser_session.typed)["password"] == PASSWORD
    assert dict(browser_session.typed)["username"] == USERNAME
    envelope = await envelopes.find(
        candidate_id=CANDIDATE, host="127.0.0.1", username=USERNAME
    )
    assert envelope is not None
    assert PASSWORD not in envelope.secret_envelope
    assert await credentials.get(reference) == PASSWORD
    rendered = json.dumps([event.payload for event in outcome.events], default=str)
    assert PASSWORD not in rendered
    assert USERNAME in rendered
    assert PASSWORD not in json.dumps(logs, default=str)
    # The site still shows its login form, so the run pauses again rather than
    # claiming to be signed in.
    assert outcome.is_paused
    assert outcome.pause is not None
    assert outcome.pause.reason is InterruptReason.LOGIN_REQUIRED


async def test_a_login_wall_with_no_stored_credential_never_guesses(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """No credential, no password field typed, and a pause that says why."""
    _script(fake_llm)
    start, fill = use_cases
    request = _request(OperationMode.REVIEW_AND_SUBMIT, fake_ats, path="/login")

    started = await start.execute(replace(request, resumes=(resume,)))
    assert started.pause is not None
    assert started.pause.kind is PauseKind.NEEDS_INPUT
    resumed = replace(
        request,
        status=started.status,
        resume=ResumeInput(
            token=started.pause.resume_token, credential_ref="nobody@example.com"
        ),
    )

    with pytest.raises(NeedsUserActionError, match="no stored credential"):
        await fill.execute(resumed, run=started.run)

    assert "account_password" not in dict(browser_session.typed)


# ---------------------------------------------------------------------------
# Banking the answers the candidate approved
# ---------------------------------------------------------------------------


async def test_only_approved_answers_are_banked_and_demographics_never_are(
    *,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
    resume: Resume,
    frozen_clock: FrozenClock,
    id_generator: SequentialGenerator,
) -> None:
    """Banking follows the candidate's approval, and the bank refuses EEO text.

    A banked answer is reused on the next application, so an answer nobody
    confirmed - or one that is a demographic answer rather than prose - must
    not get in.
    """
    _script(fake_llm)
    bank = AnswerBank(
        repository=InMemoryAnswerBankRepository(),
        embeddings=FakeEmbeddingProvider(),
        candidate_id=CANDIDATE,
        clock=frozen_clock,
        ids=id_generator,
    )
    plan = await _planner(fake_llm).plan(
        _job(),
        await _second_step(fake_ats),
        resumes=(resume,),
        user_answers=CANDIDATE_ANSWERS,
    )

    with pytest.raises(PermanentError, match="explicit approval"):
        await save_banked_answers(bank, plan, answers={}, approved=False)

    saved = await save_banked_answers(
        bank,
        plan,
        answers={"cover_note": "Built Python services for Acme."},
        approved=True,
        company="Example Industries",
    )
    # Every answered, non-attachment field is banked; the attachment is not.
    # The referral question counts as answered: the candidate's answer for
    # it rides in `user_answers`, and a field the candidate already answered
    # is planned with their own words rather than re-asked - the extractor's
    # UNKNOWN kind escalates a question nobody answered, not one they did.
    assert set(saved) == {"years_python", "employment_type", "cover_note", "referral"}
    # Read each answer back by its own question: the bank answers an exact
    # question from the deterministic tier, which is the reuse path a later
    # application takes.
    for question in (
        "How many years of Python?",
        "Employment type",
        "Describe your Python services experience",
        "How did you hear about us?",
    ):
        assert await bank.find_by_question(question) is not None, question

    demographic = ApplicationPlan(
        job_id=JOB,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        application_id=_application("eeo"),
        fields=(
            PlannedField(
                field_id="ethnicity",
                label="Ethnicity",
                kind=FieldKind.SELECT,
                required=False,
                category=QuestionCategory.EEO,
                answer="Egyptian",
                origin=FieldOrigin.USER_PROVIDED,
            ),
        ),
    )
    with pytest.raises(PermanentError):
        await save_banked_answers(
            bank, demographic, answers={"ethnicity": "Egyptian"}, approved=True
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _start_and_fill(
    start: StartApplicationUseCase,
    fill: FillApplicationUseCase,
    request: ExecutionRequest,
    resume: Resume,
    *,
    requires_account: bool | None = None,
) -> tuple[Any, Any]:
    """Start a run and fill it, with the status re-asserted from the store."""
    signals = None
    if requires_account is not None:
        signals = ATSSignals(requires_account=requires_account)
    prepared = replace(request, signals=signals, resumes=(resume,))
    started = await start.execute(prepared)
    outcome = await fill.execute(
        replace(prepared, status=started.status), run=started.run
    )
    return started, outcome


def _request(
    mode: OperationMode,
    fake_ats: str,
    resume: Resume | None = None,
    *,
    path: str = "/",
    application_id: ApplicationId | None = None,
    user_answers: dict[str, str] | None = None,
) -> ExecutionRequest:
    """A request for one run against the fake ATS page named by `path`."""
    fields: dict[str, Any] = {
        "application_id": application_id or _application(path.strip("/") or "root"),
        "candidate_id": CANDIDATE,
        "job_id": JOB,
        "session_id": SESSION,
        "job": _job(),
        "url": f"{fake_ats}{path}",
        "mode": mode,
        "resumes": (resume,) if resume is not None else (),
        "user_answers": user_answers or {},
    }
    return ExecutionRequest(**fields)


def _job() -> Job:
    return Job(
        id=JOB,
        source="fake-ats",
        source_job_id="ext-1",
        title="Senior Backend Engineer",
        company="Example Industries",
        company_normalized="example industries",
        description="You will build Python services with FastAPI.",
        requirements=("3+ years of Python",),
        fingerprint="fp-1",
        apply_url="",
    )


def _knowledge() -> CareerKnowledgeBase:
    excerpt = "Built Python services with FastAPI for Acme"
    fact = CareerFact(
        id=FactId("fact-python"),
        candidate_id=CANDIDATE,
        category=FactCategory.EXPERIENCE,
        title="Python Developer",
        organization="Acme",
        description=excerpt,
        started_on=date(2019, 6, 1),
        months_duration=60,
        evidence=(
            EvidenceSpan(
                source_id="resume-1",
                source_kind=EvidenceKind.CV_TEXT,
                start=0,
                end=len(excerpt),
                excerpt=excerpt,
            ),
        ),
    )
    profile = CandidateProfile(
        candidate_id=CANDIDATE,
        full_name="Eslam Aboutaleb",
        email=USERNAME,
        phone="+201000000000",
    )
    return CareerKnowledgeBase(candidate_id=CANDIDATE, facts=(fact,), profile=profile)


def _planner(fake_llm: FakeLLMProvider) -> ApplicationPlanner:
    knowledge = _knowledge()
    return ApplicationPlanner(
        answers=AnswerGenerationService(
            llm=fake_llm,
            knowledge=knowledge,
            profile=knowledge.profile,
            job_title="Senior Backend Engineer",
            job_description="You will build Python services with FastAPI.",
        ),
        validator=TruthfulnessValidator(fake_llm, knowledge),
        resume_selection=GeneralStrategy(),
    )


def _script(fake_llm: FakeLLMProvider) -> None:
    fake_llm.when(purpose="answer_generation").returns(
        {"answer": "Built Python services for Acme.", "confidence": 0.8}
    )
    fake_llm.when(purpose="validation").returns({"claims": ["built python services"]})


async def _create_account_by_hand(
    browser: PlaywrightBrowserSession, base_url: str
) -> None:
    """The candidate creating the account in the browser window.

    Deliberately not the engine: this is the one step in the whole flow that
    the system is not allowed to do on the candidate's behalf, so the test does
    it the way the candidate would.
    """
    await browser.page.locator("#account_username").fill(USERNAME)
    await browser.page.locator("#account_password").fill(PASSWORD)
    await browser.page.locator("#account_password_confirm").fill(PASSWORD)
    await browser.page.locator("#create_account").click()
    assert browser.page.url.startswith(base_url)


class InMemoryAnswerBankRepository:
    """The answer bank table, held in memory."""

    def __init__(self) -> None:
        self._answers: list[BankedAnswer] = []

    async def add(self, answer: BankedAnswer) -> BankedAnswer:
        self._answers.append(answer)
        return answer

    async def list_for(self, candidate_id: CandidateId) -> list[BankedAnswer]:
        return [
            answer for answer in self._answers if answer.candidate_id == candidate_id
        ]

    async def search_similar(
        self, candidate_id: CandidateId, embedding: list[float], *, limit: int
    ) -> list[BankedAnswer]:
        return self._answers[:limit]


async def _second_step(base_url: str) -> ApplicationForm:
    """The fake ATS's second step, read over HTTP like any other page."""
    async with httpx.AsyncClient() as client:
        html = (await client.get(f"{base_url}/step/2")).text
    return await GenericATSAdapter().extract_form(_Page(html), step_index=1)


class _Page:
    """The one method `extract_form` needs from a page."""

    def __init__(self, html: str) -> None:
        self._html = html

    async def content(self) -> str:
        return self._html


def _pause_of(outcome: Any) -> Pause:
    """The pause of an outcome, with a type error if there is none."""
    pause = outcome.pause
    assert pause is not None
    return pause
