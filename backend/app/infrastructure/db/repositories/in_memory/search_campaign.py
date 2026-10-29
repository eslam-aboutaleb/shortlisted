"""In-memory campaign repository for application tests."""

from dataclasses import replace
from typing import Any, cast

from app.domain.common.ids import CandidateId
from app.domain.job_search.campaign import SearchCampaign
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository


class InMemorySearchCampaignRepository(MemoryRepository):
    table = "search_campaigns"

    def _rows(self) -> list[dict[str, Any]]:
        return [
            *self._session.committed_rows(self.table),
            *self._session.pending.get(self.table, []),
        ]

    async def create(self, campaign: SearchCampaign) -> SearchCampaign:
        self._session.stage(
            self.table,
            {"id": campaign.id, "candidate_id": str(campaign.candidate_id), "record": campaign},
        )
        return campaign

    async def get(self, campaign_id: str, *, candidate_id: CandidateId) -> SearchCampaign | None:
        for row in self._rows():
            if row["id"] == campaign_id and row["candidate_id"] == str(candidate_id):
                return cast(SearchCampaign, row["record"])
        return None

    async def list_for_candidate(self, candidate_id: CandidateId) -> list[SearchCampaign]:
        campaigns = [
            cast(SearchCampaign, row["record"])
            for row in self._rows()
            if row["candidate_id"] == str(candidate_id)
        ]
        return sorted(campaigns, key=lambda item: (item.updated_at, item.id), reverse=True)[:50]

    async def page_for_candidate(
        self, candidate_id: CandidateId, *, after_id: str | None, limit: int
    ) -> list[SearchCampaign]:
        records = [
            cast(SearchCampaign, row["record"])
            for row in self._rows()
            if row["candidate_id"] == str(candidate_id)
            and (after_id is None or row["id"] > after_id)
        ]
        return sorted(records, key=lambda record: record.id)[:limit]

    async def save(self, campaign: SearchCampaign, *, expected_revision: int) -> bool:
        for row in self._rows():
            if row["id"] == campaign.id and row["candidate_id"] == str(campaign.candidate_id):
                if row["record"].revision != expected_revision:
                    return False
                row["record"] = replace(campaign, revision=expected_revision + 1)
                return True
        return False
