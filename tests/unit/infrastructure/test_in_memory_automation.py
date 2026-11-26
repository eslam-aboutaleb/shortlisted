"""Unit tests for InMemoryAutomationPolicyRepository and InMemoryBatchRunRepository."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRunId,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.policy import (
    AutoApplyMode,
    PolicyRecord,
    SalaryUnknownPolicy,
)
from app.domain.common.ids import CandidateId, JobId
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork


class _SharedUow(InMemoryUnitOfWork):
    def __init__(self, shared: MemorySession) -> None:
        super().__init__()
        self._shared = shared

    async def __aenter__(self):
        result = await super().__aenter__()
        for table, rows in self._shared.committed.items():
            self.session.committed.setdefault(table, []).extend(rows)
        return result

    async def commit(self):
        await super().commit()
        for table, rows in self.session.committed.items():
            self._shared.committed[table] = list(rows)


@pytest.mark.asyncio
async def test_automation_policy_crud_in_memory() -> None:
    now = datetime.now(UTC)
    candidate_id = CandidateId("cand-1")
    shared = MemorySession()

    async with _SharedUow(shared) as uow:
        # Initial: no active policy
        active = await uow.repositories.automation_policies.get_active(candidate_id)
        assert active is None

        # Create policy v1
        policy1 = PolicyRecord(
            id="pol-1",
            candidate_id=candidate_id,
            mode=AutoApplyMode.REVIEW_EACH,
            roles=("engineer",),
            locations=("remote",),
            seniority_levels=(),
            remote_types=(),
            source_allowlist=(),
            excluded_domains=(),
            excluded_companies=(),
            min_fit_score=70,
            salary_unknown_policy=SalaryUnknownPolicy.ACCEPT,
            max_apps_per_run=10,
            max_apps_per_day=5,
            max_apps_per_week=20,
            max_apps_per_employer=1,
            schedule="0 9 * * 1-5",
            is_recurring_submit=False,
            policy_version=1,
            confirmed_at=now,
            revoked_at=None,
            created_at=now,
            updated_at=now,
        )
        await uow.repositories.automation_policies.create(policy1)
        await uow.commit()

    async with _SharedUow(shared) as uow:
        # Check active
        active = await uow.repositories.automation_policies.get_active(candidate_id)
        assert active is not None
        assert active.id == "pol-1"
        assert active.policy_version == 1

        # Check list for scheduling
        schedulable = (
            await uow.repositories.automation_policies.list_active_for_scheduling()
        )
        assert len(schedulable) == 1
        assert schedulable[0].id == "pol-1"

        # Revoke policy
        revoked = PolicyRecord(
            id=active.id,
            candidate_id=active.candidate_id,
            mode=active.mode,
            roles=active.roles,
            locations=active.locations,
            seniority_levels=active.seniority_levels,
            remote_types=active.remote_types,
            source_allowlist=active.source_allowlist,
            excluded_domains=active.excluded_domains,
            excluded_companies=active.excluded_companies,
            min_fit_score=active.min_fit_score,
            salary_unknown_policy=active.salary_unknown_policy,
            max_apps_per_run=active.max_apps_per_run,
            max_apps_per_day=active.max_apps_per_day,
            max_apps_per_week=active.max_apps_per_week,
            max_apps_per_employer=active.max_apps_per_employer,
            schedule=active.schedule,
            is_recurring_submit=active.is_recurring_submit,
            policy_version=active.policy_version,
            confirmed_at=active.confirmed_at,
            revoked_at=datetime.now(UTC),
            created_at=active.created_at,
            updated_at=datetime.now(UTC),
        )
        await uow.repositories.automation_policies.update(revoked)
        await uow.commit()

    async with _SharedUow(shared) as uow:
        # Revoked policy is not active
        active = await uow.repositories.automation_policies.get_active(candidate_id)
        assert active is None


@pytest.mark.asyncio
async def test_batch_run_crud_in_memory() -> None:
    now = datetime.now(UTC)
    candidate_id = CandidateId("cand-2")
    batch_id = BatchRunId("batch-1")
    shared = MemorySession()

    async with _SharedUow(shared) as uow:
        batch = BatchRunRecord(
            id=batch_id,
            candidate_id=candidate_id,
            mode=AutoApplyMode.REVIEW_EACH,
            job_ids=(JobId("job-1"), JobId("job-2")),
            idempotency_key="idemp-123",
            status=BatchRunStatus.QUEUED,
            policy_id="pol-1",
            total=2,
            succeeded=0,
            failed=0,
            skipped=0,
            uncertain=0,
            created_at=now,
            started_at=None,
            finished_at=None,
        )
        await uow.repositories.batch_runs.create(batch)

        item1 = BatchRunItemRecord(
            id="item-1",
            batch_run_id=batch_id,
            candidate_id=candidate_id,
            job_id=JobId("job-1"),
            status=BatchItemStatus.QUEUED,
            application_id=None,
            attempt=0,
            policy_version=1,
            error_detail=None,
            created_at=now,
            updated_at=now,
        )
        await uow.repositories.batch_runs.create_item(item1)
        await uow.commit()

    async with _SharedUow(shared) as uow:
        fetched = await uow.repositories.batch_runs.get(
            batch_id, candidate_id=candidate_id
        )
        assert fetched is not None
        assert fetched.id == batch_id
        assert fetched.status == BatchRunStatus.QUEUED

        by_key = await uow.repositories.batch_runs.get_by_idempotency_key(
            candidate_id=candidate_id, idempotency_key="idemp-123"
        )
        assert by_key is not None
        assert by_key.id == batch_id

        items = await uow.repositories.batch_runs.list_items(batch_id)
        assert len(items) == 1
        assert items[0].job_id == "job-1"

        # Update batch run
        updated_batch = BatchRunRecord(
            id=batch_id,
            candidate_id=candidate_id,
            mode=AutoApplyMode.REVIEW_EACH,
            job_ids=(JobId("job-1"), JobId("job-2")),
            idempotency_key="idemp-123",
            status=BatchRunStatus.RUNNING,
            policy_id="pol-1",
            total=2,
            succeeded=1,
            failed=0,
            skipped=0,
            uncertain=0,
            created_at=now,
            started_at=now,
            finished_at=None,
        )
        await uow.repositories.batch_runs.update(updated_batch)
        await uow.commit()

    async with _SharedUow(shared) as uow:
        refetched = await uow.repositories.batch_runs.get(
            batch_id, candidate_id=candidate_id
        )
        assert refetched is not None
        assert refetched.status == BatchRunStatus.RUNNING
        assert refetched.succeeded == 1
