"""In-memory `Job` store — the unit-test double.

Same semantics as the SQL repository: the dedup key is
`(candidate_id, fingerprint)`, a duplicate `add` is a
`PermanentError`, and `list_by_status` orders by
`(discovered_at, id)` so the cursor means the same thing
in both implementations.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, JobId
from app.domain.common.pagination import Cursor, Page, clamp_page_size
from app.domain.common.text_norm import JobStatus
from app.domain.ports import JobRecord
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository


class InMemoryJobRepository(MemoryRepository):
    """In-memory `Job` store over the shared `MemorySession`."""

    table = "jobs"

    async def compare_and_set_status(
        self,
        job_id: JobId,
        *,
        candidate_id: CandidateId,
        expected: JobStatus,
        status: JobStatus,
    ) -> JobRecord | None:
        current = await self.get(job_id, candidate_id=candidate_id)
        if current is None or current.status is not expected:
            return None
        updated = replace(current, status=status)
        await self._replace(
            {"id": str(current.id), "candidate_id": str(candidate_id)}, _to_row(updated)
        )
        return updated

    async def save_listing_details(self, record: JobRecord) -> JobRecord:
        current = await self.get(record.id, candidate_id=record.candidate_id)
        if current is None:
            raise PermanentError("Job not found")
        updated = replace(
            record,
            status=current.status,
            discovered_at=current.discovered_at,
            id=current.id,
            fingerprint=current.fingerprint,
            source=current.source,
            external_id=current.external_id,
            url=current.url,
            title=current.title,
            company=current.company,
            company_normalized=current.company_normalized,
        )
        await self._replace(
            {"id": str(current.id), "candidate_id": str(current.candidate_id)}, _to_row(updated)
        )
        return updated

    async def get(self, job_id: JobId, *, candidate_id: CandidateId) -> JobRecord | None:
        row = await self._find(id=str(job_id), candidate_id=str(candidate_id))
        return _record_of(row)

    async def get_by_fingerprint(
        self, fingerprint: str, *, candidate_id: CandidateId
    ) -> JobRecord | None:
        row = await self._find(fingerprint=fingerprint, candidate_id=str(candidate_id))
        return _record_of(row)

    async def add(self, record: JobRecord) -> JobRecord:
        """Insert a new job; a duplicate dedup key is rejected.

        Both committed and staged rows are checked: two adds of
        the same fingerprint inside one transaction must not
        both land at commit.
        """
        if await self._find(candidate_id=str(record.candidate_id), fingerprint=record.fingerprint):
            raise _duplicate(record)
        if self._staged(record):
            raise _duplicate(record)
        self._session.stage(self.table, _to_row(record))
        return record

    async def upsert(self, record: JobRecord, *, preserve_status: bool = False) -> JobRecord:
        """Insert or update by fingerprint. Returns the stored record.

        Same identity rule as the SQL repository: a re-discovered
        posting keeps the id it was first stored under, so the
        record handed back is the stored one rather than the
        offered one.
        """
        match = {
            "candidate_id": str(record.candidate_id),
            "fingerprint": record.fingerprint,
        }
        pending = self._session.pending.get(self.table, [])
        for index, row in enumerate(pending):
            if all(row.get(key) == value for key, value in match.items()):
                merged = _stored_as(record, row["record"], preserve_status=preserve_status)
                pending[index] = _to_row(merged)
                return merged
        existing = await self._find(**match)
        if existing is None:
            self._session.stage(self.table, _to_row(record))
            return record
        stored: JobRecord = existing["record"]
        merged = _stored_as(record, stored, preserve_status=preserve_status)
        await self._replace(match, _to_row(merged))
        return merged

    async def list_by_status(
        self,
        *,
        candidate_id: CandidateId,
        status: JobStatus,
        source: str | None = None,
        posted_since: datetime | None = None,
        cursor: Cursor | None = None,
        limit: int = 50,
    ) -> Page[JobRecord]:
        return await self.list_for_candidate(
            candidate_id=candidate_id,
            status=status,
            source=source,
            posted_since=posted_since,
            cursor=cursor,
            limit=limit,
        )

    async def list_for_candidate(
        self,
        *,
        candidate_id: CandidateId,
        status: JobStatus | None = None,
        search: str = "",
        remote_type: str | None = None,
        source: str | None = None,
        posted_since: datetime | None = None,
        cursor: Cursor | None = None,
        limit: int = 50,
    ) -> Page[JobRecord]:
        size = clamp_page_size(limit)
        rows = [
            row
            for row in self._session.committed_rows(self.table)
            if row.get("candidate_id") == str(candidate_id)
            and (status is None or row.get("status") == status.value)
            and (source is None or row.get("source") == source)
            and (
                posted_since is None
                or (row.get("posted_at") is not None and row["posted_at"] >= posted_since)
            )
        ]
        rows.sort(key=lambda row: (row["discovered_at"], row["id"]))
        if cursor is not None:
            rows = [
                row
                for row in rows
                if (row["discovered_at"], row["id"]) > (cursor.created_at, cursor.entity_id)
            ]
        rows = [
            row
            for row in rows
            if (record := _record_of(row)) is not None
            and (not remote_type or record.remote_type == remote_type)
            and (
                not search
                or any(
                    search.casefold() in value.casefold()
                    for value in (record.title, record.company, *record.location)
                )
            )
        ]
        has_more = len(rows) > size
        page = rows[:size]
        next_cursor: str | None = None
        if has_more and page:
            last = page[-1]
            next_cursor = Cursor(created_at=last["discovered_at"], entity_id=last["id"]).encode()
        return Page(
            items=[record for row in page if (record := _record_of(row)) is not None],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    def _staged(self, record: JobRecord) -> bool:
        return any(
            row.get("candidate_id") == str(record.candidate_id)
            and row.get("fingerprint") == record.fingerprint
            for row in self._session.pending.get(self.table, [])
        )


def _to_row(record: JobRecord) -> dict[str, Any]:
    """The index fields plus the record itself, losslessly."""
    return {
        "id": str(record.id),
        "candidate_id": str(record.candidate_id),
        "fingerprint": record.fingerprint,
        "source": record.source,
        "status": record.status.value,
        "posted_at": record.posted_at,
        "discovered_at": record.discovered_at,
        "record": record,
    }


def _stored_as(
    offered: JobRecord, stored: JobRecord, *, preserve_status: bool = False
) -> JobRecord:
    """`offered` re-stamped with the identity the row already carries.

    The mutable columns come from the offered record; `id` and
    `discovered_at` stay the stored row's, which is the same
    rule `apply_record_to_model` applies on the SQL side.
    """
    return replace(
        offered,
        id=stored.id,
        discovered_at=stored.discovered_at,
        status=stored.status if preserve_status else offered.status,
    )


def _record_of(row: dict[str, Any] | None) -> JobRecord | None:
    return None if row is None else row["record"]


def _duplicate(record: JobRecord) -> PermanentError:
    return PermanentError(
        "a job with this fingerprint already exists for the candidate",
        details={
            "candidate_id": str(record.candidate_id),
            "fingerprint": record.fingerprint,
        },
    )


__all__ = ["InMemoryJobRepository"]
