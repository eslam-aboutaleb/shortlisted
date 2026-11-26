"""The AUTOPILOT submission policy: the guardrails that replace the click's human.

`REVIEW_AND_SUBMIT` submits because a named candidate just said so.
`AUTOPILOT` submits because a standing, explicit opt-in said the system
may - and the opt-in only ever means *within these bounds*. This module
is where those bounds live, as one policy object and one gate function,
so every autopilot submit answers the same three questions before any
vendor's control is touched:

1. **Is the mode on at all?** `AutopilotPolicy.enabled` comes from
   `APP_AUTOPILOT__ENABLED`; the default is off, and off refuses.
2. **Has today already spent the cap?** When a cap is configured -
   the default is none - it counts only confirmed submissions recorded
   in the audit log, so a crashed retry cannot spend twice and a
   refusal spends nothing.
3. **Is this a dry run?** A dry run fills and stops: the audit log gets
   a receipt, the vendor gets nothing.

The audit log is the fourth guardrail and the reason the mode can be
trusted with the other three: append-only, one receipt per event, and
queried for the cap so the counter and the history can never disagree.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId

if TYPE_CHECKING:
    from app.config.settings import Settings


class AutopilotEventLog(Protocol):
    """The append-only receipt store. Implementations: SQL and in-memory."""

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
        """Append one receipt. There is deliberately no update path."""
        ...

    async def count_today(self, *, candidate_id: CandidateId, event: str, at: datetime) -> int:
        """Receipts of one kind the candidate already has today (UTC day)."""
        ...


@dataclass(frozen=True, slots=True)
class AutopilotPolicy:
    """The configured bounds of the autonomous mode."""

    enabled: bool
    daily_cap: int | None
    dry_run: bool

    @classmethod
    def from_settings(cls, settings: Settings) -> AutopilotPolicy:
        return cls(
            enabled=settings.autopilot.enabled,
            daily_cap=settings.autopilot.daily_cap,
            dry_run=settings.autopilot.dry_run,
        )


async def assert_autopilot_allows_submission(
    *,
    policy: AutopilotPolicy,
    log: AutopilotEventLog,
    candidate_id: CandidateId,
    at: datetime,
) -> None:
    """Refuse the autonomous submission that is off or over budget.

    A refusal names the rule it applied, because "the system decided
    not to" is only auditable when the receipt and the refusal quote
    the same numbers.
    """
    if not policy.enabled:
        raise PermanentError(
            "autopilot mode is not enabled; set APP_AUTOPILOT__ENABLED=true to opt in",
        )
    if policy.daily_cap is None:
        return
    submitted_today = await log.count_today(candidate_id=candidate_id, event="submitted", at=at)
    if submitted_today >= policy.daily_cap:
        raise PermanentError(
            "the autopilot daily submission cap is reached",
            details={
                "daily_cap": policy.daily_cap,
                "submitted_today": submitted_today,
            },
        )
