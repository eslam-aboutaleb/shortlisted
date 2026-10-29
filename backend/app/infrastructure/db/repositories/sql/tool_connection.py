"""SQL store for tool connections (Plan 43 / Issue #2)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import Insert, Update

from app.domain.connections.capability import (
    ConnectionCapability,
    ConnectionStatus,
    ProviderPreference,
    ServiceType,
)
from app.domain.ports import ToolConnectionRepository
from app.infrastructure.db.models import ProviderConnection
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

    async def get_provider(
        self, service_type: ServiceType, provider_id: str, *, candidate_id: str
    ) -> ProviderPreference | None:
        row = await self._session.get(
            ProviderConnection, (candidate_id, service_type.value, provider_id)
        )
        return _provider_to_domain(row) if row is not None else None

    async def list_providers(
        self, service_type: ServiceType, *, candidate_id: str
    ) -> list[ProviderPreference]:
        rows = (
            (
                await self._session.execute(
                    select(ProviderConnection)
                    .where(
                        ProviderConnection.candidate_id == candidate_id,
                        ProviderConnection.service_type == service_type.value,
                    )
                    .order_by(ProviderConnection.provider_id)
                )
            )
            .scalars()
            .all()
        )
        return [_provider_to_domain(row) for row in rows]

    async def configure_provider(
        self, preference: ProviderPreference, *, candidate_id: str, expected_revision: int
    ) -> bool:
        values = {
            "candidate_id": candidate_id,
            "service_type": preference.service_type.value,
            "provider_id": preference.provider_id,
            "enabled": preference.enabled,
            "allowed_scopes": None
            if preference.allowed_scopes is None
            else sorted(preference.allowed_scopes),
            "revision": expected_revision + 1,
        }
        statement: Insert | Update
        if expected_revision == 0:
            statement = insert(ProviderConnection).values(**values).on_conflict_do_nothing()
        else:
            from sqlalchemy import update

            statement = (
                update(ProviderConnection)
                .where(
                    ProviderConnection.candidate_id == candidate_id,
                    ProviderConnection.service_type == preference.service_type.value,
                    ProviderConnection.provider_id == preference.provider_id,
                    ProviderConnection.revision == expected_revision,
                )
                .values(
                    enabled=values["enabled"],
                    allowed_scopes=values["allowed_scopes"],
                    revision=expected_revision + 1,
                )
            )
        result = await self._session.execute(statement.returning(ProviderConnection.revision))
        return result.scalar_one_or_none() is not None


def _provider_to_domain(row: ProviderConnection) -> ProviderPreference:
    return ProviderPreference(
        ServiceType(row.service_type),
        row.provider_id,
        row.enabled,
        None if row.allowed_scopes is None else frozenset(row.allowed_scopes),
        row.revision,
    )
