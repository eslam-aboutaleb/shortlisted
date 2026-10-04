"""Server-side hold of in-flight execution runs (spec §31).

A browser session cannot travel through a stateless API: the
session object lives in the API process, between the call that
opened it and the call that submitted the form. This registry
is that hold. It is memory on purpose - a restart loses an
open run, which is exactly what the checkpoint is for: the
run resumes from the checkpoint column, never from this dict,
so losing the dict costs a re-navigation, not a re-application.

The registry also holds the run's last outcome, the pause a
candidate asked for, and the human's approval decision, so the
review screen, the resume and the submit call all see the same run
they started.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.application.application.execute import (
    FillOutcome,
    StartedRun,
)
from app.application.application.interrupts import Pause
from app.application.application.submit import ApprovalDecision
from app.domain.common.ids import ApplicationId

logger = logging.getLogger(__name__)


@dataclass
class RunEntry:
    """One open run: the live session, its last outcome, the decision.

    `outcome` is None until the first fill completes, and
    `approval` is None until the human approves - both are
    fail-closed defaults: a missing decision is a refusal,
    never an assumption.

    `pause` is the pause the API minted for this run, when a
    candidate asked for one. The engine refuses a resume that
    does not carry the token of the pause being resumed, so
    the pause and its token have to travel together: a token
    minted by `/pause` and a pause the engine detected are
    different objects, and only the one this entry holds is
    the one a resume may answer.
    """

    run: StartedRun
    outcome: FillOutcome | None = None
    approval: ApprovalDecision | None = None
    answers: dict[str, str] = field(default_factory=dict)
    pause: Pause | None = None


class RunRegistry:
    """In-flight runs, keyed by application id."""

    def __init__(self) -> None:
        self._entries: dict[str, RunEntry] = {}

    def put(self, application_id: ApplicationId, entry: RunEntry) -> None:
        self._entries[str(application_id)] = entry

    def get(self, application_id: ApplicationId) -> RunEntry | None:
        return self._entries.get(str(application_id))

    def pop(self, application_id: ApplicationId) -> RunEntry | None:
        return self._entries.pop(str(application_id), None)

    def remove(self, application_id: ApplicationId) -> None:
        self._entries.pop(str(application_id), None)

    async def close_all(self) -> None:
        """Close every open session, on shutdown.

        Every session is attempted even when one fails. A session that
        raises on close must not strand the sessions after it: a leaked
        browser holds a page, a profile directory and a websocket open
        for the rest of the process's life. The registry is cleared
        regardless, because a session that could not be closed is not
        resumable and keeping it would invite a resume against a dead
        handle.

        Failures are logged rather than raised. This runs on the
        shutdown path, where raising would abandon the remaining
        teardown steps - but a silent swallow would hide a leaked
        browser, so each one is reported.
        """
        try:
            for entry in self._entries.values():
                try:
                    await entry.run.session.close()
                except Exception:
                    logger.warning(
                        "failed to close a browser session on shutdown",
                        exc_info=True,
                    )
        finally:
            self._entries.clear()


__all__ = ["RunEntry", "RunRegistry"]
