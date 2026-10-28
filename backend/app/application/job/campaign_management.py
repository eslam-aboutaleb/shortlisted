"""Owned campaign snapshots shared by REST, assistant and MCP adapters."""

from datetime import UTC, datetime
from typing import Any

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.job.campaigns import new_campaign
from app.application.settings.use_cases import get_settings
from app.domain.common.ids import CandidateId
from app.domain.job.workplace import RemoteType
from app.domain.job_search.campaign import SearchCampaign
from app.domain.job_search.preferences import RemoteScope
from app.domain.ports import UnitOfWork


async def create_owned_campaign(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    campaign_id: str,
    query: str,
    available_sources: tuple[str, ...],
    criteria: dict[str, Any],
) -> SearchCampaign:
    requested = criteria.get("source_names")
    sources = tuple(dict.fromkeys(requested if requested is not None else available_sources))
    if not sources or set(sources) - set(available_sources):
        raise ToolError(ErrorCode.INVALID_ARGUMENTS, "Select at least one available search source.")
    async with uow:
        existing: SearchCampaign | None = await uow.repositories.search_campaigns.get(
            campaign_id, candidate_id=candidate_id
        )
        if existing is not None:
            return existing
        settings = await get_settings(uow=uow, candidate_id=candidate_id)
        policy = await uow.repositories.automation_policies.get_active(candidate_id)
        campaign = new_campaign(
            campaign_id=campaign_id,
            candidate_id=candidate_id,
            name=criteria.get("name") or query,
            query=query,
            preferences=settings.preferences,
            source_names=sources,
            policy=policy,
            now=datetime.now(UTC),
            roles=tuple(criteria["roles"]) if criteria.get("roles") is not None else None,
            locations=tuple(criteria["locations"])
            if criteria.get("locations") is not None
            else None,
            remote_scope=RemoteScope(criteria["remote_scope"])
            if criteria.get("remote_scope")
            else None,
            eligibility_country=criteria.get("eligibility_country"),
            workplace_types=tuple(RemoteType(item) for item in criteria["workplace_types"])
            if criteria.get("workplace_types") is not None
            else None,
            technologies=tuple(criteria["technologies"])
            if criteria.get("technologies") is not None
            else None,
        )
        await uow.repositories.search_campaigns.create(campaign)
        await uow.commit()
        return campaign


async def list_owned_campaigns(
    *, uow: UnitOfWork, candidate_id: CandidateId
) -> list[SearchCampaign]:
    async with uow:
        records: list[SearchCampaign] = await uow.repositories.search_campaigns.list_for_candidate(
            candidate_id
        )
        return records


async def inspect_owned_campaign(
    *, uow: UnitOfWork, candidate_id: CandidateId, campaign_id: str
) -> SearchCampaign:
    async with uow:
        item: SearchCampaign | None = await uow.repositories.search_campaigns.get(
            campaign_id, candidate_id=candidate_id
        )
        if item is None:
            raise ToolError(ErrorCode.NOT_FOUND, "Campaign not found.")
        return item
