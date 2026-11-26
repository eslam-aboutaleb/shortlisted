"""Integration tests for the shortlist endpoints (spec §73, §15).

Shortlisting is the candidate's own decision about one of their jobs,
so what is pinned here is the rule set and its refusals:

* a shortlist is **idempotent** - clicking it twice is not an error,
  because a toggle the UI fires twice must not surface a failure;
* a job that is `REJECTED`, `EXPIRED`, `WITHDRAWN` or `APPLIED` cannot
  be shortlisted, and the refusal **names the reason** rather than
  saying "invalid";
* the status change is persisted through the domain's `JobStatus`, and
  is visible to the next read;
* both verbs are candidate-scoped: another candidate's job is a 404 on
  `POST` and on `DELETE`.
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

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import JobStatus
from app.domain.ports import JobRecord
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import jobs

pytestmark = [pytest.mark.integration, pytest.mark.api]

T0 = datetime(2026, 4, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as `test_jobs_api.py`: a subprocess, because `env.py`
    calls `asyncio.run()`.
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


def _job(candidate: CandidateId, index: int, status: JobStatus) -> JobRecord:
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source="greenhouse",
        external_id=f"ext-{index}-{uuid.uuid4().hex[:8]}",
        url=f"https://boards.example.test/jobs/{index}",
        title=f"Engineer {index}",
        company="Example Labs",
        company_normalized="example labs",
        discovered_at=T0,
        description_text="Build ingestion pipelines.",
        status=status,
    )


def _candidate() -> CandidateId:
    return CandidateId(f"shortlist-api-{uuid.uuid4().hex[:12]}")


def _seed(settings: Settings, record: JobRecord) -> None:
    """Insert one job in its own engine, in its own loop."""

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                await uow.repositories.jobs.add(record)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _stored_status(settings: Settings, record: JobRecord) -> JobStatus:
    """The status the database holds, read in its own engine."""

    async def _run() -> JobStatus:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                stored = await uow.repositories.jobs.get(
                    record.id, candidate_id=record.candidate_id
                )
                await uow.commit()
        finally:
            await engine.dispose()
        assert stored is not None
        return stored.status

    return asyncio.run(_run())


@dataclass(slots=True)
class Harness:
    """One test's world: a candidate, their job, and a client."""

    app: FastAPI
    client: TestClient
    candidate: CandidateId
    job: JobRecord

    def act_as(self, candidate: CandidateId) -> None:
        self.app.state.auth = LocalSingleUserAuth(candidate_id=str(candidate))


@contextlib.contextmanager
def _world(settings: Settings, status: JobStatus, index: int = 1) -> Iterator[Harness]:
    """The real factory over a real database, holding one job in `status`."""
    candidate = _candidate()
    record = _job(candidate, index, status)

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

    app = create_app(
        settings,
        llm_provider=FakeLLMProvider(),
        auth_provider=LocalSingleUserAuth(candidate_id=str(candidate)),
        lifespan=_lifespan,
    )

    def _uow() -> SqlAlchemyUnitOfWork:
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[jobs.get_uow] = _uow
    _seed(settings, record)
    state = Harness(
        app=app,
        client=None,  # type: ignore[arg-type]
        candidate=candidate,
        job=record,
    )
    with TestClient(app) as client:
        state.client = client
        yield state


# ---------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "start",
    [JobStatus.DISCOVERED, JobStatus.NORMALIZED, JobStatus.ENRICHED, JobStatus.SCORED],
)
def test_shortlisting_moves_the_job_to_shortlisted(
    settings: Settings, migrated_db: str, start: JobStatus
) -> None:
    with _world(settings, start) as state:
        response = state.client.post(f"/api/jobs/{state.job.id}/shortlist")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job_id"] == str(state.job.id)
    assert body["status"] == "SHORTLISTED"
    assert body["shortlisted"] is True
    assert _stored_status(settings, state.job) is JobStatus.SHORTLISTED


def test_shortlisting_twice_is_idempotent(settings: Settings, migrated_db: str) -> None:
    with _world(settings, JobStatus.SCORED) as state:
        first = state.client.post(f"/api/jobs/{state.job.id}/shortlist")
        second = state.client.post(f"/api/jobs/{state.job.id}/shortlist")

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json() == second.json()
    assert _stored_status(settings, state.job) is JobStatus.SHORTLISTED


def test_un_shortlisting_returns_the_job_to_scored(
    settings: Settings, migrated_db: str
) -> None:
    with _world(settings, JobStatus.SHORTLISTED) as state:
        response = state.client.delete(f"/api/jobs/{state.job.id}/shortlist")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "SCORED"
    assert body["shortlisted"] is False
    assert _stored_status(settings, state.job) is JobStatus.SCORED


def test_un_shortlisting_a_job_that_is_not_shortlisted_is_idempotent(
    settings: Settings, migrated_db: str
) -> None:
    with _world(settings, JobStatus.SCORED) as state:
        response = state.client.delete(f"/api/jobs/{state.job.id}/shortlist")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "SCORED"
    assert _stored_status(settings, state.job) is JobStatus.SCORED


def test_shortlist_then_un_shortlist_round_trips(
    settings: Settings, migrated_db: str
) -> None:
    with _world(settings, JobStatus.SCORED) as state:
        state.client.post(f"/api/jobs/{state.job.id}/shortlist")
        removed = state.client.delete(f"/api/jobs/{state.job.id}/shortlist")
        again = state.client.post(f"/api/jobs/{state.job.id}/shortlist")

    assert removed.json()["status"] == "SCORED"
    assert again.json()["status"] == "SHORTLISTED"
    assert _stored_status(settings, state.job) is JobStatus.SHORTLISTED


def test_the_new_status_is_visible_to_the_detail_endpoint(
    settings: Settings, migrated_db: str
) -> None:
    with _world(settings, JobStatus.SCORED) as state:
        state.client.post(f"/api/jobs/{state.job.id}/shortlist")
        body = state.client.get(f"/api/jobs/{state.job.id}").json()

    assert body["status"] == "SHORTLISTED"


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "blocked",
    [JobStatus.REJECTED, JobStatus.EXPIRED, JobStatus.WITHDRAWN, JobStatus.APPLIED],
)
def test_shortlisting_a_terminal_job_is_refused_with_the_reason(
    settings: Settings, migrated_db: str, blocked: JobStatus
) -> None:
    with _world(settings, blocked) as state:
        response = state.client.post(f"/api/jobs/{state.job.id}/shortlist")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "job_not_shortlistable"
    assert body["status"] == blocked.value
    # The reason is a code in a stated vocabulary, not prose.
    assert body["reasons"] == [blocked.value.lower()]
    assert blocked.value.lower() in body["detail"]
    assert _stored_status(settings, state.job) is blocked


def test_the_refusal_reason_is_a_job_status_value(
    settings: Settings, migrated_db: str
) -> None:
    """The reason is a `JobStatus`, so a client can render it without a table."""
    with _world(settings, JobStatus.REJECTED) as state:
        response = state.client.post(f"/api/jobs/{state.job.id}/shortlist")

    vocabulary = {status.value.lower() for status in JobStatus}
    assert set(response.json()["reasons"]) <= vocabulary


@pytest.mark.parametrize(
    "blocked", [JobStatus.REJECTED, JobStatus.EXPIRED, JobStatus.WITHDRAWN]
)
def test_a_refused_job_cannot_be_un_shortlisted_either(
    settings: Settings, migrated_db: str, blocked: JobStatus
) -> None:
    with _world(settings, blocked) as state:
        response = state.client.delete(f"/api/jobs/{state.job.id}/shortlist")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == blocked.value
    assert response.json()["shortlisted"] is False
    assert _stored_status(settings, state.job) is blocked


def test_an_unknown_job_id_is_a_404(settings: Settings, migrated_db: str) -> None:
    with _world(settings, JobStatus.SCORED) as state:
        posted = state.client.post(f"/api/jobs/{uuid.uuid4()}/shortlist")
        deleted = state.client.delete(f"/api/jobs/{uuid.uuid4()}/shortlist")

    assert posted.status_code == 404
    assert posted.json()["code"] == "job_not_found"
    assert deleted.status_code == 404
    assert deleted.json()["code"] == "job_not_found"


# ---------------------------------------------------------------------------
# Candidate isolation
# ---------------------------------------------------------------------------


def test_a_foreign_job_can_neither_be_shortlisted_nor_un_shortlisted(
    settings: Settings, migrated_db: str
) -> None:
    with _world(settings, JobStatus.SCORED) as state:
        state.act_as(_candidate())
        posted = state.client.post(f"/api/jobs/{state.job.id}/shortlist")
        deleted = state.client.delete(f"/api/jobs/{state.job.id}/shortlist")

    assert posted.status_code == 404
    assert posted.json()["code"] == "job_not_found"
    assert deleted.status_code == 404
    assert deleted.json()["code"] == "job_not_found"
    assert _stored_status(settings, state.job) is JobStatus.SCORED


def test_a_foreign_job_is_refused_even_while_it_is_shortlisted(
    settings: Settings, migrated_db: str
) -> None:
    """The 404 is the isolation, not the status: a foreign `SHORTLISTED` job
    must be as invisible as a foreign `SCORED` one, or the 404 would leak."""
    with _world(settings, JobStatus.SHORTLISTED) as state:
        state.act_as(_candidate())
        deleted = state.client.delete(f"/api/jobs/{state.job.id}/shortlist")

    assert deleted.status_code == 404
    assert _stored_status(settings, state.job) is JobStatus.SHORTLISTED


def test_a_candidate_cannot_shortlist_through_a_candidate_parameter(
    settings: Settings, migrated_db: str
) -> None:
    with _world(settings, JobStatus.SCORED) as state:
        state.act_as(_candidate())
        response = state.client.post(
            f"/api/jobs/{state.job.id}/shortlist",
            params={"candidate_id": str(state.job.candidate_id)},
        )

    assert response.status_code == 404
    assert _stored_status(settings, state.job) is JobStatus.SCORED
