"""In-memory store for automation policies (test double)."""

from __future__ import annotations

from typing import cast

from app.domain.automation.policy import PolicyRecord
from app.domain.common.ids import CandidateId
from app.domain.ports import AutomationPolicyRepository
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
    MemorySession,
)


class InMemoryAutomationPolicyRepository(MemoryRepository, AutomationPolicyRepository):
    """In-memory store for candidate automation policies."""

    table = "automation_policies"

    def __init__(self, session: MemorySession) -> None:
        super().__init__(session)

    async def get_active(self, candidate_id: CandidateId) -> PolicyRecord | None:
        latest = await self.get_latest(candidate_id)
        return latest if latest is not None and latest.is_active else None

    async def lock_candidate(self, candidate_id: CandidateId) -> None:
        del candidate_id  # SQL implements the cross-process transaction lock.

    async def get_latest(self, candidate_id: CandidateId) -> PolicyRecord | None:
        rows = await self._all(candidate_id=str(candidate_id))
        staged = [
            row
            for row in self._session.pending.get(self.table, [])
            if row.get("candidate_id") == str(candidate_id)
        ]
        all_rows = [*rows, *staged]
        records = [cast(PolicyRecord, r["record"]) for r in all_rows]
        if not records:
            return None
        return max(records, key=lambda p: (p.policy_version, p.created_at, p.id))

    async def get(self, policy_id: str, *, candidate_id: CandidateId) -> PolicyRecord | None:
        row = await self._find(candidate_id=str(candidate_id), id=policy_id)
        if row is not None:
            return cast(PolicyRecord, row["record"])
        for staged in self._session.pending.get(self.table, []):
            if staged.get("candidate_id") == str(candidate_id) and staged.get("id") == policy_id:
                return cast(PolicyRecord, staged["record"])
        return None

    async def create(self, record: PolicyRecord) -> PolicyRecord:
        self._session.stage(
            self.table,
            {
                "id": record.id,
                "candidate_id": str(record.candidate_id),
                "record": record,
            },
        )
        return record

    async def update(self, record: PolicyRecord) -> PolicyRecord:
        match = {"candidate_id": str(record.candidate_id), "id": record.id}
        for store in (
            self._session.committed.get(self.table, []),
            self._session.pending.get(self.table, []),
        ):
            for row in store:
                if all(row.get(k) == v for k, v in match.items()):
                    row["record"] = record
                    return record
        self._session.stage(
            self.table,
            {"id": record.id, "candidate_id": str(record.candidate_id), "record": record},
        )
        return record

    async def list_active_for_scheduling(self) -> list[PolicyRecord]:
        rows = await self._all()
        staged = self._session.pending.get(self.table, [])
        all_rows = [*rows, *staged]
        latest: dict[str, PolicyRecord] = {}
        for row in all_rows:
            record = cast(PolicyRecord, row["record"])
            key = str(record.candidate_id)
            current = latest.get(key)
            if current is None or (record.policy_version, record.created_at, record.id) > (
                current.policy_version,
                current.created_at,
                current.id,
            ):
                latest[key] = record
        return [record for record in latest.values() if record.is_active and record.schedule]


__all__ = ["InMemoryAutomationPolicyRepository"]
