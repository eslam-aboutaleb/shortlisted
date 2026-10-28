"""Bind source refresh to owned jobs; overlap provider I/O, serialize SQL writes."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

from fastapi import Request

from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources
from app.application.job.eligibility import listing_remote_evidence
from app.application.job.evidence import RefreshedListing, refresh_listing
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
    refreshed = await refresh_owned_listings([record], request=request, uow=uow, country=country)
    return refreshed[0]


async def refresh_owned_listings(
    records: Sequence[JobRecord],
    *,
    request: Request,
    uow: SqlAlchemyUnitOfWork,
    country: str | None = None,
    reuse_verified: bool = False,
) -> list[JobRecord]:
    if not records:
        return []
    owner = str(records[0].candidate_id)
    if len(records) > 10 or any(str(record.candidate_id) != owner for record in records):
        raise ValueError("A refresh batch must contain at most ten jobs for one candidate")
    registry = getattr(request.app.state, "sources", None)
    sources = tuple(registry.job_sources()) if isinstance(registry, SourceRegistry) else ()
    assert uow.repositories is not None
    connection = await uow.repositories.tool_connections.get(ServiceType.SEARCH, candidate_id=owner)
    if connection is not None and not connection.enabled:
        sources = ()
    from app.interfaces.api.routers.jobs import get_uow

    factory = getattr(request.state, "capability_uow_factory", None) or (
        request.app.dependency_overrides.get(get_uow, get_uow)
    )
    sources = guard_sources(sources, EffectiveCapabilityResolver(factory, owner))
    adapters = {source.name: source for source in sources}
    slots = asyncio.Semaphore(3)

    async def fetch(record: JobRecord) -> RefreshedListing:
        if reuse_verified:
            cached = listing_remote_evidence(record, country=country, now=datetime.now(UTC))
            if cached.verified and cached.is_current(
                text=record.description_text, country=country, now=datetime.now(UTC)
            ):
                return RefreshedListing(
                    record_to_job(record), record.raw_source_data["agent_listing_evidence"]
                )
        async with slots:
            return await refresh_listing(
                record_to_job(record),
                source=adapters.get(record.source),
                country=country,
                now=datetime.now(UTC),
                ids=UuidGenerator(),
            )

    refreshed = await asyncio.gather(*(fetch(record) for record in records))
    stored = []
    for record, result in zip(records, refreshed, strict=True):
        stored.append(
            await uow.repositories.jobs.save_listing_details(
                job_to_record(
                    result.job,
                    candidate_id=record.candidate_id,
                    discovered_at=record.discovered_at,
                )
            )
        )
    return stored
