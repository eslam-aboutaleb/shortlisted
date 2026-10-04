"""Integration tests for the analytics funnel skeleton (spec §55).

This endpoint ships the funnel *shape* the dashboard needs, not the
analytics product: response rates and interview rates over time are
Plan 14. What is pinned here is that every number is a real row count
over the candidate's own data, and that a stage the codebase cannot
measure says so instead of reporting a zero:

* each stage declares the table and the exact statuses it counts;
* `filtered` is reported as unsupported with a `null` count, because
  the discovery pipeline never persists a filtered-out posting - a
  zero there would read as "we looked and found none", which is a lie;
* the job-level and application-level stages are labelled as such, so a
  reader cannot mistake one population for the other;
* grouping by source, company, role and location is derived from the
  columns the tables actually have, and a truncated top-N says so.

The real router runs on the real application factory over a real
Postgres, attached the way `app.py` will attach it with the phase-0
scaffold route for the same path removed first.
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
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.common.text_norm import JobStatus
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    JobRecord,
    OperationMode,
)
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.app import API_PREFIX, create_app
from app.interfaces.api.routers import analytics as analytics_router

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: The one path this router owns; see the note in the dashboard test.
OWNED_PATHS = frozenset({f"{API_PREFIX}/analytics/funnel"})

DISCOVERED_AT = datetime(2026, 2, 1, 9, 0, tzinfo=UTC)

#: The stage names the plan asks for, in pipeline order.
PIPELINE_STAGES = (
    "discovered",
    "normalized",
    "filtered",
    "scored",
    "shortlisted",
    "ready",
    "applied",
)


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, as the schema tests do."""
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


def _store(
    settings: Settings,
    *,
    jobs: tuple[JobRecord, ...] = (),
    applications: tuple[ApplicationRecord, ...] = (),
) -> None:
    """Persist rows in their own engine, in their own loop."""

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                for record in jobs:
                    await uow.repositories.jobs.add(record)
                for record in applications:
                    await uow.repositories.applications.create(record)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Row builders
# ---------------------------------------------------------------------------


def _job(
    candidate: CandidateId,
    *,
    status: JobStatus = JobStatus.DISCOVERED,
    title: str = "Senior Backend Engineer",
    company: str = "Example Labs",
    source: str = "greenhouse",
    locations: tuple[str, ...] = ("Cairo, Egypt",),
) -> JobRecord:
    """One persisted posting, owned by one candidate."""
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source=source,
        external_id=f"ext-{uuid.uuid4().hex[:8]}",
        url=f"https://boards.example.test/jobs/{uuid.uuid4().hex[:8]}",
        title=title,
        company=company,
        company_normalized=company.strip().lower(),
        discovered_at=DISCOVERED_AT,
        description_text="Build ingestion pipelines in Python and Go.",
        location=locations,
        status=status,
    )


def _application(
    candidate: CandidateId,
    job: JobRecord,
    *,
    status: ApplicationStatus,
    idempotency_key: str,
) -> ApplicationRecord:
    """One application row in a chosen lifecycle state."""
    return ApplicationRecord(
        id=ApplicationId(str(uuid.uuid4())),
        candidate_id=candidate,
        job_id=job.id,
        status=status,
        mode=OperationMode.REVIEW_AND_SUBMIT,
        idempotency_key=idempotency_key,
        attempt=1,
        submission_token=str(uuid.uuid4()),
        created_at=DISCOVERED_AT,
        updated_at=DISCOVERED_AT,
    )


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _api(settings: Settings, candidate: CandidateId) -> Iterator[TestClient]:
    """The analytics router on the real factory, authenticated as `candidate`."""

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
    app.include_router(analytics_router.router, prefix=API_PREFIX)

    def _uow() -> SqlAlchemyUnitOfWork:
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[analytics_router.get_uow] = _uow
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def candidate() -> CandidateId:
    return CandidateId(f"analytics-{uuid.uuid4().hex[:12]}")


@pytest.fixture
def api(settings: Settings, candidate: CandidateId) -> Iterator[TestClient]:
    with _api(settings, candidate) as test_client:
        yield test_client


@pytest.fixture
def populated(settings: Settings, candidate: CandidateId) -> dict[str, Any]:
    """One candidate with job statuses across the funnel and three applications."""
    rows: dict[str, Any] = {"candidate": candidate}

    discovered = (
        _job(candidate, title="Discovered Role"),
        _job(candidate, title="Another Discovered Role"),
    )
    normalized = _job(candidate, title="Normalized Role", status=JobStatus.NORMALIZED)
    scored = _job(candidate, title="Scored Role", status=JobStatus.SCORED)
    shortlisted = _job(candidate, title="Shortlisted Role", status=JobStatus.SHORTLISTED)
    far = _job(
        candidate,
        title="Data Engineer",
        company="Other Co",
        source="lever",
        locations=("Remote",),
        status=JobStatus.SHORTLISTED,
    )
    await_review = _job(candidate, title="Awaiting Review", status=JobStatus.SHORTLISTED)

    _store(
        settings,
        jobs=(*discovered, normalized, scored, shortlisted, far, await_review),
        applications=(
            _application(
                candidate,
                shortlisted,
                status=ApplicationStatus.READY_FOR_REVIEW,
                idempotency_key="review-pending",
            ),
            _application(
                candidate,
                far,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="confirmed",
            ),
            _application(
                candidate,
                await_review,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="also-confirmed",
            ),
        ),
    )
    rows.update(
        {
            "discovered": discovered,
            "normalized": normalized,
            "scored": scored,
            "shortlisted": shortlisted,
            "far": far,
        }
    )
    return rows


def _stage(body: dict[str, Any], name: str) -> dict[str, Any]:
    """One funnel stage by name."""
    matches = [stage for stage in body["stages"] if stage["stage"] == name]
    assert len(matches) == 1, f"{name} appears {len(matches)} times"
    return matches[0]


def _dimension(body: dict[str, Any], name: str) -> dict[str, Any]:
    """One grouping by dimension."""
    matches = [group for group in body["applications_by"] if group["dimension"] == name]
    assert len(matches) == 1, f"{name} appears {len(matches)} times"
    return matches[0]


# ---------------------------------------------------------------------------
# The funnel
# ---------------------------------------------------------------------------


def test_the_funnel_reports_every_stage_in_pipeline_order(api: TestClient) -> None:
    body = api.get("/api/analytics/funnel").json()
    assert tuple(stage["stage"] for stage in body["stages"]) == PIPELINE_STAGES


def test_each_measured_stage_counts_real_rows(api: TestClient, populated: dict[str, Any]) -> None:
    body = api.get("/api/analytics/funnel").json()
    assert _stage(body, "discovered")["count"] == 2
    assert _stage(body, "normalized")["count"] == 1
    assert _stage(body, "scored")["count"] == 1
    assert _stage(body, "shortlisted")["count"] == 3
    assert _stage(body, "ready")["count"] == 1
    assert _stage(body, "applied")["count"] == 2


def test_each_stage_declares_its_table_and_statuses(api: TestClient) -> None:
    body = api.get("/api/analytics/funnel").json()
    assert _stage(body, "discovered")["entity"] == "jobs"
    assert _stage(body, "discovered")["statuses"] == ["DISCOVERED"]
    assert _stage(body, "shortlisted")["entity"] == "jobs"
    assert _stage(body, "shortlisted")["statuses"] == ["SHORTLISTED"]
    # `ready` and `applied` are application states, and the payload says so
    # rather than pretending they are more postings.
    assert _stage(body, "ready")["entity"] == "applications"
    assert _stage(body, "ready")["statuses"] == ["READY_FOR_REVIEW"]
    assert _stage(body, "applied")["entity"] == "applications"
    assert _stage(body, "applied")["statuses"] == ["SUBMITTED"]


def test_the_filtered_stage_is_unsupported_rather_than_a_fabricated_zero(
    api: TestClient, populated: dict[str, Any]
) -> None:
    # The discovery pipeline publishes `job.filtered` events and records a
    # `search_runs.jobs_filtered_out` counter, but it never *persists* a
    # filtered-out posting: `jobs` holds only the shortlist. So there is no
    # row set to count, and reporting `0` would claim a measurement that was
    # never made. `count` is `null` and the stage says why.
    stage = _stage(api.get("/api/analytics/funnel").json(), "filtered")
    assert stage["supported"] is False
    assert stage["count"] is None
    assert stage["note"]


def test_an_unsupported_stage_is_never_rendered_as_a_measured_zero(
    api: TestClient, populated: dict[str, Any]
) -> None:
    body = api.get("/api/analytics/funnel").json()
    for stage in body["stages"]:
        if stage["supported"]:
            assert isinstance(stage["count"], int)
        else:
            assert stage["count"] is None


def test_an_uncertain_submission_is_not_counted_as_applied(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    job = _job(candidate, status=JobStatus.SHORTLISTED)
    _store(
        settings,
        jobs=(job,),
        applications=(
            _application(
                candidate,
                job,
                status=ApplicationStatus.SUBMISSION_UNCERTAIN,
                idempotency_key="unverified",
            ),
            _application(
                candidate,
                job,
                status=ApplicationStatus.FAILED,
                idempotency_key="failed",
            ),
        ),
    )
    body = api.get("/api/analytics/funnel").json()
    assert _stage(body, "applied")["count"] == 0
    assert _stage(body, "ready")["count"] == 0


def test_a_count_is_not_capped_at_the_page_size(
    settings: Settings,
    candidate: CandidateId,
    api: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(analytics_router, "COUNT_PAGE_SIZE", 2)
    jobs = tuple(_job(candidate, title=f"Row {index}") for index in range(7))
    _store(settings, jobs=jobs)
    assert _stage(api.get("/api/analytics/funnel").json(), "discovered")["count"] == 7


def test_a_candidate_with_nothing_gets_zeroes_not_an_error(api: TestClient) -> None:
    response = api.get("/api/analytics/funnel")
    assert response.status_code == 200, response.text
    body = response.json()
    assert _stage(body, "discovered")["count"] == 0
    assert _stage(body, "normalized")["count"] == 0
    assert _stage(body, "scored")["count"] == 0
    assert _stage(body, "shortlisted")["count"] == 0
    assert _stage(body, "ready")["count"] == 0
    assert _stage(body, "applied")["count"] == 0
    assert all(group["groups"] == [] for group in body["applications_by"])


# ---------------------------------------------------------------------------
# Groupings
# ---------------------------------------------------------------------------


def test_the_groups_are_the_four_dimensions_the_plan_names(api: TestClient) -> None:
    body = api.get("/api/analytics/funnel").json()
    assert tuple(group["dimension"] for group in body["applications_by"]) == (
        "source",
        "company",
        "role",
        "location",
    )


def test_each_grouping_declares_the_column_it_reads(api: TestClient) -> None:
    body = api.get("/api/analytics/funnel").json()
    columns = {group["dimension"]: group["column"] for group in body["applications_by"]}
    assert columns == {
        "source": "jobs.source",
        "company": "jobs.company_normalized",
        "role": "jobs.title",
        "location": "jobs.locations[0]",
    }


def test_the_groupings_are_counted_over_the_candidate_applications(
    api: TestClient, populated: dict[str, Any]
) -> None:
    body = api.get("/api/analytics/funnel").json()
    assert _dimension(body, "source")["groups"] == [
        {"key": "greenhouse", "count": 2},
        {"key": "lever", "count": 1},
    ]
    assert _dimension(body, "company")["groups"] == [
        {"key": "example labs", "count": 2},
        {"key": "other co", "count": 1},
    ]
    assert _dimension(body, "location")["groups"] == [
        {"key": "Cairo, Egypt", "count": 2},
        {"key": "Remote", "count": 1},
    ]


def test_the_role_grouping_is_the_posting_title(api: TestClient, populated: dict[str, Any]) -> None:
    body = api.get("/api/analytics/funnel").json()
    roles = {group["key"] for group in _dimension(body, "role")["groups"]}
    assert roles == {"Shortlisted Role", "Data Engineer", "Awaiting Review"}


def test_groups_are_ordered_by_count_then_key(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    # Deterministic ordering: the same data must render the same list twice,
    # so a tie on the count is broken on the key rather than left to whatever
    # order the rows came back in.
    jobs = (
        _job(candidate, title="Tied Role", company="Beta Co"),
        _job(candidate, title="Tied Role", company="Alpha Co"),
        _job(candidate, title="Busier Role", company="Zeta Co"),
    )
    _store(
        settings,
        jobs=jobs,
        applications=(
            _application(
                candidate,
                jobs[0],
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="beta",
            ),
            _application(
                candidate,
                jobs[1],
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="alpha",
            ),
            _application(
                candidate,
                jobs[2],
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="zeta-one",
            ),
            _application(
                candidate,
                jobs[2],
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="zeta-two",
            ),
        ),
    )
    body = api.get("/api/analytics/funnel").json()
    companies = [group["key"] for group in _dimension(body, "company")["groups"]]
    assert companies == ["zeta co", "alpha co", "beta co"]


def test_a_top_n_limit_reports_that_it_truncated(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    jobs = tuple(
        _job(candidate, title=f"Role {index}", company=f"Company {index}") for index in range(4)
    )
    _store(
        settings,
        jobs=jobs,
        applications=tuple(
            _application(
                candidate, job, status=ApplicationStatus.SUBMITTED, idempotency_key=f"k{index}"
            )
            for index, job in enumerate(jobs)
        ),
    )
    body = api.get("/api/analytics/funnel?top=2").json()
    companies = _dimension(body, "company")
    assert len(companies["groups"]) == 2
    assert companies["truncated"] is True
    assert body["top"] == 2

    full = api.get("/api/analytics/funnel").json()
    assert len(_dimension(full, "company")["groups"]) == 4
    assert _dimension(full, "company")["truncated"] is False


def test_a_top_n_limit_is_clamped_not_rejected(api: TestClient, populated: dict[str, Any]) -> None:
    response = api.get("/api/analytics/funnel?top=100000")
    assert response.status_code == 200, response.text
    assert response.json()["top"] <= 500


def test_an_application_whose_posting_is_unreadable_is_reported_as_unknown(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    # Defensive, not routine: the candidate's own application may name a
    # posting this candidate cannot read, and the dimension must say so rather
    # than silently dropping the application from every total. `job_id` is a
    # foreign key, so the posting has to exist - "unreadable" is reached the
    # only way the API can produce it, which is by belonging to somebody else.
    theirs = CandidateId(f"analytics-absent-{uuid.uuid4().hex[:12]}")
    job = _job(theirs, title="Doomed Role", company="Doomed Co")
    _store(
        settings,
        jobs=(job,),
        applications=(
            _application(
                candidate,
                job,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="orphan",
            ),
        ),
    )

    body = api.get("/api/analytics/funnel").json()
    assert _stage(body, "applied")["count"] == 1
    assert {"key": "unknown", "count": 1} in _dimension(body, "company")["groups"]


# ---------------------------------------------------------------------------
# Candidate isolation
# ---------------------------------------------------------------------------


def test_another_candidate_never_appears_in_the_funnel(
    settings: Settings, candidate: CandidateId
) -> None:
    other = CandidateId(f"analytics-other-{uuid.uuid4().hex[:12]}")
    theirs = _job(other, title="Someone Else's Role", company="Their Company", source="theirboard")
    _store(
        settings,
        jobs=(theirs,),
        applications=(
            _application(
                other, theirs, status=ApplicationStatus.SUBMITTED, idempotency_key="theirs"
            ),
        ),
    )

    with _api(settings, candidate) as api:
        response = api.get("/api/analytics/funnel")
        assert response.status_code == 200, response.text
        body = response.json()
        for stage in body["stages"]:
            if stage["supported"]:
                assert stage["count"] == 0, stage["stage"]
        assert all(group["groups"] == [] for group in body["applications_by"])
        assert "Their Company" not in response.text
        assert "theirboard" not in response.text

    with _api(settings, other) as api:
        body = api.get("/api/analytics/funnel").json()
        assert _stage(body, "discovered")["count"] == 1
        assert _stage(body, "applied")["count"] == 1
        assert _dimension(body, "company")["groups"] == [{"key": "their company", "count": 1}]
