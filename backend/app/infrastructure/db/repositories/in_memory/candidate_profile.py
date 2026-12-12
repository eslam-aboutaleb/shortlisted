"""In-memory `CandidateProfile` store. One profile per candidate."""

from __future__ import annotations

from typing import Any

from app.domain.candidate.career import CandidateProfile
from app.domain.common.ids import CandidateId
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository


class InMemoryCandidateProfileRepository(MemoryRepository):
    table = "candidate_profiles"

    async def get(self, candidate_id: CandidateId) -> CandidateProfile | None:
        row = await self._find(candidate_id=str(candidate_id))
        return _to_domain(row) if row else None

    async def upsert(self, profile: CandidateProfile) -> CandidateProfile:
        """Create or replace the single profile for this candidate."""
        row = _to_row(profile)
        self._session.stage(self.table, row)
        return profile

    async def delete(self, candidate_id: CandidateId) -> None:
        rows = self._session.committed.setdefault(self.table, [])
        self._session.committed[self.table] = [
            r for r in rows if r["candidate_id"] != str(candidate_id)
        ]


def _to_row(profile: CandidateProfile) -> dict[str, Any]:
    return {
        "id": None,
        "candidate_id": str(profile.candidate_id),
        "full_name": profile.full_name,
        "email": profile.email,
        "phone": profile.phone,
        "location_city": profile.location_city,
        "location_country": profile.location_country,
        "headline": profile.headline,
        "summary": profile.summary,
        "links": list(profile.links),
        "source_content_hash": profile.source_content_hash,
        "original_resume_id": str(profile.original_resume_id)
        if profile.original_resume_id
        else None,
    }


def _to_domain(row: dict[str, Any] | None) -> CandidateProfile:
    from datetime import UTC, datetime

    assert row is not None
    return CandidateProfile(
        candidate_id=CandidateId(row["candidate_id"]),
        full_name=row["full_name"],
        email=row["email"],
        phone=row.get("phone"),
        location_city=row.get("location_city"),
        location_country=row.get("location_country"),
        headline=row.get("headline"),
        summary=row.get("summary"),
        links=tuple(row.get("links") or ()),
        original_resume_id=row.get("original_resume_id"),
        extracted_at=datetime.now(UTC),
        source_content_hash=row.get("source_content_hash"),
    )
