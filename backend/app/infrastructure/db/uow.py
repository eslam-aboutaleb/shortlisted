"""Unit of Work: the single transaction boundary for a use case.

Repositories come from the UoW, never from a constructor, so a use case cannot
accidentally commit half its work. Nesting is not supported on purpose: a
nested use case joins the caller's transaction rather than opening a second
one, because a second connection would make a partial commit invisible.
"""

from __future__ import annotations

from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.domain.common.errors import PermanentError
from app.domain.ports import SearchCampaignRepository, UnitOfWork

if TYPE_CHECKING:
    from app.infrastructure.db.repositories.in_memory.answer import (
        InMemoryAnswerRepository,
    )
    from app.infrastructure.db.repositories.in_memory.application import (
        InMemoryApplicationRepository,
    )
    from app.infrastructure.db.repositories.in_memory.assistant_thread import (
        InMemoryAssistantThreadRepository,
    )
    from app.infrastructure.db.repositories.in_memory.automation import (
        InMemoryAutomationPolicyRepository,
    )
    from app.infrastructure.db.repositories.in_memory.batch_run import (
        InMemoryBatchRunRepository,
    )
    from app.infrastructure.db.repositories.in_memory.candidate_profile import (
        InMemoryCandidateProfileRepository,
    )
    from app.infrastructure.db.repositories.in_memory.career_fact import (
        InMemoryCareerFactRepository,
    )
    from app.infrastructure.db.repositories.in_memory.job import (
        InMemoryJobRepository,
    )
    from app.infrastructure.db.repositories.in_memory.job_interest import (
        InMemoryNotInterestedRepository,
    )
    from app.infrastructure.db.repositories.in_memory.job_match import (
        InMemoryJobMatchRepository,
    )
    from app.infrastructure.db.repositories.in_memory.job_store import (
        InMemoryJobStore,
    )
    from app.infrastructure.db.repositories.in_memory.resume import (
        InMemoryResumeRepository,
    )
    from app.infrastructure.db.repositories.in_memory.search_matrix import (
        InMemorySearchMatrixStore,
    )
    from app.infrastructure.db.repositories.in_memory.search_run import (
        InMemorySearchRunStore,
    )
    from app.infrastructure.db.repositories.in_memory.settings import (
        InMemorySettingsRepository,
    )
    from app.infrastructure.db.repositories.in_memory.tool_connection import (
        InMemoryToolConnectionRepository,
    )
    from app.infrastructure.db.repositories.in_memory.user import (
        InMemoryUserRepository,
    )
    from app.infrastructure.db.repositories.in_memory.user_decision import (
        InMemoryUserDecisionRepository,
    )
    from app.infrastructure.db.repositories.sql.answer import (
        SqlAnswerRepository,
    )
    from app.infrastructure.db.repositories.sql.application import (
        SqlApplicationRepository,
    )
    from app.infrastructure.db.repositories.sql.assistant_thread import (
        SqlAssistantThreadRepository,
    )
    from app.infrastructure.db.repositories.sql.automation import (
        SqlAutomationPolicyRepository,
    )
    from app.infrastructure.db.repositories.sql.batch_run import (
        SqlBatchRunRepository,
    )
    from app.infrastructure.db.repositories.sql.candidate_profile import (
        SqlCandidateProfileRepository,
    )
    from app.infrastructure.db.repositories.sql.career_fact import (
        SqlCareerFactRepository,
    )
    from app.infrastructure.db.repositories.sql.job import SqlJobRepository
    from app.infrastructure.db.repositories.sql.job_interest import (
        SqlNotInterestedRepository,
    )
    from app.infrastructure.db.repositories.sql.job_match import (
        SqlJobMatchRepository,
    )
    from app.infrastructure.db.repositories.sql.job_store import SqlJobStore
    from app.infrastructure.db.repositories.sql.resume import (
        SqlResumeRepository,
    )
    from app.infrastructure.db.repositories.sql.search_matrix import (
        SqlSearchMatrixStore,
    )
    from app.infrastructure.db.repositories.sql.search_run import (
        SqlSearchRunStore,
    )
    from app.infrastructure.db.repositories.sql.settings import (
        SqlSettingsRepository,
    )
    from app.infrastructure.db.repositories.sql.tool_connection import (
        SqlToolConnectionRepository,
    )
    from app.infrastructure.db.repositories.sql.user import (
        SqlUserRepository,
    )
    from app.infrastructure.db.repositories.sql.user_decision import (
        SqlUserDecisionRepository,
    )


class _RepositoryBag:
    """SQL repositories, created once per UoW and sharing its session.

    The attributes are the union of the SQL and in-memory
    implementations: `InMemoryUnitOfWork` swaps the bag for the
    in-memory one, and every method a use case calls exists on
    both with the same signature.
    """

    candidate_profiles: SqlCandidateProfileRepository | InMemoryCandidateProfileRepository
    users: SqlUserRepository | InMemoryUserRepository
    resumes: SqlResumeRepository | InMemoryResumeRepository
    applications: SqlApplicationRepository | InMemoryApplicationRepository
    answers: SqlAnswerRepository | InMemoryAnswerRepository
    career_facts: SqlCareerFactRepository | InMemoryCareerFactRepository
    settings: SqlSettingsRepository | InMemorySettingsRepository
    jobs: SqlJobRepository | InMemoryJobRepository
    job_matches: SqlJobMatchRepository | InMemoryJobMatchRepository
    not_interested: SqlNotInterestedRepository | InMemoryNotInterestedRepository
    user_decisions: SqlUserDecisionRepository | InMemoryUserDecisionRepository
    search_runs: SqlSearchRunStore | InMemorySearchRunStore
    search_matrix: SqlSearchMatrixStore | InMemorySearchMatrixStore
    job_store: SqlJobStore | InMemoryJobStore
    automation_policies: SqlAutomationPolicyRepository | InMemoryAutomationPolicyRepository
    batch_runs: SqlBatchRunRepository | InMemoryBatchRunRepository
    assistant_threads: SqlAssistantThreadRepository | InMemoryAssistantThreadRepository
    tool_connections: SqlToolConnectionRepository | InMemoryToolConnectionRepository
    search_campaigns: SearchCampaignRepository

    def __init__(self, session: Any) -> None:
        from app.infrastructure.db.repositories.sql.answer import (
            SqlAnswerRepository,
        )
        from app.infrastructure.db.repositories.sql.application import (
            SqlApplicationRepository,
        )
        from app.infrastructure.db.repositories.sql.assistant_thread import (
            SqlAssistantThreadRepository,
        )
        from app.infrastructure.db.repositories.sql.automation import (
            SqlAutomationPolicyRepository,
        )
        from app.infrastructure.db.repositories.sql.batch_run import (
            SqlBatchRunRepository,
        )
        from app.infrastructure.db.repositories.sql.candidate_profile import (
            SqlCandidateProfileRepository,
        )
        from app.infrastructure.db.repositories.sql.career_fact import (
            SqlCareerFactRepository,
        )
        from app.infrastructure.db.repositories.sql.job import SqlJobRepository
        from app.infrastructure.db.repositories.sql.job_interest import (
            SqlNotInterestedRepository,
        )
        from app.infrastructure.db.repositories.sql.job_match import (
            SqlJobMatchRepository,
        )
        from app.infrastructure.db.repositories.sql.job_store import SqlJobStore
        from app.infrastructure.db.repositories.sql.resume import (
            SqlResumeRepository,
        )
        from app.infrastructure.db.repositories.sql.search_campaign import (
            SqlSearchCampaignRepository,
        )
        from app.infrastructure.db.repositories.sql.search_matrix import (
            SqlSearchMatrixStore,
        )
        from app.infrastructure.db.repositories.sql.search_run import (
            SqlSearchRunStore,
        )
        from app.infrastructure.db.repositories.sql.settings import (
            SqlSettingsRepository,
        )
        from app.infrastructure.db.repositories.sql.tool_connection import (
            SqlToolConnectionRepository,
        )
        from app.infrastructure.db.repositories.sql.user import (
            SqlUserRepository,
        )
        from app.infrastructure.db.repositories.sql.user_decision import (
            SqlUserDecisionRepository,
        )

        self.session = session
        self.candidate_profiles = SqlCandidateProfileRepository(session)
        self.users = SqlUserRepository(session)
        self.resumes = SqlResumeRepository(session)
        self.applications = SqlApplicationRepository(session)
        self.answers = SqlAnswerRepository(session)
        self.career_facts = SqlCareerFactRepository(session)
        self.settings = SqlSettingsRepository(session)
        self.jobs = SqlJobRepository(session)
        self.job_matches = SqlJobMatchRepository(session)
        self.not_interested = SqlNotInterestedRepository(session)
        self.user_decisions = SqlUserDecisionRepository(session)
        self.search_runs = SqlSearchRunStore(session)
        self.search_matrix = SqlSearchMatrixStore(session)
        self.job_store = SqlJobStore(session)
        self.automation_policies = SqlAutomationPolicyRepository(session)
        self.batch_runs = SqlBatchRunRepository(session)
        self.assistant_threads = SqlAssistantThreadRepository(session)
        self.tool_connections = SqlToolConnectionRepository(session)
        self.search_campaigns = SqlSearchCampaignRepository(session)

    async def flush(self) -> None:
        await self.session.flush()


class _InMemoryRepositoryBag(_RepositoryBag):
    """In-memory repositories, for `InMemoryUnitOfWork`."""

    def __init__(self, session: Any) -> None:
        from app.infrastructure.db.repositories.in_memory.answer import (
            InMemoryAnswerRepository,
        )
        from app.infrastructure.db.repositories.in_memory.application import (
            InMemoryApplicationRepository,
        )
        from app.infrastructure.db.repositories.in_memory.assistant_thread import (
            InMemoryAssistantThreadRepository,
        )
        from app.infrastructure.db.repositories.in_memory.automation import (
            InMemoryAutomationPolicyRepository,
        )
        from app.infrastructure.db.repositories.in_memory.batch_run import (
            InMemoryBatchRunRepository,
        )
        from app.infrastructure.db.repositories.in_memory.candidate_profile import (
            InMemoryCandidateProfileRepository,
        )
        from app.infrastructure.db.repositories.in_memory.career_fact import (
            InMemoryCareerFactRepository,
        )
        from app.infrastructure.db.repositories.in_memory.job import (
            InMemoryJobRepository,
        )
        from app.infrastructure.db.repositories.in_memory.job_interest import (
            InMemoryNotInterestedRepository,
        )
        from app.infrastructure.db.repositories.in_memory.job_match import (
            InMemoryJobMatchRepository,
        )
        from app.infrastructure.db.repositories.in_memory.job_store import (
            InMemoryJobStore,
        )
        from app.infrastructure.db.repositories.in_memory.resume import (
            InMemoryResumeRepository,
        )
        from app.infrastructure.db.repositories.in_memory.search_campaign import (
            InMemorySearchCampaignRepository,
        )
        from app.infrastructure.db.repositories.in_memory.search_matrix import (
            InMemorySearchMatrixStore,
        )
        from app.infrastructure.db.repositories.in_memory.search_run import (
            InMemorySearchRunStore,
        )
        from app.infrastructure.db.repositories.in_memory.settings import (
            InMemorySettingsRepository,
        )
        from app.infrastructure.db.repositories.in_memory.tool_connection import (
            InMemoryToolConnectionRepository,
        )
        from app.infrastructure.db.repositories.in_memory.user import (
            InMemoryUserRepository,
        )
        from app.infrastructure.db.repositories.in_memory.user_decision import (
            InMemoryUserDecisionRepository,
        )

        self.session = session
        self.candidate_profiles = InMemoryCandidateProfileRepository(session)
        self.users = InMemoryUserRepository(session)
        self.resumes = InMemoryResumeRepository(session)
        self.applications = InMemoryApplicationRepository(session)
        self.answers = InMemoryAnswerRepository(session)
        self.career_facts = InMemoryCareerFactRepository(session)
        self.settings = InMemorySettingsRepository(session)
        self.jobs = InMemoryJobRepository(session)
        self.job_matches = InMemoryJobMatchRepository(session)
        self.not_interested = InMemoryNotInterestedRepository(session)
        self.user_decisions = InMemoryUserDecisionRepository(session)
        self.search_runs = InMemorySearchRunStore(session)
        self.search_matrix = InMemorySearchMatrixStore(session)
        self.job_store = InMemoryJobStore(session)
        self.automation_policies = InMemoryAutomationPolicyRepository(session)
        self.batch_runs = InMemoryBatchRunRepository(session)
        self.assistant_threads = InMemoryAssistantThreadRepository(session)
        self.tool_connections = InMemoryToolConnectionRepository(session)
        self.search_campaigns = InMemorySearchCampaignRepository(session)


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

    def _build_repositories(self, session: AsyncSession) -> _RepositoryBag:
        """The repository bag for a new transaction.

        A subclass swaps the bag to change the repository
        implementation without touching the transaction logic.
        """
        return _RepositoryBag(session)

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
        self.repositories = self._build_repositories(self._session)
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

    def _build_repositories(self, session: Any) -> _RepositoryBag:
        return _InMemoryRepositoryBag(session)

    async def __aenter__(self) -> Self:
        from app.infrastructure.db.repositories.in_memory._base import MemorySession

        self._session = MemorySession()  # type: ignore[assignment]
        self.repositories = self._build_repositories(self._session)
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
