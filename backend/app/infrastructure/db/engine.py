"""Async engine and session factory.

One engine per process, created lazily. The Celery worker, the API and the
LangGraph checkpointer each get their own; they must not share a pool across
event loops, which is the classic source of "attached to a different loop"
errors when Playwright and Postgres end up in the same process.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config.settings import Settings, get_settings
from app.domain.common.errors import TransientError


def build_engine(settings: Settings | None = None, *, dsn: str | None = None) -> AsyncEngine:
    """Create an async engine from settings or an explicit DSN."""
    config = settings or get_settings()
    url = dsn or config.database.url
    return create_async_engine(
        url,
        echo=config.database.echo,
        pool_size=config.database.pool_size,
        max_overflow=config.database.max_overflow,
        pool_timeout=config.database.pool_timeout_seconds,
        pool_pre_ping=True,
        # A leaked connection must fail loudly in a test, not silently
        # serialize the suite behind the pool size.
        connect_args={"server_settings": {"application_name": config.observability.service_name}},
    )


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    return build_engine()


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Session factory bound to the process engine."""
    return async_sessionmaker(
        bind=get_engine(),
        expire_on_commit=False,
        autoflush=False,
    )


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """A session with a real transaction boundary.

    Commits on clean exit, rolls back on error. Prefer the UnitOfWork for
    use cases; this exists for scripts, health checks and migrations.
    """
    factory = get_session_factory()
    session = factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def check_database(settings: Settings | None = None) -> bool:
    """Liveness probe for `/api/health`. Never raises."""
    try:
        engine = build_engine(settings) if settings else get_engine()
        async with engine.connect() as conn:
            from sqlalchemy import text

            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
    finally:
        if settings:
            await engine.dispose()


async def require_database(settings: Settings | None = None) -> None:
    """Raise a classified error when the database is unreachable."""
    if not await check_database(settings):
        raise TransientError("database is unreachable")


__all__ = [
    "build_engine",
    "check_database",
    "get_engine",
    "get_session_factory",
    "require_database",
    "session_scope",
]
