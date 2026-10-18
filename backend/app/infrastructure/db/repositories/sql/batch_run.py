"""SQL store for batch runs and batch items (Plan 42)."""

from __future__ import annotations

import uuid

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.automation.batch import (
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
)
from app.domain.common.ids import CandidateId
from app.domain.ports import BatchRunRepository
from app.infrastructure.db.mappers.automation import (
    batch_item_to_domain,
    batch_item_to_model,
    batch_run_to_domain,
    batch_run_to_model,
)
from app.infrastructure.db.models import (
    BatchRun as BatchRunModel,
)
from app.infrastructure.db.models import (
    BatchRunItem as BatchRunItemModel,
)


class SqlBatchRunRepository(BatchRunRepository):
    """Postgres-backed store for batch runs and items."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(
        self, batch_run_id: BatchRunId, *, candidate_id: CandidateId
    ) -> BatchRunRecord | None:
        try:
            batch_uuid = uuid.UUID(str(batch_run_id))
        except ValueError:
            return None
        stmt = (
            select(BatchRunModel)
            .where(
                BatchRunModel.id == batch_uuid,
                BatchRunModel.candidate_id == str(candidate_id),
            )
            .with_for_update()
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return batch_run_to_domain(row) if row is not None else None

    async def get_by_idempotency_key(
        self, *, candidate_id: CandidateId, idempotency_key: str
    ) -> BatchRunRecord | None:
        stmt = select(BatchRunModel).where(
            BatchRunModel.candidate_id == str(candidate_id),
            BatchRunModel.idempotency_key == idempotency_key,
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return batch_run_to_domain(row) if row is not None else None

    async def create(self, record: BatchRunRecord) -> BatchRunRecord:
        model = batch_run_to_model(record)
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return batch_run_to_domain(model)

    async def update(self, record: BatchRunRecord) -> BatchRunRecord:
        batch_uuid = uuid.UUID(str(record.id))
        stmt = select(BatchRunModel).where(
            BatchRunModel.id == batch_uuid,
            BatchRunModel.candidate_id == str(record.candidate_id),
        )
        model = (await self._session.execute(stmt)).scalar_one()
        model.status = record.status.value
        model.total = record.total
        model.succeeded = record.succeeded
        model.failed = record.failed
        model.skipped = record.skipped
        model.uncertain = record.uncertain
        model.started_at = record.started_at
        model.finished_at = record.finished_at
        await self._session.flush()
        await self._session.refresh(model)
        return batch_run_to_domain(model)

    async def list_for_candidate(
        self, candidate_id: CandidateId, *, limit: int = 20
    ) -> list[BatchRunRecord]:
        stmt = (
            select(BatchRunModel)
            .where(BatchRunModel.candidate_id == str(candidate_id))
            .order_by(desc(BatchRunModel.created_at))
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [batch_run_to_domain(row) for row in rows]

    async def create_item(self, item: BatchRunItemRecord) -> BatchRunItemRecord:
        model = batch_item_to_model(item)
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return batch_item_to_domain(model)

    async def update_item(self, item: BatchRunItemRecord) -> BatchRunItemRecord:
        item_uuid = uuid.UUID(item.id)
        stmt = select(BatchRunItemModel).where(BatchRunItemModel.id == item_uuid)
        model = (await self._session.execute(stmt)).scalar_one()
        model.status = item.status.value
        model.application_id = uuid.UUID(str(item.application_id)) if item.application_id else None
        model.attempt = item.attempt
        model.policy_version = item.policy_version
        model.error_detail = item.error_detail
        await self._session.flush()
        await self._session.refresh(model)
        return batch_item_to_domain(model)

    async def list_items(self, batch_run_id: BatchRunId) -> list[BatchRunItemRecord]:
        batch_uuid = uuid.UUID(str(batch_run_id))
        stmt = (
            select(BatchRunItemModel)
            .where(BatchRunItemModel.batch_run_id == batch_uuid)
            .order_by(BatchRunItemModel.created_at)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [batch_item_to_domain(row) for row in rows]


__all__ = ["SqlBatchRunRepository"]
