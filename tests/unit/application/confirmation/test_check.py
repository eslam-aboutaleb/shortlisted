from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.application.confirmation.check import check_confirmation_mail
from app.application.confirmation.mail_check import MailHeader
from app.config.settings import Settings
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import ApplicationRecord, ApplicationStatus, OperationMode
from app.infrastructure.composition import build_mail_search
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.application import (
    InMemoryApplicationRepository,
)

CANDIDATE = CandidateId("cand-1")
APP = ApplicationId("app-1")
CLICK = datetime(2026, 11, 28, 15, 22, tzinfo=UTC)


class Uow:
    """A unit of work over one in-memory session that outlives `async with`."""

    def __init__(self) -> None:
        self.session = MemorySession()
        self.applications = InMemoryApplicationRepository(self.session)
        self.company: str | None = None
        self.repositories = SimpleNamespace(
            applications=self.applications, jobs=SimpleNamespace(get=self._job)
        )
        self.commits = 0

    async def _job(self, _job_id: JobId, *, candidate_id: CandidateId) -> Any:
        return SimpleNamespace(company=self.company) if self.company else None

    async def __aenter__(self) -> Uow:
        return self

    async def __aexit__(self, *_: Any) -> None:
        return None

    async def commit(self) -> None:
        self.commits += 1


class Mailbox:
    def __init__(self, headers: list[MailHeader], body: str = "") -> None:
        self.headers, self.body = headers, body

    async def search(self, *, query: str, since: datetime, limit: int) -> list[MailHeader]:
        return self.headers

    async def read_body(self, message_id: str) -> str:
        return self.body


async def seeded(status: ApplicationStatus, company: str | None = "Witness AI") -> Uow:
    uow = Uow()
    uow.company = company
    await uow.applications.create(
        ApplicationRecord(
            id=APP,
            candidate_id=CANDIDATE,
            job_id=JobId("job-1"),
            status=status,
            mode=OperationMode.AUTOPILOT,
            idempotency_key="k",
            attempt=1,
            submission_token="tok",
            created_at=CLICK,
            updated_at=CLICK,
            status_changed_at=CLICK,
        )
    )
    await uow.session.commit()
    return uow


def receipt() -> MailHeader:
    return MailHeader(
        message_id="m1",
        sender="Witness AI <no-reply@greenhouse-mail.io>",
        subject="Thank you for applying to Witness AI",
        received_at=CLICK + timedelta(minutes=2),
        snippet="We received your application",
    )


async def run(uow: Uow, mail: Mailbox) -> dict[str, Any]:
    return await check_confirmation_mail(uow, mail, candidate_id=CANDIDATE, application_id=APP)  # type: ignore[arg-type]


async def test_a_receipt_settles_an_uncertain_submission_with_mail_evidence() -> None:
    uow = await seeded(ApplicationStatus.SUBMISSION_UNCERTAIN)

    result = await run(uow, Mailbox([receipt()], "Your application ID: WAI-48213"))

    assert result["found"] is True and result["status"] == "SUBMITTED"
    assert result["receipt"]["reference"] == "WAI-48213"
    stored = await uow.applications.get(APP, candidate_id=CANDIDATE)
    assert stored is not None and stored.status is ApplicationStatus.SUBMITTED
    assert stored.confirmation_evidence is not None
    assert stored.confirmation_evidence["provenance"] == "mail-header"
    assert stored.confirmation_evidence["message_id"] == "m1"
    assert uow.commits == 1


async def test_no_receipt_leaves_the_application_uncertain() -> None:
    uow = await seeded(ApplicationStatus.SUBMISSION_UNCERTAIN)

    result = await run(uow, Mailbox([]))

    assert result["checked"] is True and result["found"] is False
    stored = await uow.applications.get(APP, candidate_id=CANDIDATE)
    assert stored is not None and stored.status is ApplicationStatus.SUBMISSION_UNCERTAIN


async def test_only_an_uncertain_submission_is_checked() -> None:
    uow = await seeded(ApplicationStatus.READY_FOR_REVIEW)

    result = await run(uow, Mailbox([receipt()]))

    assert result["checked"] is False
    stored = await uow.applications.get(APP, candidate_id=CANDIDATE)
    assert stored is not None and stored.status is ApplicationStatus.READY_FOR_REVIEW


async def test_an_already_submitted_application_is_left_alone() -> None:
    uow = await seeded(ApplicationStatus.SUBMITTED)

    result = await run(uow, Mailbox([receipt()]))

    assert result["checked"] is False and result["reason"] == "already submitted"


async def test_without_a_company_nothing_can_be_matched() -> None:
    uow = await seeded(ApplicationStatus.SUBMISSION_UNCERTAIN, company=None)

    result = await run(uow, Mailbox([receipt()]))

    assert result["checked"] is False


async def test_an_unknown_application_is_refused() -> None:
    with pytest.raises(PermanentError):
        await run(Uow(), Mailbox([]))


class BrokenMailbox(Mailbox):
    async def search(self, *, query: str, since: datetime, limit: int) -> list[MailHeader]:
        raise ConnectionError("mail server is down")


async def test_an_unreachable_mailbox_changes_nothing_and_raises_nothing() -> None:
    """A mail check is never a blocker: it reports and the run moves on."""
    uow = await seeded(ApplicationStatus.SUBMISSION_UNCERTAIN)

    result = await run(uow, BrokenMailbox([]))

    assert result["checked"] is False
    stored = await uow.applications.get(APP, candidate_id=CANDIDATE)
    assert stored is not None and stored.status is ApplicationStatus.SUBMISSION_UNCERTAIN
    assert uow.commits == 0


def test_the_submit_path_does_not_depend_on_the_mail_check() -> None:
    """Submitting returns on its own: nothing in the submit modules imports the checker."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[4] / "backend" / "app"
    for module in (
        root / "interfaces" / "mcp" / "apply.py",
        root / "application" / "application" / "submit.py",
    ):
        text = module.read_text()
        assert "application.confirmation" not in text
        assert "check_confirmation_mail" not in text
        assert "mail_search" not in text


def test_the_mail_server_is_off_until_an_operator_names_it() -> None:
    assert build_mail_search(Settings(), candidate_id="c") is None


def test_an_enabled_server_gets_only_its_own_host_and_the_two_read_tools() -> None:
    settings = Settings(
        mail_confirmation={"enabled": True, "endpoint": "https://mail.example.test/mcp"}
    )

    mail = build_mail_search(settings, candidate_id="c")

    assert mail is not None
    client = mail._client
    assert client.endpoint == "https://mail.example.test/mcp"
    assert client._read_tools == {"search_emails", "read_email"}
