"""Refresh a bounded owned batch using injected, freshly authorized source ports."""

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources
from app.application.job.eligibility import listing_remote_evidence
from app.application.job.evidence import RefreshedListing, refresh_listing
from app.application.job.records import job_to_record, record_to_job
from app.domain.common.clock import UuidGenerator
from app.domain.connections.capability import ServiceType
from app.domain.ports import JobRecord, JobSource, UnitOfWork


async def refresh_owned_listings(
    records: Sequence[JobRecord],
    *,
    sources: Sequence[JobSource],
    uow_factory: Callable[[], UnitOfWork],
    uow: UnitOfWork,
    country: str | None = None,
    reuse_verified: bool = False,
) -> list[JobRecord]:
    if not records:
        return []
    owner = str(records[0].candidate_id)
    if len(records) > 10 or any(str(record.candidate_id) != owner for record in records):
        raise ValueError("A refresh batch must contain at most ten jobs for one candidate")
    assert uow.repositories is not None
    connection = await uow.repositories.tool_connections.get(ServiceType.SEARCH, candidate_id=owner)
    if connection is not None and not connection.enabled:
        sources = ()
    sources = guard_sources(tuple(sources), EffectiveCapabilityResolver(uow_factory, owner))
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
