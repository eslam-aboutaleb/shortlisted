"""Integration tests for the dashboard summary endpoint (spec §39).

What is pinned here is the *meaning* of every stat card, because a
dashboard is the one surface where a plausible-looking number that
counts the wrong rows is worse than no number at all:

* each card declares the exact statuses it counts, in the payload,
  so a reader never has to guess what a card is;
* "needs your input" is a human waiting, not a failure - a `FAILED`
  application is the agent's problem and is counted by neither card,
  and `SUBMISSION_UNCERTAIN` is never counted as applied;
* recommendations are genuinely top-ranked by the stored weighted
  score and exclude everything the candidate has already acted on;
* a count is a count: more rows than fit in one page are still
  counted exactly, never capped at the page size;
* another candidate's rows are invisible - zero, not an error.

The real router runs on the real application factory over a real
Postgres. The router is attached the way `app.py` will attach it,
with the phase-0 scaffold route for the same path removed first, so
these tests exercise the shipped wiring rather than a private mount.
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
from app.interfaces.api.routers import dashboard as dashboard_router

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: The one path this router owns. The phase-0 scaffold declares it with a
#: 501; a test that wants the real endpoint has to remove that route first,
#: because Starlette resolves duplicate paths in registration order and the
#: scaffold is registered inside `create_app`.
OWNED_PATHS = frozenset({f"{API_PREFIX}/dashboard/summary"})

DISCOVERED_AT = datetime(2026, 2, 1, 9, 0, tzinfo=UTC)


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
    matches: tuple[JobMatchRecord, ...] = (),
    applications: tuple[ApplicationRecord, ...] = (),
) -> None:
    """Persist rows in their own engine, in their own loop.

    A fixture cannot reuse the app's engine: `TestClient` owns the loop the
    app runs in, and an async engine's pooled connections belong to the loop
    that opened them.
    """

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
    discovered_at: datetime = DISCOVERED_AT,
) -> JobRecord:
    """One persisted posting, owned by one candidate."""
    normalized = company.strip().lower()
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source=source,
        external_id=f"ext-{uuid.uuid4().hex[:8]}",
        url=f"https://boards.example.test/jobs/{uuid.uuid4().hex[:8]}",
        title=title,
        company=company,
        company_normalized=normalized,
        discovered_at=discovered_at,
        status=status,
        description_text="Build ingestion pipelines in Python and Go.",
        location=locations,
        requirements=("Python", "PostgreSQL"),
    )


def _match(
    candidate: CandidateId,
    job: JobRecord,
    *,
    score: int,
    weighted_score: float,
    is_shortlisted: bool = False,
) -> JobMatchRecord:
    """The stored fit analysis that ranking reads."""
    return JobMatchRecord(
        candidate_id=candidate,
        job_id=job.id,
        score=score,
        weighted_score=weighted_score,
        strengths=("Python",),
        gaps=("Kubernetes",),
        is_shortlisted=is_shortlisted,
        scored_at=DISCOVERED_AT,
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
        submitted_at=DISCOVERED_AT if status is ApplicationStatus.SUBMITTED else None,
        confirmation_evidence={
            "captured_at": DISCOVERED_AT.isoformat(),
            "url": "https://fixture.test/thanks",
            "text": "Synthetic employer receipt",
        }
        if status is ApplicationStatus.SUBMITTED
        else None,
        submission_token=str(uuid.uuid4()),
        created_at=DISCOVERED_AT,
        updated_at=DISCOVERED_AT,
    )


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _api(settings: Settings, candidate: CandidateId) -> Iterator[TestClient]:
    """The dashboard router on the real factory, authenticated as `candidate`."""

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
    app.include_router(dashboard_router.router, prefix=API_PREFIX)

    def _uow() -> SqlAlchemyUnitOfWork:
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[dashboard_router.get_uow] = _uow
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def candidate() -> CandidateId:
    return CandidateId(f"dash-{uuid.uuid4().hex[:12]}")


@pytest.fixture
def api(settings: Settings, candidate: CandidateId) -> Iterator[TestClient]:
    with _api(settings, candidate) as test_client:
        yield test_client


@pytest.fixture
def populated(
    settings: Settings,
    candidate: CandidateId,
) -> dict[str, Any]:
    """One candidate with a full spread of job and application statuses.

    Returns the rows by role so a test can assert against real ids rather
    than against positional indexes of a list it also wrote.
    """
    rows: dict[str, Any] = {"candidate": candidate}

    fresh = [_job(candidate, title="Fresh One"), _job(candidate, title="Fresh Two")]
    normalized = _job(candidate, title="Normalized Role", status=JobStatus.NORMALIZED)
    enriched = _job(candidate, title="Enriched Role", status=JobStatus.ENRICHED)
    scored = _job(candidate, title="Scored Role", status=JobStatus.SCORED)
    shortlisted = _job(
        candidate, title="Shortlisted Role", status=JobStatus.SHORTLISTED
    )
    rejected = _job(candidate, title="Rejected Role", status=JobStatus.REJECTED)
    applied = _job(candidate, title="Applied Role", status=JobStatus.APPLIED)

    jobs = (
        fresh[0],
        fresh[1],
        normalized,
        enriched,
        scored,
        shortlisted,
        rejected,
        applied,
    )
    _store(
        settings,
        jobs=jobs,
        matches=(
            _match(candidate, fresh[0], score=90, weighted_score=0.90),
            _match(candidate, fresh[1], score=80, weighted_score=0.80),
            _match(candidate, normalized, score=70, weighted_score=0.70),
            _match(candidate, enriched, score=65, weighted_score=0.65),
            _match(candidate, scored, score=60, weighted_score=0.60),
            _match(
                candidate,
                shortlisted,
                score=95,
                weighted_score=0.95,
                is_shortlisted=True,
            ),
            _match(candidate, rejected, score=10, weighted_score=0.10),
            _match(candidate, applied, score=96, weighted_score=0.96),
        ),
        applications=(
            _application(
                candidate,
                shortlisted,
                status=ApplicationStatus.READY_FOR_REVIEW,
                idempotency_key="awaiting-review",
            ),
            _application(
                candidate,
                applied,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="confirmed",
            ),
            _application(
                candidate,
                normalized,
                status=ApplicationStatus.BLOCKED,
                idempotency_key="paused-for-an-interrupt",
            ),
            _application(
                candidate,
                fresh[1],
                status=ApplicationStatus.SUBMISSION_UNCERTAIN,
                idempotency_key="clicked-but-unverified",
            ),
            _application(
                candidate,
                fresh[0],
                status=ApplicationStatus.FAILED,
                idempotency_key="attempted-and-failed",
            ),
        ),
    )
    rows.update(
        {
            "fresh": fresh,
            "normalized": normalized,
            "enriched": enriched,
            "scored": scored,
            "shortlisted": shortlisted,
            "rejected": rejected,
            "applied": applied,
        }
    )
    return rows


# ---------------------------------------------------------------------------
# The cards
# ---------------------------------------------------------------------------


def test_the_summary_counts_every_card(
    api: TestClient, populated: dict[str, Any]
) -> None:
    response = api.get("/api/dashboard/summary")
    assert response.status_code == 200, response.text
    body = response.json()
    # new matches: the five postings in DISCOVERED, NORMALIZED, ENRICHED or
    # SCORED - everything the candidate has neither shortlisted nor acted on.
    assert body["new_matches"] == 5
    assert body["shortlisted"] == 1
    assert body["ready_to_apply"] == 1
    assert body["applied"] == 1
    assert body["needs_your_input"] == 2


def test_the_cards_declare_the_statuses_they_count(
    api: TestClient, populated: dict[str, Any]
) -> None:
    body = api.get("/api/dashboard/summary").json()
    statuses = body["card_statuses"]
    assert set(statuses["new_matches"]) == {
        "DISCOVERED",
        "NORMALIZED",
        "ENRICHED",
        "SCORED",
    }
    assert statuses["shortlisted"] == ["SHORTLISTED"]
    assert statuses["ready_to_apply"] == ["READY_FOR_REVIEW"]
    assert statuses["applied"] == ["SUBMITTED"]
    assert set(statuses["needs_your_input"]) == {
        "BLOCKED",
        "SUBMISSION_UNCERTAIN",
        "DRY_RUN_COMPLETED",
    }


def test_a_failed_application_is_neither_applied_nor_your_input(
    api: TestClient, populated: dict[str, Any]
) -> None:
    # The candidate has exactly one FAILED application (on `fresh[0]`) and it
    # must move no card: not "applied", and not "needs your input" either -
    # a failed run is the agent's to retry, not a question for the human.
    body = api.get("/api/dashboard/summary").json()
    assert body["applied"] == 1
    assert body["needs_your_input"] == 2
    assert "FAILED" not in body["card_statuses"]["needs_your_input"]
    assert "FAILED" not in body["card_statuses"]["applied"]


def test_an_uncertain_submission_needs_the_candidate_not_the_applied_card(
    api: TestClient, populated: dict[str, Any]
) -> None:
    # `SUBMISSION_UNCERTAIN` means the vendor's confirmation was never
    # verified. Counting it as applied would assert a submission that is not
    # known to have happened; ignoring it would hide a row the candidate has
    # to resolve by hand.
    body = api.get("/api/dashboard/summary").json()
    assert body["applied"] == 1
    assert body["needs_your_input"] == 2


def test_an_awaiting_review_application_is_ready_not_your_input(
    api: TestClient, populated: dict[str, Any]
) -> None:
    # The two cards partition the applications that are waiting on a human:
    # a review the candidate must approve, or an interrupt they must clear.
    body = api.get("/api/dashboard/summary").json()
    assert body["ready_to_apply"] == 1
    assert body["needs_your_input"] == 2


def test_a_dry_run_needs_the_candidate_before_it_can_be_real(
    settings: Settings,
    candidate: CandidateId,
    api: TestClient,
) -> None:
    # A dry run stopped exactly where the candidate would decide, and it is
    # one retry away from the real run - so it waits on them. It is not
    # "ready to apply" (nothing may be submitted from it) and not "applied"
    # (nothing was), and a card that ignored it would leave the rehearsal
    # invisible.
    job = _job(candidate, title="Dry Run Role")
    _store(
        settings,
        jobs=(job,),
        applications=(
            _application(
                candidate,
                job,
                status=ApplicationStatus.DRY_RUN_COMPLETED,
                idempotency_key="rehearsed-never-submitted",
            ),
        ),
    )
    body = api.get("/api/dashboard/summary").json()
    assert body["needs_your_input"] == 1
    assert body["ready_to_apply"] == 0
    assert body["applied"] == 0
    assert "DRY_RUN_COMPLETED" in body["card_statuses"]["needs_your_input"]


# ---------------------------------------------------------------------------
# Recommendations
# ---------------------------------------------------------------------------


def test_recommendations_are_top_ranked_by_the_stored_weighted_score(
    api: TestClient, populated: dict[str, Any]
) -> None:
    body = api.get("/api/dashboard/summary").json()
    ranked = [(row["job_id"], row["weighted_score"]) for row in body["recommendations"]]
    assert [score for _, score in ranked] == sorted(
        (score for _, score in ranked), reverse=True
    )
    assert str(populated["fresh"][0].id) in dict(ranked)


def test_recommendations_exclude_every_posting_the_candidate_acted_on(
    api: TestClient, populated: dict[str, Any]
) -> None:
    body = api.get("/api/dashboard/summary").json()
    recommended = {row["job_id"] for row in body["recommendations"]}
    assert str(populated["shortlisted"].id) not in recommended
    assert str(populated["applied"].id) not in recommended
    assert str(populated["rejected"].id) not in recommended


def test_a_posting_without_a_stored_analysis_is_never_recommended(
    settings: Settings, candidate: CandidateId, api: TestClient
) -> None:
    unscored = _job(candidate, title="Never Scored")
    _store(settings, jobs=(unscored,))
    body = api.get("/api/dashboard/summary").json()
    assert body["recommendations"] == []


def test_recommendations_honour_a_smaller_limit(
    api: TestClient, populated: dict[str, Any]
) -> None:
    body = api.get("/api/dashboard/summary?limit=2").json()
    assert len(body["recommendations"]) == 2


def test_a_candidate_with_nothing_gets_zeroes_not_an_error(api: TestClient) -> None:
    response = api.get("/api/dashboard/summary")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["new_matches"] == 0
    assert body["shortlisted"] == 0
    assert body["ready_to_apply"] == 0
    assert body["applied"] == 0
    assert body["needs_your_input"] == 0
    assert body["recommendations"] == []


# ---------------------------------------------------------------------------
# A count is a count
# ---------------------------------------------------------------------------


def test_a_count_is_not_capped_at_the_page_size(
    settings: Settings,
    candidate: CandidateId,
    api: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The exact number of rows, proven with a page size far smaller than the
    # row count. A count that stopped at the page boundary would report 2.
    monkeypatch.setattr(dashboard_router, "COUNT_PAGE_SIZE", 2)
    jobs = tuple(_job(candidate, title=f"Row {index}") for index in range(7))
    _store(
        settings,
        jobs=jobs,
        applications=(
            _application(
                candidate,
                jobs[0],
                status=ApplicationStatus.READY_FOR_REVIEW,
                idempotency_key="one-of-many",
            ),
        ),
    )
    body = api.get("/api/dashboard/summary").json()
    assert body["new_matches"] == 7
    assert body["ready_to_apply"] == 1


# ---------------------------------------------------------------------------
# Candidate isolation
# ---------------------------------------------------------------------------


def test_another_candidate_never_appears_in_the_summary(
    settings: Settings, candidate: CandidateId
) -> None:
    other = CandidateId(f"dash-other-{uuid.uuid4().hex[:12]}")
    theirs = _job(other, title="Someone Else's Role")
    theirs_shortlisted = _job(
        other, title="Theirs Shortlisted", status=JobStatus.SHORTLISTED
    )
    _store(
        settings,
        jobs=(theirs, theirs_shortlisted),
        matches=(
            _match(other, theirs, score=99, weighted_score=0.99),
            _match(
                other,
                theirs_shortlisted,
                score=98,
                weighted_score=0.98,
                is_shortlisted=True,
            ),
        ),
        applications=(
            _application(
                other,
                theirs_shortlisted,
                status=ApplicationStatus.SUBMITTED,
                idempotency_key="theirs",
            ),
        ),
    )

    with _api(settings, candidate) as api:
        response = api.get("/api/dashboard/summary")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["new_matches"] == 0
        assert body["shortlisted"] == 0
        assert body["applied"] == 0
        assert body["needs_your_input"] == 0
        assert body["recommendations"] == []
        assert str(theirs.id) not in response.text

    # And the other candidate sees only their own rows: their counts come
    # back, and `theirs` is recommended because it is a match they have not
    # shortlisted yet, while `theirs_shortlisted` is excluded as acted-on.
    with _api(settings, other) as api:
        response = api.get("/api/dashboard/summary")
        body = response.json()
        assert body["new_matches"] == 1
        assert body["shortlisted"] == 1
        assert body["applied"] == 1
        assert [r["job_id"] for r in body["recommendations"]] == [str(theirs.id)]
        assert str(theirs_shortlisted.id) not in response.text


def test_the_summary_requires_authentication(
    settings: Settings, candidate: CandidateId
) -> None:
    with _api(settings, candidate) as api:
        api.app.state.auth = _RefuseEverything()
        response = api.get("/api/dashboard/summary")
        assert response.status_code != 200
        assert "counts" not in response.text


class _RefuseEverything:
    """An auth provider that authenticates nobody."""

    async def authenticate(self, headers: dict[str, str]) -> None:
        return None
