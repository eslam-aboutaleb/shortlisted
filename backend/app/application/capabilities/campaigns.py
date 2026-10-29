"""Safe campaign projections and durable snapshot creation."""

from collections.abc import Callable
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from app.application.capabilities.delivery import OperationContext, OperationHandler
from app.application.capabilities.external import ErrorCode, ToolError
from app.application.job.campaign_management import create_owned_campaign
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.common.pagination import Cursor
from app.domain.common.text_norm import stable_hash
from app.domain.job_search.campaign import SearchCampaign
from app.domain.ports import UnitOfWork


def public_campaign(record: SearchCampaign) -> dict[str, Any]:
    return {
        "id": record.id,
        "name": record.name[:300],
        "query": record.query[:300],
        "status": record.status.value,
        "revision": record.revision,
        "preferences": record.preferences.to_dict(),
        "preferences_version": record.preferences_version,
        "source_names": list(record.source_names),
        "eligibility_country": record.eligibility_country,
        "last_run_key": record.last_run_key,
        "submission_authorized": False,
    }


async def list_external_campaigns(
    *, uow: UnitOfWork, owner: CandidateId, limit: int = 10, cursor: str | None = None
) -> dict[str, Any]:
    binding = stable_hash("mcp-campaigns", str(owner))[:24]
    after = None
    try:
        if cursor:
            prefix, separator, after = Cursor.decode(cursor).entity_id.partition("@")
            if not separator or prefix != binding:
                raise ValueError("Wrong cursor scope")
            UUID(after)
        if not 1 <= limit <= 20:
            raise ValueError("Invalid page size")
    except (ValueError, PermanentError) as exc:
        raise ToolError(
            ErrorCode.INVALID_ARGUMENTS, "The campaign cursor or page size is invalid."
        ) from exc
    async with uow:
        records = await uow.repositories.search_campaigns.page_for_candidate(
            owner,
            after_id=after,
            limit=limit + 1,
        )
    more = len(records) > limit
    items = records[:limit]
    fields = {
        "id",
        "name",
        "query",
        "status",
        "revision",
        "preferences_version",
        "submission_authorized",
    }
    return {
        "campaigns": [
            {key: value for key, value in public_campaign(record).items() if key in fields}
            for record in items
        ],
        "has_more": more,
        "next_cursor": Cursor(items[-1].created_at, f"{binding}@{items[-1].id}").encode()
        if more
        else None,
    }


class CampaignCommands:
    def __init__(
        self, uow_factory: Callable[[], UnitOfWork], source_names: tuple[str, ...]
    ) -> None:
        self.uow_factory, self.source_names = uow_factory, source_names

    def handlers(self) -> dict[str, OperationHandler]:
        return {"create_campaign": self.create}

    async def create(self, context: OperationContext) -> dict[str, Any]:
        await context.check_cancelled()
        identity = str(uuid5(NAMESPACE_URL, f"job-agent-campaign:{context.record.id}"))
        await context.checkpoint({"campaign_id": identity, "phase": "campaign_snapshot"})
        args = context.record.arguments
        record = await create_owned_campaign(
            uow=self.uow_factory(),
            candidate_id=CandidateId(context.record.principal),
            campaign_id=identity,
            query=str(args["query"]),
            criteria=args,
            available_sources=self.source_names,
        )
        return {"campaign": public_campaign(record), "campaign_id": identity}
