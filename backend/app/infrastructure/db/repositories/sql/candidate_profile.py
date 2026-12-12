"""SQL `CandidateProfile` repository (one profile per candidate)."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.candidate.career import CandidateProfile
from app.domain.common.ids import CandidateId
from app.infrastructure.db.mappers.candidate import (
    profile_to_domain,
    profile_to_model,
)
from app.infrastructure.db.models import (
    CandidateProfile as CandidateProfileModel,
)


class SqlCandidateProfileRepository:
    """Postgres-backed `CandidateProfile` store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, candidate_id: CandidateId) -> CandidateProfile | None:
        row = (
            await self._session.execute(
                select(CandidateProfileModel).where(
                    CandidateProfileModel.candidate_id == str(candidate_id)
                )
            )
        ).scalar_one_or_none()
        return profile_to_domain(row) if row is not None else None

    async def upsert(self, profile: CandidateProfile) -> CandidateProfile:
        """Create or replace the single profile for this candidate.

        The surrogate `id` and `created_at` are preserved across an
        update, so a re-extraction does not look like a new profile.
        """
        row = (
            await self._session.execute(
                select(CandidateProfileModel).where(
                    CandidateProfileModel.candidate_id == str(profile.candidate_id)
                )
            )
        ).scalar_one_or_none()
        if row is None:
            self._session.add(profile_to_model(profile))
        else:
            _apply_changes(row, profile)
        return profile


def _apply_changes(row: CandidateProfileModel, profile: CandidateProfile) -> None:
    row.source_content_hash = profile.source_content_hash
    row.full_name = profile.full_name
    row.email = profile.email
    row.phone = profile.phone
    row.location_city = profile.location_city
    row.location_country = profile.location_country
    row.headline = profile.headline
    row.summary = profile.summary
    row.links = list(profile.links) if profile.links else None
    row.original_resume_id = (
        None if profile.original_resume_id is None else uuid.UUID(str(profile.original_resume_id))
    )


__all__ = ["SqlCandidateProfileRepository"]
