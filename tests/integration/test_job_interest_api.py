"""Integration tests for the not-interested endpoints (plan 41, B).

The browser-only "skip" lived in the query cache and died on reload, so
the only thing that made it honest was telling the candidate it was
temporary. What is pinned here is the replacement's contract, over a
real Postgres and the real router:

* the decision is **the candidate's**, stored in its own table and
  scoped by candidate - another candidate's job is a 404 on both verbs,
  exactly as it is for the shortlist;
* the **employer's posting is untouched**: `jobs.status` reads the same
  before and after a dismissal and its undo, because a candidate's
  decision is not a statement about the listing;
* the listing and the dashboard's recommendations **honour the
  decision**, and undoing it brings the posting back to both - which is
  what "stays dismissed across sessions and can be restored" means;
* marking twice is **one stored row**, enforced by the database rather
  than by a guard in the endpoint.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import JobStatus
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import JobRecord
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.interfaces.api.app import API_PREFIX, create_app
from app.interfaces.api.routers import dashboard as dashboard_router
from app.interfaces.api.routers import jobs

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: The one path the dashboard router owns. The phase-0 scaffold declares it
#: with a 501 inside `create_app`, and Starlette resolves duplicate paths in
#: registration order, so the scaffold route is removed before the real one
#: is included - the same dance `test_dashboard_api.py` does.
OWNED_PATHS = frozenset({f"{API_PREFIX}/dashboard/summary"})

T0 = datetime(2026, 5, 1, tzinfo=UTC)

#: Where this file runs. The compose database is shared with every worktree
#: on this machine, and an `alembic upgrade head` against it resolves every
#: branch's revisions - including the ones only another branch has - so a
#: parallel worktree's head is enough to block this one. `APP_DATABASE__URL`
#: names the settings key itself, so pointing it elsewhere moves this file's
#: schema, its rows and its readers together; the default is the compose
#: database, exactly as `conftest.py` resolves it.
_PORT = (
    os.environ.get("POSTGRES_PORT") or os.environ.get("APP_DATABASE__PORT") or "5432"
)
TEST_DSN = os.environ.get(
    "APP_TEST__DATABASE_URL",
    os.environ.get(
        "APP_DATABASE__URL",
        f"postgresql+asyncpg://jobagent:jobagent@127.0.0.1:{_PORT}/jobagent",
    ),
)


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db() -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as `test_jobs_api.py`: a subprocess, because `env.py`
    calls `asyncio.run()`. Twice, so a revision that is not idempotent
    fails here rather than in the next run. The URL is handed to the
    subprocess explicitly, because the suite's hermetic-environment
    fixture strips `APP_*` from the process the way it strips it from
    this one.
    """
    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "APP_ENVIRONMENT": "test",
                "APP_DATABASE__URL": TEST_DSN,
            },
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield TEST_DSN


# ---------------------------------------------------------------------------
# Row builders
# ---------------------------------------------------------------------------


def _job(
    candidate: CandidateId,
    index: int,
    *,
    status: JobStatus = JobStatus.SCORED,
    title: str = "Senior Backend Engineer",
) -> JobRecord:
    """One persisted posting, owned by one candidate."""
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source="greenhouse",
        external_id=f"ext-{index}-{uuid.uuid4().hex[:8]}",
        url=f"https://boards.example.test/jobs/{index}",
        title=title,
        company=f"Company {index}",
        company_normalized=f"company {index}",
        discovered_at=T0.replace(minute=index),
        description_text="Build ingestion pipelines in Python and Go.",
        location=("Cairo, Egypt",),
        requirements=("Python", "PostgreSQL"),
        status=status,
    )


def _match(
    candidate: CandidateId, job: JobRecord, *, weighted_score: float
) -> JobMatchRecord:
    """The stored fit analysis the dashboard's ranking reads."""
    return JobMatchRecord(
        candidate_id=candidate,
        job_id=job.id,
        score=80,
        weighted_score=weighted_score,
        strengths=("Python",),
        gaps=("Kubernetes",),
        scored_at=T0,
    )


def _candidate() -> CandidateId:
    """A unique candidate per test: the shared schema holds every test's rows."""
    return CandidateId(f"interest-api-{uuid.uuid4().hex[:12]}")


def _store(
    settings: Settings,
    *,
    jobs: tuple[JobRecord, ...] = (),
    matches: tuple[JobMatchRecord, ...] = (),
) -> None:
    """Persist rows in their own engine, in their own loop.

    A test cannot reuse the app's engine: `TestClient` owns the loop the
    app runs in, and an async engine's pooled connections belong to the
    loop that opened them.
    """

    async def _run() -> None:
        engine = build_engine(settings, dsn=TEST_DSN)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                for record in jobs:
                    await uow.repositories.jobs.add(record)
                for record in matches:
                    await uow.repositories.job_matches.upsert(record)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _read(
    settings: Settings, candidate_id: CandidateId, job_id: JobId
) -> tuple[Any, Any]:
    """The posting's stored status and its stored decision, from the database.

    Read in their own engine and loop, so what is asserted is what the
    router committed rather than what this process still remembers.
    """

    async def _run() -> tuple[Any, Any]:
        engine = build_engine(settings, dsn=TEST_DSN)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                job = await uow.repositories.jobs.get(job_id, candidate_id=candidate_id)
                decision = await uow.repositories.not_interested.get(
                    job_id, candidate_id=candidate_id
                )
                await uow.commit()
        finally:
            await engine.dispose()
        return (None if job is None else job.status, decision)

    return asyncio.run(_run())


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Harness:
    """One test's world: a candidate, their postings, and a client."""

    app: FastAPI
    client: TestClient
    candidate: CandidateId
    jobs: list[JobRecord]

    def act_as(self, candidate: CandidateId) -> None:
        self.app.state.auth = LocalSingleUserAuth(candidate_id=str(candidate))

    def mark(self, job_id: str | JobId, reason: str | None = None) -> Any:
        body = {} if reason is None else {"reason": reason}
        return self.client.post(f"/api/jobs/{job_id}/not-interested", json=body)

    def undo(self, job_id: str | JobId) -> Any:
        return self.client.delete(f"/api/jobs/{job_id}/not-interested")

    def list_jobs(self) -> dict[str, Any]:
        response = self.client.get("/api/jobs")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def dashboard(self) -> dict[str, Any]:
        response = self.client.get("/api/dashboard/summary")
        assert response.status_code == 200, response.text
        return dict(response.json())


@contextlib.contextmanager
def _world(
    settings: Settings,
    postings: tuple[JobRecord, ...],
    matches: tuple[JobMatchRecord, ...] = (),
    candidate: CandidateId | None = None,
) -> Iterator[Harness]:
    """The real factory over a real database, with this test's rows in it."""

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            # Disposed in the app's own loop: an engine's pool belongs to the
            # loop that opened it, and disposing it from another one leaks
            # every connection the pool still holds.
            engine = getattr(app.state, "test_engine", None)
            if engine is not None:
                await engine.dispose()

    owner = candidate if candidate is not None else _candidate()
    app = create_app(
        settings,
        llm_provider=FakeLLMProvider(),
        auth_provider=LocalSingleUserAuth(candidate_id=str(owner)),
        lifespan=_lifespan,
    )
    app.router.routes = [
        route
        for route in app.router.routes
        if getattr(route, "path", "") not in OWNED_PATHS
    ]
    app.include_router(dashboard_router.router, prefix=API_PREFIX)

    def _uow() -> SqlAlchemyUnitOfWork:
        # Built on first use, so the engine and its pool are created inside
        # the loop TestClient runs the app in.
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings, dsn=TEST_DSN)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[jobs.get_uow] = _uow
    app.dependency_overrides[dashboard_router.get_uow] = _uow
    _store(settings, jobs=postings, matches=matches)
    state = Harness(app=app, client=None, candidate=owner, jobs=list(postings))  # type: ignore[arg-type]
    with TestClient(app) as client:
        state.client = client
        yield state


# ---------------------------------------------------------------------------
# The write
# ---------------------------------------------------------------------------


def test_marking_a_posting_not_interested_records_the_decision(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    job = _job(candidate, 1)
    with _world(settings, (job,), candidate=candidate) as state:
        response = state.mark(job.id, "The commute is not workable")
        detail = state.client.get(f"/api/jobs/{job.id}")
        stored_status, stored = _read(settings, candidate, job.id)

    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["job_id"] == str(job.id)
    assert body["not_interested"] is True
    assert body["reason"] == "The commute is not workable"
    assert datetime.fromisoformat(body["decided_at"]).tzinfo is not None

    # The decision is on the read the cards and the details screen use.
    assert detail.status_code == 200, detail.text
    payload = detail.json()["not_interested"]
    assert payload is not None
    assert payload["reason"] == "The commute is not workable"
    assert stored is not None
    assert stored.reason == "The commute is not workable"
    # The employer's posting is exactly where the pipeline left it.
    assert stored_status is JobStatus.SCORED


def test_a_blank_reason_is_stored_as_no_reason(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    job = _job(candidate, 1)
    with _world(settings, (job,), candidate=candidate) as state:
        first = state.mark(job.id, "   ")
        second = state.mark(job.id)
        detail = state.client.get(f"/api/jobs/{job.id}")

    assert first.status_code == 200, first.json()
    assert first.json()["reason"] is None
    assert second.json()["reason"] is None
    # The instant the candidate first made up their mind survives the
    # correction, so a re-mark is not a fresh decision.
    assert detail.json()["not_interested"] == {
        "reason": None,
        "decided_at": first.json()["decided_at"],
    }


def test_marking_twice_keeps_one_stored_decision(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    job = _job(candidate, 1)
    with _world(settings, (job,), candidate=candidate) as state:
        first = state.mark(job.id, "First reason")
        second = state.mark(job.id, "Second reason")
        detail = state.client.get(f"/api/jobs/{job.id}")

    assert first.status_code == 200, first.json()
    assert second.status_code == 200, second.json()
    assert second.json()["reason"] == "Second reason"
    assert detail.json()["not_interested"]["reason"] == "Second reason"

    async def _rows() -> int:
        engine = build_engine(settings, dsn=TEST_DSN)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                rows = await uow.session.execute(_count_sql(), _params(candidate, job))
                return int(rows.scalar_one())
        finally:
            await engine.dispose()

    assert asyncio.run(_rows()) == 1


def test_undoing_the_decision_restores_the_posting_to_every_read(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    kept = _job(candidate, 1)
    dismissed = _job(candidate, 2, title="Platform Engineer")
    with _world(settings, (kept, dismissed), candidate=candidate) as state:
        state.mark(dismissed.id, "Not for me")
        # The dismissal is durable across requests, which is the whole
        # point of replacing the browser-only skip.
        listed = {row["id"] for row in state.list_jobs()["items"]}
        undone = state.undo(dismissed.id)
        restored = {row["id"] for row in state.list_jobs()["items"]}
        detail = state.client.get(f"/api/jobs/{dismissed.id}")

    assert listed == {str(kept.id)}
    assert undone.status_code == 200, undone.json()
    assert undone.json()["not_interested"] is False
    assert restored == {str(kept.id), str(dismissed.id)}
    assert detail.json()["not_interested"] is None


def test_undoing_a_decision_that_was_never_made_is_not_an_error(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    job = _job(candidate, 1)
    with _world(settings, (job,), candidate=candidate) as state:
        response = state.undo(job.id)
        stored_status, stored = _read(settings, candidate, job.id)

    assert response.status_code == 200, response.json()
    assert response.json()["not_interested"] is False
    assert stored is None
    assert stored_status is JobStatus.SCORED


def test_the_employers_posting_is_unchanged_by_the_candidates_decision(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    job = _job(candidate, 1)
    with _world(settings, (job,), candidate=candidate) as state:
        state.mark(job.id, "Later, maybe")
        # A shortlist still works, and a dismissal never moved the
        # posting out from under the pipeline's own status.
        shortlisted = state.client.post(f"/api/jobs/{job.id}/shortlist")
        after_shortlist = _read(settings, candidate, job.id)
        state.undo(job.id)
        after_undo = _read(settings, candidate, job.id)

    assert shortlisted.status_code == 200, shortlisted.text
    assert after_shortlist[0] is JobStatus.SHORTLISTED
    assert after_shortlist[1] is not None
    # Undoing the decision leaves the shortlist the candidate asked for.
    assert after_undo[0] is JobStatus.SHORTLISTED
    assert after_undo[1] is None


def test_a_dismissed_posting_is_excluded_from_the_dashboard_recommendations(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    strong = _job(candidate, 1, title="Strong Match")
    weaker = _job(candidate, 2, title="Weaker Match")
    with _world(
        settings,
        (strong, weaker),
        (
            _match(candidate, strong, weighted_score=0.9),
            _match(candidate, weaker, weighted_score=0.5),
        ),
        candidate=candidate,
    ) as state:
        recommended = {row["job_id"] for row in state.dashboard()["recommendations"]}
        state.mark(strong.id)
        after_dismissal = {
            row["job_id"] for row in state.dashboard()["recommendations"]
        }
        state.undo(strong.id)
        after_undo = {row["job_id"] for row in state.dashboard()["recommendations"]}

    assert recommended == {str(strong.id), str(weaker.id)}
    # A dismissed posting is one the candidate has acted on, so the
    # dashboard does not advise them to look at it again.
    assert after_dismissal == {str(weaker.id)}
    assert after_undo == {str(strong.id), str(weaker.id)}


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_an_unknown_job_id_is_a_404(settings: Settings, migrated_db: str) -> None:
    candidate = _candidate()
    job = _job(candidate, 1)
    with _world(settings, (job,), candidate=candidate) as state:
        missing = str(uuid.uuid4())
        posted = state.client.post(f"/api/jobs/{missing}/not-interested")
        deleted = state.client.delete(f"/api/jobs/{missing}/not-interested")

    assert posted.status_code == 404
    assert posted.json()["code"] == "job_not_found"
    assert deleted.status_code == 404
    assert deleted.json()["code"] == "job_not_found"


def test_another_candidates_job_cannot_be_dismissed_or_restored(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    job = _job(candidate, 1)
    with _world(settings, (job,), candidate=candidate) as state:
        state.act_as(_candidate())
        posted = state.client.post(f"/api/jobs/{job.id}/not-interested")
        deleted = state.client.delete(f"/api/jobs/{job.id}/not-interested")
        stored_status, stored = _read(settings, candidate, job.id)

    # The 404 is the isolation: an id is not a capability, and another
    # candidate's decision is never reachable through one.
    assert posted.status_code == 404
    assert posted.json()["code"] == "job_not_found"
    assert deleted.status_code == 404
    assert stored is None
    assert stored_status is JobStatus.SCORED


def test_the_pair_is_unique_in_the_database(
    settings: Settings, migrated_db: str
) -> None:
    """One decision per candidate and posting, enforced by Postgres.

    The rows are inserted under the constraint rather than through the
    store, whose own "replace rather than duplicate" logic would hide
    it: what is asserted is the guarantee a future writer cannot opt
    out of.
    """
    candidate = _candidate()
    job = _job(candidate, 1)
    _store(settings, jobs=(job,))

    async def _insert_twice() -> None:
        engine = build_engine(settings, dsn=TEST_DSN)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                for _ in range(2):
                    await uow.session.execute(_insert_sql(), _params(candidate, job))
                await uow.commit()
        finally:
            await engine.dispose()

    with pytest.raises(IntegrityError) as excinfo:
        asyncio.run(_insert_twice())
    assert "uq_job_not_interested_candidate_id_job_id" in str(excinfo.value)


def _insert_sql() -> Any:
    import sqlalchemy as sa

    return sa.text(
        "insert into job_not_interested (candidate_id, job_id) values (:candidate, :job)"
    )


def _params(candidate: CandidateId, job: JobRecord) -> dict[str, str]:
    return {"candidate": str(candidate), "job": str(job.id)}


def _count_sql() -> Any:
    import sqlalchemy as sa

    return sa.text(
        "select count(*) from job_not_interested where candidate_id = :candidate and job_id = :job"
    )
