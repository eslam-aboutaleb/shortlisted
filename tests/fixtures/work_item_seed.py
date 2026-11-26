"""Seed one owned unanswered intervention without touching other fixture subjects."""

import asyncio
import json
import os
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.infrastructure.db.models import Application, ApplicationAnswer, Job
from tests.fixtures.salary_job_seed import CANDIDATE

APP_ID = uuid5(NAMESPACE_URL, "work-item-acceptance-application")
JOB_ID = uuid5(NAMESPACE_URL, "work-item-acceptance-job")
ANSWER_ID = uuid5(NAMESPACE_URL, "work-item-acceptance-answer")


async def seed():
    engine = create_async_engine(os.environ["E2E_DATABASE_URL"])
    now = datetime.now(UTC)
    rows = [
        (
            Job,
            {
                "id": JOB_ID,
                "candidate_id": CANDIDATE,
                "fingerprint": "work-acceptance-job",
                "source": "work_fixture",
                "external_id": "work-acceptance-job",
                "url": "http://127.0.0.1:18931/greenhouse/apply",
                "title": "Intervention Engineer",
                "company": "WorkNeedEmployer",
                "company_normalized": "workneedemployer",
                "description_text": "Synthetic role for persisted intervention checks",
            },
        ),
        (
            Application,
            {
                "id": APP_ID,
                "candidate_id": CANDIDATE,
                "job_id": JOB_ID,
                "status": "PREPARING",
                "mode": "REVIEW_AND_SUBMIT",
                "idempotency_key": "work-acceptance-application",
                "status_changed_at": now,
                "updated_at": now,
            },
        ),
        (
            ApplicationAnswer,
            {
                "id": ANSWER_ID,
                "candidate_id": CANDIDATE,
                "application_id": APP_ID,
                "field_id": "notice",
                "question_type": "TEXT",
                "question_text": "Notice period",
                "normalized_question": "notice period",
                "value": None,
                "needs_user_input": True,
                "origin": "UNKNOWN",
                "edited_by_user": False,
                "updated_at": now,
            },
        ),
    ]
    try:
        async with engine.begin() as connection:
            for model, values in rows:
                await connection.execute(
                    insert(model)
                    .values(**values)
                    .on_conflict_do_update(
                        index_elements=["id"],
                        set_={k: v for k, v in values.items() if k != "id"},
                    )
                )
    finally:
        await engine.dispose()
    print(json.dumps({"application_id": str(APP_ID), "answer_id": str(ANSWER_ID)}))


if __name__ == "__main__":
    asyncio.run(seed())
