"""Integration tests for the discovery trigger API (spec §14, §59, §66, §73).

These run the real router on the real application factory over a real Postgres,
so what is pinned here is the endpoint contract rather than a use case's
internals:

* `POST /api/search` **returns before the run finishes** - the request answers
  while the pipeline is still searching, which is the only behaviour that makes
  the endpoint usable against real sources;
* a repeated or concurrent post with the same idempotency key produces **one**
  run, never a `UniqueViolationError` (spec §45, §69);
* `GET /api/discovery/runs` reports stage progress and is **candidate-scoped**;
* a subscribed SSE client receives `job.discovered`, `job.filtered` and
  `job.scored` during the run (spec §59).

No test reaches a real job site (spec §61): the source is a double that
returns a fixed payload, reached through the router's own source seam - the
same one-shot substitution `test_applications_api.py` uses for the browser.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId
from app.domain.job.events import ScoreOutcome
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus, make_event
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import discovery
from app.interfaces.api.sse.stream import event_stream

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: Long enough that a request which waited for the run would visibly wait, short
#: enough not to slow the suite: the source sleeps this long per query.
SOURCE_DELAY = 0.3

#: How long a polling helper waits for a background run to finish.
RUN_TIMEOUT = 20.0

#: A handshake event the SSE test publishes to learn when the stream subscribed.
#: Not a domain event name and never asserted on.
PROBE_EVENT = "test.stream_probe"


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI.

    Same fixture as `test_applications_api.py`: a subprocess, because `env.py`
    calls `asyncio.run()`, and two passes so a revision that is not idempotent
    fails here rather than in the next run.
    """
    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={**os.environ, "APP_ENVIRONMENT": "test"},
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield settings.database.url


def _search_runs(settings: Settings, candidate: CandidateId) -> list[dict[str, Any]]:
    """Every `search_runs` row the candidate owns, read outside the app loop."""
    from sqlalchemy import select

    from app.infrastructure.db.models import SearchRun as SearchRunModel

    async def _run() -> list[dict[str, Any]]:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                rows = (
                    await uow.session.execute(
                        select(SearchRunModel).where(SearchRunModel.candidate_id == str(candidate))
                    )
                ).scalars()
                return [{"run_key": row.run_key, "status": row.status} for row in rows.all()]
        finally:
            await engine.dispose()

    return asyncio.run(_run())


# ---------------------------------------------------------------------------
# Discovery doubles
# ---------------------------------------------------------------------------


def _postings() -> list[RawJob]:
    """One posting inside the freshness window and one well outside it.

    The stale one is refused by the hard-filter chain, so the run emits
    `job.filtered` *and* records a non-zero `jobs_filtered_out`. A run that
    filtered nothing would leave the run list's counters untested, and a
    duplicate pair would only ever exercise dedup's column.
    """
    now = datetime.now(UTC)
    return [
        RawJob(
            source="recording",
            external_id="ext-fresh",
            url="https://jobs.example.test/1",
            title="Backend Engineer",
            description_html="<p>Build ingestion pipelines in Python.</p>",
            company_raw="Example Labs",
            location_raw="Cairo, Egypt",
            remote=False,
            posted_at=now,
            tags=("python",),
        ),
        RawJob(
            source="recording",
            external_id="ext-stale",
            url="https://jobs.example.test/2",
            title="Backend Engineer",
            description_html="<p>Posted long before the freshness window.</p>",
            company_raw="Example Labs",
            location_raw="Cairo, Egypt",
            remote=False,
            posted_at=now - timedelta(days=400),
            tags=("python",),
        ),
    ]


class _SlowSource:
    """A job source returning a fixed payload, after a delay.

    The delay is what makes non-blocking behaviour observable: a request that
    waited for the run could not answer before `search` had been entered, so
    `search_calls` being empty at the moment the response arrives is a fact
    about the endpoint rather than about the scheduler.

    Only the first query of a cycle gets the payload, so the run's funnel counts
    the postings rather than the matrix size: the number of queries the
    preferences expand to is not what any of these assertions is about.
    `batches_served` counts the payload deliveries, which is what "one cycle ran"
    means independently of how many queries a cycle sends.
    """

    name = "recording"

    def __init__(self, jobs: Sequence[RawJob], *, delay: float = 0.0) -> None:
        self._jobs = list(jobs)
        self._delay = delay
        self.search_calls: list[JobQuery] = []
        self.batches_served = 0
        self.closed = False
        self.release: threading.Event | None = None

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls.append(query)
        if self.release is not None:
            await asyncio.to_thread(self.release.wait)
        if self._delay:
            await asyncio.sleep(self._delay)
        if len(self.search_calls) > 1:
            return []
        self.batches_served += 1
        return list(self._jobs)

    async def get_job(self, job_url: str) -> RawJob:
        raise AssertionError("the discovery path never fetches a single posting")

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        self.closed = True

    def reset(self) -> None:
        """Forget the calls so far, so one phase is measured against another."""
        self.search_calls.clear()
        self.batches_served = 0


class _FixedScorer:
    """The scoring hook the pipeline calls on its shortlist (spec §14, §15)."""

    name = "fixed"

    def __init__(self, score: int = 72) -> None:
        self._score = score
        self.scored: list[str] = []

    async def score(self, job: Any, *, preferences: SearchPreferences) -> ScoreOutcome:
        self.scored.append(str(job.id))
        assert preferences is not None
        return ScoreOutcome(score=self._score, details={"source": "test"})


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


def _build_app(
    settings: Settings,
    *,
    candidate: CandidateId,
    source: _SlowSource,
    scorer: _FixedScorer | None = None,
    event_bus: InProcessEventBus | None = None,
) -> FastAPI:
    """The discovery router on the real factory, wired to doubles.

    The engine is built on first use so its pool belongs to the loop the app
    actually runs in - `TestClient` owns one, and the async tests own another.
    """
    app = create_app(
        settings,
        llm_provider=FakeLLMProvider(),
        event_bus=event_bus or InProcessEventBus(),
        auth_provider=LocalSingleUserAuth(candidate_id=str(candidate)),
    )
    # The composition root owns router registration; this file owns the
    # router's contract. Registering it here only when the factory has not
    # keeps these endpoint tests independent of that wiring without
    # registering every route twice.
    if not any(getattr(route, "path", "") == "/api/search" for route in app.routes):
        app.include_router(discovery.router, prefix="/api")

    def _uow() -> SqlAlchemyUnitOfWork:
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    # The background run opens its own transaction through a factory, so both
    # dependencies land on one engine inside one loop.
    app.dependency_overrides[discovery.get_uow] = _uow
    app.dependency_overrides[discovery.get_task_uow] = lambda: _uow
    app.dependency_overrides[discovery.get_sources] = lambda: (source,)
    app.dependency_overrides[discovery.get_scorer] = lambda: scorer
    return app


def _configure_search(client: Any, **overrides: Any) -> None:
    """Give the candidate at least one role, so the matrix is not empty."""
    current = client.get("/api/settings").json()
    payload = {key: value for key, value in current.items() if key != "version"}
    payload["included_roles"] = ["backend engineer"]
    payload.update(overrides)
    payload["version"] = current["version"]
    stored = client.put("/api/settings", json=payload)
    assert stored.status_code == 200, stored.text


@dataclass(slots=True)
class Harness:
    """One test's application, wired to doubles."""

    app: FastAPI
    client: TestClient
    settings: Settings
    source: _SlowSource
    scorer: _FixedScorer
    candidate: CandidateId

    @property
    def runs(self) -> Any:
        return self.app.state.discovery_runs

    @staticmethod
    def key(name: str) -> str:
        """A run key unique to this process.

        `search_runs.run_key` is unique globally, not per candidate, so a fixed
        key would collide with a previous run of this file - and the pipeline
        would replay it instead of running. `test_discovery_stores.py` makes the
        same point.
        """
        return f"{name}-{uuid.uuid4().hex[:8]}"

    def start(self, run_key: str) -> dict[str, Any]:
        response = self.client.post("/api/search", json={"idempotency_key": run_key})
        assert response.status_code == 202, response.text
        return dict(response.json())

    def listed(self) -> list[dict[str, Any]]:
        response = self.client.get("/api/discovery/runs")
        assert response.status_code == 200, response.text
        return [dict(item) for item in response.json()["items"]]

    def await_run(self, run_key: str) -> dict[str, Any]:
        return _await_run(self.listed, run_key)

    def act_as(self, candidate: CandidateId) -> None:
        self.app.state.auth = LocalSingleUserAuth(candidate_id=str(candidate))


@pytest.fixture
def harness(settings: Settings, migrated_db: str) -> Iterator[Harness]:
    """The discovery router on the real factory, over a real database."""
    candidate = CandidateId(f"search-api-{uuid.uuid4().hex[:12]}")
    source = _SlowSource(_postings(), delay=SOURCE_DELAY)
    scorer = _FixedScorer()
    app = _build_app(settings, candidate=candidate, source=source, scorer=scorer)
    with TestClient(app) as client:
        _configure_search(client)
        yield Harness(
            app=app,
            client=client,
            settings=settings,
            source=source,
            scorer=scorer,
            candidate=candidate,
        )


def _await_run(listed: Any, run_key: str) -> dict[str, Any]:
    """The run's entry once it stops being in progress."""
    deadline = time.monotonic() + RUN_TIMEOUT
    while time.monotonic() < deadline:
        for item in listed():
            if item["run_key"] == run_key:
                if not item["in_progress"]:
                    return item
                break
        time.sleep(0.05)
    raise AssertionError(f"run {run_key!r} never finished")


# ---------------------------------------------------------------------------
# POST /api/search returns before the run finishes
# ---------------------------------------------------------------------------


def test_post_answers_before_the_pipeline_has_searched(harness: Harness) -> None:
    """A response must arrive while a source is held behind an unreleased gate.

    A blocking implementation times out while the gate is closed. SQL latency
    on a shared runner cannot be mistaken for time spent waiting on a provider.
    """
    run_key = harness.key("non-blocking")
    release = threading.Event()
    harness.source.release = release
    with ThreadPoolExecutor(max_workers=1) as executor:
        response = executor.submit(harness.start, run_key)
        try:
            run = response.result(timeout=15)
            assert harness.source.batches_served == 0, "the request waited for the source"
        finally:
            release.set()
    assert run["run_id"] == run_key
    assert run["status"] == "RUNNING"
    assert run["replayed"] is False

    finished = harness.await_run(run_key)

    assert finished["status"] == "COMPLETED"
    assert harness.source.search_calls, "the background run never searched"


def test_the_background_task_is_tracked_while_it_runs(harness: Harness) -> None:
    """A task nothing holds is a task the loop may collect mid-flight.

    The registry keeps the strong reference, which is also what the shutdown
    sweep iterates; so "still running" and "still reachable" are one fact.
    """
    run_key = harness.key("tracked")
    harness.start(run_key)

    live = harness.runs.get(harness.candidate, run_key)

    assert live is not None
    assert live.task is not None
    assert not live.task.done()

    harness.await_run(run_key)

    assert live.task is not None and live.task.done()


def test_the_run_is_listed_with_stage_progress(harness: Harness) -> None:
    """A run in flight is visible before it is recorded, and after."""
    run_key = harness.key("progress")
    harness.start(run_key)

    in_flight = _run_entry(harness.listed(), run_key)

    assert in_flight["status"] == "RUNNING"
    assert in_flight["in_progress"] is True
    assert in_flight["created_at"] is not None

    finished = harness.await_run(run_key)

    assert finished["status"] == "COMPLETED"
    assert finished["in_progress"] is False
    # Two postings normalized, neither an exact duplicate, one refused by the
    # freshness filter, so one survived to be scored.
    assert finished["jobs_discovered"] == 2
    assert finished["jobs_deduplicated"] == 0
    assert finished["jobs_filtered_out"] == 1
    # `search_runs` has no scored column, so the score count is what the run
    # observed on the bus while it ran.
    assert finished["jobs_scored"] == 1
    assert finished["error"] is None


def _run_entry(items: list[dict[str, Any]], run_key: str) -> dict[str, Any]:
    for item in items:
        if item["run_key"] == run_key:
            return item
    raise AssertionError(f"{run_key!r} is not listed")


# ---------------------------------------------------------------------------
# Idempotency (spec §45, §69)
# ---------------------------------------------------------------------------


def test_a_repeated_post_returns_the_same_run_and_searches_once(
    harness: Harness,
) -> None:
    run_key = harness.key("retry-me")
    first = harness.start(run_key)
    harness.await_run(run_key)
    searches_after_first = len(harness.source.search_calls)

    second = harness.start(run_key)

    assert second["run_id"] == first["run_id"]
    assert second["replayed"] is True
    assert second["status"] == "COMPLETED"
    # The replay searched nothing and started nothing.
    assert len(harness.source.search_calls) == searches_after_first
    rows = _search_runs(harness.settings, harness.candidate)
    assert [row["run_key"] for row in rows] == [run_key]


def test_two_concurrent_posts_with_one_key_produce_one_run(
    settings: Settings, migrated_db: str
) -> None:
    """The conflict is decided, not left to a unique constraint.

    Both posts are in flight together. Exactly one may start a cycle: the second
    finds the key claimed and joins the run already there. What proves it is
    what the source was asked for - one reference cycle is run first to learn
    what a cycle costs, then the pair is measured against it - because the row
    count cannot: the unique constraint holds it at one either way.
    """
    candidate = CandidateId(f"search-race-{uuid.uuid4().hex[:12]}")
    source = _SlowSource(_postings(), delay=0.0)
    app = _build_app(settings, candidate=candidate, source=source, scorer=_FixedScorer())
    run_key = f"race-{uuid.uuid4().hex[:8]}"

    async def _drive() -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await _give_roles(client)
            reference = f"reference-{uuid.uuid4().hex[:8]}"
            await client.post("/api/search", json={"idempotency_key": reference})
            await _wait_for_run(client, reference)
            queries_per_cycle = len(source.search_calls)
            source.reset()

            body = {"idempotency_key": run_key}
            responses = await asyncio.gather(
                client.post("/api/search", json=body),
                client.post("/api/search", json=body),
            )
            assert [response.status_code for response in responses] == [202, 202]
            started = [dict(response.json()) for response in responses]

            listed = await _wait_for_run(client, run_key)
            engine = getattr(app.state, "test_engine", None)
            if engine is not None:
                await engine.dispose()
                app.state.test_engine = None
            return started, listed, queries_per_cycle

    started, listed, queries_per_cycle = asyncio.run(_drive())

    assert {item["run_id"] for item in started} == {run_key}
    # Exactly one of the two posts started a cycle: the source served its
    # payload once, and spent exactly what one cycle spends.
    assert sorted(item["replayed"] for item in started) == [False, True]
    assert source.batches_served == 1
    assert len(source.search_calls) == queries_per_cycle
    keys = [item["run_key"] for item in listed]
    assert run_key in keys
    # One entry for the key, not one per post.
    assert keys.count(run_key) == 1
    assert _run_entry(listed, run_key)["status"] == "COMPLETED"


async def _give_roles(client: httpx.AsyncClient) -> None:
    """Store preferences with at least one role, so the matrix is not empty."""
    current = (await client.get("/api/settings")).json()
    payload = {key: value for key, value in current.items() if key != "version"}
    payload["included_roles"] = ["backend engineer"]
    payload["version"] = current["version"]
    stored = await client.put("/api/settings", json=payload)
    assert stored.status_code == 200, stored.text


async def _wait_for_run(client: httpx.AsyncClient, run_key: str) -> list[dict[str, Any]]:
    deadline = time.monotonic() + RUN_TIMEOUT
    while time.monotonic() < deadline:
        items = [dict(item) for item in (await client.get("/api/discovery/runs")).json()["items"]]
        for item in items:
            if item["run_key"] == run_key and not item["in_progress"]:
                return items
        await asyncio.sleep(0.05)
    raise AssertionError(f"run {run_key!r} never finished")


def test_a_recorded_run_says_what_it_searched_and_which_sources_answered(
    harness: Harness,
) -> None:
    """The run list has to explain a run, not only count it.

    The dashboard card reads these fields to say what was searched, which
    sources answered and where the funnel emptied. They come from the run's
    own row: the plan the cycle searched with, and the per-source health it
    observed. A run recorded before the plan column existed reads `{}`, which
    the API reports as an empty plan rather than inventing terms.
    """
    run_key = harness.key("explained-run")
    harness.start(run_key)
    entry = harness.await_run(run_key)

    # A run that failed never writes a row, so it has no plan to report and the
    # assertion below would read that absence as a missing field. Name the
    # failure instead of hiding it behind a KeyError.
    assert entry["status"] == "COMPLETED", entry.get("error")
    assert entry["in_progress"] is False

    plan = entry["search_plan"]
    assert plan["roles"] == ["backend engineer"]
    assert plan["shortlist"] > 0
    assert entry["window_start"] is not None
    assert entry["window_end"] is not None

    # The funnel's own numbers, recorded rather than derived by the reader.
    assert isinstance(entry["jobs_shortlisted"], int)
    assert isinstance(entry["jobs_fetched_raw"], int)
    assert isinstance(entry["jobs_unique_live"], int)
    assert entry["jobs_unique_live"] <= entry["jobs_fetched_raw"]

    # Every source the cycle touched is named with what it did, so a card can
    # say "1 of 2 answered" instead of guessing from a total.
    sources = {source["name"]: source for source in entry["sources"]}
    assert sources, "a completed run must report the sources it queried"
    assert all(source["status"] in {"ok", "failed", "unavailable"} for source in sources.values())
    assert any(source["status"] == "ok" for source in sources.values())
    assert sum(source["fetched_count"] for source in sources.values()) >= 0


def test_a_blank_idempotency_key_is_refused(harness: Harness) -> None:
    response = harness.client.post("/api/search", json={"idempotency_key": "  "})

    assert response.status_code == 422
    assert harness.source.search_calls == []


# ---------------------------------------------------------------------------
# Candidate scoping
# ---------------------------------------------------------------------------


def test_the_run_list_never_shows_another_candidates_runs(harness: Harness) -> None:
    other = CandidateId(f"search-other-{uuid.uuid4().hex[:12]}")
    foreign_key = harness.key("someone-elses-run")
    my_key = harness.key("my-run")
    harness.act_as(other)
    foreign = harness.start(foreign_key)
    harness.await_run(foreign_key)

    harness.act_as(harness.candidate)
    mine = harness.start(my_key)
    harness.await_run(my_key)

    listed = {item["run_key"] for item in harness.listed()}

    assert mine["run_id"] in listed
    assert foreign["run_id"] not in listed


# ---------------------------------------------------------------------------
# SSE (spec §59)
# ---------------------------------------------------------------------------


class _EndlessRequest:
    """A request that never disconnects, so the stream runs until cancelled.

    `ASGITransport` buffers a streaming response until it completes and the
    generator only completes on disconnect, so the frames are collected by
    driving `event_stream` - the generator `/api/events/stream` serves - with
    the app's own bus, in the same loop the run publishes from.
    """

    async def is_disconnected(self) -> bool:
        await asyncio.sleep(0)
        return False


async def _collect_frames(bus: InProcessEventBus, frames: list[str]) -> None:
    async for frame in event_stream(
        _EndlessRequest(),
        bus=bus,
        heartbeat_seconds=1,
        reconnect_ms=2000,
    ):
        frames.append(frame)


async def _await_subscription(
    bus: InProcessEventBus, frames: list[str], candidate: CandidateId
) -> None:
    """Wait until the stream's subscriber is actually on the bus.

    The bus does not replay, so an event published before the stream subscribed
    is gone. Rather than sleep and hope, publish a probe and wait for it to come
    back through the stream: the moment it arrives, the subscription the run's
    events need is in place.
    """
    deadline = time.monotonic() + RUN_TIMEOUT
    while time.monotonic() < deadline:
        await bus.publish(make_event(PROBE_EVENT, candidate_id=candidate))
        await asyncio.sleep(0.01)
        if any(f"event: {PROBE_EVENT}" in frame for frame in frames):
            return
    raise AssertionError("the SSE stream never subscribed")


async def test_a_subscribed_client_receives_the_discovery_events(
    settings: Settings, migrated_db: str
) -> None:
    """The end-to-end property: run the pipeline, receive its events.

    `sse.stream` subscribes as `DEFAULT_CANDIDATE_ID`, so the candidate here is
    that one: this asserts the router publishes into the bus the live stream
    reads, with the pipeline's own event names and its own payload.
    """
    candidate = CandidateId(DEFAULT_CANDIDATE_ID)
    source = _SlowSource(_postings(), delay=0.0)
    bus = InProcessEventBus()
    app = _build_app(
        settings, candidate=candidate, source=source, scorer=_FixedScorer(), event_bus=bus
    )
    run_key = f"sse-{uuid.uuid4().hex[:8]}"
    frames: list[str] = []
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await _give_roles(client)
            collector = asyncio.create_task(_collect_frames(bus, frames))
            await _await_subscription(bus, frames, candidate)
            started = await client.post("/api/search", json={"idempotency_key": run_key})
            assert started.status_code == 202
            await _wait_for_run(client, run_key)
            # Let the stream drain what the run published.
            await asyncio.sleep(0.1)
            collector.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await collector
    finally:
        engine = getattr(app.state, "test_engine", None)
        if engine is not None:
            await engine.dispose()

    names = _event_names(frames)

    assert "connected" in names
    assert "job.discovered" in names
    assert "job.filtered" in names
    assert "job.scored" in names
    # The frames carry the pipeline's payload, not a renamed copy of it: the
    # frame's event id is the request's trace id, and its data is the posting.
    discovered = next(f for f in frames if "job.discovered" in f)
    assert "Backend Engineer" in discovered
    filtered = next(f for f in frames if "job.filtered" in f)
    assert "stale_posting" in filtered
    assert "score" in next(f for f in frames if "job.scored" in f)


def _event_names(frames: Sequence[str]) -> list[str]:
    """The event name of each frame.

    A frame that carries an event id starts with `id:`, so the name is not
    always the frame's first line.
    """
    names: list[str] = []
    for frame in frames:
        for line in frame.splitlines():
            if line.startswith("event: "):
                names.append(line.removeprefix("event: "))
                break
    return names


# ---------------------------------------------------------------------------
# Shutdown
# ---------------------------------------------------------------------------


def test_background_runs_are_cancelled_on_shutdown(settings: Settings, migrated_db: str) -> None:
    """A run in flight when the process stops must not outlive it.

    The lifespan's teardown is where the browser runs are closed; this is the
    same requirement for a discovery run, whose task holds a database session.
    """
    candidate = CandidateId(f"search-shutdown-{uuid.uuid4().hex[:12]}")
    source = _SlowSource(_postings(), delay=5.0)
    app = _build_app(settings, candidate=candidate, source=source, scorer=None)

    run_key = f"on-shutdown-{uuid.uuid4().hex[:8]}"
    with TestClient(app) as client:
        _configure_search(client)
        response = client.post("/api/search", json={"idempotency_key": run_key})
        assert response.status_code == 202
        assert response.json()["run_id"] == run_key
        task = app.state.discovery_runs.get(candidate, run_key).task
        assert task is not None and not task.done()

    assert task.cancelled() or task.done()
