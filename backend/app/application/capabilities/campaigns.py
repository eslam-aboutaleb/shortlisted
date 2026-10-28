"""Safe campaign projections and durable snapshot creation."""

from collections.abc import Callable
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from app.application.capabilities.delivery import OperationContext, OperationHandler
from app.application.job.campaign_management import create_owned_campaign
from app.domain.common.ids import CandidateId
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
