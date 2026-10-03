"""A shared test double: an in-memory UoW that survives across requests.

`InMemoryUnitOfWork` builds a fresh session per transaction —
right for unit tests of a single use-case call, but it loses
state between HTTP requests. This subclass seeds each
transaction from one shared session and harvests it on exit,
so a write in one request is observable in the next.
"""

from __future__ import annotations

from types import TracebackType
from typing import Self

from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork


class PersistentUnitOfWork(InMemoryUnitOfWork):
    """An in-memory UoW whose committed rows survive across requests."""

    def __init__(self, shared: MemorySession) -> None:
        super().__init__()
        self._shared_session = shared

    async def __aenter__(self) -> Self:
        result = await super().__aenter__()
        session = self.session
        for table, rows in self._shared_session.committed.items():
            session.committed.setdefault(table, []).extend(rows)
        return result

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        session = self._session
        await super().__aexit__(exc_type, exc, tb)
        # Rollback already discarded anything uncommitted, so
        # whatever is left here is durable.
        if session is not None:
            self._shared_session.committed = {
                table: list(rows) for table, rows in session.committed.items()
            }


__all__ = ["PersistentUnitOfWork"]
