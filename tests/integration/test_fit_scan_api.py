"""Recommended jobs from an explicit scan, judged by the host agent.

The dashboard used to recommend only what a model had scored, so a deployment
with no model key discovered thousands of postings and recommended none of
them. The model-free path is a request: the candidate presses "Start scan" (or
runs `/recommend` in the agent that hosts this plugin), the host agent reads a
batch of their unjudged postings and sends verdicts back.

What these tests pin, on a real Postgres through the real routers:

* a scan request is recorded once, not duplicated by a second press;
* the dashboard publishes the request, so an empty list can say it is waiting
  rather than looking like nothing was ever asked;
* the host agent's verdicts become the recommended list, labelled
  `host_agent` - never presented as a model fit score;
* the scan is marked answered with the number of postings actually judged,
  which is not a claim that the whole shortlist was judged.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.application.capabilities.external import ExternalDispatcher
from app.config.settings import Settings
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import JobStatus
from app.domain.ports import JobRecord
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.models import FitScan as FitScanModel
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.app import API_PREFIX, create_app
from app.interfaces.api.routers import dashboard as dashboard_router
from app.interfaces.api.routers import fit_scans as fit_scans_router
from app.interfaces.api.routers.mcp_facade import _fit_handlers

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: The dashboard path the phase-0 scaffold also declares; the real router has
#: to replace it rather than be shadowed by it.
OWNED_PATHS = frozenset({f"{API_PREFIX}/dashboard/summary"})

DISCOVERED_AT = datetime(2026, 2, 1, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, as the schema tests do."""
    backend = Path(__file__).resolve().parents[2] / "backend"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=backend,
        capture_output=True,
        text=True,
        env={**os.environ, "APP_ENVIRONMENT": "test"},
    )
    assert result.returncode == 0, f"alembic upgrade failed:\n{result.stderr[-2000:]}"
    yield settings.database.url


def _job(candidate: CandidateId, *, title: str) -> JobRecord:
    """One persisted posting the candidate has not acted on."""
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source="greenhouse",
        external_id=f"ext-{uuid.uuid4().hex[:8]}",
        url=f"https://boards.example.test/jobs/{uuid.uuid4().hex[:8]}",
        title=title,
        company="Example Labs",
        company_normalized="example labs",
        discovered_at=DISCOVERED_AT,
        status=JobStatus.DISCOVERED,
        description_text="Build retrieval pipelines with Python and LangGraph.",
        location=("Cairo, Egypt",),
        requirements=("Python", "LangGraph"),
    )


def _store(settings: Settings, jobs: tuple[JobRecord, ...]) -> None:
    """Persist the postings in their own engine, in their own loop.

    A `TestClient` owns the loop the app runs in, so a sync test seeds through
    a second engine of its own rather than reaching into the app's.
    """

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            await _seed(engine, jobs)
        finally:
            await engine.dispose()

    asyncio.run(_run())


async def _seed(engine: AsyncEngine, jobs: tuple[JobRecord, ...]) -> None:
    """Persist the postings on an engine the caller already owns."""
    async with SqlAlchemyUnitOfWork(engine=engine) as uow:
        for record in jobs:
            await uow.repositories.jobs.add(record)
        await uow.commit()


@contextlib.contextmanager
def _api(settings: Settings, candidate: CandidateId) -> Iterator[TestClient]:
    """The real app, authenticated as `candidate`."""

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            engine = getattr(app.state, "test_engine", None)
            if engine is not None:
                await engine.dispose()

    app = create_app(
        settings,
        auth_provider=LocalSingleUserAuth(candidate_id=str(candidate)),
        lifespan=_lifespan,
    )
    app.router.routes = [
        route for route in app.router.routes if getattr(route, "path", "") not in OWNED_PATHS
    ]
    app.include_router(dashboard_router.router, prefix=API_PREFIX)

    def _uow() -> SqlAlchemyUnitOfWork:
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[dashboard_router.get_uow] = _uow
    app.dependency_overrides[fit_scans_router.get_uow] = _uow
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def candidate() -> CandidateId:
    return CandidateId(f"scan-{uuid.uuid4().hex[:12]}")


class TestScanRequest:
    def test_a_press_is_recorded_once_and_not_duplicated(
        self, settings: Settings, candidate: CandidateId, migrated_db: str
    ) -> None:
        with _api(settings, candidate) as client:
            first = client.post(f"{API_PREFIX}/fit-scans")
            second = client.post(f"{API_PREFIX}/fit-scans")
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert first.json()["status"] == "REQUESTED"
        # Pressing the button twice asks the same question: one request, so
        # the host agent is not told there is twice as much to do.
        assert first.json()["scan_id"] == second.json()["scan_id"]
        assert first.json()["jobs_reviewed"] == 0

    def test_the_dashboard_publishes_the_waiting_request(
        self, settings: Settings, candidate: CandidateId, migrated_db: str
    ) -> None:
        _store(settings, (_job(candidate, title="AI Engineer"),))
        with _api(settings, candidate) as client:
            assert client.get(f"{API_PREFIX}/dashboard/summary").json()["fit_scan"] is None
            client.post(f"{API_PREFIX}/fit-scans")
            summary = client.get(f"{API_PREFIX}/dashboard/summary").json()
        assert summary["fit_scan"]["status"] == "REQUESTED"
        # Nothing has been judged, so nothing is recommended - and the payload
        # says which of those two facts it is.
        assert summary["recommendations"] == []
        assert summary["recommended_by"] is None

    def test_a_scan_with_no_candidate_never_asked_reports_nothing(
        self, settings: Settings, candidate: CandidateId, migrated_db: str
    ) -> None:
        with _api(settings, candidate) as client:
            latest = client.get(f"{API_PREFIX}/fit-scans/latest")
        assert latest.status_code == 200
        assert latest.json() is None


class TestHostJudgedRecommendations:
    async def test_the_host_agent_judges_a_batch_and_the_list_says_who_judged_it(
        self, settings: Settings, candidate: CandidateId, migrated_db: str
    ) -> None:
        jobs = (
            _job(candidate, title="AI Engineer"),
            _job(candidate, title="Data Engineer"),
        )
        engine = build_engine(settings)
        await _seed(engine, jobs)

        def factory() -> SqlAlchemyUnitOfWork:
            return SqlAlchemyUnitOfWork(engine=engine)

        request = SimpleNamespace(
            app=SimpleNamespace(dependency_overrides={}, state=SimpleNamespace()),
        )
        request.app.dependency_overrides[fit_scans_router.get_uow] = factory
        principal = SimpleNamespace(candidate_id=candidate)
        dispatcher = ExternalDispatcher(
            granted_scopes=lambda: ["jobs:read", "discovery:write"],
            handlers=_fit_handlers(request=request, principal=principal),  # type: ignore[arg-type]
        )
        try:
            # The candidate presses "Start scan": the request row the host
            # agent's answer will settle.
            async with factory() as uow:
                uow.session.add(
                    FitScanModel(
                        candidate_id=str(candidate),
                        status="REQUESTED",
                        jobs_requested=20,
                        jobs_reviewed=0,
                        requested_at=datetime.now(UTC),
                    )
                )
                await uow.commit()

            task = await dispatcher.call("get_fit_task", {})
            assert task["status"] == "succeeded", task
            postings = task["data"]["postings"]
            assert {posting["title"] for posting in postings} == {"AI Engineer", "Data Engineer"}

            judged = await dispatcher.call(
                "submit_fit",
                {
                    "verdicts": [
                        {"job_id": postings[0]["job_id"], "score": 82, "strengths": ["Python"]},
                        {"job_id": postings[1]["job_id"], "score": 41, "gaps": ["No LangGraph"]},
                    ]
                },
            )
            assert judged["status"] == "succeeded", judged
            assert judged["data"]["evaluated_by"] == "host_agent"

            async with factory() as uow:
                row = (
                    await uow.session.execute(
                        select(FitScanModel).where(FitScanModel.candidate_id == str(candidate))
                    )
                ).scalar_one()
                # Read inside the session: the row's attributes expire when it
                # closes, and a scan's state is exactly what this asserts.
                scan = {
                    "status": row.status,
                    "jobs_reviewed": row.jobs_reviewed,
                    "answered_at": row.answered_at,
                }
                stored = await uow.repositories.job_matches.list_for_candidate(
                    candidate_id=candidate, limit=10
                )
            assert scan["status"] == "ANSWERED"
            assert scan["jobs_reviewed"] == 2
            assert scan["answered_at"] is not None
            # The ranking's own ordering: the higher host score first.
            assert [match.score for match in stored] == [82, 41]
            assert {match.model_version for match in stored} == {"host_agent"}
        finally:
            await engine.dispose()

    async def test_a_verdict_for_another_candidates_posting_is_refused(
        self, settings: Settings, candidate: CandidateId, migrated_db: str
    ) -> None:
        other = CandidateId(f"other-{uuid.uuid4().hex[:8]}")
        foreign = _job(other, title="Someone Else's Role")
        engine = build_engine(settings)
        await _seed(engine, (foreign,))

        def factory() -> SqlAlchemyUnitOfWork:
            return SqlAlchemyUnitOfWork(engine=engine)

        request = SimpleNamespace(
            app=SimpleNamespace(dependency_overrides={}, state=SimpleNamespace()),
        )
        request.app.dependency_overrides[fit_scans_router.get_uow] = factory
        dispatcher = ExternalDispatcher(
            granted_scopes=lambda: ["jobs:read", "discovery:write"],
            handlers=_fit_handlers(  # type: ignore[arg-type]
                request=request, principal=SimpleNamespace(candidate_id=candidate)
            ),
        )
        try:
            refused = await dispatcher.call(
                "submit_fit", {"verdicts": [{"job_id": str(foreign.id), "score": 90}]}
            )
            assert refused["status"] == "failed"
            assert refused["error"]["code"] == "invalid_arguments"
        finally:
            await engine.dispose()


def test_the_catalog_offers_both_steps_without_a_model_key() -> None:
    """The pair is in the catalog, so a host agent can discover it."""
    from app.application.capabilities.external import CATALOG

    by_name = {tool.name: tool for tool in CATALOG}
    assert by_name["get_fit_task"].required_scope == "jobs:read"
    assert by_name["submit_fit"].required_scope == "discovery:write"
    assert (
        "score"
        in by_name["submit_fit"].input_schema["properties"]["verdicts"]["items"]["properties"]
    )
