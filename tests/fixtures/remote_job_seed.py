"""Deterministic owned posting evidence for residence SQL/browser checks."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.domain.common.text_norm import stable_hash
from app.infrastructure.db.models import Job
from tests.fixtures.salary_job_seed import CANDIDATE

_DATASET = json.loads(
    (Path(__file__).parents[1] / "evals/datasets/remote_eligibility.json").read_text()
)
CASES = [{"id": case["id"], **case["input"]} for case in _DATASET["examples"]]


def values_for(case, *, candidate_id=CANDIDATE, now=None):
    now = now or datetime.now(UTC)
    key = f"remote-e2e-{candidate_id}-{case['id']}"
    return {
        "id": uuid5(NAMESPACE_URL, key),
        "candidate_id": candidate_id,
        "fingerprint": key,
        "source": "remote_fixture",
        "external_id": key,
        "url": "http://127.0.0.1:18931/greenhouse/apply",
        "title": case["id"] + " ResidenceFixture",
        "company": "ResidenceFixture",
        "company_normalized": "residencefixture",
        "description_text": case["text"],
        "remote_type": "REMOTE",
        "status": "SCORED",
        "salary_state": "SALARY_UNKNOWN",
        "discovered_at": now - timedelta(minutes=10),
        "raw_source_data": {
            "agent_listing_evidence": {
                "version": 2,
                "status": "refreshed",
                "checked_at": now.isoformat(),
                "content_hash": stable_hash(case["text"]),
                "excerpt": case["text"],
            }
        },
    }


async def seed():
    engine = create_async_engine(os.environ["E2E_DATABASE_URL"])
    try:
        async with engine.begin() as connection:
            for case in CASES:
                values = values_for(case)
                await connection.execute(
                    insert(Job)
                    .values(**values)
                    .on_conflict_do_update(
                        index_elements=["id"],
                        set_={k: v for k, v in values.items() if k != "id"},
                    )
                )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
