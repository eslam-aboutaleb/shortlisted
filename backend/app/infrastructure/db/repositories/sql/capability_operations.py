"""PostgreSQL identity reservation; each public method owns one short transaction."""

from dataclasses import asdict
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.capabilities.external import TOOLS_BY_NAME, ErrorCode, ToolError
from app.application.capabilities.operations import OperationRecord, OperationState, can_renew
from app.infrastructure.db.models import CapabilityOperation as Model
from app.infrastructure.db.models import CapabilityOperationKey as Key
from app.infrastructure.db.models import McpOperationAudit as Audit


def _record(row: Model) -> OperationRecord:
    return OperationRecord(
        id=row.id,
        principal=row.principal,
        tool=row.tool,
        idempotency_key=row.idempotency_key,
        input_hash=row.input_hash,
        state=OperationState(row.state),
        created_at=row.created_at,
        updated_at=row.updated_at,
        expires_at=row.expires_at,
        cancel_requested=row.cancel_requested,
        result=row.result,
        revision=row.revision,
        arguments=row.arguments,
        lease_expires_at=row.lease_expires_at,
    )


def _audit(session: AsyncSession, record: OperationRecord, event: str, now: datetime) -> None:
    session.add(
        Audit(
            id=str(uuid4()),
            operation_id=record.id,
            principal=record.principal,
            tool=record.tool if record.tool in TOOLS_BY_NAME else "unknown",
            event=event,
            created_at=now,
        )
    )


class SqlOperationStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], *, max_active: int = 10) -> None:
        self._sessions = sessions
        self.max_active = max_active

    async def reserve(self, record: OperationRecord, now: datetime) -> tuple[OperationRecord, bool]:
        async with self._sessions.begin() as session:
            # Bound accepted work across API replicas. Replays remain available
            # when the queue is full; the same lock also serializes key renewal.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:principal, 991))"),
                {"principal": record.principal},
            )
            await self._require_capacity(session, record, now)
            await session.execute(insert(Model).values(**asdict(record)))
            identity = {
                "principal": record.principal,
                "tool": record.tool,
                "idempotency_key": record.idempotency_key,
            }
            claimed = await session.scalar(
                insert(Key)
                .values(**identity, operation_id=record.id)
                .on_conflict_do_nothing()
                .returning(Key.operation_id)
            )
            if claimed:
                _audit(session, record, "accepted", now)
                return record, True
            key = (
                await session.execute(select(Key).filter_by(**identity).with_for_update())
            ).scalar_one()
            # The key lock serializes renewal, and a row lock serializes it with state changes.
            row = (
                await session.execute(
                    select(Model).where(Model.id == key.operation_id).with_for_update()
                )
            ).scalar_one()
            existing = _record(row)
            if existing.expires_at <= now and can_renew(existing):
                key.operation_id = record.id
                _audit(session, record, "accepted", now)
                return record, True
            await session.execute(delete(Model).where(Model.id == record.id))
            return existing, False

    async def _require_capacity(
        self, session: AsyncSession, record: OperationRecord, now: datetime
    ) -> None:
        active = await session.scalar(
            select(func.count())
            .select_from(Model)
            .where(
                Model.principal == record.principal,
                Model.state.in_(["queued", "running"]),
            )
        )
        if (active or 0) < self.max_active:
            return
        existing = await session.scalar(
            select(Model)
            .join(Key, Key.operation_id == Model.id)
            .where(
                Key.principal == record.principal,
                Key.tool == record.tool,
                Key.idempotency_key == record.idempotency_key,
            )
        )
        if existing is not None and not (
            existing.expires_at <= now and can_renew(_record(existing))
        ):
            return
        raise ToolError(
            ErrorCode.UNAVAILABLE, "The accepted-work limit was reached; poll existing work first."
        )

    async def get(self, principal: str, operation_id: str) -> OperationRecord | None:
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(Model).where(Model.id == operation_id, Model.principal == principal)
                )
            ).scalar_one_or_none()
            return _record(row) if row is not None else None

    async def list_recent(self, principal: str, limit: int) -> list[OperationRecord]:
        async with self._sessions() as session:
            rows = await session.execute(
                select(Model)
                .where(Model.principal == principal)
                .order_by(Model.created_at.desc())
                .limit(limit)
            )
            return [_record(row) for row in rows.scalars()]

    async def find_for_application(
        self, principal: str, application_id: str
    ) -> OperationRecord | None:
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(Model)
                    .where(
                        Model.principal == principal,
                        Model.result["application_id"].astext == application_id,
                        Model.tool == "prepare_application",
                    )
                    .order_by(Model.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            return _record(row) if row is not None else None

    async def save(self, record: OperationRecord, *, expected_revision: int) -> bool:
        async with self._sessions.begin() as session:
            changed = await session.scalar(
                update(Model)
                .where(
                    Model.id == record.id,
                    Model.principal == record.principal,
                    Model.revision == expected_revision,
                )
                .values(
                    state=record.state.value,
                    updated_at=record.updated_at,
                    cancel_requested=record.cancel_requested,
                    result=record.result,
                    revision=expected_revision + 1,
                )
                .returning(Model.id)
            )
            if changed is not None:
                _audit(
                    session,
                    record,
                    "cancellation_requested"
                    if record.cancel_requested and record.state is not OperationState.CANCELLED
                    else record.state.value,
                    record.updated_at,
                )
            return changed is not None

    async def claim_next(
        self,
        *,
        tools: tuple[str, ...],
        now: datetime,
        lease_seconds: int = 120,
        principal: str | None = None,
    ) -> OperationRecord | None:
        """Claim registered handlers once; running work cannot be reclaimed by redelivery."""
        if not tools or lease_seconds < 1:
            return None
        async with self._sessions.begin() as session:
            row = (
                await session.execute(
                    select(Model)
                    .where(
                        Model.state == OperationState.QUEUED.value,
                        Model.tool.in_(tools),
                        *([Model.principal == principal] if principal else []),
                    )
                    .order_by(Model.created_at, Model.id)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            row.state = OperationState.RUNNING.value
            row.updated_at = now
            row.revision += 1
            row.lease_expires_at = now + timedelta(seconds=lease_seconds)
            result = _record(row)
            _audit(session, result, "running", now)
            return result

    async def browser_cancellations(self) -> list[OperationRecord]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(Model)
                .where(
                    Model.tool.in_(["fill_application", "pause_application", "resume_application"]),
                    Model.cancel_requested.is_(True),
                    Model.state.in_(["needs_user_action", "ready_for_review"]),
                )
                .order_by(Model.created_at)
                .limit(20)
            )
            return [_record(row) for row in rows]

    async def recover_expired(self, *, now: datetime) -> int:
        """Unknown worker outcomes require reconciliation, never automatic effect replay."""
        async with self._sessions.begin() as session:
            identities = (
                (
                    await session.execute(
                        update(Model)
                        .where(
                            Model.state == OperationState.RUNNING.value,
                            Model.lease_expires_at <= now,
                        )
                        .values(
                            state=OperationState.UNCERTAIN.value,
                            updated_at=now,
                            revision=Model.revision + 1,
                        )
                        .returning(Model)
                    )
                )
                .scalars()
                .all()
            )
            for row in identities:
                _audit(session, _record(row), "uncertain", now)
            return len(identities)
