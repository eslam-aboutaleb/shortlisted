"""Owned campaign cursors can traverse beyond the legacy UI's latest-50 list."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.application.capabilities.campaigns import list_external_campaigns
from app.application.capabilities.external import ToolError
from app.application.job.campaigns import new_campaign
from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import SearchPreferences
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration


async def test_campaign_cursor_pages_all_owned_records_without_large_snapshots(
    settings,
):
    engine = build_engine(settings)
    owner, other = CandidateId(str(uuid4())), CandidateId(str(uuid4()))
    identities = []
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            for index in range(61):
                campaign = new_campaign(
                    campaign_id=str(uuid4()),
                    candidate_id=owner,
                    name=f"Owned {index}",
                    query="Python",
                    preferences=SearchPreferences(),
                    source_names=("fixture",),
                    policy=None,
                    now=datetime.now(UTC),
                )
                identities.append(campaign.id)
                await uow.repositories.search_campaigns.create(campaign)
            await uow.commit()
        cursor = None
        seen = []
        while True:
            page = await list_external_campaigns(
                uow=SqlAlchemyUnitOfWork(engine=engine),
                owner=owner,
                limit=20,
                cursor=cursor,
            )
            assert all("preferences" not in row for row in page["campaigns"])
            seen.extend(row["id"] for row in page["campaigns"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
            with pytest.raises(ToolError):
                await list_external_campaigns(
                    uow=SqlAlchemyUnitOfWork(engine=engine),
                    owner=other,
                    limit=20,
                    cursor=cursor,
                )
        assert seen == sorted(identities) and len(seen) == 61
    finally:
        await engine.dispose()
