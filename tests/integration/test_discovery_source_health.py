"""A failed/429 search persists degradation while retaining successful observations/jobs."""

from uuid import uuid4

import pytest
from tests.fixtures.remote_job_seed import CASES
from tests.unit.application.job.test_discovery import (
    FakeSource,
    Harness,
    _prefs,
    _raw_job,
)

from app.domain.common.clock import UuidGenerator
from app.domain.common.errors import TransientError
from app.domain.common.ids import CandidateId
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration


async def test_failed_source_keeps_previous_success_and_results(settings):
    engine = build_engine(settings)
    owner = CandidateId(str(uuid4()))
    raw = [
        _raw_job(
            index=i, title=f"AI Engineer eligibility {i}", description_html=case["text"]
        )
        for i, case in enumerate(CASES)
    ]

    class Source(FakeSource):
        broken = False

        async def get_job(self, url):
            return next(job for job in raw if job.url == url)

        async def search(self, query):
            if self.broken:
                raise TransientError("Rate limited", details={"status": 429})
            return raw

    source = Source(raw)
    try:
        async with SqlAlchemyUnitOfWork(engine=engine) as uow:
            h = Harness(
                source,
                id_generator=UuidGenerator(),
                search_run_store=uow.repositories.search_runs,
                search_matrix_store=uow.repositories.search_matrix,
                job_store=uow.repositories.job_store,
                source_attempts=1,
            )
            first = await h.use_case.execute(
                candidate_id=owner,
                preferences=_prefs(eligibility_country="EG"),
                run_key=str(uuid4()),
            )
            assert first.source_health["fake"]["last_fetch_status"] == "ok"
            assert first.source_health["fake"]["checked_count"] == 10
            await uow.commit()
            source.broken = True
            failed_key = str(uuid4())
            second = await h.use_case.execute(
                candidate_id=owner,
                preferences=_prefs(eligibility_country="EG"),
                run_key=failed_key,
            )
            health = second.source_health["fake"]
            assert health["last_fetch_status"] == "failed"
            assert (
                health["last_successful_fetch"]
                == first.source_health["fake"]["last_successful_fetch"]
            )
            assert health["failed_count"] == 1
            assert health["verified_geographic_scope_count"] == 0
            await uow.commit()
            saved = await uow.repositories.search_runs.find_run(
                candidate_id=owner, run_key=failed_key
            )
            assert saved["source_health"]["fake"] == health
            page = await uow.repositories.jobs.list_for_candidate(
                candidate_id=owner, limit=100
            )
            assert len(page.items) == 10
    finally:
        await engine.dispose()
