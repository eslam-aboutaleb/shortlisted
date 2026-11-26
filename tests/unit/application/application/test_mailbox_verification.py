"""Unit tests: the autopilot answering a verification wall from the mailbox.

The walk's rule is that two walls - the OTP challenge and the
email-verification prompt - can be answered from the candidate's own
mailbox, but only under `AUTOPILOT`, only through the wired reader, and
only when the answer is unambiguous. These tests drive the real engine
over fakes and assert the consequences:

* a code in the mailbox is typed into the wall, submitted, and receipted -
  and the run walks on instead of pausing;
* no code, an ambiguous pair of links, or a non-autopilot mode each leave
  the pause exactly as a human would see it;
* the reader is asked only about mail from the ATS's own domain, and what
  the run used is what the audit log says.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from app.application.application.email_verification import VerificationCode
from app.application.application.execute import (
    ExecutionCheckpoint,
    ExecutionRequest,
    FillApplicationUseCase,
    build_execution_engine,
)
from app.application.application.interrupts import HmacTokenSigner, InterruptReason
from app.application.application.planner import ApplicationPlan
from app.domain.application.state_machine import ApplicationStatus
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import ApplicationId, CandidateId, JobId, SessionId
from app.domain.job.job import Job
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ApplicationRecord,
    FieldKind,
    OperationMode,
)
from app.infrastructure.application.state_machine import ApplicationStateMachineAdapter
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.application import (
    InMemoryApplicationRepository,
)
from app.infrastructure.events.bus import InProcessEventBus

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("engine-mailbox")
JOB_ID = JobId("88888888-8888-4888-8888-888888888888")
SESSION_ID = SessionId("session-engine-mailbox")
NOW = datetime(2026, 7, 1, 10, 0, tzinfo=UTC)
APPLY_URL = "https://jobs.example.test/acme/apply"
CODE = VerificationCode(
    code="123456", sender="noreply@jobs.example.test", received_at=NOW
)
VERIFY_URL = "https://jobs.example.test/verify?token=abc"


def _job() -> Job:
    return Job(
        id=JOB_ID,
        source="ashby",
        source_job_id="ashby-1",
        title="Backend Engineer",
        company="Acme",
        company_normalized="acme",
        description="Build things.",
        apply_url=APPLY_URL,
    )


def _wall_form() -> ApplicationForm:
    """The OTP wall as the extractor saw it: one code control, nothing else."""
    return ApplicationForm(
        fields=(
            ApplicationField(
                field_id="otp_code",
                label="Verification code",
                kind=FieldKind.TEXT,
                required=True,
                input_type="text",
            ),
        ),
    )


def _review_form() -> ApplicationForm:
    """The page behind the wall: the review page, with nothing left to fill."""
    return ApplicationForm(fields=(), submit_label="Submit application")


class _Page:
    url = APPLY_URL


class _ScriptedAdapter:
    """A wall on the first page, the review page behind it.

    `reasons` and `forms` are read in call order: the first interrupt
    check declares the wall, the re-check after the mailbox answers it
    declares nothing, and each extract returns the page the walk is on.
    """

    name = "scripted"
    host_patterns = ("jobs.example.test",)
    capabilities = frozenset()

    def __init__(self, reasons: list[InterruptReason | None]) -> None:
        self._reasons = list(reasons)
        self._forms = [_wall_form(), _review_form()]
        self.interrupt_checks = 0
        self.navigations = 0
        self.filled: list[tuple[str, str]] = []

    def can_handle(self, url: str) -> bool:
        return True

    async def detect_auth_requirement(self, page: Any) -> InterruptReason | None:
        reason = self._reasons[min(self.interrupt_checks, len(self._reasons) - 1)]
        self.interrupt_checks += 1
        return reason

    async def detect_captcha(self, page: Any) -> bool:
        return False

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        return self._forms[min(step_index, len(self._forms) - 1)]

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        self.filled.append((field.field_id, answer))

    async def fill_unresolved(
        self, page: Any, field: ApplicationField, answer: str
    ) -> None:
        self.filled.append((field.field_id, answer))

    async def navigate_next(self, page: Any) -> bool:
        self.navigations += 1
        return True

    async def submit(self, page: Any) -> bool:
        return False

    async def detect_submission(self, page: Any) -> bool:
        return False


class _FakeSession:
    page = _Page()

    def __init__(self) -> None:
        self.navigated: list[str] = []
        self.filled: list[tuple[str, str]] = []
        self.closed = False

    @property
    def session_id(self) -> SessionId:
        return SESSION_ID

    @property
    def is_attached(self) -> bool:
        return True

    async def navigate(self, url: str) -> None:
        self.navigated.append(url)

    async def fill_field(self, field_id: str, value: str) -> None:
        self.filled.append((field_id, value))

    async def capture_state(self, *, label: str) -> str:
        return f"stored/{label}"

    async def close(self) -> None:
        self.closed = True


class _FixedSessionFactory:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session

    async def open(self) -> _FakeSession:
        return self._session


class _FixedResolver:
    def __init__(self, adapter: _ScriptedAdapter) -> None:
        self._adapter = adapter

    def ats_for(self, url: str) -> _ScriptedAdapter:
        return self._adapter


class _EmptyPlanner:
    """Nothing left to plan: the page behind the wall is only a review."""

    async def plan(
        self,
        job: Job,
        form: ApplicationForm,
        *,
        resumes: Any = (),
        mode: Any = None,
        signals: Any = None,
        application_id: Any = None,
        user_answers: Any = None,
    ) -> ApplicationPlan:
        return ApplicationPlan(job_id=job.id, application_id=application_id, fields=())


class _MemoryCheckpoints:
    def __init__(self) -> None:
        self.saved: list[ExecutionCheckpoint] = []

    async def save(self, checkpoint: ExecutionCheckpoint) -> None:
        self.saved.append(checkpoint)

    async def load(
        self, *, application_id: Any, session_id: Any
    ) -> ExecutionCheckpoint | None:
        return self.saved[-1] if self.saved else None


class _FakeMailbox:
    """The mailbox reader, with a scripted answer and a record of the ask."""

    def __init__(
        self, *, code: VerificationCode | None = None, links: tuple[str, ...] = ()
    ) -> None:
        self._code = code
        self._links = list(links)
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
        return self._code

    async def fetch_links(
        self, *, sender_domain: str, not_before: datetime, max_messages: int = 10
    ) -> list[str]:
        self.link_asks.append(
            {"sender_domain": sender_domain, "not_before": not_before}
        )
        return list(self._links)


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


@dataclass
class _Harness:
    fill_use_case: FillApplicationUseCase
    applications: InMemoryApplicationRepository
    session: MemorySession
    adapter: _ScriptedAdapter
    browser: _FakeSession
    audit: _RecordingAuditLog
    mailbox: _FakeMailbox

    async def execute(
        self, application_id: ApplicationId, *, mode: OperationMode
    ) -> Any:
        request = ExecutionRequest(
            application_id=application_id,
            candidate_id=CANDIDATE,
            job_id=JOB_ID,
            session_id=SESSION_ID,
            job=_job(),
            url=APPLY_URL,
            mode=mode,
            status=ApplicationStatus.DISCOVERED,
        )
        await self._seed(request)
        return await self.fill_use_case.execute(request)

    async def _seed(self, request: ExecutionRequest) -> None:
        if await self.applications.get_by_id(request.application_id) is not None:
            return
        await self.applications.create(
            ApplicationRecord(
                id=request.application_id,
                candidate_id=CANDIDATE,
                job_id=request.job_id,
                status=ApplicationStatus.DISCOVERED,
                mode=request.mode,
                idempotency_key=str(request.application_id),
                attempt=1,
                submission_token="",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        await self.session.commit()


def _engine(
    *,
    reasons: list[InterruptReason | None],
    mailbox: _FakeMailbox | None,
    audit: _RecordingAuditLog,
    poll_seconds: float = 0.0,
) -> _Harness:
    """The engine, its fakes, and the audit log it receipts into.

    `poll_seconds` defaults to zero: a miss is reported on the first
    pass, so no test waits out the real poll window.
    """
    adapter = _ScriptedAdapter(reasons)
    browser = _FakeSession()
    session = MemorySession()
    applications = InMemoryApplicationRepository(session)
    engine = build_execution_engine(
        planner=_EmptyPlanner(),
        sessions=_FixedSessionFactory(browser),  # type: ignore[arg-type]
        ats=_FixedResolver(adapter),  # type: ignore[arg-type]
        state_machine=ApplicationStateMachineAdapter(applications),
        events=InProcessEventBus(),
        checkpoints=_MemoryCheckpoints(),
        clock=FrozenClock(NOW),
        ids=SequentialGenerator("engine"),
        signer=HmacTokenSigner(b"engine-mailbox-signing-key"),
        mailbox=mailbox,
        autopilot_log=audit,
        mailbox_poll_seconds=poll_seconds,
        mailbox_poll_interval_seconds=0.01,
    )
    return _Harness(
        fill_use_case=FillApplicationUseCase(engine),
        applications=applications,
        session=session,
        adapter=adapter,
        browser=browser,
        audit=audit,
        mailbox=mailbox if mailbox is not None else _FakeMailbox(),
    )


# ---------------------------------------------------------------------------
# The wall answered
# ---------------------------------------------------------------------------


async def test_autopilot_types_the_mailbox_code_and_walks_on() -> None:
    """The code is typed, the wall is submitted, and the run reaches review."""
    audit = _RecordingAuditLog()
    mailbox = _FakeMailbox(code=CODE)
    harness = _engine(
        reasons=[InterruptReason.OTP_REQUIRED, None],
        mailbox=mailbox,
        audit=audit,
    )
    application_id = ApplicationId("aaaaaaaa-1111-4111-8111-111111111111")

    outcome = await harness.execute(application_id, mode=OperationMode.AUTOPILOT)

    assert outcome.pause is None
    assert outcome.is_at_review is True
    # The code went into the wall's own control, once, and the wall's
    # continue was clicked once.
    assert harness.browser.filled == [("otp_code", "123456")]
    assert harness.adapter.navigations == 1
    # The ask was scoped to the ATS's own domain, and the receipt is the
    # code itself - the only part of the mail the run is allowed to keep.
    assert mailbox.code_asks[0]["sender_domain"] == "jobs.example.test"
    assert audit.events == [
        {
            "event": "verification_code_used",
            "detail": {"code": "123456"},
            "dry_run": False,
        }
    ]


async def test_autopilot_follows_the_one_verification_link() -> None:
    """One unambiguous on-domain link is opened; the run walks on."""
    audit = _RecordingAuditLog()
    mailbox = _FakeMailbox(links=(VERIFY_URL,))
    harness = _engine(
        reasons=[InterruptReason.EMAIL_VERIFICATION_REQUIRED, None],
        mailbox=mailbox,
        audit=audit,
    )
    application_id = ApplicationId("aaaaaaaa-2222-4222-8222-222222222222")

    outcome = await harness.execute(application_id, mode=OperationMode.AUTOPILOT)

    assert outcome.pause is None
    assert outcome.is_at_review is True
    assert VERIFY_URL in harness.browser.navigated
    assert mailbox.link_asks[0]["sender_domain"] == "jobs.example.test"
    assert audit.events == [
        {
            "event": "verification_link_followed",
            "detail": {"url": VERIFY_URL},
            "dry_run": False,
        }
    ]


# ---------------------------------------------------------------------------
# The wall kept
# ---------------------------------------------------------------------------


async def test_no_code_in_the_mailbox_is_still_a_pause() -> None:
    """A mailbox without the code answers nothing; the human keeps the wall."""
    audit = _RecordingAuditLog()
    mailbox = _FakeMailbox(code=None)
    harness = _engine(
        reasons=[InterruptReason.OTP_REQUIRED, None],
        mailbox=mailbox,
        audit=audit,
    )
    application_id = ApplicationId("aaaaaaaa-3333-4333-8333-333333333333")

    outcome = await harness.execute(application_id, mode=OperationMode.AUTOPILOT)

    assert outcome.pause is not None
    assert outcome.pause.reason is InterruptReason.OTP_REQUIRED
    assert harness.browser.filled == []
    assert audit.events == []


async def test_two_verification_links_are_a_pause_not_a_guess() -> None:
    """Ambiguity stops the run; it never picks one of two links."""
    audit = _RecordingAuditLog()
    mailbox = _FakeMailbox(
        links=(VERIFY_URL, "https://jobs.example.test/verify?token=def")
    )
    harness = _engine(
        reasons=[InterruptReason.EMAIL_VERIFICATION_REQUIRED, None],
        mailbox=mailbox,
        audit=audit,
    )
    application_id = ApplicationId("aaaaaaaa-4444-4444-8444-444444444444")

    outcome = await harness.execute(application_id, mode=OperationMode.AUTOPILOT)

    assert outcome.pause is not None
    assert outcome.pause.reason is InterruptReason.EMAIL_VERIFICATION_REQUIRED
    assert VERIFY_URL not in harness.browser.navigated
    assert audit.events == []


async def test_the_mailbox_is_autopilots_alone() -> None:
    """A human-driven run with the reader wired never touches the mailbox."""
    audit = _RecordingAuditLog()
    mailbox = _FakeMailbox(code=CODE)
    harness = _engine(
        reasons=[InterruptReason.OTP_REQUIRED, None],
        mailbox=mailbox,
        audit=audit,
    )
    application_id = ApplicationId("aaaaaaaa-5555-4555-8555-555555555555")

    outcome = await harness.execute(application_id, mode=OperationMode.FILL_ONLY)

    assert outcome.pause is not None
    assert outcome.pause.reason is InterruptReason.OTP_REQUIRED
    assert mailbox.code_asks == []
    assert harness.browser.filled == []
    assert audit.events == []


async def test_no_mailbox_wired_is_the_plain_pause() -> None:
    """The default the mode ships with: walls wait for a human."""
    audit = _RecordingAuditLog()
    harness = _engine(
        reasons=[InterruptReason.OTP_REQUIRED, None],
        mailbox=None,
        audit=audit,
    )
    application_id = ApplicationId("aaaaaaaa-6666-4666-8666-666666666666")

    outcome = await harness.execute(application_id, mode=OperationMode.AUTOPILOT)

    assert outcome.pause is not None
    assert outcome.pause.reason is InterruptReason.OTP_REQUIRED
    assert audit.events == []
