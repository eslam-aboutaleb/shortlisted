"""AUTOPILOT answering a real verification wall from the mailbox.

The unit suite for the mailbox seam runs on hand-written doubles, which
can prove the engine's *decisions* and cannot prove anything about a
page. These tests close that gap: a real Chromium, the real generic ATS
adapter, and the fake ATS's own OTP wall - the page that accepts exactly
one code. So what is asserted here is only what a double cannot assert:

* the code the mailbox supplied really is typed into the wall's own
  control, the wall's own submit really moves the page, and the run
  really finishes behind it;
* a mailbox without the code leaves the real wall standing, with the
  pause a human would resume - and nothing typed anywhere.

The mailbox itself stays a double: the Gmail reader has its own unit
suite, and pointing a browser test at a real mailbox would prove the
mailbox, not the walk. The planner, request and scripting helpers come
from the interrupts suite, whose fixture page set this wall belongs to.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from tests.browser.test_interrupts import (
    CANDIDATE_ANSWERS,
    SIGNING_KEY,
    _planner,
    _request,
    _script,
    _start_and_fill,
)
from tests.fake_ats.server import FAKE_OTP, port_of, serve_fake_ats
from tests.fake_ats.session import (
    FakeATSRegistry,
    InMemoryCheckpointStore,
    PlaywrightBrowserSession,
    RecordingStateMachine,
    SingleSessionFactory,
    browser_settings,
)

from app.application.application.email_verification import VerificationCode
from app.application.application.execute import (
    FillApplicationUseCase,
    StartApplicationUseCase,
    build_execution_engine,
)
from app.application.application.interrupts import HmacTokenSigner, InterruptReason
from app.domain.application.state_machine import ApplicationStatus
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId, SessionId
from app.domain.ports import OperationMode
from app.domain.resume.resume import Resume, ResumeKind
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.browser.manager import BrowserManagerFactory
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.browser

CANDIDATE = CandidateId("candidate-autopilot")
SESSION_NOW = datetime(2026, 5, 4, 9, 0, tzinfo=UTC)


class _FakeMailbox:
    """The mailbox reader as the walk sees it, with a record of the ask."""

    def __init__(self, code: str | None) -> None:
        self._code = code
        self.code_asks: list[dict[str, Any]] = []
        self.link_asks: list[dict[str, Any]] = []

    async def fetch_code(
        self,
        *,
        sender_domain: str,
        not_before: datetime,
        max_messages: int = 10,
    ) -> VerificationCode | None:
        self.code_asks.append(
            {"sender_domain": sender_domain, "not_before": not_before}
        )
        if self._code is None:
            return None
        return VerificationCode(
            code=self._code,
            sender=f"noreply@{sender_domain}",
            received_at=SESSION_NOW,
        )

    async def fetch_links(
        self, *, sender_domain: str, not_before: datetime, max_messages: int = 10
    ) -> list[str]:
        self.link_asks.append(
            {"sender_domain": sender_domain, "not_before": not_before}
        )
        return []


class _RecordingAuditLog:
    """The receipt store: a list of what the run said it used."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def record(
        self,
        *,
        candidate_id: CandidateId,
        event: str,
        dry_run: bool,
        at: datetime,
        application_id: ApplicationId | None = None,
        job_id: JobId | None = None,
        detail: dict[str, object] | None = None,
    ) -> None:
        self.events.append({"event": event, "detail": detail or {}, "dry_run": dry_run})

    async def count_today(
        self, *, candidate_id: CandidateId, event: str, at: datetime
    ) -> int:
        return 0


@pytest.fixture
def fake_ats() -> Iterator[str]:
    with serve_fake_ats() as base_url:
        yield base_url


@pytest.fixture
async def browser_session(
    fake_ats: str, tmp_path: Path
) -> AsyncIterator[PlaywrightBrowserSession]:
    """A real Chromium session, pointed at the fake ATS and nothing else."""
    browser = browser_settings(tmp_path / "profile", port=port_of(fake_ats))
    driver = PlaywrightBrowserSession(
        manager_factory=BrowserManagerFactory(settings=browser),
        settings=browser,
        adapter=GenericATSAdapter(),
        target_host="127.0.0.1",
        session_id=SessionId("session-1"),
        resume_dir=tmp_path / "storage",
    )
    yield driver
    await driver.close()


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
def mailbox() -> _FakeMailbox:
    return _FakeMailbox(code=FAKE_OTP)


@pytest.fixture
def audit() -> _RecordingAuditLog:
    return _RecordingAuditLog()


@pytest.fixture
def use_cases(
    *,
    fake_llm: FakeLLMProvider,
    browser_session: PlaywrightBrowserSession,
    machine: RecordingStateMachine,
    bus: InProcessEventBus,
    frozen_clock: FrozenClock,
    id_generator: SequentialGenerator,
    mailbox: _FakeMailbox,
    audit: _RecordingAuditLog,
) -> tuple[StartApplicationUseCase, FillApplicationUseCase]:
    factory = SingleSessionFactory(browser_session, adapter=browser_session.adapter)
    engine = build_execution_engine(
        planner=_planner(fake_llm),
        sessions=factory,
        ats=FakeATSRegistry(factory.adapter),
        state_machine=machine,
        events=bus,
        checkpoints=InMemoryCheckpointStore(),
        clock=frozen_clock,
        ids=id_generator,
        signer=HmacTokenSigner(SIGNING_KEY),
        mailbox=mailbox,
        autopilot_log=audit,
        # A miss is reported on the first pass: no test waits out the
        # real poll window, and the frozen clock never would.
        mailbox_poll_seconds=0.0,
        mailbox_poll_interval_seconds=0.01,
    )
    return StartApplicationUseCase(engine), FillApplicationUseCase(engine)


@pytest.fixture
def machine() -> RecordingStateMachine:
    return RecordingStateMachine(start=ApplicationStatus.DISCOVERED)


@pytest.fixture
def bus() -> InProcessEventBus:
    return InProcessEventBus()


async def test_autopilot_types_the_mailbox_code_into_the_real_wall(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    mailbox: _FakeMailbox,
    audit: _RecordingAuditLog,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """The wall a human would resume is answered by the run itself.

    The code crosses every real boundary: out of the mailbox, into the
    wall's own control in a real browser, through the vendor's own
    submit - and the page behind the wall is the one the vendor serves
    for the right code and no other.
    """
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.AUTOPILOT,
        fake_ats,
        path="/otp",
        user_answers=dict(CANDIDATE_ANSWERS),
    )

    started, outcome = await _start_and_fill(start, fill, request, resume)

    assert started.pause is None
    assert outcome.pause is None
    assert outcome.is_at_review
    # The code was typed once, into the control the wall named - and the
    # page really moved: the vendor answered the post with its next step.
    assert ("otp", FAKE_OTP) in browser_session.typed
    assert browser_session.page.url.endswith("/otp/verify")
    # The ask was scoped to the host the run is on, and the receipt is
    # the code itself - the one part of the mail the run may keep.
    assert [ask["sender_domain"] for ask in mailbox.code_asks] == ["127.0.0.1"]
    assert audit.events == [
        {
            "event": "verification_code_used",
            "detail": {"code": FAKE_OTP},
            "dry_run": False,
        }
    ]


async def test_autopilot_without_the_code_keeps_the_wall_for_a_human(
    resume: Resume,
    *,
    use_cases: tuple[StartApplicationUseCase, FillApplicationUseCase],
    browser_session: PlaywrightBrowserSession,
    mailbox: _FakeMailbox,
    audit: _RecordingAuditLog,
    fake_llm: FakeLLMProvider,
    fake_ats: str,
) -> None:
    """A mailbox without the code is the plain pause, on the real page."""
    mailbox._code = None
    _script(fake_llm)
    start, fill = use_cases
    request = _request(
        OperationMode.AUTOPILOT,
        fake_ats,
        path="/otp",
        user_answers=dict(CANDIDATE_ANSWERS),
    )

    started, outcome = await _start_and_fill(start, fill, request, resume)

    pause = started.pause
    assert pause is not None
    assert pause.reason is InterruptReason.OTP_REQUIRED
    assert outcome.is_paused
    assert browser_session.typed == []
    assert browser_session.page.url.endswith("/otp")
    assert audit.events == []
