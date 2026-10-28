"""Candidate-owned search campaigns. These endpoints grant no submission authority."""

from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.application.capabilities.external import ToolError
from app.application.job.campaign_management import (
    create_owned_campaign,
    inspect_owned_campaign,
    list_owned_campaigns,
)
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
    try:
        campaign = await create_owned_campaign(
            uow=uow,
            candidate_id=CandidateId(str(principal.candidate_id)),
            campaign_id=str(uuid4()),
            query=body.query,
            available_sources=tuple(source.name for source in get_sources(request)),
            criteria=body.model_dump(mode="json", exclude_none=True),
        )
    except ToolError as exc:
        raise HTTPException(422, exc.message) from exc
    return response(campaign)


@router.get("")
async def list_campaigns(
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> list[dict[str, Any]]:
    return [
        response(item)
        for item in await list_owned_campaigns(
            uow=uow,
            candidate_id=CandidateId(str(principal.candidate_id)),
        )
    ]


@router.get("/{campaign_id}")
async def inspect_campaign(
    campaign_id: str,
    principal: Any = Depends_principal,
    uow: SqlAlchemyUnitOfWork = Depends_uow,
) -> dict[str, Any]:
    try:
        return response(
            await inspect_owned_campaign(
                uow=uow,
                candidate_id=CandidateId(str(principal.candidate_id)),
                campaign_id=campaign_id,
            )
        )
    except ToolError as exc:
        raise HTTPException(404, exc.message) from exc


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
