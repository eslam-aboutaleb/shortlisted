"""The instant kill switch: a stop that lands while the queue is backed up.

The whole value of a kill switch is when it is used at the worst moment -
a run is stuck, a vendor is misbehaving, someone else's browser is open -
and what is pinned here is the ordering that makes it work:

* the stop is checked **before** the browser slot and **before** the quota
  slot, so a stopped delivery is refused immediately instead of waiting for
  the very slot the stopped system is holding;
* an attempt that already cleared the check is not killed mid-flight - it
  holds its slot, finishes or releases it cleanly, and only the *next*
  attempt is refused;
* the refusal is recorded: a `system.stopped` event naming the trigger,
  counted under it, so "nothing happened" is an auditable fact rather than
  an absence.

Nothing here needs a container. The worker's collaborators are the same
in-memory doubles the limits suite uses; what is under test is the order
of the gates, not the browser behind them.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import pytest

from app.application.system.stop_policy import STOP_RULE, TRIGGER_STOP_FILE
from app.config.settings import Settings, load_settings
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.observability.metrics import render_metrics
from app.workers.applications import (
    ApplicationDeps,
    ApplicationRequest,
    execute_application,
)
from app.workers.limits import (
    BrowserSessionLimiter,
    DailyApplicationQuota,
    InMemoryCounterStore,
    LimitPolicy,
)

pytestmark = [pytest.mark.integration]

CANDIDATE_ID = CandidateId("candidate-stop-queue")
APPLICATION_ID = "55555555-5555-5555-8555-555555555555"

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}


class _VendorClosedTheFormError(RuntimeError):
    """The in-flight attempt's own failure, entirely unrelated to any stop."""


class _ReachedTheWorkspaceError(RuntimeError):
    """A delivery that should have been refused got as far as a workspace."""


class _HeldWorkspace:
    """One in-flight attempt, held open until the test lets it go.

    Entering is the moment that matters: the attempt now holds its browser
    slot and has spent its quota slot, so nothing about it can be withdrawn
    - not even a stop switch. Its own failure raises from `__aenter__`, which
    is how the run "releases cleanly": the worker's release paths see an
    ordinary failure, exactly as they would for a vendor that closed a form.
    """

    def __init__(self, gate: _WorkspaceGate) -> None:
        self._gate = gate

    async def __aenter__(self) -> Any:
        self._gate.entered += 1
        self._gate.inside.set()
        await self._gate._release.wait()
        raise _VendorClosedTheFormError("the employer closed the form mid-fill")

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        return False


class _WorkspaceGate:
    """The workspace factory, holding its run open until the test lets it go.

    It counts its entries and signals when one is inside: the second delivery
    must not get as far as a workspace at all, because a stopped system opens
    nothing.
    """

    def __init__(self) -> None:
        self._release = asyncio.Event()
        self.inside = asyncio.Event()
        self.entered = 0

    def workspace(
        self, request: ApplicationRequest
    ) -> AbstractAsyncContextManager[Any]:
        del request
        return _HeldWorkspace(self)

    def open(self) -> None:
        self._release.set()


class _IterativeIds:
    """Ids from a counter, so two deliveries get two different sessions."""

    def __init__(self) -> None:
        self.count = 0

    def new_id(self) -> str:
        self.count += 1
        return f"session-{self.count}"


class _RefusingWorkspace:
    """A workspace that fails the moment it is entered.

    The point of the shape is the opposite of the gate's: a delivery that
    should have been refused never gets here, so entering is the failure.
    It raises rather than waits, so a check that has been removed entirely
    fails in milliseconds with the workspace's own error instead of parking
    the test on an event nobody will set.
    """

    def __init__(self) -> None:
        self.entered = 0

    def workspace(
        self, request: ApplicationRequest
    ) -> AbstractAsyncContextManager[Any]:
        del request

        @contextlib.asynccontextmanager
        async def entered() -> AsyncIterator[Any]:
            self.entered += 1
            raise _ReachedTheWorkspaceError("the delivery was not refused")
            yield None  # pragma: no cover - unreachable, the raise comes first

        return entered()


def _arm(path: Path) -> None:
    """Drop a stop file, the way an operator's `touch` lands it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def _stop_settings(stop_file: Path, stop_state_file: Path) -> Settings:
    return load_settings(
        _env_file=None,
        environment="test",
        llm={"models": LLM_MODELS},
        redis={"url": "redis://127.0.0.1:6379/15"},
        browser={"user_data_dir": "var/browser", "profile_dir": "var/browser/profile"},
        storage={"local_root": "var/storage"},
        security={"master_key": "test-master-key-not-a-real-secret"},
        system={"stop_file": str(stop_file), "stop_state_file": str(stop_state_file)},
    )


def _request() -> ApplicationRequest:
    return ApplicationRequest(application_id=APPLICATION_ID, candidate_id=CANDIDATE_ID)


def _unused(name: str) -> Callable[..., Any]:
    """A dependency a refused delivery must never reach."""

    def _refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{name} must not be touched by a refused delivery")

    return _refuse


def _deps(
    *,
    settings: Settings,
    workspace: _WorkspaceGate | _RefusingWorkspace,
    bus: InProcessEventBus | None,
    limiter: BrowserSessionLimiter | None,
    quota: DailyApplicationQuota | None,
) -> ApplicationDeps:
    return ApplicationDeps(
        uow_factory=_unused("uow_factory"),
        run_writer=_unused("run_writer"),
        workspace=workspace.workspace,
        settings=settings,
        clock=FrozenClock(),
        ids=_IterativeIds(),
        browsers=limiter,
        quota=quota,
        events=bus,
    )


async def test_a_stop_file_landing_mid_queue_blocks_the_next_attempt(
    tmp_path: Path,
) -> None:
    """The switch, used at the worst possible moment.

    Delivery one is in flight: it passed the check, it holds the one
    browser slot and it has spent its quota slot. The operator drops the
    STOP file while it is running. Delivery two must then be refused
    *without* waiting for the slot delivery one is holding - if the check
    sat after the slot, delivery two would queue behind the very run the
    stop is meant to interrupt - and delivery one must be left to finish
    or release cleanly rather than be killed underneath it.
    """
    stop_file = tmp_path / "STOP"
    settings = _stop_settings(stop_file, tmp_path / "state" / "stop.json")
    bus = InProcessEventBus()
    gate = _WorkspaceGate()
    limiter = BrowserSessionLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_concurrent_browser_sessions=1),
        poll_interval_seconds=0.01,
    )
    quota = DailyApplicationQuota(
        InMemoryCounterStore(), policy=LimitPolicy(max_applications_per_day=5)
    )
    deps = _deps(
        settings=settings, workspace=gate, bus=bus, limiter=limiter, quota=quota
    )

    in_flight = asyncio.create_task(
        execute_application(_request(), deps, run_id="run-in-flight")
    )
    await gate.inside.wait()
    assert limiter.in_flight == 1, "the in-flight attempt holds the one browser slot"

    _arm(stop_file)  # the operator's `touch`, landing while the run is open

    next_up = asyncio.create_task(
        execute_application(_request(), deps, run_id="run-next")
    )
    answer: BlockedError | None = None
    try:
        try:
            # A bounded wait, with the second delivery shielded from the
            # cancellation the deadline applies. A check placed *after* the
            # slot would park this delivery behind the in-flight one, so what
            # the deadline proves is that the answer arrives without the
            # slot being offered at all.
            await asyncio.wait_for(asyncio.shield(next_up), timeout=2)
        except TimeoutError as exc:  # pragma: no cover
            raise AssertionError(
                "the second delivery waited for the slot the stopped system is "
                "still holding: the stop check must sit before the slot, not after it"
            ) from exc
        else:  # pragma: no cover - unreachable while the gate holds the slot
            raise AssertionError("the second delivery was not refused")
    except BlockedError as refusal:
        answer = refusal
    finally:
        # Whatever happened, the second delivery is dropped and the first is
        # released: a failing implementation leaves no task behind, and a
        # passing one still has its in-flight run to finish.
        next_up.cancel()
        # Awaiting the task drains it whichever way it ended - the refusal
        # that was just recorded, or the cancellation - so no error is left
        # unretrieved on the event loop.
        with contextlib.suppress(BaseException):
            await next_up
        gate.open()  # the in-flight run is allowed to finish on its own terms

    assert answer is not None
    assert answer.rule == STOP_RULE
    assert answer.details["trigger"] == TRIGGER_STOP_FILE
    # The refused delivery never entered a workspace, and the one browser slot
    # is still accounted for by the in-flight attempt - the only delivery that
    # ever took it. A check placed *after* the slot would have parked this
    # delivery behind the in-flight one, which is what the timeout above
    # forbids.
    assert gate.entered == 1, "the refused delivery never entered a workspace"
    assert limiter.in_flight == 1, "the refused delivery never took a browser slot"

    # The in-flight attempt was not killed underneath: it failed on its own
    # error and released everything it held.
    with pytest.raises(_VendorClosedTheFormError):
        await in_flight
    assert limiter.in_flight == 0
    assert await quota.consume(CANDIDATE_ID) == 1, (
        "the refused delivery never spent a quota slot, and the in-flight one "
        "gave its slot back when it failed"
    )
    # And the refusal is recorded: one event, naming the trigger.
    assert [event.name for event in bus.published] == ["system.stopped"]
    assert bus.published[0].payload == {"trigger": TRIGGER_STOP_FILE}
    assert bus.published[0].candidate_id == CANDIDATE_ID
    assert bus.published[0].application_id == APPLICATION_ID


async def test_a_refused_delivery_is_counted_under_its_trigger(tmp_path: Path) -> None:
    """The counter is a series per trigger, and a stop adds one to it."""
    stop_file = tmp_path / "STOP"
    _arm(stop_file)
    workspace = _RefusingWorkspace()
    deps = _deps(
        settings=_stop_settings(stop_file, tmp_path / "state" / "stop.json"),
        workspace=workspace,
        bus=None,
        limiter=None,
        quota=None,
    )

    with pytest.raises(BlockedError):
        await execute_application(_request(), deps, run_id="run-counted")

    assert workspace.entered == 0, "a refused delivery never opened a workspace"
    series = [
        line
        for line in render_metrics()[0].decode().splitlines()
        if line.startswith("jobagent_system_stops_total{")
        and 'trigger="stop_file"' in line
    ]
    assert series, "a refused attempt is counted, under the trigger that refused it"
    assert float(series[0].rsplit(" ", 1)[1]) >= 1
