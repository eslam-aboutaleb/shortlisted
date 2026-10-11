"""The instant kill switch: one question, asked live, before anything acts.

Submission is the one irreversible act in this system, so the check that
guards it outranks every other gate: before a queued run takes a browser
slot or consumes its daily quota, before the submit path builds a request,
and before an application run is launched from the API, ``StopPolicy`` is
asked whether the system is stopped. Two triggers stop it, either one
enough:

* a **STOP file** the operator drops at ``APP_SYSTEM__STOP_FILE`` - a
  ``touch`` from a shell is enough, with no deploy, reload or restart;
* the **settings toggle** the candidate flips on the settings page,
  persisted at ``APP_SYSTEM__STOP_STATE_FILE`` so it survives a restart.

Both are read with two ``Path.exists()`` stats on every call and nothing
is cached, because a stop is only worth what it is worth at the instant it
is checked: a decision taken when the application was approved, or when
the run was queued, is not a decision about the submission that is about
to happen (spec §43, ``constraint.submission_approval_freshness``). A
test that creates the file between two calls is what proves this - see
``tests/unit/application/system/test_stop_policy.py``.

This module is application layer, so it imports nothing from
infrastructure and counts nothing itself: the caller hands in the event
bus that records the refusal, the counter that counts it and the clock
that timestamps it. The event bus is the audit trail - no new table,
nothing to migrate, and the stop is visible on the candidate's event
stream the moment it trips.

The readiness probe deliberately does not report stop state. A stopped
system is a *working* system: a 503 would make a supervisor restart into
the same stop, and a load balancer pull a process that is behaving
exactly as asked. The stop is surfaced where a human looks for it - the
dashboard banner, ``GET /api/settings/system``, and the ``system.stopped``
event.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from app.domain.common.clock import Clock
from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import DomainEvent, EventBus

if TYPE_CHECKING:
    from app.config.settings import Settings

#: The `BlockedError` rule every stop refusal carries. The error middleware
#: copies it onto the problem+json body, so the UI can say *why* it was
#: refused instead of apologising generically.
STOP_RULE = "system_stopped"

#: The two triggers, as published in the event payload and the metric label.
#: A closed vocabulary: a label nobody planned is a cardinality problem, and
#: an audit line that spells its trigger differently each time is not an
#: audit line.
TRIGGER_STOP_FILE = "stop_file"
TRIGGER_SETTINGS = "settings"


@dataclass(frozen=True, slots=True)
class StopState:
    """Why the system is stopped, and nothing else.

    ``trigger`` is one of :data:`TRIGGER_STOP_FILE` or
    :data:`TRIGGER_SETTINGS`, so a caller can record which switch was
    thrown without a second read that could disagree with the first.
    """

    trigger: str


class StopCounterSeries(Protocol):
    """The one series a counter hands back, as the metrics module shapes it."""

    def inc(self, amount: float = 1) -> None: ...


class StopCounter(Protocol):
    """What the policy counts a stop with, as the metrics module gives it.

    Declared as a protocol rather than importing the Prometheus counter:
    the application layer may not import infrastructure, and a duck-typed
    counter is the narrowest thing that satisfies. A deployment that hands
    in nothing still refuses the attempt - it just does not count it.
    """

    def labels(self, *, trigger: str) -> StopCounterSeries: ...


class StopPolicy:
    """The switch, asked before every application attempt.

    Built from the two configured paths and holding no state of its own:
    ``is_stopped`` stats the filesystem on every call, so the answer is as
    fresh as the filesystem is.
    """

    __slots__ = ("_stop_file", "_stop_state_file")

    def __init__(self, *, stop_file: str = "", stop_state_file: str = "") -> None:
        self._stop_file = stop_file
        self._stop_state_file = stop_state_file

    @classmethod
    def from_settings(cls, settings: Settings) -> StopPolicy:
        """A policy from a configured ``Settings`` object.

        The paths are read here, per construction, and the *decision* is
        still recomputed per call: the paths only change when the process
        is reconfigured, while the files they name can appear underneath
        it at any moment.
        """
        return cls(
            stop_file=settings.system.stop_file,
            stop_state_file=settings.system.stop_state_file,
        )

    @property
    def stop_file(self) -> str:
        """The operator's STOP file path, empty when unconfigured."""
        return self._stop_file

    @property
    def stop_state_file(self) -> str:
        """Where the settings toggle persists, empty when unconfigured."""
        return self._stop_state_file

    def is_stopped(self, candidate_id: CandidateId) -> StopState | None:
        """Whether the system is stopped, and by which trigger.

        ``None`` means not stopped. The read is deliberately two fresh
        ``Path.exists()`` stats and nothing else - no memoised decision,
        no approval-time snapshot - so a stop that lands while an attempt
        is in flight stops the *next* attempt.
        """
        del candidate_id  # a stop is system-wide; the id travels with the refusal
        if self._stop_file and Path(self._stop_file).exists():
            return StopState(TRIGGER_STOP_FILE)
        if self._stop_state_file and Path(self._stop_state_file).exists():
            return StopState(TRIGGER_SETTINGS)
        return None

    async def refuse_if_stopped(
        self,
        *,
        candidate_id: CandidateId,
        clock: Clock,
        events: EventBus | None = None,
        counter: StopCounter | None = None,
        trace_id: str | None = None,
        application_id: ApplicationId | None = None,
        job_id: JobId | None = None,
    ) -> StopState | None:
        """Raise ``BlockedError(rule=STOP_RULE)`` when stopped.

        The refusal is recorded before it is raised: the event carries the
        trigger and the candidate, so the audit line exists even though
        nothing was submitted, and the counter is incremented exactly once
        per refused attempt. Returns ``None`` when the system is running,
        which is what lets a caller write ``await policy.refuse_if_stopped(...)``
        as a single unconditional line.
        """
        state = self.is_stopped(candidate_id)
        if state is None:
            return None
        if counter is not None:
            counter.labels(trigger=state.trigger).inc()
        if events is not None:
            await events.publish(
                DomainEvent(
                    name="system.stopped",
                    occurred_at=clock.now(),
                    candidate_id=candidate_id,
                    payload={"trigger": state.trigger},
                    trace_id=trace_id,
                    application_id=application_id,
                    job_id=job_id,
                )
            )
        raise BlockedError(
            _message_for(state.trigger),
            rule=STOP_RULE,
            details={"trigger": state.trigger, "stop": "all application attempts"},
        )

    # -- the settings toggle -------------------------------------------------

    def set_persisted(self, enabled: bool) -> None:
        """Persist or clear the settings toggle.

        The state is the file's existence, so clearing the toggle is a
        removal and never a rewrite: a leftover file is indistinguishable
        from an operator's STOP file, and the only honest way to clear it
        is to take the file away.
        """
        if not self._stop_state_file:
            raise PermanentError(
                "the settings-page stop toggle is not configured: "
                "set APP_SYSTEM__STOP_STATE_FILE to a path the API and the "
                "worker can both write and stat",
                details={"setting": "APP_SYSTEM__STOP_STATE_FILE"},
            )
        target = Path(self._stop_state_file)
        if not enabled:
            # A file that is not there is not an error: the toggle being off
            # and the file being absent are the same state, and a second
            # "off" must not fail because the first already worked.
            with contextlib.suppress(FileNotFoundError):
                target.unlink()
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()


def _message_for(trigger: str) -> str:
    if trigger == TRIGGER_STOP_FILE:
        return (
            "The system is stopped: the operator's stop file is present. "
            "Remove it to allow applications again."
        )
    return (
        "The system is stopped: the application stop toggle is on. "
        "Turn it off in settings to allow applications again."
    )


__all__ = [
    "STOP_RULE",
    "TRIGGER_SETTINGS",
    "TRIGGER_STOP_FILE",
    "StopCounter",
    "StopPolicy",
    "StopState",
]
