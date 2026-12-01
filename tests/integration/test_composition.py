"""Integration tests for the composition root (spec §14, §15, §56, §58).

`create_app` used to publish no job sources, no scorer and no FX provider, so a
real `POST /api/search` discovered nothing, `job.scored` was never published and
every cross-currency salary floor compared as `SALARY_UNKNOWN`. The pieces all
existed and were tested; nothing composed them. What is pinned here is that both
paths through the factory work:

* **No providers.** The app builds and runs with nothing wired, a search records
  an empty cycle instead of failing, and the discovery dependencies answer with
  the honest "nothing here" values. This is the path the whole suite runs on, so
  it has to stay cheap and it has to stay honest.
* **Providers wired.** A real `GreenhouseSource` over a stubbed transport, a
  scorer on `app.state`, a seeded FX provider and the four vendor ATS adapters -
  none of which reach the network or a real model.

What is deliberately *not* tested here is any adapter's own behaviour:
`tests/unit/infrastructure/sources/` and `tests/unit/infrastructure/ats/` own
that. This file owns the wiring - that a provider given to the factory reaches
the code that consumes it, and that one which is not given reaches nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import (
    ComplianceSettings,
    FXSettings,
    GreenhouseConfig,
    ScoringSettings,
    Settings,
)
from app.domain.candidate.career import CareerFact, FactCategory, FactOrigin
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import PermanentError, TransientError
from app.domain.common.ids import CandidateId, FactId, JobId
from app.domain.job.events import ScoreOutcome
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import FXRateProvider, JobQuery, RawJob
from app.infrastructure.ats.ashby import AshbyAdapter
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.ats.greenhouse import GreenhouseAdapter
from app.infrastructure.ats.lever import LeverAdapter
from app.infrastructure.ats.workday import WorkdayAdapter
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.composition import (
    DatabaseFitScorer,
    build_ats_registry,
    build_fx_provider,
    build_greenhouse_sources,
    build_job_scorer,
    build_source_registry,
)
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.embeddings.fake_embeddings import FakeEmbeddingProvider
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.fx.fake_fx import FakeFXRateProvider
from app.infrastructure.fx.frankfurter import FrankfurterRateProvider
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.infrastructure.sources.compliance import SourceMode
from app.infrastructure.sources.greenhouse import GreenhouseSource
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import discovery

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: How long a polling helper waits for a background run to finish.
RUN_TIMEOUT = 20.0

#: The board the stubbed Greenhouse transport answers for. A Greenhouse board
#: token is a public board identifier rather than a credential.
BOARD = "example-labs"

#: A posting inside the freshness window.
LISTING: dict[str, Any] = {
    "id": 4242,
    "title": "Backend Engineer",
    "absolute_url": "https://boards.greenhouse.io/example-labs/jobs/4242",
    "location": {"name": "Cairo, Egypt"},
    "created_at": datetime.now(UTC).isoformat(),
    "content": "<p>Build ingestion pipelines in Python.</p>",
}

#: The analysis the scripted model returns for `job_matching`. `strengths` and
#: `evidence_fact_ids` are empty, so no claim is unsupported, no penalty is
#: applied and the score that comes back is the one that was scripted.
SCRIPTED_ANALYSIS: dict[str, Any] = {
    "fit_score": 72,
    "confidence": 0.8,
    "strengths": [],
    "gaps": [],
    "hard_failures": [],
    "required_match": 0.75,
    "preferred_match": 0.5,
    "explanations": ["scripted analysis"],
    "evidence_fact_ids": [],
    # The agent pins `job_matching@v2`, whose rubric is required: an
    # answer without all five dimensions is a schema violation, not an
    # analysis. These tiers describe this fixture honestly - the
    # posting's one stated technology is matched by the candidate's one
    # fact, everything the posting never mentions is only partially
    # known, and nothing in it opens a red flag.
    "dimension_scores": [
        {
            "dimension": "cv_match",
            "score": 4,
            "evidence_tier": "supported",
            "evidence": ["fact-Python"],
            "gaps": [],
        },
        {
            "dimension": "target_alignment",
            "score": 3,
            "evidence_tier": "partial",
            "evidence": [],
            "gaps": ["the fixture states no target roles"],
        },
        {
            "dimension": "compensation",
            "score": 3,
            "evidence_tier": "partial",
            "evidence": [],
            "gaps": ["the posting states no compensation"],
        },
        {
            "dimension": "cultural_signals",
            "score": 3,
            "evidence_tier": "partial",
            "evidence": [],
            "gaps": ["the posting states no team or process detail"],
        },
        {
            "dimension": "red_flags",
            "score": 5,
            "evidence_tier": "supported",
            "evidence": ["Build ingestion pipelines in Python."],
            "gaps": [],
        },
    ],
}


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI.

    Same fixture as `test_search_api.py`: a subprocess, because `env.py` calls
    `asyncio.run()`, and two passes so a revision that is not idempotent fails
    here rather than in the next run.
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
# Doubles
# ---------------------------------------------------------------------------


class _FixedSource:
    """A job source returning one fixed payload, once per cycle.

    Used where the *wiring* is under test rather than an adapter's HTTP
    behaviour; the real `GreenhouseSource` covers the adapter.
    """

    name = "recording"

    def __init__(self, jobs: Sequence[RawJob]) -> None:
        self._jobs = list(jobs)
        self.search_calls = 0

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls += 1
        return list(self._jobs) if self.search_calls == 1 else []

    async def get_job(self, job_url: str) -> RawJob:
        raise AssertionError("the discovery path never fetches a single posting")

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        return None


class _RecordingScorer:
    """The pipeline's scoring hook, recording every posting it was asked about."""

    name = "recording"

    def __init__(self, score: int = 72) -> None:
        self._score = score
        self.scored: list[str] = []

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        self.scored.append(str(job.id))
        return ScoreOutcome(score=self._score, details={"source": "composition-test"})


class _RecordingBus(InProcessEventBus):
    """The process bus, whose `published` list already keeps what it published."""

    def names(self) -> list[str]:
        return [event.name for event in self.published]


class _ConstantEmbeddings:
    """Embeddings that give every text the same direction.

    The pre-screen only has to *pass* for the model stage to be reached, and a
    provider whose answer depends on a hash would make that a coin flip.
    """

    model = "composition/embeddings"
    dimensions = 2

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls.extend(texts)
        return [[1.0, 0.0] for _ in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        return [1.0, 0.0]


class _FakeFactsRepository:
    """The slice of the career-fact repository the scorer reads.

    Holds the caller's list rather than a copy of it: a test changes the facts
    to prove the scorer re-reads them, and a copy would make that change
    invisible to the repository and the assertion vacuous.
    """

    def __init__(self, facts: list[CareerFact]) -> None:
        self._facts = facts
        self.calls = 0

    async def list_for_candidate(
        self,
        *,
        candidate_id: CandidateId,
        category: FactCategory | None = None,
    ) -> list[CareerFact]:
        self.calls += 1
        return [fact for fact in self._facts if fact.candidate_id == candidate_id]


class _FakeRepositories:
    def __init__(self, facts: list[CareerFact]) -> None:
        self.career_facts = _FakeFactsRepository(facts)


class _FakeUnitOfWork:
    """A UnitOfWork with no session, for the scorer and nothing else."""

    def __init__(self, repositories: _FakeRepositories) -> None:
        self.repositories = repositories

    async def __aenter__(self) -> _FakeUnitOfWork:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def commit(self) -> None:
        return None


def _fact(title: str) -> CareerFact:
    """A user-stated skill fact, which needs no evidence span."""
    return CareerFact(
        id=FactId(f"fact-{title}"),
        candidate_id=SCORING_CANDIDATE,
        category=FactCategory.SKILL,
        title=title,
        months_duration=24,
        origin=FactOrigin.USER,
    )


#: The candidate the scorer tests score for. Distinct from any run's candidate,
#: because those tests never touch a database.
SCORING_CANDIDATE = CandidateId("composition-scorer")


def _posting(**overrides: Any) -> RawJob:
    fields: dict[str, Any] = {
        "source": "recording",
        "external_id": f"ext-{uuid.uuid4().hex[:8]}",
        "url": "https://jobs.example.test/1",
        "title": "Backend Engineer",
        "description_html": "<p>Build ingestion pipelines in Python.</p>",
        "company_raw": "Example Labs",
        "location_raw": "Cairo, Egypt",
        "remote": False,
        "posted_at": datetime.now(UTC),
        "tags": ("python",),
    }
    fields.update(overrides)
    return RawJob(**fields)


def _scored_job() -> Job:
    """A posting with no requirements, so the rule filter cannot veto it."""
    return Job(
        id=JobId("job-composition"),
        source="recording",
        source_job_id="ext-1",
        title="Backend Engineer",
        company="Example Labs",
        company_normalized="example labs",
        description="Build ingestion pipelines in Python.",
        requirements=(),
        fingerprint="fp-composition",
    )


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Harness:
    """One test's app, wired through the factory and nothing else."""

    app: FastAPI
    client: TestClient
    settings: Settings
    source: _FixedSource
    bus: _RecordingBus

    @staticmethod
    def key(name: str) -> str:
        """A run key unique to this process.

        `search_runs.run_key` is unique globally, so a fixed key would collide
        with a previous run of this file and the pipeline would replay it.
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
        deadline = time.monotonic() + RUN_TIMEOUT
        while time.monotonic() < deadline:
            for item in self.listed():
                if item["run_key"] == run_key and not item["in_progress"]:
                    return item
            time.sleep(0.05)
        raise AssertionError(f"run {run_key!r} never finished")


def _build_app(
    settings: Settings,
    *,
    candidate: CandidateId,
    sources: SourceRegistry | None,
    scorer: Any | None,
    fx_provider: FXRateProvider | None,
    bus: InProcessEventBus,
) -> FastAPI:
    """The real factory, with the engine bound to the loop `TestClient` owns.

    Only the database is overridden: `sources`, `scorer` and `fx_provider` go
    through `create_app`, because the wiring under test is exactly what
    `dependency_overrides` on those dependencies would bypass.
    """
    app = create_app(
        settings,
        llm_provider=FakeLLMProvider(),
        event_bus=bus,
        auth_provider=LocalSingleUserAuth(candidate_id=str(candidate)),
        sources=sources,
        scorer=scorer,
        fx_provider=fx_provider,
    )

    def _uow() -> SqlAlchemyUnitOfWork:
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[discovery.get_uow] = _uow
    app.dependency_overrides[discovery.get_task_uow] = lambda: _uow
    return app


def _configure_search(client: TestClient, **overrides: Any) -> None:
    """Give the candidate a role (and optionally a floor), so the matrix is not empty."""
    current = client.get("/api/settings").json()
    payload = {key: value for key, value in current.items() if key != "version"}
    payload["included_roles"] = ["backend engineer"]
    payload.update(overrides)
    payload["version"] = current["version"]
    stored = client.put("/api/settings", json=payload)
    assert stored.status_code == 200, stored.text


@pytest.fixture
def harness(
    settings: Settings,
    migrated_db: str,
) -> Iterator[Callable[..., Harness]]:
    """Build one harness per test, entering and leaving its client each time.

    The registry the harness builds passes the double's own name through the
    default-deny policy, exactly as a real adapter would have to: a source the
    policy refuses is not registered, and a test that wanted one would have to
    allow it on purpose.
    """
    entered: list[TestClient] = []

    def _build(
        *,
        postings: Sequence[RawJob] = (),
        scorer: Any | None = None,
        fx_provider: FXRateProvider | None = None,
        sources: SourceRegistry | None = None,
        **preferences: Any,
    ) -> Harness:
        candidate = CandidateId(f"composition-{uuid.uuid4().hex[:12]}")
        source = _FixedSource(postings)
        bus = _RecordingBus()
        app = _build_app(
            settings,
            candidate=candidate,
            sources=(
                sources
                if sources is not None
                else build_source_registry(
                    _settings_allowing(settings, source.name),
                    job_sources=(source,),
                )
            ),
            scorer=scorer,
            fx_provider=fx_provider,
            bus=bus,
        )
        client = TestClient(app)
        client.__enter__()
        entered.append(client)
        _configure_search(client, **preferences)
        return Harness(app=app, client=client, settings=settings, source=source, bus=bus)

    yield _build
    for client in entered:
        with contextlib.suppress(Exception):
            client.__exit__(None, None, None)


def _request_for(app: FastAPI) -> Request:
    """A request bound to `app`, for calling a dependency directly."""
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/search",
            "headers": [],
            "app": app,
            "state": {},
        }
    )


def _settings_allowing(settings: Settings, *names: str) -> Settings:
    """A copy of `settings` whose compliance allow-list also lists `names`.

    The `settings` fixture is session-scoped, so its allow-list is never
    mutated; and a copy is enough because only this test's composition reads it.
    """
    allowed = tuple(sorted({*settings.compliance.allowed_sources, *names}))
    return settings.model_copy(update={"compliance": ComplianceSettings(allowed_sources=allowed)})


# ---------------------------------------------------------------------------
# No providers: the state the whole suite runs on
# ---------------------------------------------------------------------------


def test_the_app_builds_with_no_providers_at_all(settings: Settings) -> None:
    """Nothing is built unless a caller supplies it, and that is not an error.

    The three slots the discovery pipeline reads are all `None`, and each
    dependency answers the honest "nothing here" value: no sources, no scorer,
    and a provider that quotes no rate rather than a fabricated one.
    """
    app = create_app(_feeds_off(settings), llm_provider=FakeLLMProvider())

    assert app.state.sources is None
    assert app.state.scorer is None
    assert app.state.fx_provider is None

    request = _request_for(app)
    assert discovery.get_sources(request) == ()
    assert discovery.get_scorer(request) is None
    unavailable = discovery.get_fx_provider(request)
    assert unavailable.name == "unavailable"
    assert asyncio.run(unavailable.get_rate("USD", "EGP")) is None


def test_a_search_with_no_sources_requires_setup(
    settings: Settings,
    harness: Callable[..., Harness],
) -> None:
    built = harness(sources=build_source_registry(settings))
    response = built.client.post("/api/search", json={"idempotency_key": Harness.key("no-sources")})
    assert response.status_code == 409
    assert response.json()["code"] == "CONFIGURATION_REQUIRED"
    assert "job.discovered" not in built.bus.names()


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


def test_a_registered_source_reaches_the_pipeline(harness: Callable[..., Harness]) -> None:
    """The wiring that was missing: a registered source is actually searched.

    Asserted through the run's own counters rather than through a spy, because
    the failure this pins is "the pipeline searched nothing" - and a spy would
    still pass if the pipeline ignored the sources it was handed.
    """
    built = harness(postings=[_posting()])
    run_key = Harness.key("wired-source")

    built.start(run_key)
    finished = built.await_run(run_key)

    assert finished["status"] == "COMPLETED"
    assert finished["jobs_discovered"] == 1
    assert built.source.search_calls >= 1, "the pipeline never called the source"
    listed = built.client.get("/api/jobs").json()
    assert [job["title"] for job in listed["items"]] == ["Backend Engineer"]


def test_the_real_greenhouse_adapter_is_what_the_registry_holds(
    settings: Settings,
) -> None:
    """The real adapter, over a stubbed transport, is the source that registers.

    A `GreenhouseSource` is built by `build_greenhouse_sources`, registered by
    `build_source_registry` and handed to the pipeline through the port. Nothing
    here reaches `boards-api.greenhouse.io`: the transport is stubbed.
    """
    handler = _greenhouse_handler()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    (source,) = build_greenhouse_sources(settings, boards=[BOARD], client=client)
    registry = build_source_registry(settings, job_sources=(source,))

    assert isinstance(source, GreenhouseSource)
    assert source.requires_credentials is False
    assert [registered.name for registered in registry.job_sources()] == ["greenhouse"]


def _greenhouse_handler() -> Any:
    """A transport answering the Greenhouse board listing."""

    def handle(request: httpx.Request) -> httpx.Response:
        if not request.url.path.startswith("/v1/boards/"):
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json={"content": [dict(LISTING)]})

    return handle


def test_a_source_the_policy_forbids_is_left_unregistered(settings: Settings) -> None:
    """Default-deny, and a refusal does not stop the other sources registering.

    LinkedIn may never be searched, and a name outside the allow-list cannot
    register in any mode. Both are skipped rather than raised on, so one unlisted
    adapter cannot stop the process from starting - and neither is stored, which
    is the point: an unregistered source fails closed.
    """
    assert "linkedin" in settings.compliance.allowed_sources

    linkedin = _FixedSource([_posting()])
    linkedin.name = "linkedin"
    unlisted = _FixedSource([_posting()])
    unlisted.name = "adzuna"
    generic = _FixedSource([_posting()])
    generic.name = "generic"

    registry = build_source_registry(
        settings,
        job_sources=(linkedin, unlisted, generic),
        modes={"generic": SourceMode.SEARCH},
    )

    assert [source.name for source in registry.job_sources()] == ["generic"]


def test_build_greenhouse_sources_needs_a_board(settings: Settings) -> None:
    """No board list means no source: a blank token would refuse every query."""
    assert build_greenhouse_sources(settings, boards=()) == ()
    assert build_greenhouse_sources(settings, boards=["  "]) == ()

    sources = build_greenhouse_sources(settings, boards=[BOARD, BOARD])

    assert [source.name for source in sources] == ["greenhouse"]


# ---------------------------------------------------------------------------
# Configured boards: both composition roots
# ---------------------------------------------------------------------------

#: A second board token, so "two configured boards" is a real list.
SECOND_BOARD = "northwind-labs"


def _feeds_off(settings: Settings) -> Settings:
    """A copy with the three free feeds switched off.

    They are on by default now, so the tests that pin "nothing but the named
    boards" or "no providers at all" must say so explicitly.
    """
    sources = settings.sources
    return settings.model_copy(
        update={
            "sources": sources.model_copy(
                update={
                    name: getattr(sources, name).model_copy(update={"enabled": False})
                    for name in (
                        "remotive",
                        "arbeitnow",
                        "remoteok",
                        "himalayas",
                        "weworkremotely",
                        "wuzzuf",
                        "bayt",
                    )
                }
            )
        }
    )


def _with_boards(settings: Settings, *tokens: str) -> Settings:
    """A copy of `settings` whose Greenhouse board list is `tokens`, free feeds off.

    `model_copy` rather than a fresh `Settings`, so the session-scoped fixture -
    its database URLs and its compliance allow-list - stays put and only the
    list under test changes.
    """
    quiet = _feeds_off(settings)
    return quiet.model_copy(
        update={
            "sources": quiet.sources.model_copy(
                update={"greenhouse": GreenhouseConfig(boards=tokens)}
            )
        }
    )


def _without_greenhouse(settings: Settings) -> Settings:
    """A copy whose allow-list refuses Greenhouse, to prove default-deny."""
    refused = tuple(name for name in settings.compliance.allowed_sources if name != "greenhouse")
    return settings.model_copy(update={"compliance": ComplianceSettings(allowed_sources=refused)})


def _worker_runtime(settings: Settings) -> Any:
    """`build_runtime` with the worker's process-wide singleton put back.

    `build_runtime` itself neither reads nor writes the module global, so the
    runtime another test installed through `set_runtime` is untouched; it is
    restored explicitly anyway, because the singleton is process-wide and this
    file runs beside test files that do install one.
    """
    from app.workers import runtime as worker_runtime

    previous = worker_runtime._runtime
    try:
        return worker_runtime.build_runtime(settings)
    finally:
        if previous is None:
            worker_runtime.reset_runtime()
        else:
            worker_runtime.set_runtime(previous)


def test_the_api_registers_the_configured_greenhouse_boards(settings: Settings) -> None:
    """A real `POST /api/search` discovers the boards the deployment named.

    `_publish_providers` runs while `create_app` builds, so what the API would
    search is one attribute read - no lifespan, no request, and nothing that
    reaches `boards-api.greenhouse.io`. The board reaches the registry through
    the spec §11 allow-list like any other source.
    """
    configured = _with_boards(settings, BOARD)

    app = create_app(configured)

    registry = app.state.sources
    assert registry is not None
    registered = registry.job_sources()
    assert [source.name for source in registered] == ["greenhouse"]
    assert [source.identity for source in registered] == [BOARD]
    assert asyncio.run(registered[0].is_configured()) is True


def test_the_api_registers_nothing_when_no_board_is_configured(settings: Settings) -> None:
    """No boards and SerpAPI off is the state this factory has always been in.

    The slot stays `None` rather than becoming an empty registry, because the
    rest of the suite reads an absent registry as "no sources" and a search
    with one records an empty cycle exactly as it did before boards were wired.
    """
    assert settings.sources.greenhouse.boards == ()
    assert settings.discovery.web_search_enabled is False

    app = create_app(_feeds_off(settings))

    assert app.state.sources is None


def test_the_worker_registers_the_boards_the_api_would(settings: Settings) -> None:
    """One configured list, two processes: the scheduled run finds the same boards.

    `build_runtime` is the worker's composition root and it builds its sources
    through the same `build_configured_sources` the API calls, so a Celery Beat
    discovery task searches what a `POST /api/search` would. Both roots are read
    from the same settings copy, because two implementations of this wiring are
    exactly the defect the shared builder exists to prevent.
    """
    configured = _with_boards(settings, BOARD)

    api = create_app(configured).state.sources
    worker = _worker_runtime(configured)

    assert api is not None
    assert [source.name for source in api.job_sources()] == ["greenhouse"]
    assert [source.name for source in worker.sources] == ["greenhouse"]


def test_every_configured_board_registers(
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every configured board registers, and none of them is dropped.

    `SourceRegistry` keys a registration on `(name, identity)`, so
    two boards of one kind are two registrations: the identity is
    the board token and the kind stays `greenhouse`, which is what
    `RawJob.source`, dedup and the API read. Nothing is skipped
    here, so nothing is logged about a duplicate either — the old
    behaviour, where the second board was refused and an operator
    who listed five boards discovered one, is what this replaced.
    """
    configured = _with_boards(settings, BOARD, SECOND_BOARD)

    with caplog.at_level(logging.WARNING, logger="app.infrastructure.composition"):
        registry = build_source_registry(
            configured,
            job_sources=build_greenhouse_sources(
                configured, boards=configured.sources.greenhouse.boards
            ),
        )

    registered = registry.job_sources()
    assert [source.name for source in registered] == ["greenhouse", "greenhouse"]
    assert [source.identity for source in registered] == [BOARD, SECOND_BOARD]
    assert "already holds" not in caplog.text
    # A name answers with the first registration; an identity answers with its own.
    assert registry.get_job_source("greenhouse") is registered[0]
    assert registry.get_job_source("greenhouse", identity=SECOND_BOARD) is registered[1]
    assert len(asyncio.run(registry.configured_sources())) == 2


def test_both_composition_roots_register_every_configured_board(settings: Settings) -> None:
    """Parity between the two roots, per board rather than per kind.

    The API's `_publish_providers` and the worker's `build_runtime`
    both flatten `build_configured_sources` through
    `build_source_registry`, so a scheduled discovery run searches
    every board a `POST /api/search` would. The worker's own tuple
    holding them all is the property this pins: one configured list,
    two processes, the same boards.
    """
    configured = _with_boards(settings, BOARD, SECOND_BOARD)

    api = create_app(configured).state.sources
    worker = _worker_runtime(configured)

    assert api is not None
    assert [source.identity for source in api.job_sources()] == [BOARD, SECOND_BOARD]
    assert [source.name for source in worker.sources] == ["greenhouse", "greenhouse"]
    assert [source.identity for source in worker.sources] == [BOARD, SECOND_BOARD]


def test_a_board_the_policy_forbids_is_left_unregistered(
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Default-deny, across the whole composition root rather than one builder.

    Greenhouse is absent from this deployment's allow-list, so the
    configured boards register nothing — logged, with the source's
    name and no URL or token — and the process still builds: an app
    that starts with no sources is the honest state for a policy
    that forbids the only kind configured. Every board is refused,
    not just one: the gate answers about the kind, so no board of a
    forbidden kind gets in behind the others.
    """
    refused = _without_greenhouse(_with_boards(settings, BOARD, SECOND_BOARD))
    assert "greenhouse" not in refused.compliance.allowed_sources

    with caplog.at_level(logging.WARNING, logger="app.infrastructure.composition"):
        registry = build_source_registry(
            refused,
            job_sources=build_greenhouse_sources(refused, boards=refused.sources.greenhouse.boards),
        )
    assert list(registry.job_sources()) == []
    assert caplog.text.count("compliance policy refuses") == 2

    app = create_app(refused)

    assert app.state.sources is not None, "the app must build with a forbidden board"
    assert list(app.state.sources.job_sources()) == []


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def test_a_wired_scorer_scores_the_shortlist(harness: Callable[..., Harness]) -> None:
    """`app.state.scorer` reaches the pipeline, and the run publishes `job.scored`.

    The observable is the run's own scored count and the event on the bus, not a
    spy on the scorer: an unwired pipeline publishes nothing at all, which is the
    gap this pins shut.
    """
    built = harness(postings=[_posting()], scorer=_RecordingScorer())
    run_key = Harness.key("wired-scorer")

    built.start(run_key)
    finished = built.await_run(run_key)

    assert finished["jobs_scored"] == 1
    assert "job.scored" in built.bus.names()


def test_an_unwired_scorer_publishes_nothing(harness: Callable[..., Harness]) -> None:
    """The other half of the same contract: no scorer, no `job.scored`."""
    built = harness(postings=[_posting()], scorer=None)
    run_key = Harness.key("unwired-scorer")

    built.start(run_key)
    finished = built.await_run(run_key)

    assert finished["jobs_scored"] == 0
    assert "job.scored" not in built.bus.names()
    assert built.app.state.scorer is None


def test_the_database_scorer_scores_against_the_stored_facts() -> None:
    """The cascade the composition root builds, over the candidate's own facts.

    The facts are read per call rather than captured at startup, so a fact added
    after the process started is a fact the scorer can see; and an unchanged fact
    set keeps the cascade's caches, so the same posting is analysed once.
    """
    facts = [_fact("Python")]
    repositories = _FakeRepositories(facts)
    llm = FakeLLMProvider()
    llm.when(purpose="job_matching").returns(dict(SCRIPTED_ANALYSIS))
    scorer = DatabaseFitScorer(
        llm=llm,
        embeddings=_ConstantEmbeddings(),
        uow_factory=lambda: _FakeUnitOfWork(repositories),
        candidate_id=SCORING_CANDIDATE,
        clock=FrozenClock(datetime(2026, 1, 15, tzinfo=UTC)),
    )

    first = asyncio.run(scorer.score(_scored_job(), preferences=SearchPreferences()))
    second = asyncio.run(scorer.score(_scored_job(), preferences=SearchPreferences()))

    assert first.score == 72
    assert second.score == 72
    # The facts were read on every call - they can change under a long-lived
    # process - but the analysis of an unchanged posting under an unchanged
    # profile was paid for once.
    assert repositories.career_facts.calls == 2
    assert len(llm.calls_for("job_matching")) == 1

    facts.append(_fact("FastAPI"))
    third = asyncio.run(scorer.score(_scored_job(), preferences=SearchPreferences()))

    assert third.score == 72
    assert len(llm.calls_for("job_matching")) == 2, (
        "a changed fact set must rebuild the cascade rather than answer from "
        "the previous profile's caches"
    )


def test_build_job_scorer_needs_both_model_ports(settings: Settings) -> None:
    """Half a cascade is worse than none: a stage that prunes or fails, silently.

    Scoring is on by default, so with both ports present the two ports are the
    only thing that can stand between the pipeline and a scorer.
    """
    enabled = settings.model_copy(update={"scoring": ScoringSettings(enabled=True)})
    without_llm = build_job_scorer(
        enabled,
        llm=None,
        embeddings=FakeEmbeddingProvider(),
        uow_factory=lambda: None,
        candidate_id=SCORING_CANDIDATE,
    )
    without_embeddings = build_job_scorer(
        enabled,
        llm=FakeLLMProvider(),
        embeddings=None,
        uow_factory=lambda: None,
        candidate_id=SCORING_CANDIDATE,
    )
    both = build_job_scorer(
        enabled,
        llm=FakeLLMProvider(),
        embeddings=FakeEmbeddingProvider(),
        uow_factory=lambda: None,
        candidate_id=SCORING_CANDIDATE,
    )

    assert without_llm is None
    assert without_embeddings is None
    assert both is not None


def test_build_job_scorer_is_absent_when_scoring_is_switched_off(
    settings: Settings,
) -> None:
    """The operator's switch, read before the ports are even looked at.

    Both ports are supplied here and the scorer is still absent, so what decided
    it was the switch and not a broken wiring. The same call with the switch on
    builds one, which is what proves the rest of the LLM surface is untouched:
    the ports are still usable, the pipeline simply is not scoring with them.
    """
    off = settings.model_copy(update={"scoring": ScoringSettings(enabled=False)})
    on = settings.model_copy(update={"scoring": ScoringSettings(enabled=True)})
    ports = {
        "llm": FakeLLMProvider(),
        "embeddings": FakeEmbeddingProvider(),
        "uow_factory": lambda: None,
        "candidate_id": SCORING_CANDIDATE,
    }

    assert off.scoring.enabled is False
    assert build_job_scorer(off, **ports) is None
    assert build_job_scorer(on, **ports) is not None


# ---------------------------------------------------------------------------
# Exchange rates
# ---------------------------------------------------------------------------


def test_build_fx_provider_returns_the_named_provider(settings: Settings) -> None:
    """Frankfurter needs no credential, so it is built; the others are not faked.

    The switch is on here, because rates are off by default and a deployment
    that wants them has to say so first.
    """
    assert settings.fx.default_provider == "frankfurter"
    enabled = settings.model_copy(update={"fx": FXSettings(enabled=True)})
    credentialed = settings.model_copy(
        update={"fx": FXSettings(default_provider="openexchangerates", enabled=True)}
    )

    provider = build_fx_provider(enabled)
    unimplemented = build_fx_provider(credentialed)

    assert isinstance(provider, FrankfurterRateProvider)
    assert provider.requires_credentials is False
    assert unimplemented is None, (
        "an unimplemented provider must be absent, not a plausible-looking one"
    )


def test_build_fx_provider_is_absent_when_the_switch_is_off(settings: Settings) -> None:
    """Off is the default, and the off state is a real absence.

    Nothing is built, so the FX slot stays unset and a cross-currency
    comparison answers `SALARY_UNKNOWN` rather than being compared against a
    rate no provider ever published. The switch is read before the provider,
    so a deployment that never asked for rates gets no provider at all - and
    the credential a named provider would need is never even looked at.
    """
    assert settings.fx.enabled is False
    explicit = settings.model_copy(update={"fx": FXSettings(enabled=False)})

    assert build_fx_provider(settings) is None
    assert build_fx_provider(explicit) is None


def _frankfurter(handler: Any) -> FrankfurterRateProvider:
    return FrankfurterRateProvider(
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        clock=FrozenClock(datetime(2026, 1, 15, 12, 0, tzinfo=UTC)),
    )


def test_frankfurter_reports_the_rate_the_api_published() -> None:
    """The published date is the rate's timestamp, not the moment of the request."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["from"] == "USD"
        assert request.url.params["to"] == "EGP"
        return httpx.Response(
            200,
            json={"amount": 1.0, "base": "USD", "date": "2026-01-14", "rates": {"EGP": 48.5}},
        )

    rate = asyncio.run(_frankfurter(handler).get_rate("USD", "EGP"))

    assert rate is not None
    assert rate.rate == Decimal("48.5")
    assert rate.base == "USD"
    assert rate.quote == "EGP"
    assert rate.source == "frankfurter"
    assert rate.rate_timestamp == datetime(2026, 1, 14, tzinfo=UTC)
    assert rate.fetched_at == datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def test_frankfurter_answers_none_for_a_pair_it_cannot_quote() -> None:
    """An omitted currency is "no rate", which is `SALARY_UNKNOWN` upstream."""
    provider = _frankfurter(
        lambda request: httpx.Response(
            200, json={"amount": 1.0, "base": "USD", "date": "2026-01-14", "rates": {}}
        )
    )

    assert asyncio.run(provider.get_rate("USD", "EGP")) is None
    assert asyncio.run(provider.get_rate("USD", "USD")) is None, "an identical pair is not a rate"


def test_frankfurter_never_invents_a_rate_from_an_unusable_payload() -> None:
    """A payload with no date cannot be aged, so it is not a rate.

    A missing date, a non-numeric rate and a zero rate all answer `None`; each
    would otherwise become a number the salary policy treats as current, and a
    wrong salary floor is worse than an unknown one. A payload quoting a
    different base than the one asked for is a provider defect and is refused.
    """
    no_date = _frankfurter(
        lambda request: httpx.Response(200, json={"base": "USD", "rates": {"EGP": 48.5}})
    )
    not_a_number = _frankfurter(
        lambda request: httpx.Response(
            200, json={"base": "USD", "date": "2026-01-14", "rates": {"EGP": "n/a"}}
        )
    )
    zero = _frankfurter(
        lambda request: httpx.Response(
            200, json={"base": "USD", "date": "2026-01-14", "rates": {"EGP": 0}}
        )
    )
    wrong_base = _frankfurter(
        lambda request: httpx.Response(
            200, json={"base": "EUR", "date": "2026-01-14", "rates": {"EGP": 48.5}}
        )
    )

    assert asyncio.run(no_date.get_rate("USD", "EGP")) is None
    assert asyncio.run(not_a_number.get_rate("USD", "EGP")) is None
    assert asyncio.run(zero.get_rate("USD", "EGP")) is None
    with pytest.raises(PermanentError):
        asyncio.run(wrong_base.get_rate("USD", "EGP"))


def test_frankfurter_classifies_failures_instead_of_quoting_through_them() -> None:
    """A 404 is "no rate"; a 5xx is retryable; a non-JSON body is not a payload."""
    missing = _frankfurter(lambda request: httpx.Response(404, json={"error": "unknown"}))
    broken = _frankfurter(lambda request: httpx.Response(200, text="not json"))
    server_error = _frankfurter(lambda request: httpx.Response(503, json={}))

    assert asyncio.run(missing.get_rate("USD", "EGP")) is None
    with pytest.raises(PermanentError):
        asyncio.run(broken.get_rate("USD", "EGP"))
    with pytest.raises(TransientError):
        asyncio.run(server_error.get_rate("USD", "EGP"))


def test_an_unwired_fx_provider_cannot_enforce_a_foreign_floor(
    harness: Callable[..., Harness],
) -> None:
    """No rate means no comparison: the floor is not enforced, and nothing says so.

    `SALARY_UNKNOWN` is the least severe outcome the salary policy has, so a run
    that cannot convert a posting's salary *passes* it rather than refusing it -
    which is why this posting survives a floor it misses by half. That is the
    cost of the missing provider, pinned as it is rather than described: an
    unwired process cannot enforce a cross-currency floor.
    """
    built = harness(
        postings=[_posting(salary_raw="$4000 - $5000 monthly", currency_raw="USD")],
        scorer=None,
        salary_floors={"EGP/MONTH": 500_000},
    )
    run_key = Harness.key("no-fx")

    built.start(run_key)
    finished = built.await_run(run_key)

    assert finished["status"] == "COMPLETED"
    assert finished["jobs_discovered"] == 1
    assert finished["jobs_filtered_out"] == 0
    assert "job.filtered" not in built.bus.names()


def test_a_seeded_fx_provider_enforces_the_floor(harness: Callable[..., Harness]) -> None:
    """The same posting and the same floor, with a rate: the comparison happens.

    This is the difference a wired provider makes, and the reason the composition
    matters: the run's verdict changes because the port behind it is no longer
    the one that quotes nothing. The rate is a double's, seeded, never guessed.
    """
    fx = FakeFXRateProvider({"USD/EGP": Decimal("50")}, rate_timestamp=datetime.now(UTC))
    built = harness(
        postings=[_posting(salary_raw="$4000 - $5000 monthly", currency_raw="USD")],
        scorer=None,
        fx_provider=fx,
        salary_floors={"EGP/MONTH": 500_000},
    )
    run_key = Harness.key("seeded-fx")

    built.start(run_key)
    finished = built.await_run(run_key)

    assert fx.calls == ["USD/EGP"], "the provider was never asked"
    assert finished["jobs_filtered_out"] == 1
    filtered = [event for event in built.bus.published if event.name == "job.filtered"]
    assert filtered, "the posting was dropped without a recorded reason"
    assert "below_minimum" in filtered[0].payload["reasons"]


def test_no_provider_is_ever_a_guessed_rate(harness: Callable[..., Harness]) -> None:
    """The unwired provider's answer for any pair is `None`, never `1.0`."""
    built = harness(postings=[_posting()])
    provider = discovery.get_fx_provider(_request_for(built.app))

    assert asyncio.run(provider.get_rate("USD", "EGP")) is None
    assert asyncio.run(provider.get_rate("EUR", "EGP")) is None


# ---------------------------------------------------------------------------
# ATS adapters
# ---------------------------------------------------------------------------


def test_every_vendor_adapter_is_registered() -> None:
    """The registered vendor adapters are reachable, and every other URL still resolves.

    The generic adapter is the fallback, so this changes nothing for a host no
    vendor claims - which is what makes registering them safe.
    """
    registry = build_ats_registry()

    cases = {
        "https://boards.greenhouse.io/acme/jobs/1": GreenhouseAdapter,
        "https://jobs.lever.co/acme/1": LeverAdapter,
        "https://acme.lever.co/jobs/1": LeverAdapter,
        "https://jobs.ashbyhq.com/acme/1": AshbyAdapter,
        "https://acme.wd1.myworkdayjobs.com/en-US/jobs": WorkdayAdapter,
    }
    for url, expected in cases.items():
        assert isinstance(registry.ats_for(url), expected), url

    assert isinstance(registry.ats_for("https://careers.example.test/jobs/1"), GenericATSAdapter)


def test_the_applications_router_resolves_vendors_too() -> None:
    """The dependency the applications router uses is the composed registry."""
    from app.interfaces.api.routers import applications

    resolver = applications.get_ats()

    assert isinstance(resolver.ats_for("https://boards.greenhouse.io/a/jobs/1"), GreenhouseAdapter)
