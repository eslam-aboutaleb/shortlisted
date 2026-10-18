"""SQL store for tool connections (Plan 43 / Issue #2)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.connections.capability import (
    ConnectionCapability,
    ConnectionStatus,
    ServiceType,
)
from app.domain.ports import ToolConnectionRepository
from app.infrastructure.db.models import ToolConnection as ToolConnectionModel


def _conn_to_domain(model: ToolConnectionModel) -> ConnectionCapability:
    return ConnectionCapability(
        service_type=ServiceType(model.service_type),
        name=model.name,
        status=ConnectionStatus(model.status),
        enabled=model.enabled,
        scopes=list(model.scopes or []),
        metadata=dict(model.metadata_json or {}),
        last_tested_at=model.last_tested_at,
        error_message=model.error_message,
    )


def _conn_to_model(domain: ConnectionCapability) -> ToolConnectionModel:
    return ToolConnectionModel(
        service_type=domain.service_type.value,
        name=domain.name,
        status=domain.status.value,
        enabled=domain.enabled,
        scopes=list(domain.scopes or []),
        metadata_json=dict(domain.metadata or {}),
        last_tested_at=domain.last_tested_at,
        error_message=domain.error_message,
    )


class SqlToolConnectionRepository(ToolConnectionRepository):
    """Postgres-backed store for external tool connection states."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(
        self, service_type: ServiceType, *, candidate_id: str = "local-candidate"
    ) -> ConnectionCapability | None:
        st_val = service_type.value if hasattr(service_type, "value") else str(service_type)
        stmt = select(ToolConnectionModel).where(
            ToolConnectionModel.service_type == st_val,
            ToolConnectionModel.candidate_id == candidate_id,
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return _conn_to_domain(row) if row is not None else None

    async def list_all(
        self, *, candidate_id: str = "local-candidate"
    ) -> list[ConnectionCapability]:
        stmt = (
            select(ToolConnectionModel)
            .where(ToolConnectionModel.candidate_id == candidate_id)
            .order_by(ToolConnectionModel.service_type)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_conn_to_domain(r) for r in rows]

    async def upsert(
        self, connection: ConnectionCapability, *, candidate_id: str = "local-candidate"
    ) -> ConnectionCapability:
        st_val = (
            connection.service_type.value
            if hasattr(connection.service_type, "value")
            else str(connection.service_type)
        )
        stmt = select(ToolConnectionModel).where(
            ToolConnectionModel.service_type == st_val,
            ToolConnectionModel.candidate_id == candidate_id,
        )
        model = (await self._session.execute(stmt)).scalar_one_or_none()
        if model is None:
            model = _conn_to_model(connection)
            model.candidate_id = candidate_id
            self._session.add(model)
        else:
            model.name = connection.name
            model.status = connection.status.value
            model.enabled = connection.enabled
            model.scopes = list(connection.scopes or [])
            model.metadata_json = dict(connection.metadata or {})
            model.last_tested_at = connection.last_tested_at
            model.error_message = connection.error_message

        await self._session.flush()
        await self._session.refresh(model)
        return _conn_to_domain(model)

    async def delete(
        self, service_type: ServiceType, *, candidate_id: str = "local-candidate"
    ) -> bool:
        st_val = service_type.value if hasattr(service_type, "value") else str(service_type)
        stmt = select(ToolConnectionModel).where(
            ToolConnectionModel.service_type == st_val,
            ToolConnectionModel.candidate_id == candidate_id,
        )
        model = (await self._session.execute(stmt)).scalar_one_or_none()
        if model is None:
            return False
        await self._session.delete(model)
        await self._session.flush()
        return True
