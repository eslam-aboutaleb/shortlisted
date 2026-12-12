"""Shared bounded discovery orchestration for the internal assistant and durable MCP jobs."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.connections.effective import EffectiveCapabilityResolver, guard_sources
from app.application.job.diagnostics import search_diagnostics
from app.application.job.discovery import DiscoverJobsUseCase
from app.application.job.search_intent import SEARCH_FIELDS, requested_criteria, search_preferences
from app.application.job.search_results import inspect_search_results
from app.application.settings.use_cases import get_settings
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.ids import CandidateId
from app.domain.connections.capability import ServiceType
from app.domain.job_search.campaign import CampaignStatus
from app.domain.ports import EventBus, FXRateProvider, JobSource, UnitOfWork

#: Sources one pass reads. Every configured board is a source of its own
#: (four Ashby boards are four sources named "ashby"), so a cap of five
#: silently dropped whole boards before ranking.
MAX_SOURCES_PER_PASS = 12


def bounded_sources(sources: tuple[JobSource, ...]) -> tuple[JobSource, ...]:
    """The sources one pass reads, in their configured order."""
    return tuple(sources[:MAX_SOURCES_PER_PASS])


def select_sources(
    sources: tuple[JobSource, ...], requested: list[str] | None
) -> tuple[JobSource, ...]:
    if requested is None:
        return sources
    selected = set(requested)
    if not selected or selected - {source.name for source in sources}:
        raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Select configured search sources.")
    return tuple(source for source in sources if source.name in selected)


async def search_owned_jobs(
    *,
    candidate_id: CandidateId,
    args: dict[str, Any],
    uow_factory: Callable[[], UnitOfWork],
    sources: tuple[JobSource, ...],
    fx: FXRateProvider,
    events: EventBus,
    run_key: str | None = None,
) -> dict[str, Any]:
    async with uow_factory() as uow:
        assert uow.repositories is not None
        connection = await uow.repositories.tool_connections.get(
            ServiceType.SEARCH, candidate_id=str(candidate_id)
        )
        if connection is not None and not connection.enabled:
            return {
                "status": "blocked",
                "sources_queried": 0,
                "matches_found": 0,
                "jobs": [],
                "reason": "Search connection is disconnected",
            }
    query = str(args.get("query", "")).strip()[:300]
    if not query:
        raise ValueError("A search query is required")
    sources = select_sources(sources, args.get("source_names"))
    if not sources:
        return {
            "status": "unavailable",
            "sources_queried": 0,
            "matches_found": 0,
            "jobs": [],
            "errors": ["No configured search source"],
        }
    async with uow_factory() as uow:
        assert uow.repositories is not None
        settings = await get_settings(uow=uow, candidate_id=candidate_id)
        campaign = None
        if args.get("campaign_id"):
            campaign = await uow.repositories.search_campaigns.get(
                str(args["campaign_id"]), candidate_id=CandidateId(str(candidate_id))
            )
            if any(key in args for key in SEARCH_FIELDS):
                raise ToolError(
                    ErrorCode.CONFLICT, "Create a new campaign to change its search criteria"
                )
            if campaign is None:
                raise ToolError(ErrorCode.NOT_FOUND, "Campaign not found")
            if campaign.status != CampaignStatus.ACTIVE:
                return {"status": "blocked", "reason": "Campaign is not active", "jobs": []}
            sources = tuple(source for source in sources if source.name in campaign.source_names)
            if not sources:
                return {
                    "status": "unavailable",
                    "reason": "Campaign sources are unavailable",
                    "jobs": [],
                }
        requested = requested_criteria(args)
        effective = (
            campaign.preferences
            if campaign
            else search_preferences(settings.preferences, query=query, criteria=args)
        )
        country = campaign.eligibility_country if campaign else args.get("eligibility_country")
        if effective.limits.discover == 0:
            return {
                "status": "blocked",
                "reason": "Your saved discovery limit is zero",
                "sources_queried": 0,
                "matches_found": 0,
                "jobs": [],
            }
        preferences = replace(
            effective,
            eligibility_country=country or effective.eligibility_country,
            limits=replace(
                effective.limits,
                discover=min(effective.limits.discover, 40),
                shortlist=min(effective.limits.shortlist, 10),
                prepare=min(effective.limits.prepare, 1),
                submit=min(effective.limits.submit, 1),
            ),
        )
        run_key = run_key or f"assistant:{candidate_id}:{uuid4()}"
        sources = bounded_sources(sources)
        summary = await DiscoverJobsUseCase(
            sources=guard_sources(
                sources, EffectiveCapabilityResolver(uow_factory, str(candidate_id))
            ),
            fx_provider=fx,
            event_bus=events,
            search_run_store=uow.repositories.search_runs,
            search_matrix_store=uow.repositories.search_matrix,
            job_store=uow.repositories.job_store,
            clock=SystemClock(),
            id_generator=UuidGenerator(),
        ).execute(
            candidate_id=CandidateId(str(candidate_id)),
            preferences=preferences,
            run_key=run_key,
        )
        if campaign is not None:
            checkpointed = await uow.repositories.search_campaigns.save(
                replace(campaign, last_run_key=run_key, updated_at=datetime.now(UTC)),
                expected_revision=campaign.revision,
            )
            if not checkpointed:
                # A pause/cancel from another transaction wins. Results
                # can still be inspected, but no state is resurrected.
                campaign = await uow.repositories.search_campaigns.get(
                    campaign.id, candidate_id=CandidateId(str(candidate_id))
                )
        # Keep the ingested jobs and completed search checkpoint even if
        # a later verification/provider operation cannot finish.
        await uow.commit()
        found, excluded = await inspect_search_results(
            summary.candidates or summary.shortlist,
            preferences=preferences,
            country=country,
            candidate_id=CandidateId(str(candidate_id)),
            sources=tuple(sources),
            fx=fx,
            uow_factory=uow_factory,
            uow=uow,
            remote_open_only=bool(args.get("remote_open_only")),
            primary_families=frozenset(
                str(family) for family in args.get("primary_role_families") or ()
            ),
        )
        await uow.commit()
    return {
        "status": "partial"
        if summary.sources_skipped
        or any(job["verification"]["listing"] != "refreshed" for job in [*found, *excluded])
        else ("completed" if summary.sources_queried else "unavailable"),
        "run_key": summary.run_key,
        "source_health": dict(summary.source_health),
        "diagnostics": search_diagnostics(
            jobs=found,
            excluded=excluded,
            source_health=summary.source_health,
            sources_queried=len(summary.sources_queried),
            fetched=summary.raw,
            filtered=summary.filtered_out,
        ),
        "campaign_id": campaign.id if campaign else None,
        "eligibility_country": country,
        "query_plan": {"requested": requested, "effective_preferences": preferences.to_dict()},
        "sources_queried": len(summary.sources_queried),
        "sources_unavailable": list(summary.sources_unavailable),
        "matches_found": len(found),
        "jobs": found,
        "excluded_jobs": excluded,
        "errors": [{"source": name, "status": "failed"} for name in summary.sources_skipped],
        "note": (
            "Listings retain detail verification and ordering reasons. Geographic hiring, "
            "salary and personal work authorization are separate checks. Query order is not "
            "a personal fit score. Unknown checks remain unknown; no application was submitted."
        ),
    }
