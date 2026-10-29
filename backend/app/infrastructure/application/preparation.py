"""Prepare-only engine composition; this path has no browser-opening adapter."""

from typing import Any

from app.application.application.execute import build_execution_engine
from app.application.application.interrupts import HmacTokenSigner
from app.application.application.owned_planner import build_owned_planner
from app.domain.common.clock import SystemClock, UuidGenerator
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId
from app.domain.job.job import Job
from app.domain.ports import ATSAdapter, BrowserSession, EventBus, LLMProvider
from app.infrastructure.application.state_machine import ApplicationStateMachineAdapter
from app.infrastructure.browser.checkpoint_store import SqlSessionCheckpointStore
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork


class PreparationOnlyBrowser:
    async def open(self) -> BrowserSession:
        raise BlockedError("Prepare-only operations cannot open a browser.", rule="PREPARE_ONLY")


class PreparationOnlyATS:
    def ats_for(self, url: str) -> ATSAdapter | None:
        del url
        return None


async def build_prepare_only_engine(
    *,
    uow: SqlAlchemyUnitOfWork,
    job: Job,
    candidate_id: CandidateId,
    llm: LLMProvider,
    events: EventBus,
    signing_key: str,
) -> Any:
    assert uow.repositories is not None and uow.session is not None
    return build_execution_engine(
        planner=await build_owned_planner(uow=uow, job=job, candidate_id=candidate_id, llm=llm),
        sessions=PreparationOnlyBrowser(),
        ats=PreparationOnlyATS(),
        state_machine=ApplicationStateMachineAdapter(uow.repositories.applications),
        events=events,
        checkpoints=SqlSessionCheckpointStore(uow.session),
        clock=SystemClock(),
        ids=UuidGenerator(),
        signer=HmacTokenSigner(signing_key.encode()),
    )
