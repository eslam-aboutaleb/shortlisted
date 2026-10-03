"""A minimal async session stand-in.

Implements just the surface the in-memory repositories use, so a unit test needs
no database while still exercising real `commit`/`rollback` semantics.
"""

from __future__ import annotations

from typing import Any


class MemorySession:
    """Records committed data and discards it on rollback."""

    def __init__(self) -> None:
        #: Committed rows, by table name. Reset on rollback.
        self.committed: dict[str, list[dict[str, Any]]] = {}
        #: Everything written since the last commit.
        self.pending: dict[str, list[dict[str, Any]]] = {}
        self.committed_flag = False

    def stage(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        """Queue a write. Durable only after `commit`."""
        self.pending.setdefault(table, []).append(row)
        return row

    def committed_rows(self, table: str) -> list[dict[str, Any]]:
        return list(self.committed.get(table, []))

    async def flush(self) -> None:
        # Nothing to push: writes land at commit, which is what a test asserting
        # rollback behaviour depends on.
        return None

    async def commit(self) -> None:
        for table, rows in self.pending.items():
            self.committed.setdefault(table, []).extend(rows)
        self.pending.clear()
        self.committed_flag = True

    async def rollback(self) -> None:
        self.pending.clear()
        self.committed_flag = False

    async def close(self) -> None:
        return None


class MemoryRepository:
    """Base for the in-memory repositories."""

    table = "rows"

    def __init__(self, session: MemorySession) -> None:
        self._session = session

    async def _find(self, **match: Any) -> dict[str, Any] | None:
        for row in self._session.committed_rows(self.table):
            if all(row.get(key) == value for key, value in match.items()):
                return row
        return None

    async def _all(self, **match: Any) -> list[dict[str, Any]]:
        return [
            row
            for row in self._session.committed_rows(self.table)
            if all(row.get(key) == value for key, value in match.items())
        ]

    async def _replace(self, match: dict[str, Any], new_row: dict[str, Any]) -> None:
        rows = self._session.committed.setdefault(self.table, [])
        for index, row in enumerate(rows):
            if all(row.get(k) == v for k, v in match.items()):
                rows[index] = new_row
                return
        rows.append(new_row)
