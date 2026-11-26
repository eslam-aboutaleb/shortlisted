"""The five-dimension rubric, end to end: rank, store, read back, serve.

The three gaps this closes meet in one place here, so this file runs
against the real Postgres the compose stack provides:

* a ranked posting persists its rubric into `job_matches.components`
  (JSONB, no migration), because the projection puts it there;
* the row reads back through the SQL mapper with every citation and gap
  intact, because the read path copies the column rather than a chosen
  subset of it;
* the jobs API serves what was stored — on the detail and on the
  listing — and invents nothing for a posting nobody analysed.

The rubric is a v2 shape: a match written by a v1 analysis has no key
at all, and the API answers with an empty list rather than five
dimensions nobody scored.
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

from app.application.matching.ranking import JobRanker
from app.config.settings import Settings
from app.domain.common.clock import FrozenClock, SeededRandomSource
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.text_norm import JobStatus
from app.domain.job.job import (
    EmploymentType,
    Job,
    RemoteType,
    Seniority,
)
from app.domain.job_search.preferences import SearchPreferences
from app.domain.matching.fit_score import (
    EVIDENCE_PARTIAL,
    EVIDENCE_SUPPORTED,
    EVIDENCE_UNKNOWN,
    SCORING_DIMENSIONS,
    DimensionScore,
    FitScore,
)
from app.domain.matching.ports import JobMatchRecord
from app.domain.ports import JobRecord
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import jobs

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: One instant, shared by the seeded row and the ranker's clock, so the
#: ordering key is total and a failure names the fixtures it read.
T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as `test_jobs_api.py`: a subprocess, because `env.py`
    calls `asyncio.run()`. Twice, so a revision that is not idempotent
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


# ---------------------------------------------------------------------------
# The fixture data
# ---------------------------------------------------------------------------


def _rubric() -> tuple[DimensionScore, ...]:
    """The five dimensions, each citing evidence and naming a gap."""
    tiers = (EVIDENCE_SUPPORTED, EVIDENCE_PARTIAL, EVIDENCE_UNKNOWN)
    return tuple(
        DimensionScore(
            dimension=dimension,
            score=1 + index,
            evidence_tier=tiers[index % 3],
            evidence=(f"fact-{index}",),
            gaps=(f"check {dimension}",),
        )
        for index, dimension in enumerate(sorted(SCORING_DIMENSIONS))
    )


def _fit(**overrides: Any) -> FitScore:
    fields: dict[str, Any] = {
        "fit_score": 74,
        "confidence": 0.9,
        "strengths": ("Python in production",),
        "gaps": ("No Kubernetes evidence",),
        "hard_failures": (),
        "required_match": 0.75,
        "preferred_match": 0.5,
        "explanations": (),
        "evidence_fact_ids": (),
        "dimension_scores": _rubric(),
    }
    fields.update(overrides)
    return FitScore(**fields)


def _posting() -> Job:
    """A posting the ranker can rank: analyzable, positive, no hard failure."""
    return Job(
        id=JobId(str(uuid.uuid4())),
        source="greenhouse",
        source_job_id=f"ext-{uuid.uuid4().hex[:8]}",
        title="Backend Engineer",
        company="Example Labs",
        company_normalized="example labs",
        description="Build ingestion pipelines in Python.",
        requirements=("Python",),
        skills=("python",),
        location=("Cairo",),
        posted_at=None,
        seniority=Seniority.MID,
        remote_type=RemoteType.HYBRID,
        employment_type=EmploymentType.FULL_TIME,
        fingerprint=f"fp-{uuid.uuid4().hex}",
    )


def _job(candidate: CandidateId, posting: Job) -> JobRecord:
    """The stored row for `posting`, which `job_matches` points at."""
    return JobRecord(
        id=posting.id,
        candidate_id=candidate,
        fingerprint=posting.fingerprint,
        source=posting.source,
        external_id=posting.source_job_id,
        url="https://boards.example.test/jobs/1",
        title=posting.title,
        company=posting.company,
        company_normalized=posting.company_normalized,
        discovered_at=T0,
        description_text=posting.description,
        location=posting.location,
        remote_type=posting.remote_type.value,
        employment_type=posting.employment_type.value,
        seniority=posting.seniority,
        status=JobStatus.SCORED,
        posted_at=None,
        requirements=posting.requirements,
        skills=posting.skills,
    )


def _candidate() -> CandidateId:
    """A unique candidate per test: the shared schema holds every test's rows."""
    return CandidateId(f"rubric-{uuid.uuid4().hex[:12]}")


def _seed(settings: Settings, records: list[JobRecord]) -> None:
    """Insert job rows in their own engine, in their own loop.

    A test cannot reuse the app's engine: `TestClient` owns the loop the
    app runs in, and an async engine's pooled connections belong to the
    loop that opened them. This engine is created and disposed in one loop.
    """

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                for record in records:
                    await uow.repositories.jobs.add(record)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _rank_and_store(
    settings: Settings, candidate: CandidateId, posting: Job, fit: FitScore
) -> JobMatchRecord | None:
    """Seed the job, rank its analysis through the real store, read it back.

    One engine in one loop, exactly as `_seed`: the ranking writes the
    projection and the read that follows is the one a repository read
    performs, so a dropped key shows up here rather than in production.
    """

    async def _run() -> JobMatchRecord | None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                repositories = uow.repositories
                ranker = JobRanker(
                    clock=FrozenClock(T0),
                    random_source=SeededRandomSource(0),
                    candidate_id=candidate,
                    job_match_store=repositories.job_matches,
                )
                await ranker.rank(
                    jobs=[posting],
                    fits={posting.id: fit},
                    preferences=SearchPreferences(),
                )
                await uow.commit()
            # A second unit of work, so the row is read as a stored row
            # rather than as the object the projection just built.
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                stored = await uow.repositories.job_matches.get(job_id=posting.id)
                await uow.commit()
            return stored
        finally:
            await engine.dispose()

    return asyncio.run(_run())


def _store_legacy_match(
    settings: Settings, candidate: CandidateId, posting: Job
) -> None:
    """Write a match row with the pre-rubric `components` shape, by hand."""

    async def _run() -> None:
        record = JobMatchRecord(
            candidate_id=candidate,
            job_id=posting.id,
            score=60,
            weighted_score=0.6,
            components={
                "hard_failures": [],
                "required_match": 0.5,
                "preferred_match": 0.5,
                "reasons": ["a legacy reason"],
                "breakdown": {"semantic_fit": 0.6},
                "exploration_boost": 0.0,
            },
            scored_at=T0,
        )
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                await uow.repositories.job_matches.upsert(record)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# The rubric survives the projection and the column
# ---------------------------------------------------------------------------


def test_a_scored_posting_persists_the_rubric_and_reads_it_back(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    posting = _posting()
    _seed(settings, [_job(candidate, posting)])

    stored = _rank_and_store(settings, candidate, posting, _fit())

    assert stored is not None
    assert stored.score == 74
    # The column carries the rubric, not a flattened summary of it.
    assert stored.components["dimension_scores"] == [
        dimension.to_dict() for dimension in _rubric()
    ]
    # And the read path hands the value objects back: a projection nobody
    # can read is the defect this closes, not a new feature.
    assert [
        DimensionScore.from_dict(entry)
        for entry in stored.components["dimension_scores"]
    ] == list(_rubric())
    # The rest of the projection rides along untouched.
    assert stored.components["breakdown"]
    assert stored.components["reasons"]
    assert stored.strengths == ("Python in production",)


def test_a_v1_analysis_persists_an_empty_rubric(
    settings: Settings, migrated_db: str
) -> None:
    """A match from an analysis with no rubric stores none, not a template."""
    candidate = _candidate()
    posting = _posting()
    _seed(settings, [_job(candidate, posting)])

    stored = _rank_and_store(settings, candidate, posting, _fit(dimension_scores=()))

    assert stored is not None
    assert stored.components["dimension_scores"] == []


# ---------------------------------------------------------------------------
# The API serves what was stored
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _world(
    settings: Settings, records: list[JobRecord], candidate: CandidateId
) -> Iterator[TestClient]:
    """The real factory over the real database, with this test's rows in it."""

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
        # Built on first use, so the engine and its pool are created inside the
        # loop the TestClient runs the app in.
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[jobs.get_uow] = _uow
    _seed(settings, records)
    with TestClient(app) as client:
        yield client


def test_the_jobs_api_serves_the_stored_rubric(
    settings: Settings, migrated_db: str
) -> None:
    """The detail a review screen reads: every dimension, tier and citation."""
    candidate = _candidate()
    posting = _posting()
    _seed(settings, [_job(candidate, posting)])
    _rank_and_store(settings, candidate, posting, _fit())

    with _world(settings, [], candidate) as client:
        detail = client.get(f"/api/jobs/{posting.id}").json()

    assert detail["fit_score"] == 74
    served = detail["fit_dimension_scores"]
    assert [entry["dimension"] for entry in served] == [d.dimension for d in _rubric()]
    assert [entry["score"] for entry in served] == [d.score for d in _rubric()]
    assert [entry["evidence_tier"] for entry in served] == [
        d.evidence_tier for d in _rubric()
    ]
    assert [entry["evidence"] for entry in served] == [
        list(d.evidence) for d in _rubric()
    ]
    assert [entry["gaps"] for entry in served] == [list(d.gaps) for d in _rubric()]


def test_the_listing_serves_the_rubric_too(
    settings: Settings, migrated_db: str
) -> None:
    candidate = _candidate()
    posting = _posting()
    _seed(settings, [_job(candidate, posting)])
    _rank_and_store(settings, candidate, posting, _fit())

    with _world(settings, [], candidate) as client:
        row = client.get("/api/jobs").json()["items"][0]

    assert [entry["dimension"] for entry in row["fit_dimension_scores"]] == [
        d.dimension for d in _rubric()
    ]
    assert row["fit_dimension_scores"][0]["evidence_tier"] == EVIDENCE_SUPPORTED


def test_a_posting_nobody_analysed_has_no_rubric(
    settings: Settings, migrated_db: str
) -> None:
    """No analysis means no rubric. Five dimensions would be a fabrication."""
    candidate = _candidate()
    posting = _posting()
    job = _job(candidate, posting)

    with _world(settings, [job], candidate) as client:
        detail = client.get(f"/api/jobs/{posting.id}").json()
        row = client.get("/api/jobs").json()["items"][0]

    assert detail["fit_score"] is None
    assert detail["fit_dimension_scores"] == []
    assert row["fit_dimension_scores"] == []


def test_a_match_written_before_the_rubric_serves_none(
    settings: Settings, migrated_db: str
) -> None:
    """A stored row with no rubric key reads as an empty list, not an error."""
    candidate = _candidate()
    posting = _posting()
    job = _job(candidate, posting)
    # The job row first: `job_matches` is a child of `jobs`, and a legacy
    # analysis is one written for a posting that was discovered. It is
    # already in the database, so the world is built with nothing to seed.
    _seed(settings, [job])
    _store_legacy_match(settings, candidate, posting)

    with _world(settings, [], candidate) as client:
        detail = client.get(f"/api/jobs/{posting.id}").json()

    assert detail["fit_score"] == 60
    assert detail["fit_dimension_scores"] == []
    assert detail["explanations"] == [{"kind": "reason", "text": "a legacy reason"}]
