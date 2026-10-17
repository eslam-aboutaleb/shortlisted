"""In-memory store for tool connections (test double)."""

from __future__ import annotations

from typing import cast

from app.domain.connections.capability import (
    ConnectionCapability,
    ServiceType,
)
from app.domain.ports import ToolConnectionRepository
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
    MemorySession,
)


class InMemoryToolConnectionRepository(MemoryRepository, ToolConnectionRepository):
    """In-memory store for external tool connection states."""

    table = "tool_connections"

    def __init__(self, session: MemorySession) -> None:
        super().__init__(session)

    async def get(self, service_type: ServiceType) -> ConnectionCapability | None:
        row = await self._find(
            service_type=str(service_type.value if hasattr(service_type, "value") else service_type)
        )
        if row is not None:
            return cast(ConnectionCapability, row["record"])
        for staged in self._session.pending.get(self.table, []):
            if staged.get("service_type") == str(
                service_type.value if hasattr(service_type, "value") else service_type
            ):
                return cast(ConnectionCapability, staged["record"])
        return None

    async def list_all(self) -> list[ConnectionCapability]:
        records: dict[str, ConnectionCapability] = {}
        for row in self._session.committed_rows(self.table):
            rec = cast(ConnectionCapability, row["record"])
            records[rec.service_type.value] = rec
        for staged in self._session.pending.get(self.table, []):
            rec = cast(ConnectionCapability, staged["record"])
            records[rec.service_type.value] = rec
        return list(records.values())

    async def upsert(self, connection: ConnectionCapability) -> ConnectionCapability:
        st_val = (
            connection.service_type.value
            if hasattr(connection.service_type, "value")
            else str(connection.service_type)
        )
        await self._replace(
            {"service_type": st_val}, {"service_type": st_val, "record": connection}
        )
        # Also update in pending
        found = False
        for i, staged in enumerate(self._session.pending.get(self.table, [])):
            if staged.get("service_type") == st_val:
                self._session.pending[self.table][i] = {
                    "service_type": st_val,
                    "record": connection,
                }
                found = True
                break
        if not found:
            self._session.stage(self.table, {"service_type": st_val, "record": connection})
        return connection

    async def delete(self, service_type: ServiceType) -> bool:
        st_val = service_type.value if hasattr(service_type, "value") else str(service_type)
        committed = self._session.committed.get(self.table, [])
        initial_len = len(committed)
        self._session.committed[self.table] = [
            r for r in committed if r.get("service_type") != st_val
        ]
        pending = self._session.pending.get(self.table, [])
        self._session.pending[self.table] = [r for r in pending if r.get("service_type") != st_val]
        return len(self._session.committed.get(self.table, [])) < initial_len
