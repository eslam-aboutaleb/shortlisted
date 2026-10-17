"""SQL store for candidate automation policies (Plan 42)."""

from __future__ import annotations

import uuid

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.automation.policy import PolicyRecord
from app.domain.common.ids import CandidateId
from app.domain.ports import AutomationPolicyRepository
from app.infrastructure.db.mappers.automation import (
    policy_to_domain,
    policy_to_model,
)
from app.infrastructure.db.models import AutomationPolicy as AutomationPolicyModel


class SqlAutomationPolicyRepository(AutomationPolicyRepository):
    """Postgres-backed store for automation policies."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_active(self, candidate_id: CandidateId) -> PolicyRecord | None:
        """Get the most recent non-revoked policy for the candidate."""
        stmt = (
            select(AutomationPolicyModel)
            .where(
                AutomationPolicyModel.candidate_id == str(candidate_id),
                AutomationPolicyModel.revoked_at.is_(None),
            )
            .order_by(desc(AutomationPolicyModel.policy_version))
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return policy_to_domain(row) if row is not None else None

    async def get(self, policy_id: str, *, candidate_id: CandidateId) -> PolicyRecord | None:
        try:
            policy_uuid = uuid.UUID(policy_id)
        except ValueError:
            return None
        stmt = select(AutomationPolicyModel).where(
            AutomationPolicyModel.id == policy_uuid,
            AutomationPolicyModel.candidate_id == str(candidate_id),
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return policy_to_domain(row) if row is not None else None

    async def create(self, record: PolicyRecord) -> PolicyRecord:
        model = policy_to_model(record)
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return policy_to_domain(model)

    async def update(self, record: PolicyRecord) -> PolicyRecord:
        policy_uuid = uuid.UUID(record.id)
        stmt = select(AutomationPolicyModel).where(
            AutomationPolicyModel.id == policy_uuid,
            AutomationPolicyModel.candidate_id == str(record.candidate_id),
        )
        model = (await self._session.execute(stmt)).scalar_one()
        model.mode = record.mode.value
        model.roles = list(record.roles)
        model.locations = list(record.locations)
        model.seniority_levels = list(record.seniority_levels)
        model.remote_types = list(record.remote_types)
        model.source_allowlist = list(record.source_allowlist)
        model.excluded_domains = list(record.excluded_domains)
        model.excluded_companies = list(record.excluded_companies)
        model.min_fit_score = record.min_fit_score
        model.salary_unknown_policy = record.salary_unknown_policy.value
        model.max_apps_per_run = record.max_apps_per_run
        model.max_apps_per_day = record.max_apps_per_day
        model.max_apps_per_week = record.max_apps_per_week
        model.max_apps_per_employer = record.max_apps_per_employer
        model.schedule = record.schedule
        model.is_recurring_submit = record.is_recurring_submit
        model.policy_version = record.policy_version
        model.confirmed_at = record.confirmed_at
        model.revoked_at = record.revoked_at
        await self._session.flush()
        await self._session.refresh(model)
        return policy_to_domain(model)

    async def list_active_for_scheduling(self) -> list[PolicyRecord]:
        stmt = (
            select(AutomationPolicyModel)
            .where(
                AutomationPolicyModel.revoked_at.is_(None),
                AutomationPolicyModel.schedule.is_not(None),
            )
            .order_by(desc(AutomationPolicyModel.created_at))
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [policy_to_domain(row) for row in rows]


__all__ = ["SqlAutomationPolicyRepository"]
