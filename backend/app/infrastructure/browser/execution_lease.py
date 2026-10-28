"""A live browser belongs to one worker until explicitly closed or recovered."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.domain.common.errors import NeedsUserActionError
from app.infrastructure.db.models import Application, BrowserExecutionLeaseRow


class SqlBrowserExecutionLease:
    def __init__(self, engine: AsyncEngine) -> None:
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def acquire(self, application: str, candidate: str, owner: str) -> bool:
        try:
            application_id = UUID(application)
        except ValueError:
            return False
        async with self.sessions.begin() as session:
            owned = await session.scalar(
                select(Application.id).where(
                    Application.id == application_id, Application.candidate_id == candidate
                )
            )
            if owned is None:
                return False
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"browser-lease:{application}"},
            )
            lease = await session.get(BrowserExecutionLeaseRow, application, with_for_update=True)
            if lease is None:
                session.add(
                    BrowserExecutionLeaseRow(
                        application_id=application,
                        candidate_id=candidate,
                        owner=owner,
                        acquired_at=datetime.now(UTC),
                    )
                )
            elif lease.owner != owner or lease.candidate_id != candidate:
                raise NeedsUserActionError(
                    "This application has a browser on another worker. "
                    "Close or explicitly recover that session before continuing."
                )

        return True

    async def release(self, application: str, candidate: str, owner: str) -> None:
        async with self.sessions.begin() as session:
            lease = await session.get(BrowserExecutionLeaseRow, application, with_for_update=True)
            if lease and lease.owner == owner and lease.candidate_id == candidate:
                await session.delete(lease)
