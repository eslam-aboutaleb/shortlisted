"""The kill switch's third check site: the API's own launch point.

The worker checks the switch before it takes a browser slot, and the submit
path checks it before it clicks. A run launched from the API is a run no queue
ever held, so it has passed neither gate - which is why `POST /start` asks the
question itself, before the transaction is even opened. What is pinned here:

* a stopped system refuses the launch with a 403 problem detail carrying
  `code: "blocked"` and `rule: "system_stopped"`, so the review screen can say
  *why* rather than apologise generically (`problem.isBlocked`);
* the refusal arrives before anything is built - no engine, no browser, no
  unit of work - because a stop is only worth what it is worth at the instant
  it is checked, and the engine build is the last point at which "before" is
  still cheap (spec §43, `constraint.submission_approval_freshness`);
* the refusal is recorded on the event bus, naming the trigger and the
  candidate, and counted under it - "nothing was launched" is an auditable
  fact, not an absence;
* a running system is not refused: the check is a stop, not a new reason to
  refuse, and the same request reaches the record lookup it always reached.

The second half is the worker's guarantee at the boundary the switch cannot
cross: an attempt that already cleared the gate holds its slot, finishes its
own run on its own terms, and only the *next* delivery is refused. Unlike
`test_instant_stop_switch.py`, the in-flight attempt here *completes* rather
than failing, which is the half of that guarantee a stop must not break: a run
that is working is left working, and the quota slot it spent stays spent.

Nothing here needs a container. The API runs the real factory over one
in-memory unit of work, as `test_system_stop_toggle_api.py` does, and the
worker's collaborators are the same in-memory doubles `test_limits.py` uses.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.application.application.execute import StartOutcome
from app.application.application.planner import ApplicationPlan
from app.application.system.stop_policy import STOP_RULE, TRIGGER_STOP_FILE
from app.config.settings import Settings, load_settings
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import BlockedError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId
from app.domain.job.job import Job
from app.domain.ports import ApplicationStatus, OperationMode
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.infrastructure.observability.metrics import render_metrics
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import applications as applications_router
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

#: The candidate the local single-user auth hands to every request.
CANDIDATE_ID = CandidateId("local-candidate")
APPLICATION_ID = ApplicationId("66666666-6666-6666-8666-666666666666")
JOB_ID = JobId("77777777-7777-5777-8777-777777777777")
RUN_ID = "run-1"

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}


# ---------------------------------------------------------------------------
# The deployment under test
# ---------------------------------------------------------------------------


def _stop_settings(stop_file: Path, stop_state_file: Path) -> Settings:
    """The deployment with both stop paths pointed at the test's own files."""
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


def _arm(path: Path) -> None:
    """Drop a stop file, the way an operator's `touch` lands it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


@pytest.fixture
def stop_settings(tmp_path: Path) -> Settings:
    return _stop_settings(tmp_path / "STOP", tmp_path / "state" / "stop.json")


@pytest.fixture
async def stop_client(stop_settings: Settings) -> AsyncIterator[TestClient]:
    """The real app factory over one in-memory UoW, as `test_settings_api` does.

    The applications router's own UoW is overridden with the in-memory one:
    the stop check is asked before that transaction is opened on purpose, so
    the only request that reaches it is the one a running system would make.
    """
    app = create_app(stop_settings)

    uow = InMemoryUnitOfWork()

    async def override_uow() -> AsyncIterator[InMemoryUnitOfWork]:
        yield uow

    app.dependency_overrides[applications_router.get_uow] = override_uow
    with TestClient(app) as test_client:
        yield test_client


def _start_route(application_id: ApplicationId = APPLICATION_ID) -> str:
    return f"/api/applications/{application_id}/start"


# ---------------------------------------------------------------------------
# The API start route
# ---------------------------------------------------------------------------


async def test_the_start_route_refuses_a_launch_while_the_system_is_stopped(
    stop_client: TestClient,
    stop_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal is a problem detail the review screen already knows.

    `BlockedError` with `rule="system_stopped"` reaches the error middleware,
    which puts the rule on the problem body: the frontend's `isBlocked` is
    `code === "blocked"`, and the dashboard names the rule rather than
    apologising generically.
    """
    built: list[Any] = []

    async def _engine_must_not_be_built(**kwargs: Any) -> Any:
        built.append(kwargs)
        raise AssertionError("a stopped system must not build an execution engine")

    monkeypatch.setattr(applications_router, "_engine", _engine_must_not_be_built)
    _arm(Path(stop_settings.system.stop_file))

    response = stop_client.post(_start_route(), json={})

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "blocked"
    assert body["rule"] == STOP_RULE
    assert body["detail"]
    assert "stop file" in body["detail"], "the refusal says which switch was thrown"
    assert built == [], (
        "no engine, and therefore no browser, is built for a refused launch"
    )


async def test_a_refused_launch_is_recorded_on_the_event_bus_and_counted(
    stop_client: TestClient,
    stop_settings: Settings,
) -> None:
    """The audit line for a launch that never happened.

    The event names the trigger and the candidate and carries a trace id the
    operator can quote; the counter is a series per trigger, so the two
    switches are counted apart rather than blended into one number nobody can
    act on.
    """
    bus = stop_client.app.state.event_bus
    assert not bus.published, "nothing is refused on a running system"
    _arm(Path(stop_settings.system.stop_file))

    response = stop_client.post(_start_route(), json={})

    assert response.status_code == 403
    stopped = [event for event in bus.published if event.name == "system.stopped"]
    assert len(stopped) == 1
    assert stopped[0].candidate_id == CANDIDATE_ID
    assert stopped[0].payload == {"trigger": TRIGGER_STOP_FILE}
    assert stopped[0].application_id == APPLICATION_ID
    assert stopped[0].trace_id, "the refusal carries the request's trace id"
    series = [
        line
        for line in render_metrics()[0].decode().splitlines()
        if line.startswith("jobagent_system_stops_total{")
        and 'trigger="stop_file"' in line
    ]
    assert series, "a refused launch is counted, under the trigger that refused it"
    assert float(series[0].rsplit(" ", 1)[1]) >= 1


async def test_the_start_route_is_not_refused_while_the_system_is_running(
    stop_client: TestClient,
) -> None:
    """The check is a stop, not a new reason to refuse.

    The same request, with nothing stopped, is answered by the record lookup
    it has always been answered by: the gate did not fire, and the endpoint
    says the application is not the candidate's instead of saying anything
    about a stop.
    """
    response = stop_client.post(_start_route(), json={})

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "application_not_found"
    assert "system_stopped" not in body.values()


# ---------------------------------------------------------------------------
# The attempt the switch cannot reach
# ---------------------------------------------------------------------------


@dataclass
class _StoppedRecord:
    """The row the run the worker is filling was planned from."""

    mode: OperationMode = OperationMode.REVIEW_AND_SUBMIT
    job_id: JobId = JOB_ID
    status: ApplicationStatus = ApplicationStatus.DISCOVERED


class _Workspace:
    """One open run: the record it was planned from, the job, and the engine.

    A plain class rather than a dataclass because none of it is under test -
    the worker reads it to build its execution request and moves on.
    """

    def __init__(self, engine: _CompletingEngine) -> None:
        self.engine = engine
        self.record = _StoppedRecord()
        self.job = _job()
        self.resumes: tuple[ResumeId, ...] = ()
        self.answers: dict[str, str] = {}


def _job() -> Job:
    return Job(
        id=JOB_ID,
        source="greenhouse",
        source_job_id="gh-42",
        title="Senior Backend Engineer",
        company="Acme",
        company_normalized="acme",
        description="Distributed systems in Python.",
        apply_url="https://apply.example.test/apply/42",
    )


class _CompletingEngine:
    """The engine half of a run that finishes what it started.

    `run is None` is the prepare-only answer, which is the only one a double
    can give without a browser: the worker turns it into its own result shape
    and returns it as a *success*, which is the case under test. What matters
    is that nothing about the attempt is withdrawn once it has started.
    """

    async def start(self, request: Any) -> StartOutcome:
        del request
        return StartOutcome(
            application_id=APPLICATION_ID,
            status=ApplicationStatus.DISCOVERED,
            mode=OperationMode.REVIEW_AND_SUBMIT,
            plan=_plan(),
            opened_browser=False,
            run=None,
        )


def _plan() -> ApplicationPlan:
    return ApplicationPlan(
        job_id=JOB_ID,
        application_id=APPLICATION_ID,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        resume_id=ResumeId("resume-1"),
        fields=(),
    )


def _unused(name: str) -> Callable[..., Any]:
    """A dependency a refused delivery must never reach."""

    def _refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{name} must not be touched by a refused delivery")

    return _refuse


class _IterativeIds:
    def new_id(self) -> str:
        return "session-1"


def _completing_workspace(
    stop_file: Path,
    *,
    entered: list[int],
) -> Callable[[ApplicationRequest], contextlib._AsyncGeneratorContextManager[Any]]:
    """A workspace factory that drops the stop file the moment the run opens.

    Entering the workspace is the moment the attempt has already passed the
    gate: it holds its browser slot and has spent its quota slot. The touch
    lands there, between the gate and the fill, which is the only place a stop
    can arrive from while a run is genuinely in flight.
    """

    @contextlib.asynccontextmanager
    async def workspace(request: ApplicationRequest) -> AsyncIterator[_Workspace]:
        del request
        entered.append(1)
        _arm(stop_file)
        yield _Workspace(engine=_CompletingEngine())

    return workspace


def _deps(
    *,
    settings: Settings,
    workspace: Callable[[ApplicationRequest], Any],
    limiter: BrowserSessionLimiter | None,
    quota: DailyApplicationQuota | None,
    bus: Any = None,
) -> ApplicationDeps:
    return ApplicationDeps(
        uow_factory=_unused("uow_factory"),
        run_writer=_unused("run_writer"),
        workspace=workspace,
        settings=settings,
        clock=FrozenClock(),
        ids=_IterativeIds(),
        browsers=limiter,
        quota=quota,
        events=bus,
    )


async def test_an_in_flight_attempt_completes_and_only_the_next_one_is_refused(
    tmp_path: Path,
) -> None:
    """A stop is not a kill: a run that already passed the gate finishes.

    The operator's stop lands while the first attempt is inside its workspace.
    That attempt is not interrupted - it holds its slot, completes, and keeps
    the quota slot it spent, because a completed application really did happen.
    The second delivery is refused without waiting for the first one's slot,
    and the refusal is the only event on the bus.
    """
    stop_file = tmp_path / "STOP"
    entered: list[int] = []
    limiter = BrowserSessionLimiter(
        InMemoryCounterStore(),
        policy=LimitPolicy(max_concurrent_browser_sessions=1),
        poll_interval_seconds=0.01,
    )
    quota = DailyApplicationQuota(
        InMemoryCounterStore(), policy=LimitPolicy(max_applications_per_day=5)
    )
    deps = _deps(
        settings=_stop_settings(stop_file, tmp_path / "state" / "stop.json"),
        workspace=_completing_workspace(stop_file, entered=entered),
        limiter=limiter,
        quota=quota,
    )

    result = await execute_application(
        ApplicationRequest(application_id=APPLICATION_ID, candidate_id=CANDIDATE_ID),
        deps,
        run_id="run-completes",
    )

    assert result.status == ApplicationStatus.DISCOVERED.value
    assert result.opened_browser is False
    assert len(entered) == 1, "the completing attempt entered its workspace"
    assert limiter.in_flight == 0, "and gave its browser slot back on the way out"

    with pytest.raises(BlockedError) as refused:
        await execute_application(
            ApplicationRequest(
                application_id=APPLICATION_ID, candidate_id=CANDIDATE_ID
            ),
            deps,
            run_id="run-refused",
        )

    assert refused.value.rule == STOP_RULE
    assert refused.value.details["trigger"] == TRIGGER_STOP_FILE
    assert len(entered) == 1, "the refused delivery never entered a workspace"
    assert limiter.in_flight == 0, "and never waited for the slot the run gave back"
    # The completed attempt's slot is the only one ever spent: the refused
    # delivery spent nothing, and the completed one kept the slot it earned.
    assert await quota.consume(CANDIDATE_ID) == 2
