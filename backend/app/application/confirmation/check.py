"""Settle an uncertain submission from the employer's receipt email.

The one write is the same compare-and-set the candidate's own confirmation
uses, so `SUBMITTED` lands together with its evidence or not at all. The
evidence says where it came from: a mail header, which a sender can forge, is
recorded as that and not as the vendor's page.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.application.confirmation.mail_check import MailSearch, find_receipt
from app.domain.application.state_machine import assert_mode_allows_submission
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId
from app.domain.ports import ApplicationStatus, UnitOfWork

PROVENANCE = "mail-header"


async def check_confirmation_mail(
    uow: UnitOfWork,
    mail: MailSearch,
    *,
    candidate_id: CandidateId,
    application_id: ApplicationId,
    window: timedelta = timedelta(hours=6),
) -> dict[str, Any]:
    """Look for the receipt of an owned, uncertain application and record it.

    No receipt leaves the application exactly as it was: silence is never
    read as a failed submit.
    """
    async with uow:
        record = await uow.repositories.applications.get(application_id, candidate_id=candidate_id)
        if record is None:
            raise PermanentError("No such application.")
        if record.status is ApplicationStatus.SUBMITTED:
            return {
                "application_id": str(record.id),
                "checked": False,
                "status": record.status.value,
                "reason": "already submitted",
            }
        if record.status is not ApplicationStatus.SUBMISSION_UNCERTAIN:
            return {
                "application_id": str(record.id),
                "checked": False,
                "status": record.status.value,
                "reason": "only an uncertain submission has a receipt to look for",
            }
        assert_mode_allows_submission(record.mode)
        job = await uow.repositories.jobs.get(record.job_id, candidate_id=candidate_id)
        company = (getattr(job, "company", None) or record.company or "").strip()
        if not company:
            return {
                "application_id": str(record.id),
                "checked": False,
                "status": record.status.value,
                "reason": "the application has no company name to match a receipt against",
            }
        clicked_at = record.status_changed_at or record.updated_at
        try:
            finding = await find_receipt(
                mail, company=company, submitted_at=clicked_at, window=window
            )
        except Exception:  # an unreachable mailbox never blocks or fails the run
            return {
                "application_id": str(record.id),
                "checked": False,
                "status": record.status.value,
                "reason": "the mailbox could not be read; nothing changed, try again later",
            }
        if finding is None:
            return {
                "application_id": str(record.id),
                "checked": True,
                "found": False,
                "status": record.status.value,
                "note": "No receipt email in the window. The application stays uncertain.",
            }
        evidence = {
            "provenance": PROVENANCE,
            "text": f"Receipt email from {finding.sender}: {finding.subject}"
            + (f" (reference {finding.reference})" if finding.reference else ""),
            "url": "",
            "captured_at": finding.received_at.isoformat(),
            "screenshot": "",
            "message_id": finding.message_id,
            "reference": finding.reference or "",
        }
        won = await uow.repositories.applications.compare_and_set_submitted(
            record.id,
            expected_status=ApplicationStatus.SUBMISSION_UNCERTAIN,
            submission_token=record.submission_token,
            confirmation=evidence,
        )
        if not won:
            raise PermanentError("the application is no longer awaiting a confirmation")
        await uow.commit()
        return {
            "application_id": str(record.id),
            "checked": True,
            "found": True,
            "status": ApplicationStatus.SUBMITTED.value,
            "receipt": {
                "sender": finding.sender,
                "subject": finding.subject,
                "received_at": finding.received_at.isoformat(),
                "reference": finding.reference,
                "message_id": finding.message_id,
                "provenance": PROVENANCE,
            },
        }
