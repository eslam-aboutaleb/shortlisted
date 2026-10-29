"""Candidate-scoped search snapshots with optimistic lifecycle/checkpoint writes."""

import uuid
from datetime import datetime
from typing import cast

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.ids import CandidateId
from app.domain.job_search.campaign import CampaignStatus, SearchCampaign
from app.domain.job_search.preferences import SearchPreferences
from app.infrastructure.db.models import SearchCampaign as Model


def _domain(row: Model) -> SearchCampaign:
    return SearchCampaign(
        id=str(row.id),
        candidate_id=CandidateId(row.candidate_id),
        name=row.name,
        query=row.query,
        preferences=SearchPreferences.from_dict(row.preferences),
        preferences_version=row.preferences_version,
        source_names=tuple(row.source_names),
        status=CampaignStatus(row.status),
        revision=row.revision,
        policy_id=row.policy_id,
        policy_version=row.policy_version,
        last_run_key=row.last_run_key,
        created_at=cast(datetime, row.created_at),
        updated_at=cast(datetime, row.updated_at),
        eligibility_country=row.eligibility_country,
    )


class SqlSearchCampaignRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, campaign: SearchCampaign) -> SearchCampaign:
        self.session.add(
            Model(
                id=uuid.UUID(campaign.id),
                eligibility_country=campaign.eligibility_country,
                candidate_id=str(campaign.candidate_id),
                name=campaign.name,
                query=campaign.query,
                preferences=campaign.preferences.to_dict(),
                preferences_version=campaign.preferences_version,
                source_names=list(campaign.source_names),
                status=campaign.status.value,
                revision=campaign.revision,
                policy_id=campaign.policy_id,
                policy_version=campaign.policy_version,
                last_run_key=campaign.last_run_key,
                created_at=campaign.created_at,
                updated_at=campaign.updated_at,
            )
        )
        await self.session.flush()
        return campaign

    async def get(self, campaign_id: str, *, candidate_id: CandidateId) -> SearchCampaign | None:
        try:
            identity = uuid.UUID(campaign_id)
        except ValueError:
            return None
        row = (
            await self.session.execute(
                select(Model).where(Model.id == identity, Model.candidate_id == str(candidate_id))
            )
        ).scalar_one_or_none()
        return _domain(row) if row is not None else None

    async def list_for_candidate(self, candidate_id: CandidateId) -> list[SearchCampaign]:
        rows = (
            await self.session.execute(
                select(Model)
                .where(Model.candidate_id == str(candidate_id))
                .order_by(Model.updated_at.desc(), Model.id.desc())
                .limit(50)
            )
        ).scalars()
        return [_domain(row) for row in rows]

    async def page_for_candidate(
        self, candidate_id: CandidateId, *, after_id: str | None, limit: int
    ) -> list[SearchCampaign]:
        query = select(Model).where(Model.candidate_id == str(candidate_id))
        if after_id is not None:
            query = query.where(Model.id > uuid.UUID(after_id))
        rows = await self.session.scalars(query.order_by(Model.id).limit(limit))
        return [_domain(row) for row in rows]

    async def save(self, campaign: SearchCampaign, *, expected_revision: int) -> bool:
        result = await self.session.execute(
            update(Model)
            .where(
                Model.id == uuid.UUID(campaign.id),
                Model.candidate_id == str(campaign.candidate_id),
                Model.revision == expected_revision,
            )
            .values(
                status=campaign.status.value,
                revision=expected_revision + 1,
                last_run_key=campaign.last_run_key,
                updated_at=campaign.updated_at,
            )
            .returning(Model.id)
        )
        return result.scalar_one_or_none() is not None
