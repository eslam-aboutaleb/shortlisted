"""Bind source refresh to the existing owned job repository and application services."""

from datetime import UTC, datetime

from fastapi import Request

from app.application.job.evidence import refresh_listing
from app.domain.common.clock import UuidGenerator
from app.domain.connections.capability import ServiceType
from app.domain.ports import JobRecord
from app.infrastructure.db.mappers.job import job_to_record, record_to_job
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.sources.registry import SourceRegistry


async def refresh_owned_listing(
    record: JobRecord,
    *,
    request: Request,
    uow: SqlAlchemyUnitOfWork,
    country: str | None = None,
) -> JobRecord:
    registry = getattr(request.app.state, "sources", None)
    sources = tuple(registry.job_sources()) if isinstance(registry, SourceRegistry) else ()
    source = next((item for item in sources if item.name == record.source), None)
    assert uow.repositories is not None
    connection = await uow.repositories.tool_connections.get(
        ServiceType.SEARCH, candidate_id=str(record.candidate_id)
    )
    if connection is not None and not connection.enabled:
        source = None
    refreshed = await refresh_listing(
        record_to_job(record),
        source=source,
        country=country,
        now=datetime.now(UTC),
        ids=UuidGenerator(),
    )
    return await uow.repositories.jobs.save_listing_details(
        job_to_record(
            refreshed.job,
            candidate_id=record.candidate_id,
            discovered_at=record.discovered_at,
        )
    )
