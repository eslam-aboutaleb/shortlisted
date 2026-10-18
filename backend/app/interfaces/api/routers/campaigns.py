"""Candidate-owned search campaigns. These endpoints grant no submission authority."""

from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.application.job.campaigns import new_campaign
from app.application.settings.use_cases import get_settings
from app.domain.common.ids import CandidateId
from app.domain.job.workplace import RemoteType
from app.domain.job_search.campaign import CampaignStatus, SearchCampaign
from app.domain.job_search.preferences import RemoteScope
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.routers.discovery import get_sources

router = APIRouter(prefix="/campaigns", tags=["campaigns"])
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class CampaignCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: Text
    name: Text | None = None
    roles: list[Text] | None = Field(default=None, min_length=1, max_length=20)
    locations: list[Text] | None = Field(default=None, max_length=20)
    remote_scope: RemoteScope | None = None
    source_names: list[Text] | None = Field(default=None, min_length=1, max_length=20)
    eligibility_country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    workplace_types: list[RemoteType] | None = Field(default=None, max_length=3)
    technologies: list[Text] | None = Field(default=None, max_length=20)


class CampaignChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: CampaignStatus
    expected_revision: int = Field(ge=1)


def get_uow() -> SqlAlchemyUnitOfWork:
    return SqlAlchemyUnitOfWork()


Depends_uow = Depends(get_uow)


def response(campaign: SearchCampaign) -> dict[str, Any]:
    result = asdict(campaign)
    result["preferences"] = campaign.preferences.to_dict()
    result["created_at"] = campaign.created_at.isoformat()
    result["updated_at"] = campaign.updated_at.isoformat()
    result["submission_authorized"] = False
    return result


@router.post("", status_code=201)
async def create_campaign(
    body: CampaignCreate,
    request: Request,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> dict[str, Any]:
    owner = CandidateId(str(principal.candidate_id))
    available = tuple(source.name for source in get_sources(request))
    sources = tuple(
        dict.fromkeys(body.source_names if body.source_names is not None else available)
    )
    if not sources or set(sources) - set(available):
        raise HTTPException(422, "Select at least one available search source")
    async with uow:
        assert uow.repositories is not None
        settings = await get_settings(uow=uow, candidate_id=owner)
        policy = await uow.repositories.automation_policies.get_active(owner)
        campaign = new_campaign(
            campaign_id=str(uuid4()),
            candidate_id=owner,
            name=body.name or body.query,
            query=body.query,
            preferences=settings.preferences,
            source_names=sources,
            policy=policy,
            now=datetime.now(UTC),
            roles=tuple(body.roles) if body.roles is not None else None,
            locations=tuple(body.locations) if body.locations is not None else None,
            remote_scope=body.remote_scope,
            eligibility_country=body.eligibility_country,
            workplace_types=tuple(body.workplace_types)
            if body.workplace_types is not None
            else None,
            technologies=tuple(body.technologies) if body.technologies is not None else None,
        )
        await uow.repositories.search_campaigns.create(campaign)
        await uow.commit()
        return response(campaign)


@router.get("")
async def list_campaigns(
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> list[dict[str, Any]]:
    async with uow:
        assert uow.repositories is not None
        return [
            response(item)
            for item in await uow.repositories.search_campaigns.list_for_candidate(
                CandidateId(str(principal.candidate_id))
            )
        ]


@router.get("/{campaign_id}")
async def inspect_campaign(
    campaign_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> dict[str, Any]:
    async with uow:
        assert uow.repositories is not None
        item = await uow.repositories.search_campaigns.get(
            campaign_id, candidate_id=CandidateId(str(principal.candidate_id))
        )
        if item is None:
            raise HTTPException(404, "Campaign not found")
        return response(item)


@router.patch("/{campaign_id}")
async def change_campaign(
    campaign_id: str,
    body: CampaignChange,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> dict[str, Any]:
    async with uow:
        assert uow.repositories is not None
        item = await uow.repositories.search_campaigns.get(
            campaign_id, candidate_id=CandidateId(str(principal.candidate_id))
        )
        if item is None:
            raise HTTPException(404, "Campaign not found")
        if item.revision != body.expected_revision:
            raise HTTPException(409, "Campaign changed; refresh before retrying")
        if item.status == CampaignStatus.CANCELLED:
            raise HTTPException(409, "A cancelled campaign cannot be changed")
        updated = replace(item, status=body.status, updated_at=datetime.now(UTC))
        if not await uow.repositories.search_campaigns.save(
            updated, expected_revision=body.expected_revision
        ):
            raise HTTPException(409, "Campaign changed; refresh before retrying")
        await uow.commit()
        return response(replace(updated, revision=body.expected_revision + 1))
