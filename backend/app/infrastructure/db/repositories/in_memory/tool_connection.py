"""In-memory store for tool connections (test double)."""

from __future__ import annotations

from typing import cast

from app.domain.connections.capability import (
    ConnectionCapability,
    ProviderPreference,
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

    async def get(
        self, service_type: ServiceType, *, candidate_id: str = "local-candidate"
    ) -> ConnectionCapability | None:
        row = await self._find(
            candidate_id=candidate_id,
            service_type=str(
                service_type.value if hasattr(service_type, "value") else service_type
            ),
        )
        if row is not None:
            return cast(ConnectionCapability, row["record"])
        for staged in self._session.pending.get(self.table, []):
            if staged.get("candidate_id") == candidate_id and staged.get("service_type") == str(
                service_type.value if hasattr(service_type, "value") else service_type
            ):
                return cast(ConnectionCapability, staged["record"])
        return None

    async def list_all(
        self, *, candidate_id: str = "local-candidate"
    ) -> list[ConnectionCapability]:
        records: dict[str, ConnectionCapability] = {}
        for row in self._session.committed_rows(self.table):
            if row.get("candidate_id") != candidate_id:
                continue
            rec = cast(ConnectionCapability, row["record"])
            records[rec.service_type.value] = rec
        for staged in self._session.pending.get(self.table, []):
            if staged.get("candidate_id") != candidate_id:
                continue
            rec = cast(ConnectionCapability, staged["record"])
            records[rec.service_type.value] = rec
        return list(records.values())

    async def upsert(
        self, connection: ConnectionCapability, *, candidate_id: str = "local-candidate"
    ) -> ConnectionCapability:
        st_val = (
            connection.service_type.value
            if hasattr(connection.service_type, "value")
            else str(connection.service_type)
        )
        await self._replace(
            {"service_type": st_val, "candidate_id": candidate_id},
            {"service_type": st_val, "candidate_id": candidate_id, "record": connection},
        )
        # Also update in pending
        found = False
        for i, staged in enumerate(self._session.pending.get(self.table, [])):
            if staged.get("service_type") == st_val and staged.get("candidate_id") == candidate_id:
                self._session.pending[self.table][i] = {
                    "service_type": st_val,
                    "candidate_id": candidate_id,
                    "record": connection,
                }
                found = True
                break
        if not found:
            self._session.stage(
                self.table,
                {"service_type": st_val, "candidate_id": candidate_id, "record": connection},
            )
        return connection

    async def delete(
        self, service_type: ServiceType, *, candidate_id: str = "local-candidate"
    ) -> bool:
        st_val = service_type.value if hasattr(service_type, "value") else str(service_type)
        committed = self._session.committed.get(self.table, [])
        initial_len = len(committed)
        self._session.committed[self.table] = [
            r
            for r in committed
            if not (r.get("service_type") == st_val and r.get("candidate_id") == candidate_id)
        ]
        pending = self._session.pending.get(self.table, [])
        self._session.pending[self.table] = [
            r
            for r in pending
            if not (r.get("service_type") == st_val and r.get("candidate_id") == candidate_id)
        ]
        return len(self._session.committed.get(self.table, [])) < initial_len

    async def get_provider(
        self, service_type: ServiceType, provider_id: str, *, candidate_id: str
    ) -> ProviderPreference | None:
        preferences = await self.list_providers(service_type, candidate_id=candidate_id)
        return next((p for p in preferences if p.provider_id == provider_id), None)

    async def list_providers(
        self, service_type: ServiceType, *, candidate_id: str
    ) -> list[ProviderPreference]:
        rows = self._session.committed_rows("provider_connections") + self._session.pending.get(
            "provider_connections", []
        )
        latest: dict[str, ProviderPreference] = {}
        for row in rows:
            if row["candidate_id"] == candidate_id and row["service_type"] == service_type:
                preference = cast(ProviderPreference, row["record"])
                latest[preference.provider_id] = preference
        return list(latest.values())

    async def configure_provider(
        self, preference: ProviderPreference, *, candidate_id: str, expected_revision: int
    ) -> bool:
        from dataclasses import replace

        current = await self.get_provider(
            preference.service_type, preference.provider_id, candidate_id=candidate_id
        )
        if (current.revision if current else 0) != expected_revision:
            return False
        self._session.stage(
            "provider_connections",
            {
                "candidate_id": candidate_id,
                "service_type": preference.service_type,
                "record": replace(preference, revision=expected_revision + 1),
            },
        )
        return True
