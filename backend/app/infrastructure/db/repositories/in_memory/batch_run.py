"""In-memory store for batch runs and items (test double)."""

from typing import cast

from app.domain.automation.batch import (
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
)
from app.domain.common.ids import CandidateId
from app.domain.ports import BatchRunRepository
from app.infrastructure.db.repositories.in_memory._base import (
    MemoryRepository,
    MemorySession,
)


class InMemoryBatchRunRepository(MemoryRepository, BatchRunRepository):
    """In-memory store for batch runs and child items."""

    table = "batch_runs"
    items_table = "batch_run_items"

    def __init__(self, session: MemorySession) -> None:
        super().__init__(session)

    async def get(
        self, batch_run_id: BatchRunId, *, candidate_id: CandidateId
    ) -> BatchRunRecord | None:
        row = await self._find(id=str(batch_run_id), candidate_id=str(candidate_id))
        if row is not None:
            return cast(BatchRunRecord, row["record"])
        for staged in self._session.pending.get(self.table, []):
            if staged.get("id") == str(batch_run_id) and staged.get("candidate_id") == str(
                candidate_id
            ):
                return cast(BatchRunRecord, staged["record"])
        return None

    async def get_by_idempotency_key(
        self, *, candidate_id: CandidateId, idempotency_key: str
    ) -> BatchRunRecord | None:
        row = await self._find(candidate_id=str(candidate_id), idempotency_key=idempotency_key)
        if row is not None:
            return cast(BatchRunRecord, row["record"])
        for staged in self._session.pending.get(self.table, []):
            if (
                staged.get("candidate_id") == str(candidate_id)
                and staged.get("idempotency_key") == idempotency_key
            ):
                return cast(BatchRunRecord, staged["record"])
        return None

    async def create(self, record: BatchRunRecord) -> BatchRunRecord:
        self._session.stage(
            self.table,
            {
                "id": str(record.id),
                "candidate_id": str(record.candidate_id),
                "idempotency_key": record.idempotency_key,
                "record": record,
            },
        )
        return record

    async def update(self, record: BatchRunRecord) -> BatchRunRecord:
        match = {"candidate_id": str(record.candidate_id), "id": str(record.id)}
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
            {
                "id": str(record.id),
                "candidate_id": str(record.candidate_id),
                "idempotency_key": record.idempotency_key,
                "record": record,
            },
        )
        return record

    async def list_for_candidate(
        self, candidate_id: CandidateId, *, limit: int = 20
    ) -> list[BatchRunRecord]:
        rows = await self._all(candidate_id=str(candidate_id))
        staged = [
            row
            for row in self._session.pending.get(self.table, [])
            if row.get("candidate_id") == str(candidate_id)
        ]
        all_records: list[BatchRunRecord] = [
            cast(BatchRunRecord, r["record"]) for r in (*rows, *staged)
        ]
        all_records.sort(key=lambda r: r.created_at, reverse=True)
        return all_records[:limit]

    async def create_item(self, item: BatchRunItemRecord) -> BatchRunItemRecord:
        self._session.stage(
            self.items_table,
            {
                "id": item.id,
                "batch_run_id": str(item.batch_run_id),
                "candidate_id": str(item.candidate_id),
                "job_id": str(item.job_id),
                "record": item,
            },
        )
        return item

    async def update_item(self, item: BatchRunItemRecord) -> BatchRunItemRecord:
        match = {"id": item.id}
        for store in (
            self._session.committed.get(self.items_table, []),
            self._session.pending.get(self.items_table, []),
        ):
            for row in store:
                if all(row.get(k) == v for k, v in match.items()):
                    row["record"] = item
                    return item
        self._session.stage(
            self.items_table,
            {
                "id": item.id,
                "batch_run_id": str(item.batch_run_id),
                "candidate_id": str(item.candidate_id),
                "job_id": str(item.job_id),
                "record": item,
            },
        )
        return item

    async def list_items(self, batch_run_id: BatchRunId) -> list[BatchRunItemRecord]:
        committed = self._session.committed.get(self.items_table, [])
        staged = self._session.pending.get(self.items_table, [])
        all_items: list[BatchRunItemRecord] = [
            cast(BatchRunItemRecord, r["record"])
            for r in (*committed, *staged)
            if r.get("batch_run_id") == str(batch_run_id)
        ]
        all_items.sort(key=lambda i: i.created_at)
        return all_items


__all__ = ["InMemoryBatchRunRepository"]
