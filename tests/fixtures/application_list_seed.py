"""Synthetic SQL rows for real-API list semantics browser tests; no submission calls."""

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.infrastructure.db.models import Application, Job

CANDIDATE = "a6d63512-b6a0-4f27-84c3-1c3cabc14019"


async def seed():
    port = os.environ.get("POSTGRES_PORT", "5432")
    global_cases = "--global" in sys.argv
    engine = create_async_engine(
        os.environ.get("E2E_DATABASE_URL")
        or f"postgresql+asyncpg://jobagent:jobagent@127.0.0.1:{port}/jobagent"
    )
    result = {}
    try:
        async with engine.begin() as connection:
            statuses = (
                ["READY_FOR_REVIEW"] * 94 + ["BLOCKED"]
                if global_cases
                else ["READY_FOR_REVIEW", "SUBMITTED", "SUBMISSION_UNCERTAIN"]
            )
            for index, status in enumerate(statuses):
                key = f"application-list-{('global' if global_cases else 'semantics')}-{index}"
                job, application = (
                    uuid5(NAMESPACE_URL, key),
                    uuid5(NAMESPACE_URL, key + "-application"),
                )
                job_values = {
                    "id": job,
                    "candidate_id": CANDIDATE,
                    "fingerprint": key,
                    "source": "acceptance",
                    "external_id": key,
                    "url": "http://127.0.0.1:18931/greenhouse/apply",
                    "title": f"Global semantics role {index}"
                    if global_cases
                    else f"List semantics role {index}",
                    "company": "PaginationFixture" if global_cases else "Example Labs",
                    "company_normalized": "paginationfixture"
                    if global_cases
                    else "example labs",
                    "description_text": "Synthetic list fixture",
                }
                await connection.execute(
                    insert(Job).values(**job_values).on_conflict_do_nothing()
                )
                receipt = {
                    "text": "Synthetic employer confirmed this application",
                    "url": "http://127.0.0.1:18931/greenhouse/confirmation",
                    "captured_at": "2026-10-04T11:30:00+00:00",
                    "screenshot": "fixture-receipt",
                }
                values = {
                    "id": application,
                    "job_id": job,
                    "candidate_id": CANDIDATE,
                    "idempotency_key": key,
                    "status": status,
                    "mode": "REVIEW_AND_SUBMIT",
                    "created_at": datetime.now(UTC) - timedelta(days=200)
                    if global_cases
                    else datetime(2026, 10, 3, 10, tzinfo=UTC),
                    "updated_at": datetime.now(UTC) - timedelta(days=index)
                    if global_cases
                    else datetime.now(UTC),
                    "submitted_at": datetime(2026, 10, 4, 11, 30, tzinfo=UTC)
                    if status == "SUBMITTED"
                    else None,
                    "confirmation_evidence": receipt if status == "SUBMITTED" else None,
                }
                await connection.execute(
                    insert(Application)
                    .values(**values)
                    .on_conflict_do_update(
                        index_elements=["id"],
                        set_={k: v for k, v in values.items() if k != "id"},
                    )
                )
                result[status] = {
                    "application_id": str(application),
                    "job_id": str(job),
                }
        print(json.dumps(result))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
