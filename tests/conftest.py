"""Shared test fixtures for the whole suite.

Marker policy and the default `-m "not llm and not eval"` filter live in
`backend/pyproject.toml`; this file supplies the fixtures and enforces the
"no real I/O in unit tests" rule.

Container fixtures are session-scoped: starting Postgres per test would dominate
the suite's runtime. They skip cleanly when Docker is unavailable so a developer
without Docker can still run the unit suite.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from app.config.settings import Settings, load_settings
from app.domain.common.clock import FrozenClock, SeededRandomSource, SequentialGenerator
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId
from app.infrastructure.fx.fake_fx import FakeFXRateProvider
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.infrastructure.notifications.fake_notification import FakeNotificationProvider

if TYPE_CHECKING:
    from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

FIXED_NOW = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
    "tailoring": "test/tailoring",
}


@pytest.fixture(scope="session", autouse=True)
def _integration_database_environment() -> Iterator[None]:
    """Module-scoped Alembic subprocesses must use the test database too."""
    port = os.environ.get("POSTGRES_PORT", "5432")
    dsn = os.environ.get(
        "APP_TEST__DATABASE_URL",
        f"postgresql+asyncpg://jobagent:jobagent@127.0.0.1:{port}/jobagent",
    )
    sync_dsn = os.environ.get("APP_TEST__DATABASE_SYNC_URL", dsn.replace("+asyncpg", "+psycopg"))
    with pytest.MonkeyPatch.context() as patch:
        for key in [key for key in os.environ if key.startswith("APP_")]:
            patch.delenv(key, raising=False)
        patch.setenv("APP_DATABASE__URL", dsn)
        patch.setenv("APP_DATABASE__SYNC_URL", sync_dsn)
        patch.setenv("APP_TEST__DATABASE_URL", dsn)
        patch.setenv("APP_TEST__DATABASE_SYNC_URL", sync_dsn)
        patch.setenv("APP_ENVIRONMENT", "test")
        patch.setenv("APP_SECURITY__MASTER_KEY", "test-only-master-key-not-a-secret")
        # Module/session fixtures run before function-scoped isolation. Their
        # Alembic/worker subprocesses need a complete, synthetic configuration
        # even in CI, where there is no developer .env to fill the missing roles.
        for role, model in LLM_MODELS.items():
            patch.setenv(f"APP_LLM__MODELS__{role.upper()}", model)
        yield


# ---------------------------------------------------------------------------
# Clock / randomness
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def isolated_environment(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[None]:
    """Hermetic environment for every test.

    Importing `litellm` calls `load_dotenv()`, which writes the developer's
    `.env` into `os.environ` for the whole process. A test that builds
    `Settings(_env_file=None)` then still sees those variables, so an override
    silently loses to the developer's real configuration and the result depends
    on test order.

    Each test therefore starts from an environment containing no `APP_*` keys,
    and any mutation is undone afterwards. Test LLM models and test environment
    are injected hermetically, except in configuration/cipher negative tests.
    """
    test_dsn = os.environ["APP_TEST__DATABASE_URL"]
    test_sync_dsn = os.environ["APP_TEST__DATABASE_SYNC_URL"]
    for key in [k for k in os.environ if k.startswith("APP_")]:
        monkeypatch.delenv(key, raising=False)
    # A function-scoped override may resolve the shared Settings fixture only
    # after this fixture starts. Keep its explicitly selected test DSNs available.
    monkeypatch.setenv("APP_TEST__DATABASE_URL", test_dsn)
    monkeypatch.setenv("APP_TEST__DATABASE_SYNC_URL", test_sync_dsn)
    module_name = request.module.__name__ if request.module else ""
    if not (
        module_name.endswith("test_settings")
        or (module_name.endswith("test_cipher") and "crypto" not in module_name)
    ):
        for role, model in LLM_MODELS.items():
            monkeypatch.setenv(f"APP_LLM__MODELS__{role.upper()}", model)
        monkeypatch.setenv("APP_ENVIRONMENT", "test")
        if request.node.get_closest_marker("integration"):
            monkeypatch.setenv("APP_DATABASE__URL", test_dsn)
            monkeypatch.setenv("APP_DATABASE__SYNC_URL", test_sync_dsn)
        monkeypatch.setenv("APP_SECURITY__MASTER_KEY", "test-only-master-key-not-a-secret")
    yield


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> Iterator[None]:
    """The settings singleton must not leak between tests."""
    from app.config.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _mock_celery_send_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never reach a real message broker in the test suite."""
    from app.infrastructure.queue.celery_app import celery_app

    monkeypatch.setattr(celery_app, "send_task", lambda *args, **kwargs: None)


@pytest.fixture
def frozen_clock() -> FrozenClock:
    """A clock at a fixed instant. Tests move it explicitly."""
    return FrozenClock(FIXED_NOW)


@pytest.fixture
def seeded_random() -> SeededRandomSource:
    return SeededRandomSource(seed=1234)


@pytest.fixture
def id_generator() -> SequentialGenerator:
    return SequentialGenerator("test")


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    """Valid settings pointed at a throwaway directory, with no real secrets.

    Session-scoped: settings are inherently process-level, and module-scoped
    fixtures (the migration runner) need them.
    """
    tmp_path = tmp_path_factory.mktemp("settings")
    port = os.environ.get("POSTGRES_PORT") or os.environ.get("APP_DATABASE__PORT") or "5432"
    return load_settings(
        _env_file=None,
        environment="test",
        # Pointed at the compose database so `make migrate` has a target.
        database={
            "url": os.environ.get(
                "APP_TEST__DATABASE_URL",
                f"postgresql+asyncpg://jobagent:jobagent@127.0.0.1:{port}/jobagent",
            ),
            "sync_url": os.environ.get(
                "APP_TEST__DATABASE_SYNC_URL",
                f"postgresql+psycopg://jobagent:jobagent@127.0.0.1:{port}/jobagent",
            ),
        },
        redis={"url": "redis://127.0.0.1:6379/15"},
        llm={
            "models": LLM_MODELS,
            "prices": {
                model: {
                    "input_per_token": "0",
                    "output_per_token": "0",
                    "version": "explicit-synthetic-free-fixture-v1",
                }
                for model in LLM_MODELS.values()
            },
        },
        browser={
            "user_data_dir": tmp_path / "browser",
            "profile_dir": tmp_path / "browser" / "profile",
        },
        storage={"local_root": tmp_path / "storage"},
        security={"master_key": "test-master-key-not-a-real-secret"},
    )


# ---------------------------------------------------------------------------
# Candidate
# ---------------------------------------------------------------------------


@pytest.fixture
def candidate_id() -> CandidateId:
    return DEFAULT_CANDIDATE_ID


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_llm() -> FakeLLMProvider:
    """A scripted LLM. No test may reach a real provider without the `llm` marker."""
    return FakeLLMProvider()


@pytest.fixture
def fake_fx() -> FakeFXRateProvider:
    return FakeFXRateProvider()


@pytest.fixture
def fake_notification() -> FakeNotificationProvider:
    return FakeNotificationProvider()


# ---------------------------------------------------------------------------
# Containers
# ---------------------------------------------------------------------------


def _docker_available() -> bool:
    """Whether testcontainers can start a container.

    Uses the Docker SDK's own ping rather than shelling out to the `docker`
    CLI: the CLI lives inside the Docker Desktop app bundle and is usually not
    on PATH, so a subprocess check would skip the whole integration suite on a
    machine where Docker works perfectly well.
    """
    if os.environ.get("SKIP_CONTAINERS") == "1":
        return False
    try:
        import docker
    except ImportError:
        return False
    try:
        docker.from_env().ping()
    except Exception:
        return False
    return True


@pytest.fixture(scope="session")
def postgres_container() -> Iterator[str]:
    """A disposable PostgreSQL 16 + pgvector, or a skip.

    `TEST_POSTGRES_URL` (a `postgresql+psycopg://` URL to a server that
    may create databases and the `vector` extension) stands in for the
    container on a machine with no Docker.
    """
    override = os.environ.get("TEST_POSTGRES_URL")
    if override:
        yield override
        return
    if not _docker_available():
        pytest.skip("Docker is not available; integration tests are skipped")
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("pgvector/pgvector:pg16", driver="psycopg") as pg:
        # The extension must exist before migrations run.
        yield pg.get_connection_url()


@pytest.fixture(scope="session")
def redis_container() -> Iterator[str]:
    """A disposable Redis, or a skip.

    `TEST_REDIS_URL` stands in for the container on a machine with no Docker.
    """
    override = os.environ.get("TEST_REDIS_URL")
    if override:
        yield override
        return
    if not _docker_available():
        pytest.skip("Docker is not available; integration tests are skipped")
    from testcontainers.community.redis import RedisContainer

    with RedisContainer("redis:7-alpine") as rc:
        yield f"redis://{rc.get_container_host_ip()}:{rc.get_exposed_port(6379)}"


@pytest.fixture
async def pg_dsn(postgres_container: str) -> AsyncIterator[str]:
    """Async SQLAlchemy URL for the containerised database."""
    dsn = postgres_container.replace("postgresql+psycopg://", "postgresql+asyncpg://")
    yield dsn


@pytest.fixture
async def pg_uow(pg_dsn: str) -> AsyncIterator[SqlAlchemyUnitOfWork]:
    """A migrated, isolated database and a UnitOfWork bound to it.

    Each test gets its own schema so ordering never matters and a failed test
    cannot leave state behind for the next one.
    """
    import uuid

    from sqlalchemy.ext.asyncio import create_async_engine

    from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

    engine = create_async_engine(pg_dsn, echo=False)
    schema = f"test_{uuid.uuid4().hex[:12]}"
    async with engine.begin() as conn:
        await conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    try:
        uow = SqlAlchemyUnitOfWork(engine=engine, schema=schema)
        async with uow:
            yield uow
    finally:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        await engine.dispose()
