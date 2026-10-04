"""What a notification says.

**A notification states that something happened and where to look.** It never
carries the thing itself. No answer text, no CV excerpt, no URL with a token
in it, no recipient of another channel. A Telegram message is a message on a
third party's servers: whatever is in it has left this machine and is outside
every control here, so the content rule is enforced in code rather than left to
whoever writes the next message.

That is why the signature takes only identifiers and short public strings. The
function cannot be handed an answer to leak, because there is no parameter that
accepts one. The rendering is pure, so a test can pin the exact text without a
channel, a clock or a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from re import compile as re_compile
from typing import Final

from app.domain.common.ids import ApplicationId, JobId

#: A taxonomy code: `COMPLIANCE_REFUSED`, not a sentence.
CODE_RE = re_compile(r"[A-Z][A-Z0-9_]*")

#: Longest reason code a notification will carry.
MAX_REASON_CODE_LENGTH: Final[int] = 64


class NotificationType(StrEnum):
    """The `notifications` vocabulary (spec §60)."""

    NEW_HIGH_FIT_JOB = "new_high_fit_job"
    NEEDS_INPUT = "needs_input"
    READY_FOR_REVIEW = "ready_for_review"
    SUBMITTED = "submitted"
    FAILED = "failed"
    OTP_REQUIRED = "otp_required"


#: The dashboard path the candidate reads the detail at. Relative on purpose:
#: this is an instruction to a human on this machine, not a link an unrelated
#: browser could follow.
DETAIL_PATH: Final[str] = "/applications"


@dataclass(frozen=True, slots=True)
class RenderedNotification:
    """A subject and a body, ready for any channel."""

    notification_type: NotificationType
    subject: str
    body: str

    def as_email(self) -> tuple[str, str]:
        return self.subject, self.body

    def as_telegram(self) -> str:
        """Telegram has no subject line, so the subject becomes the first line."""
        return f"{self.subject}\n\n{self.body}"


def _detail_line(
    *,
    application_id: ApplicationId | None,
    job_id: JobId | None,
    job_title: str | None,
    company: str | None,
) -> str:
    """Where to look, named in the fewest words that are still unambiguous."""
    where = job_title or "a posting"
    if company:
        where = f"{where} at {company}"
    if application_id is not None:
        return f"Open {DETAIL_PATH}/{application_id} to review {where}."
    if job_id is not None:
        return f"Open /jobs/{job_id} to review {where}."
    return f"Open the dashboard to review {where}."


def render(
    notification_type: NotificationType,
    *,
    job_title: str | None = None,
    company: str | None = None,
    job_id: JobId | None = None,
    application_id: ApplicationId | None = None,
    fit_score: int | None = None,
    reason: str | None = None,
) -> RenderedNotification:
    """The message for one notification.

    `reason` is a taxonomy code or a short status word - never a free-text
    error. An exception message can quote a posting or a server response, and
    this is the wrong place for one.
    """
    subject, summary = _headline(notification_type, job_title=job_title, company=company)
    lines = [
        summary,
        _detail_line(
            application_id=application_id,
            job_id=job_id,
            job_title=job_title,
            company=company,
        ),
    ]
    if notification_type is NotificationType.NEW_HIGH_FIT_JOB and fit_score is not None:
        lines.append(f"Fit score: {fit_score}.")
    if notification_type in (NotificationType.FAILED, NotificationType.OTP_REQUIRED):
        lines.append(_reason_line(reason))
    lines.append("This message contains no CV or answer text; open the app for the detail.")
    return RenderedNotification(
        notification_type=notification_type,
        subject=subject,
        body="\n".join(lines),
    )


def _reason_line(reason: str | None) -> str:
    """The reason, if it is a code, and never a message.

    An exception message can quote a posting, a server response or a CV line.
    So a reason travels only when it looks like a taxonomy code - uppercase,
    digits and underscores, bounded length - and anything else is reported as
    withheld rather than forwarded to a third party's servers.
    """
    if reason is None:
        return "Reason: not recorded."
    if len(reason) > MAX_REASON_CODE_LENGTH or not CODE_RE.fullmatch(reason):
        return "Reason: withheld (not a taxonomy code)."
    return f"Reason: {reason}."


def _headline(
    notification_type: NotificationType,
    *,
    job_title: str | None,
    company: str | None,
) -> tuple[str, str]:
    """The subject line and the one-sentence summary for each type."""
    target = _target(job_title, company)
    match notification_type:
        case NotificationType.NEW_HIGH_FIT_JOB:
            return f"New high-fit role: {target}", "A new posting looks like a strong fit."
        case NotificationType.NEEDS_INPUT:
            return f"Input needed: {target}", "An application cannot continue without your answer."
        case NotificationType.READY_FOR_REVIEW:
            return f"Ready for review: {target}", "An application is prepared and waiting for you."
        case NotificationType.SUBMITTED:
            return f"Submitted: {target}", "An application was submitted."
        case NotificationType.FAILED:
            return f"Application failed: {target}", "An application did not go through."
        case NotificationType.OTP_REQUIRED:
            return f"One-time code needed: {target}", (
                "The site asked for a one-time code. Enter it in the open browser window."
            )


def _target(job_title: str | None, company: str | None) -> str:
    """The shortest description of a posting that a reader can still recognise."""
    if job_title and company:
        return f"{job_title} at {company}"
    return job_title or company or "a posting"


__all__ = ["DETAIL_PATH", "NotificationType", "RenderedNotification", "render"]
