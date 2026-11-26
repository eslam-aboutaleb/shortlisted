"""Integration tests for the analytics funnel skeleton (spec §55).

This endpoint ships the funnel *shape* the dashboard needs, not the
analytics product: response rates and interview rates over time are a
later addition. What is pinned here is that every number is a real row count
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
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.common.text_norm import JobStatus
from app.domain.job.salary import SalaryInfo
from app.domain.matching.ports import JobMatchRecord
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

#: The paths this router owns; see the note in the dashboard test.
OWNED_PATHS = frozenset(
    {
        f"{API_PREFIX}/analytics/funnel",
        f"{API_PREFIX}/analytics/responses",
    }
)

DISCOVERED_AT = datetime(2026, 2, 1, 9, 0, tzinfo=UTC)

#: The stage names the funnel reports, in pipeline order.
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
    matches: tuple[JobMatchRecord, ...] = (),
) -> None:
    """Persist rows in their own engine, in their own loop."""

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                for record in jobs:
                    await uow.repositories.jobs.add(record)
                for record in matches:
                    await uow.repositories.job_matches.upsert(record)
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
    created_at: datetime = DISCOVERED_AT,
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
        submitted_at=created_at if status is ApplicationStatus.SUBMITTED else None,
        confirmation_evidence={
            "captured_at": created_at.isoformat(),
            "url": "https://fixture.test/thanks",
            "text": "Synthetic employer receipt",
        }
        if status is ApplicationStatus.SUBMITTED
        else None,
        submission_token=str(uuid.uuid4()),
        created_at=created_at,
        updated_at=created_at,
    )


def _match(
    candidate: CandidateId,
    job: JobRecord,
    *,
    score: int,
    weighted: float = 0.0,
) -> JobMatchRecord:
    """One stored fit analysis for a posting."""
    return JobMatchRecord(
        candidate_id=candidate,
        job_id=job.id,
        score=score,
        weighted_score=weighted or score / 100.0,
        scored_at=DISCOVERED_AT,
    )


def _salaried_job(
    candidate: CandidateId,
    *,
    title: str = "Salaried Role",
    currency: str = "EGP",
    annual_min: str,
    annual_max: str,
    status: JobStatus = JobStatus.SHORTLISTED,
) -> JobRecord:
    """A posting that stated a base salary, already normalized to annual.

    Built through `SalaryInfo.to_dict`/`from_dict` on purpose: that pair is
    what persistence stores and reads back, so the test cannot accidentally
    assert on a shape the round trip would not produce.
    """
    job = _job(candidate, title=title, status=status)
    payload = {
        "original": {
            "min": {"amount": annual_min, "currency": currency},
            "max": {"amount": annual_max, "currency": currency},
            "currency": currency,
            "period": "YEAR",
            "raw_text": f"{annual_min}-{annual_max} {currency} per year",
        },
        "normalized": {
            "annual": {
                "min": {"amount": annual_min, "currency": currency},
                "max": {"amount": annual_max, "currency": currency},
            },
            "monthly": None,
        },
        "converted": {"egp": None, "usd": None},
        "bonus": None,
        "equity_raw": None,
        "state": "SALARY_KNOWN",
    }
    salary = SalaryInfo.from_dict(payload)
    return replace(
        job,
        salary=salary,
        salary_min=annual_min,
        salary_max=annual_max,
        salary_currency=currency,
        salary_period="YEAR",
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
        route
        for route in app.router.routes
        if getattr(route, "path", "") not in OWNED_PATHS
    ]
    # `create_app` already includes `analytics.router`, so it is *not*
    # re-included here: a second include of the same router registers every
    # route twice, which FastAPI reports as a duplicate operation id the first
    # time anything asks for the OpenAPI document. The owned paths are dropped
    # above so a leftover scaffold cannot answer before the real route; the
    # OpenAPI tag assertion below is what proves the scaffold is gone rather
    # than shadowed.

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
    shortlisted = _job(
        candidate, title="Shortlisted Role", status=JobStatus.SHORTLISTED
    )
    far = _job(
        candidate,
        title="Data Engineer",
        company="Other Co",
        source="lever",
        locations=("Remote",),
        status=JobStatus.SHORTLISTED,
    )
    await_review = _job(
        candidate, title="Awaiting Review", status=JobStatus.SHORTLISTED
    )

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


def test_each_measured_stage_counts_real_rows(
    api: TestClient, populated: dict[str, Any]
) -> None:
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


def test_the_role_grouping_is_the_posting_title(
    api: TestClient, populated: dict[str, Any]
) -> None:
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
        _job(candidate, title=f"Role {index}", company=f"Company {index}")
        for index in range(4)
    )
    _store(
        settings,
        jobs=jobs,
        applications=tuple(
            _application(
                candidate,
                job,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key=f"k{index}",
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


def test_a_top_n_limit_is_clamped_not_rejected(
    api: TestClient, populated: dict[str, Any]
) -> None:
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
    theirs = _job(
        other, title="Someone Else's Role", company="Their Company", source="theirboard"
    )
    _store(
        settings,
        jobs=(theirs,),
        applications=(
            _application(
                other,
                theirs,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="theirs",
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
        assert _dimension(body, "company")["groups"] == [
            {"key": "their company", "count": 1}
        ]


# ---------------------------------------------------------------------------
# Response, interview and outcome analytics (spec §55)
# ---------------------------------------------------------------------------

#: Two applications two weeks after `DISCOVERED_AT`, so the timeline has more
#: than one bucket to prove it buckets at all.
LATER = DISCOVERED_AT + timedelta(weeks=2)


@pytest.fixture
def outcomes(settings: Settings, candidate: CandidateId) -> dict[str, Any]:
    """One candidate with a submitted, a rejected and a pending application."""
    submitted = _job(candidate, title="Submitted Role", status=JobStatus.SHORTLISTED)
    rejected = _job(candidate, title="Rejected Role", status=JobStatus.SHORTLISTED)
    pending = _job(candidate, title="Pending Role", status=JobStatus.SHORTLISTED)
    far_away = _job(candidate, title="Later Role", status=JobStatus.SHORTLISTED)
    _store(
        settings,
        jobs=(submitted, rejected, pending, far_away),
        applications=(
            _application(
                candidate,
                submitted,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="sub",
            ),
            _application(
                candidate,
                rejected,
                status=ApplicationStatus.REJECTED,
                idempotency_key="rej",
            ),
            _application(
                candidate,
                pending,
                status=ApplicationStatus.READY_FOR_REVIEW,
                idempotency_key="pend",
            ),
            _application(
                candidate,
                far_away,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="later",
                created_at=LATER,
            ),
        ),
        matches=(
            _match(candidate, submitted, score=80),
            _match(candidate, rejected, score=40),
        ),
    )
    return {"candidate": candidate}


def _responses(api: TestClient) -> dict[str, Any]:
    """The response-analytics payload, asserting the call itself succeeded."""
    response = api.get("/api/analytics/responses")
    assert response.status_code == 200, response.text
    return response.json()


def test_the_response_analytics_route_is_real_not_a_501(api: TestClient) -> None:
    # `/api/analytics/responses` was declared up front as a scaffold so the
    # frontend client would compile. The real router replaces it, and the
    # OpenAPI document is the contract: the path must leave the `scaffold` tag
    # or the replacement is shadowed rather than done.
    spec = api.get("/openapi.json").json()
    tags = [
        tag
        for operation in spec["paths"]["/api/analytics/responses"].values()
        for tag in operation.get("tags", [])
    ]
    assert "scaffold" not in tags, tags


def test_every_outcome_count_says_whether_it_is_measured(api: TestClient) -> None:
    outcomes_ = _responses(api)["outcomes"]
    assert set(outcomes_) == {
        "applications",
        "responses",
        "interviews",
        "rejections",
        "offers",
    }
    for key, measured in outcomes_.items():
        if measured["supported"]:
            assert isinstance(measured["count"], int), key
        else:
            assert measured["count"] is None, key
            assert measured["note"], key


def test_applications_and_rejections_are_counted(
    api: TestClient, outcomes: dict[str, Any]
) -> None:
    counted = _responses(api)["outcomes"]
    assert counted["applications"]["count"] == 4
    assert counted["applications"]["supported"] is True
    assert counted["rejections"] == {
        "key": "rejections",
        "count": 1,
        "supported": True,
        "statuses": ["REJECTED"],
        "note": None,
    }


def test_interviews_and_offers_are_unmeasurable_rather_than_zero(
    api: TestClient, outcomes: dict[str, Any]
) -> None:
    # `ApplicationStatus` has no INTERVIEWED and no OFFER member, and no column
    # records what an employer replied. There is therefore no row set to count,
    # and `0` would claim a measurement that was never taken. `REJECTED` is the
    # only reply-shaped status the machine can express, and it is a rejection -
    # counting it as "a response" would be inventing the other half.
    counted = _responses(api)["outcomes"]
    for key in ("responses", "interviews", "offers"):
        assert counted[key]["count"] is None, key
        assert counted[key]["supported"] is False, key
        assert "REJECTED" not in counted[key]["statuses"], key


def test_the_response_and_interview_rates_are_null_and_say_why(
    api: TestClient, outcomes: dict[str, Any]
) -> None:
    rates = {rate["name"]: rate for rate in _responses(api)["rates"]}
    assert {"response_rate", "interview_rate", "rejection_rate"} <= set(rates)
    for name in ("response_rate", "interview_rate"):
        assert rates[name]["value"] is None, name
        assert rates[name]["supported"] is False, name
        assert rates[name]["note"], name


def test_the_rejection_rate_is_measured_against_submitted_only(
    api: TestClient, outcomes: dict[str, Any]
) -> None:
    # Two submitted, one rejected: the denominator is what was actually sent,
    # not every application row, so a pending review cannot deflate the rate.
    rate = {rate["name"]: rate for rate in _responses(api)["rates"]}["rejection_rate"]
    assert rate["supported"] is True
    assert rate["numerator"] == 1
    assert rate["denominator"] == 2
    assert rate["value"] == 0.5


def test_a_candidate_who_submitted_nothing_has_no_rejection_rate(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    # Zero submissions is not a zero rejection rate: nothing was sent, so the
    # ratio is undefined and says so rather than dividing by zero or claiming 0.
    job = _job(candidate, status=JobStatus.SHORTLISTED)
    _store(
        settings,
        jobs=(job,),
        applications=(
            _application(
                candidate,
                job,
                status=ApplicationStatus.READY_FOR_REVIEW,
                idempotency_key="a",
            ),
        ),
    )
    rate = {rate["name"]: rate for rate in _responses(api)["rates"]}["rejection_rate"]
    assert rate["denominator"] == 0
    assert rate["value"] is None
    assert rate["supported"] is True
    assert rate["note"]


def test_the_average_fit_score_is_over_scored_postings_only(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    scored = _job(candidate, title="Scored", status=JobStatus.SHORTLISTED)
    unscored = _job(candidate, title="Unscored", status=JobStatus.SHORTLISTED)
    _store(
        settings,
        jobs=(scored, unscored),
        matches=(
            _match(candidate, scored, score=80),
            _match(candidate, unscored, score=40),
        ),
        applications=(
            _application(
                candidate,
                scored,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="a",
            ),
            _application(
                candidate,
                unscored,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="b",
            ),
            # An application to a posting nothing scored must not drag the mean
            # down to 40 and be read as "the candidate scores 40 here".
            _application(
                candidate,
                scored,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="c",
            ),
        ),
    )
    body = _responses(api)["average_fit_score"]
    assert body["column"] == "job_matches.score"
    assert body["sample_size"] == 2
    assert body["value"] == 60.0
    assert body["supported"] is True


def test_an_unscored_candidate_has_no_average_fit_score_not_a_zero(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    job = _job(candidate, status=JobStatus.SHORTLISTED)
    _store(
        settings,
        jobs=(job,),
        applications=(
            _application(
                candidate, job, status=ApplicationStatus.SUBMITTED, idempotency_key="a"
            ),
        ),
    )
    body = _responses(api)["average_fit_score"]
    assert body["sample_size"] == 0
    assert body["value"] is None
    assert body["supported"] is True
    assert body["note"]


def test_the_average_salary_is_grouped_by_currency_and_never_converted(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    # Averaging across currencies needs a rate, and a rate nobody looked up is
    # exactly the invention the spec forbids. So the average is per currency.
    egp_low = _salaried_job(
        candidate, title="EGP Low", annual_min="120000", annual_max="120000"
    )
    egp_high = _salaried_job(
        candidate, title="EGP High", annual_min="180000", annual_max="180000"
    )
    usd = _salaried_job(
        candidate,
        title="USD Role",
        currency="USD",
        annual_min="60000",
        annual_max="60000",
    )
    quiet = _job(candidate, title="No Salary", status=JobStatus.SHORTLISTED)
    jobs = (egp_low, egp_high, usd, quiet)
    _store(
        settings,
        jobs=jobs,
        applications=tuple(
            _application(
                candidate,
                job,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key=f"k{index}",
            )
            for index, job in enumerate(jobs)
        ),
    )
    body = _responses(api)["average_salary"]
    assert body["sample_size"] == 3
    averages = {entry["currency"]: entry for entry in body["by_currency"]}
    assert set(averages) == {"EGP", "USD"}
    assert averages["EGP"]["postings"] == 2
    assert averages["EGP"]["average_min_annual"] == "150000.00"
    assert averages["USD"]["average_min_annual"] == "60000.00"


def test_a_posting_with_no_salary_is_excluded_from_the_average(
    api: TestClient, outcomes: dict[str, Any]
) -> None:
    # None of the four postings in the `outcomes` fixture stated a salary, so
    # the average is absent rather than 0 - a zero here would read as "the
    # market pays nothing".
    body = _responses(api)["average_salary"]
    assert body["sample_size"] == 0
    assert body["by_currency"] == []
    assert body["note"]


def test_the_timeline_buckets_by_week_and_keeps_the_unmeasurable_rates_null(
    api: TestClient, outcomes: dict[str, Any]
) -> None:
    timeline = _responses(api)["timeline"]
    assert len(timeline) == 2
    first, second = timeline
    assert first["week"] != second["week"]
    assert first["applications"] == 3
    assert first["rejections"] == 1
    assert second["applications"] == 1
    assert second["rejections"] == 0
    # The first week holds one submission and one rejection, so its rate is
    # 1/1. The second holds a submission and no rejection, so its denominator
    # is 1 and its numerator 0 - a real zero over a real denominator, which
    # is the only kind of zero a rate is allowed to carry.
    assert first["rejection_rate"] == 1.0
    assert second["rejection_rate"] == 0.0
    for bucket in timeline:
        assert bucket["response_rate"] is None
        assert bucket["interview_rate"] is None
        assert "response_rate" in bucket["unmeasured_rates"]


def test_the_timeline_is_ordered_oldest_first(
    api: TestClient, outcomes: dict[str, Any]
) -> None:
    weeks = [bucket["week"] for bucket in _responses(api)["timeline"]]
    assert weeks == sorted(weeks)


def test_the_response_analytics_never_counts_another_candidates_rows(
    settings: Settings, candidate: CandidateId
) -> None:
    other = CandidateId(f"analytics-resp-other-{uuid.uuid4().hex[:12]}")
    theirs = _salaried_job(
        other, title="Theirs", annual_min="999999", annual_max="999999"
    )
    _store(
        settings,
        jobs=(theirs,),
        matches=(_match(other, theirs, score=1),),
        applications=(
            _application(
                other,
                theirs,
                status=ApplicationStatus.REJECTED,
                idempotency_key="theirs",
            ),
        ),
    )
    with _api(settings, candidate) as api:
        response = api.get("/api/analytics/responses")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["outcomes"]["applications"]["count"] == 0
        assert body["outcomes"]["rejections"]["count"] == 0
        assert body["average_fit_score"]["sample_size"] == 0
        assert body["average_salary"]["sample_size"] == 0
        assert body["timeline"] == []
        assert "999999" not in response.text
