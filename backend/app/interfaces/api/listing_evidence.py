"""Bind API composition to the shared owned listing refresh service."""

from collections.abc import Sequence

from fastapi import Request

from app.application.job.refresh import refresh_owned_listings as refresh_records
from app.domain.ports import JobRecord
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.sources.registry import SourceRegistry


async def refresh_owned_listing(
    record: JobRecord, *, request: Request, uow: SqlAlchemyUnitOfWork, country: str | None = None
) -> JobRecord:
    return (await refresh_owned_listings([record], request=request, uow=uow, country=country))[0]


async def refresh_owned_listings(
    records: Sequence[JobRecord],
    *,
    request: Request,
    uow: SqlAlchemyUnitOfWork,
    country: str | None = None,
    reuse_verified: bool = False,
) -> list[JobRecord]:
    from app.interfaces.api.routers.jobs import get_uow

    registry = getattr(request.app.state, "sources", None)
    sources = tuple(registry.job_sources()) if isinstance(registry, SourceRegistry) else ()
    factory = getattr(
        request.state, "capability_uow_factory", None
    ) or request.app.dependency_overrides.get(get_uow, get_uow)
    return await refresh_records(
        records,
        sources=sources,
        uow_factory=factory,
        uow=uow,
        country=country,
        reuse_verified=reuse_verified,
    )
