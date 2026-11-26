"""Synthetic salary evidence for real API/browser checks; no external calls."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.domain.common.money import Money, SalaryPeriod
from app.domain.job.salary import SalaryInfo
from app.domain.job.salary_parser import ParsedSalary
from app.infrastructure.db.models import Job

CANDIDATE = "a6d63512-b6a0-4f27-84c3-1c3cabc14019"


async def seed():
    port = os.environ.get("POSTGRES_PORT", "5432")
    engine = create_async_engine(
        os.environ.get("E2E_DATABASE_URL")
        or f"postgresql+asyncpg://jobagent:jobagent@127.0.0.1:{port}/jobagent"
    )
    cases = [
        ("S1 annual pass", "USD", "YEAR", 36000, 36000),
        ("S2 below", "USD", "YEAR", 24000, 24000),
        ("S3 possible", "USD", "YEAR", 20000, 60000),
        ("S4 EGP below", "EGP", "MONTH", 100000, 100000),
        ("S5 high pass", "USD", "YEAR", 140000, 140000),
        ("S6 undisclosed", "USD", "YEAR", None, None),
        ("S7 FX unavailable", "GBP", "YEAR", 100000, 100000),
    ]
    try:
        async with engine.begin() as connection:
            for index, (title, currency, period, low, high) in enumerate(cases):
                key = "salary-e2e-" + str(index)
                parsed = (
                    SalaryInfo.from_parsed(
                        ParsedSalary(
                            min=Money.of(low, currency),
                            max=Money.of(high, currency),
                            currency=currency,
                            period=SalaryPeriod(period),
                            raw_text=f"{currency} {low}-{high} per {period}",
                        )
                    )
                    if low is not None
                    else None
                )
                values = {
                    "id": uuid5(NAMESPACE_URL, key),
                    "candidate_id": CANDIDATE,
                    "fingerprint": key,
                    "source": "salary_fixture",
                    "external_id": key,
                    "url": "http://127.0.0.1:18931/greenhouse/apply",
                    "title": title,
                    "company": "SalaryFixture",
                    "company_normalized": "salaryfixture",
                    "description_text": "Synthetic salary listing",
                    "remote_type": "REMOTE",
                    "status": "SCORED",
                    "salary_min": low,
                    "salary_max": high,
                    "salary_currency": currency,
                    "salary_period": period,
                    "salary_state": "SALARY_KNOWN" if parsed else "SALARY_UNKNOWN",
                    "salary_data": parsed.to_dict() if parsed else None,
                    "discovered_at": datetime(2026, 1, 1, tzinfo=UTC)
                    + timedelta(seconds=index),
                }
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
