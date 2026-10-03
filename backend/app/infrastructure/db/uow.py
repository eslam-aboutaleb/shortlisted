"""Unit of Work: the single transaction boundary for a use case.

Repositories come from the UoW, never from a constructor, so a use case cannot
accidentally commit half its work. Nesting is not supported on purpose: a
nested use case joins the caller's transaction rather than opening a second
one, because a second connection would make a partial commit invisible.
"""

from __future__ import annotations

from types import TracebackType
from typing import Any, Self

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.domain.common.errors import PermanentError
from app.domain.ports import UnitOfWork


class _RepositoryBag:
    """Repositories, created once per UoW and sharing its session."""

    def __init__(self, session: Any) -> None:
        from app.infrastructure.db.repositories.in_memory.candidate_profile import (
            InMemoryCandidateProfileRepository,
        )
        from app.infrastructure.db.repositories.in_memory.career_fact import (
            InMemoryCareerFactRepository,
        )
        from app.infrastructure.db.repositories.in_memory.resume import (
            InMemoryResumeRepository,
        )
        from app.infrastructure.db.repositories.in_memory.settings import (
            InMemorySettingsRepository,
        )

        self.session = session
        self.candidate_profiles = InMemoryCandidateProfileRepository(session)
        self.resumes = InMemoryResumeRepository(session)
        self.career_facts = InMemoryCareerFactRepository(session)
        self.settings = InMemorySettingsRepository(session)

    async def flush(self) -> None:
        await self.session.flush()


class SqlAlchemyUnitOfWork(UnitOfWork):
    """Async SQLAlchemy UoW.

    Usage:

        async with SqlAlchemyUnitOfWork() as uow:
            profile = await uow.repositories.candidate_profiles.get(...)
            ...
            await uow.commit()

    Exiting without `commit()` rolls back, so an exception part-way through a
    use case cannot leave a half-written profile.
    """

    def __init__(
        self,
        *,
        engine: AsyncEngine | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        schema: str | None = None,
    ) -> None:
        self._engine = engine
        self._session_factory = session_factory
        self._schema = schema
        self._session: AsyncSession | None = None
        self._owns_engine = False
        self.repositories: _RepositoryBag | None = None
        self._committed = False

    async def __aenter__(self) -> Self:
        if self._session is not None:
            raise PermanentError(
                "a UnitOfWork cannot be nested; join the caller's transaction instead"
            )
        if self._session_factory is None:
            from app.infrastructure.db.engine import build_engine, get_session_factory

            if self._engine is None:
                self._engine = build_engine()
                self._owns_engine = True
            self._session_factory = (
                get_session_factory()
                if self._engine is None
                else (
                    async_sessionmaker(bind=self._engine, expire_on_commit=False, autoflush=False)
                )
            )
        self._session = self._session_factory()
        self.repositories = _RepositoryBag(self._session)
        self._committed = False
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if exc_type is not None or not self._committed:
                await self.rollback()
        finally:
            if self._session is not None:
                await self._session.close()
                self._session = None
            self.repositories = None
            if self._owns_engine and self._engine is not None:
                await self._engine.dispose()
                self._engine = None

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise PermanentError("the UnitOfWork is not active")
        return self._session

    def _repositories(self) -> _RepositoryBag:
        if self.repositories is None:
            raise PermanentError("the UnitOfWork is not active")
        return self.repositories

    async def commit(self) -> None:
        await self._repositories().flush()
        await self.session.commit()
        self._committed = True

    async def rollback(self) -> None:
        await self.session.rollback()
        self._committed = False

    async def flush(self) -> None:
        await self._repositories().flush()


class InMemoryUnitOfWork(SqlAlchemyUnitOfWork):
    """UoW over an in-memory session, for unit tests.

    The repositories are in-memory, so this needs no database at all; it keeps
    the same `commit`/`rollback` semantics so a test exercises the use case's
    transactional behaviour rather than a special case.
    """

    def __init__(self) -> None:
        self._session = None
        self._committed = False
        self._owns_engine = False
        self._engine = None
        self._session_factory = None
        self._schema = None
        self.repositories = None
        self._bag: Any = None

    async def __aenter__(self) -> Self:
        from app.infrastructure.db.repositories.in_memory._base import MemorySession

        self._session = MemorySession()  # type: ignore[assignment]
        self.repositories = _RepositoryBag(self._session)
        self._committed = False
        return self

    def _repositories(self) -> _RepositoryBag:
        if self.repositories is None:
            raise PermanentError("the UnitOfWork is not active")
        return self.repositories

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is not None or not self._committed:
            await self.rollback()
        self._session = None
        self.repositories = None

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise PermanentError("the UnitOfWork is not active")
        return self._session


__all__ = ["InMemoryUnitOfWork", "SqlAlchemyUnitOfWork"]
