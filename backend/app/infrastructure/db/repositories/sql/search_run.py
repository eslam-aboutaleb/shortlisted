"""SQL search-run store (spec §14).

`run_key` carries a global unique constraint
(`uq_search_runs_run_key`), which is stricter than the
port's per-candidate wording: a re-run with an existing
key is a replay, whatever the candidate. The flush is
here, not at commit, so a duplicate surfaces at the
store boundary as a `PermanentError` instead of
poisoning the commit.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.infrastructure.db.models import SearchRun as SearchRunModel


class SqlSearchRunStore:
    """Postgres-backed `SearchRunStore` port."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_run(
        self, *, candidate_id: CandidateId, run_key: str
    ) -> Mapping[str, Any] | None:
        """The stored row for `run_key`, or `None`."""
        row = (
            await self._session.execute(
                select(SearchRunModel).where(
                    SearchRunModel.candidate_id == str(candidate_id),
                    SearchRunModel.run_key == run_key,
                )
            )
        ).scalar_one_or_none()
        return _to_mapping(row) if row is not None else None

    async def insert_run(self, *, run: Mapping[str, Any]) -> None:
        """Insert one run row; a duplicate `run_key` is rejected."""
        try:
            self._session.add(_to_model(run))
            await self._session.flush()
        except IntegrityError as exc:
            raise PermanentError(
                "a search run with this run_key already exists",
                details={"run_key": str(run["run_key"])},
            ) from exc


def _to_model(run: Mapping[str, Any]) -> SearchRunModel:
    """A run mapping as a row, with the schema's defaults applied."""
    return SearchRunModel(
        candidate_id=str(run["candidate_id"]),
        run_key=str(run["run_key"]),
        preferences_hash=str(run["preferences_hash"]),
        window_start=run["window_start"],
        window_end=run["window_end"],
        status=str(run.get("status", "RUNNING")),
        jobs_discovered=int(run.get("jobs_discovered", 0)),
        jobs_deduplicated=int(run.get("jobs_deduplicated", 0)),
        jobs_filtered_out=int(run.get("jobs_filtered_out", 0)),
        error=run.get("error"),
        # The audit counters the funnel computes and a replay reads back:
        # `jobs_shortlisted` is the cap the live run applied (the funnel
        # arithmetic cannot recover a capped count) and
        # `salary_unverified` counts the postings kept because their
        # cross-currency floor could not be evaluated.
        jobs_shortlisted=int(run.get("jobs_shortlisted", 0)),
        salary_unverified=int(run.get("salary_unverified", 0)),
    )


def _to_mapping(row: SearchRunModel) -> dict[str, Any]:
    """A row as the mapping the port returns."""
    return {
        "candidate_id": row.candidate_id,
        "run_key": row.run_key,
        "preferences_hash": row.preferences_hash,
        "window_start": row.window_start,
        "window_end": row.window_end,
        "status": row.status,
        "jobs_discovered": row.jobs_discovered,
        "jobs_deduplicated": row.jobs_deduplicated,
        "jobs_filtered_out": row.jobs_filtered_out,
        "error": row.error,
        "jobs_shortlisted": row.jobs_shortlisted,
        "salary_unverified": row.salary_unverified,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


__all__ = ["SqlSearchRunStore"]
