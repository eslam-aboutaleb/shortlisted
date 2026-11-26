"""Deterministic broker fixture around the production batch claim/checkpoint loop.

Only loaded by the isolated Phase 0 worker subprocess; never registered in the
production Celery app. The barrier reproduces losing a worker after persisting
an application but before checkpointing its item.
"""

from __future__ import annotations

import asyncio
import os

from celery import Celery
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app.domain.automation.batch import BatchRunId
from app.domain.common.ids import CandidateId
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.workers.batch import execute_batch
from tests.integration.test_agent_baseline_sql import store_preparation

app = Celery(
    "batch-baseline",
    broker=os.environ.get("BASELINE_BROKER_URL", "redis://127.0.0.1:6379/14"),
)
app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_transport_options={
        "visibility_timeout": 2,
        "polling_interval": 0.1,
        "unacked_restore_throttle": 1,
    },
)


@app.task(name="baseline.prepare")
def prepare(batch_id: str, candidate_id: str, barrier: str) -> None:
    async def execute() -> None:
        engine = create_async_engine(os.environ["BASELINE_DATABASE_URL"])
        broker = Redis.from_url(os.environ["BASELINE_BROKER_URL"])

        async def processor(item):
            result = await store_preparation(
                item, lambda: SqlAlchemyUnitOfWork(engine=engine)
            )
            await broker.set(barrier + ":entered", "1", ex=60)
            if not await broker.exists(barrier + ":released"):
                await broker.blpop(barrier + ":continue", timeout=30)
            return result

        try:
            await execute_batch(
                batch_run_id=BatchRunId(batch_id),
                candidate_id=CandidateId(candidate_id),
                uow_factory=lambda: SqlAlchemyUnitOfWork(engine=engine),
                processor=processor,
            )
        finally:
            await broker.aclose()
            await engine.dispose()

    asyncio.run(execute())
