"""In-memory career-fact store."""

from __future__ import annotations

from typing import Any

from app.domain.candidate.career import CareerFact, EvidenceKind, FactCategory, FactOrigin
from app.domain.common.ids import CandidateId, FactId, ResumeId
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository


class InMemoryCareerFactRepository(MemoryRepository):
    table = "career_facts"

    async def get(self, fact_id: FactId, *, candidate_id: CandidateId) -> CareerFact | None:
        row = await self._find(id=str(fact_id), candidate_id=str(candidate_id))
        return _to_domain(row) if row else None

    async def add(self, fact: CareerFact) -> CareerFact:
        self._session.stage(self.table, _to_row(fact))
        return fact

    async def add_many(self, facts: list[CareerFact]) -> list[CareerFact]:
        for fact in facts:
            await self.add(fact)
        return facts

    async def list_for_candidate(
        self, *, candidate_id: CandidateId, category: FactCategory | None = None
    ) -> list[CareerFact]:
        match: dict[str, Any] = {"candidate_id": str(candidate_id)}
        if category is not None:
            match["category"] = category.value
        rows = await self._all(**match)
        return [_to_domain(row) for row in rows]

    async def list_approved_references(
        self, *, candidate_id: CandidateId, after: FactId | None, limit: int
    ) -> list[tuple[FactId, FactCategory]]:
        rows = await self._all(candidate_id=str(candidate_id))
        usable = sorted(
            (
                row
                for row in rows
                if row.get("allowed_for_application")
                and row.get("evidence")
                and (after is None or row["id"] > str(after))
            ),
            key=lambda row: row["id"],
        )
        return [(FactId(row["id"]), FactCategory(row["category"])) for row in usable[:limit]]

    async def delete_for_resume(self, *, candidate_id: CandidateId, resume_id: ResumeId) -> int:
        """Replace-on-reupload: facts derived from the old parse are dropped."""
        rows = self._session.committed.get(self.table, [])
        keep = [
            r
            for r in rows
            if not (r["candidate_id"] == str(candidate_id) and r.get("resume_id") == str(resume_id))
        ]
        removed = len(rows) - len(keep)
        self._session.committed[self.table] = keep
        return removed

    async def update(self, fact: CareerFact, *, candidate_id: CandidateId) -> CareerFact | None:
        """Rewrite one fact's candidate-editable columns.

        The stored row keeps its `resume_id`: that column is not a domain
        field but the source of the fact's first CV-text evidence span, so
        losing it would orphan a fact from the CV it came from and make the
        replace-on-reupload delete miss it.

        The row is replaced in place rather than staged, so the write is
        observable to the next read in the same way a committed column is.
        """
        row = await self._find(id=str(fact.id), candidate_id=str(candidate_id))
        if row is None:
            return None
        updated = _to_row(fact)
        updated["resume_id"] = row.get("resume_id")
        await self._replace(
            {"id": str(fact.id), "candidate_id": str(candidate_id)},
            updated,
        )
        return _to_domain(updated)

    async def delete(self, fact_id: FactId, *, candidate_id: CandidateId) -> int:
        """Delete one of the candidate's own facts, and count what went.

        Scoped by the same predicate the reads use, so an id belonging to
        another candidate is simply not in the rows that match.
        """
        rows = self._session.committed.get(self.table, [])
        keep = [
            r
            for r in rows
            if not (r["id"] == str(fact_id) and r["candidate_id"] == str(candidate_id))
        ]
        removed = len(rows) - len(keep)
        self._session.committed[self.table] = keep
        return removed


def _to_row(fact: CareerFact) -> dict[str, Any]:
    return {
        "id": str(fact.id),
        "candidate_id": str(fact.candidate_id),
        "category": fact.category.value,
        "title": fact.title,
        "organization": fact.organization,
        "description": fact.description,
        "started_on": fact.started_on.isoformat() if fact.started_on else None,
        "ended_on": fact.ended_on.isoformat() if fact.ended_on else None,
        "months_duration": fact.months_duration,
        "origin": fact.origin.value,
        "confidence": fact.confidence,
        "is_current": fact.is_current,
        "allowed_for_application": fact.allowed_for_application,
        "evidence": [
            {
                "source_id": span.source_id,
                "source_kind": span.source_kind.value,
                "start": span.start,
                "end": span.end,
                "excerpt": span.excerpt,
                "section": span.section,
            }
            for span in fact.evidence
        ],
        "resume_id": next(
            (span.source_id for span in fact.evidence if span.source_kind is EvidenceKind.CV_TEXT),
            None,
        ),
    }


def _to_domain(row: dict[str, Any]) -> CareerFact:
    from datetime import date

    from app.domain.candidate.career import EvidenceKind, EvidenceSpan

    return CareerFact(
        id=FactId(row["id"]),
        candidate_id=CandidateId(row["candidate_id"]),
        category=FactCategory(row["category"]),
        title=row["title"],
        organization=row.get("organization"),
        description=row.get("description"),
        started_on=date.fromisoformat(row["started_on"]) if row.get("started_on") else None,
        ended_on=date.fromisoformat(row["ended_on"]) if row.get("ended_on") else None,
        months_duration=row.get("months_duration"),
        origin=FactOrigin(row.get("origin", "cv")),
        confidence=row.get("confidence", 1.0),
        is_current=row.get("is_current", False),
        allowed_for_application=row.get("allowed_for_application", True),
        evidence=tuple(
            EvidenceSpan(
                source_id=e["source_id"],
                source_kind=EvidenceKind(e["source_kind"]),
                start=e["start"],
                end=e["end"],
                excerpt=e["excerpt"],
                section=e.get("section"),
            )
            for e in row.get("evidence", [])
        ),
    )
