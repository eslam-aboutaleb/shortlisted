"""Integration tests for the jobs list and detail endpoints (spec §73).

These run the real jobs router on the real application factory over a
real Postgres, so what is pinned here is the endpoint contract the
dashboard and the jobs page depend on rather than a repository's
internals:

* every response is **candidate-scoped by construction** - a job
  belonging to another candidate is a 404, never a 200, so an id is
  not a capability;
* money is never a bare float: a salary arrives as a value object
  with its currency and its cadence, or as an explicit unknown;
* a fit score comes from `job_matches` and is **null when no analysis
  is stored** - never fabricated as zero;
* the listing spans every `JobStatus`, and the cursor resumes at the
  next row with **no overlap and no gap** across the merged result.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.money import Money, SalaryPeriod
from app.domain.common.text_norm import JobStatus
from app.domain.job.salary import SalaryInfo
from app.domain.job.salary_parser import ParsedSalary
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import JobRecord
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import jobs

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: Every instant the fixtures seed, one second apart, so the cursor's
#: `(discovered_at, id)` order is total and readable in a failure.
T0 = datetime(2026, 3, 1, tzinfo=UTC)


def _at(index: int) -> datetime:
    return T0 + timedelta(seconds=index)


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as `test_job_repository.py`: a subprocess, because
    `env.py` calls `asyncio.run()`. Twice, so a revision that is not
    idempotent fails here rather than in the next run.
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


def _salary() -> SalaryInfo:
    """A monthly EGP band, normalised by the domain rather than by hand."""
    return SalaryInfo.from_parsed(
        ParsedSalary(
            min=Money.of("30000", "EGP"),
            max=Money.of("45000", "EGP"),
            currency="EGP",
            period=SalaryPeriod.MONTH,
            raw_text="30,000 - 45,000 EGP per month",
        )
    )


def _job(
    candidate: CandidateId,
    index: int,
    *,
    title: str,
    status: JobStatus = JobStatus.SCORED,
    source: str = "greenhouse",
    with_salary: bool = True,
) -> JobRecord:
    salary = _salary() if with_salary else None
    original = salary.original if salary is not None else None
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source=source,
        external_id=f"ext-{index}-{uuid.uuid4().hex[:8]}",
        url=f"https://boards.example.test/jobs/{index}",
        apply_url=f"https://boards.example.test/jobs/{index}/apply",
        title=title,
        company=f"Company {index}",
        company_normalized=f"company {index}",
        discovered_at=_at(index),
        description_text="Build ingestion pipelines in Python and PostgreSQL.",
        location=("Cairo", "Egypt"),
        remote_type="HYBRID",
        employment_type="FULL_TIME",
        salary=salary,
        salary_min=original.min if original is not None else None,
        salary_max=original.max if original is not None else None,
        salary_currency=original.currency if original is not None else None,
        salary_period=(
            original.period.value
            if original is not None
            else SalaryPeriod.UNKNOWN.value
        ),
        status=status,
        posted_at=_at(index) - timedelta(days=1),
        requirements=("Python", "PostgreSQL"),
        preferred_requirements=("Kubernetes",),
        skills=("python", "postgresql", "async"),
    )


def _match(
    candidate: CandidateId,
    job: JobRecord,
    *,
    score: int,
    weighted: float,
    strengths: tuple[str, ...] = ("Python in production",),
    gaps: tuple[str, ...] = ("No Kubernetes evidence",),
) -> JobMatchRecord:
    """A stored fit analysis, as the ranking layer would have written it."""
    return JobMatchRecord(
        candidate_id=candidate,
        job_id=job.id,
        score=score,
        weighted_score=weighted,
        components={
            "hard_failures": [],
            "required_match": 0.9,
            "preferred_match": 0.4,
            "reasons": [
                "Python is a stated requirement",
                "Hybrid matches the preference",
            ],
            "breakdown": {"skills": 0.8, "simplicity": 0.5},
            "exploration_boost": 0.0,
        },
        strengths=strengths,
        gaps=gaps,
        model_version="test/match",
        prompt_version="job_matching/v1",
        scored_at=_at(0),
    )


def _candidate() -> CandidateId:
    """A unique candidate per test: the shared schema holds every test's rows."""
    return CandidateId(f"jobs-api-{uuid.uuid4().hex[:12]}")


def _seed(
    settings: Settings, records: list[JobRecord], matches: list[JobMatchRecord]
) -> None:
    """Insert jobs and match rows in their own engine, in their own loop.

    A test cannot reuse the app's engine: `TestClient` owns the loop the
    app runs in, and an async engine's pooled connections belong to the loop
    that opened them. This engine is created and disposed in one loop.
    """

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                for record in records:
                    await uow.repositories.jobs.add(record)
                for match in matches:
                    await uow.repositories.job_matches.upsert(match)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


@dataclass(slots=True)
class Harness:
    """One test's world: a candidate, their jobs, and a client."""

    app: FastAPI
    client: TestClient
    candidate: CandidateId
    records: list[JobRecord] = field(default_factory=list)

    def list_jobs(self, **params: Any) -> dict[str, Any]:
        response = self.client.get("/api/jobs", params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def job(self, job_id: str | JobId) -> dict[str, Any]:
        response = self.client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def act_as(self, candidate: CandidateId) -> None:
        self.app.state.auth = LocalSingleUserAuth(candidate_id=str(candidate))


@contextlib.contextmanager
def _world(
    settings: Settings,
    records: list[JobRecord],
    matches: list[JobMatchRecord],
    candidate: CandidateId | None = None,
) -> Iterator[Harness]:
    """The real factory over a real database, with this test's rows in it."""
    owner = candidate if candidate is not None else _candidate()
    state = Harness(
        app=None,  # type: ignore[arg-type]
        client=None,  # type: ignore[arg-type]
        candidate=owner,
        records=records,
    )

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
        auth_provider=LocalSingleUserAuth(candidate_id=str(owner)),
        lifespan=_lifespan,
    )

    def _uow() -> SqlAlchemyUnitOfWork:
        # Built on first use, so the engine and its pool are created inside the
        # loop TestClient runs the app in.
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[jobs.get_uow] = _uow
    state.app = app
    _seed(settings, records, matches)
    with TestClient(app) as client:
        state.client = client
        yield state


# ---------------------------------------------------------------------------
# The listing
# ---------------------------------------------------------------------------


def test_the_list_carries_the_fields_a_job_row_renders(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    scored = _job(candidate, 1, title="Senior Backend Engineer")
    match = _match(candidate, scored, score=86, weighted=0.81)
    with _world(settings, [scored], [match], candidate) as state:
        row = state.list_jobs()["items"][0]

    assert row["id"] == str(scored.id)
    assert row["title"] == "Senior Backend Engineer"
    assert row["company"] == "Company 1"
    assert row["source"] == "greenhouse"
    assert row["status"] == "SCORED"
    assert row["remote_type"] == "HYBRID"
    assert row["employment_type"] == "FULL_TIME"
    assert row["location"] == ["Cairo", "Egypt"]
    assert datetime.fromisoformat(row["posted_at"]) == _at(1) - timedelta(days=1)
    assert datetime.fromisoformat(row["discovered_at"]) == _at(1)
    assert row["url"] == scored.url
    assert row["apply_url"] == scored.apply_url
    assert row["fit_score"] == 86
    assert row["fit_weighted_score"] == pytest.approx(0.81)


def test_a_salary_arrives_as_a_value_object_and_never_a_bare_float(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    paid = _job(candidate, 1, title="Paid Engineer")
    undisclosed = _job(candidate, 2, title="Unpaid Listing", with_salary=False)
    with _world(settings, [paid, undisclosed], [], candidate) as state:
        rows = {row["id"]: row for row in state.list_jobs()["items"]}

    salary = rows[str(paid.id)]["salary"]
    original = salary["original"]
    # The stated figure, in the stated currency, on the stated cadence.
    assert original["currency"] == "EGP"
    assert original["period"] == "MONTH"
    assert original["min"]["currency"] == "EGP"
    assert original["min"]["amount"] == "30000"
    assert original["max"]["amount"] == "45000"
    # An amount is a decimal string, never a JSON float.
    assert isinstance(original["min"]["amount"], str)
    # The cadence is projected, not lost: both projections carry the currency.
    assert salary["normalized"]["annual"]["min"]["currency"] == "EGP"
    assert salary["normalized"]["monthly"]["min"]["currency"] == "EGP"
    assert salary["state"] == "SALARY_KNOWN"

    # A posting that disclosed nothing says so; it is never zero.
    assert rows[str(undisclosed.id)]["salary"] is None


def test_a_job_with_no_stored_analysis_is_listed_with_a_null_score(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    scored = _job(candidate, 1, title="Scored Engineer")
    unscored = _job(
        candidate, 2, title="Unscored Engineer", status=JobStatus.DISCOVERED
    )
    match = _match(candidate, scored, score=70, weighted=0.5)
    with _world(settings, [scored, unscored], [match], candidate) as state:
        rows = {row["id"]: row for row in state.list_jobs()["items"]}

    assert rows[str(scored.id)]["fit_score"] == 70
    # Absent, not zero: nobody analysed this posting, which is a different
    # statement from "it fits badly".
    assert rows[str(unscored.id)]["fit_score"] is None
    assert rows[str(unscored.id)]["fit_weighted_score"] is None
    assert rows[str(unscored.id)]["strengths"] == []
    assert rows[str(unscored.id)]["gaps"] == []


def test_the_list_filters_by_status(settings: Settings, migrated_db: str) -> None:
    candidate = _candidate()
    rejected = _job(candidate, 1, title="Rejected Engineer", status=JobStatus.REJECTED)
    kept = _job(candidate, 2, title="Kept Engineer", status=JobStatus.SHORTLISTED)
    with _world(settings, [rejected, kept], [], candidate) as state:
        rows = state.list_jobs(status="SHORTLISTED")["items"]

    assert [row["id"] for row in rows] == [str(kept.id)]


def test_the_list_filters_by_source(settings: Settings, migrated_db: str) -> None:
    candidate = _candidate()
    lever = _job(candidate, 1, title="Lever Engineer", source="lever")
    greenhouse = _job(candidate, 2, title="Greenhouse Engineer", source="greenhouse")
    with _world(settings, [lever, greenhouse], [], candidate) as state:
        rows = state.list_jobs(source="lever")["items"]

    assert [row["id"] for row in rows] == [str(lever.id)]


def test_the_list_searches_title_and_company(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    python = _job(candidate, 1, title="Python Engineer")
    unrelated = _job(candidate, 2, title="Warehouse Picker")
    with _world(settings, [python, unrelated], [], candidate) as state:
        found = state.list_jobs(search="python")["items"]
        by_company = state.list_jobs(search="company 2")["items"]
        nothing = state.list_jobs(search="kubernetes")["items"]

    assert [row["id"] for row in found] == [str(python.id)]
    assert [row["id"] for row in by_company] == [str(unrelated.id)]
    assert nothing == []


def test_an_unknown_job_id_is_a_404(settings: Settings, migrated_db: str) -> None:
    with _world(settings, [], []) as state:
        response = state.client.get(f"/api/jobs/{uuid.uuid4()}")

    assert response.status_code == 404
    assert response.json()["code"] == "job_not_found"


# ---------------------------------------------------------------------------
# Candidate isolation
# ---------------------------------------------------------------------------


def test_another_candidates_job_never_resolves(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    mine = _job(candidate, 1, title="My Job")
    also_mine = _job(candidate, 2, title="Also Mine")
    with _world(settings, [mine, also_mine], [], candidate) as state:
        state.act_as(_candidate())
        response = state.client.get(f"/api/jobs/{mine.id}")
        listing = state.list_jobs()

    assert response.status_code == 404
    assert response.json()["code"] == "job_not_found"
    # And it is absent from the intruder's listing, not merely unfetchable.
    assert listing["items"] == []


def test_a_candidate_cannot_widen_the_scope_with_a_parameter(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    mine = _job(candidate, 1, title="My Job")
    with _world(settings, [mine], [], candidate) as state:
        state.act_as(_candidate())
        listing = state.list_jobs(candidate_id=str(candidate))
        response = state.client.get(
            f"/api/jobs/{mine.id}", params={"candidate_id": str(candidate)}
        )

    assert listing["items"] == []
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Detail
# ---------------------------------------------------------------------------


def test_the_detail_returns_the_requirements_skills_and_fit_explanations(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    job = _job(candidate, 1, title="Senior Backend Engineer")
    match = _match(candidate, job, score=91, weighted=0.87)
    with _world(settings, [job], [match], candidate) as state:
        body = state.job(job.id)

    assert body["requirements"] == ["Python", "PostgreSQL"]
    assert body["preferred_requirements"] == ["Kubernetes"]
    assert body["skills"] == ["python", "postgresql", "async"]
    assert body["description_text"].startswith("Build ingestion")
    assert body["fit_score"] == 91
    assert body["fit_weighted_score"] == pytest.approx(0.87)
    assert body["strengths"] == ["Python in production"]
    assert body["gaps"] == ["No Kubernetes evidence"]
    assert body["fit_model_version"] == "test/match"
    assert body["fit_prompt_version"] == "job_matching/v1"
    kinds = {item["kind"] for item in body["explanations"]}
    assert kinds == {"strength", "gap", "reason"}
    texts = [item["text"] for item in body["explanations"]]
    assert "Python in production" in texts
    assert "No Kubernetes evidence" in texts
    assert "Python is a stated requirement" in texts


def test_the_detail_of_an_unscored_job_has_no_explanations(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    job = _job(candidate, 1, title="Unscored Engineer", status=JobStatus.DISCOVERED)
    with _world(settings, [job], [], candidate) as state:
        body = state.job(job.id)

    assert body["fit_score"] is None
    assert body["fit_weighted_score"] is None
    assert body["explanations"] == []
    assert body["requirements"] == ["Python", "PostgreSQL"]


# ---------------------------------------------------------------------------
# Pagination across every status
# ---------------------------------------------------------------------------


def _one_per_status(candidate: CandidateId) -> list[JobRecord]:
    """Five jobs, one in each of five statuses, in discovery order.

    Reading one status at a time and concatenating would return them
    grouped by status instead of by discovery, which is what the ordering
    below pins against.
    """
    return [
        _job(candidate, 1, title="Alpha Engineer", status=JobStatus.DISCOVERED),
        _job(candidate, 2, title="Beta Engineer", status=JobStatus.SCORED),
        _job(candidate, 3, title="Gamma Engineer", status=JobStatus.SHORTLISTED),
        _job(candidate, 4, title="Delta Engineer", status=JobStatus.REJECTED),
        _job(candidate, 5, title="Epsilon Engineer", status=JobStatus.NORMALIZED),
    ]


def test_the_cursor_pages_across_every_status_without_overlap_or_gap(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    records = _one_per_status(candidate)
    with _world(settings, records, [], candidate) as state:
        seen: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            page = state.list_jobs(limit=2, **({"cursor": cursor} if cursor else {}))
            pages += 1
            assert pages <= 5, "pagination did not terminate"
            seen.extend(row["id"] for row in page["items"])
            cursor = page["next_cursor"]
            if not page["has_more"]:
                break
        final_cursor = cursor

    assert final_cursor is None
    # Every job, once, in the one total order the cursor encodes.
    assert seen == [str(record.id) for record in records]
    assert len(set(seen)) == len(seen)


def test_a_status_filter_pages_within_that_status_alone(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    records = _one_per_status(candidate)
    with _world(settings, records, [], candidate) as state:
        page = state.list_jobs(status="SCORED", limit=1)

    assert [row["id"] for row in page["items"]] == [str(records[1].id)]
    assert page["has_more"] is False
    assert page["next_cursor"] is None


def test_a_search_resumes_past_the_rows_it_filtered_out(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    # A non-matching posting sits at index 2, between two that match. A
    # filter applied after the page was fetched would either let it through
    # or make it a hole in the sequence; neither is acceptable.
    records = [
        _job(candidate, 1, title="Python Engineer", status=JobStatus.DISCOVERED),
        _job(candidate, 2, title="Rust Wizard", status=JobStatus.DISCOVERED),
        _job(candidate, 3, title="Go Engineer", status=JobStatus.DISCOVERED),
        _job(candidate, 4, title="Rust Engineer", status=JobStatus.DISCOVERED),
        _job(candidate, 5, title="Cobol Operator", status=JobStatus.DISCOVERED),
    ]
    with _world(settings, records, [], candidate) as state:
        seen: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            page = state.list_jobs(
                search="engineer", limit=2, **({"cursor": cursor} if cursor else {})
            )
            pages += 1
            assert pages <= 4, "the filtered listing did not terminate"
            seen.extend(row["id"] for row in page["items"])
            cursor = page["next_cursor"]
            if not page["has_more"]:
                break

    # The row the filter skipped never appeared, and never blocked resumption.
    assert seen == [str(records[0].id), str(records[2].id), str(records[3].id)]
    assert len(set(seen)) == 3


def test_a_malformed_cursor_is_refused(settings: Settings, migrated_db: str) -> None:
    with _world(settings, [_job(_candidate(), 1, title="Any")], []) as state:
        response = state.client.get("/api/jobs", params={"cursor": "not-a-cursor"})

    assert response.status_code == 422
    assert response.json()["code"] == "permanent"


def test_an_unknown_status_is_refused(settings: Settings, migrated_db: str) -> None:
    with _world(settings, [_job(_candidate(), 1, title="Any")], []) as state:
        response = state.client.get("/api/jobs", params={"status": "NOT_A_STATUS"})

    assert response.status_code == 422
