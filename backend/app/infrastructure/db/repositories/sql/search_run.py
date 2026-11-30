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

    async def find_last_run(self, *, candidate_id: CandidateId) -> Mapping[str, Any] | None:
        """The candidate's most recent run row, or `None`.

        What the discovery carry reads: the previous cycle's deficit.
        Ordered by `window_end` descending and bounded to one row, so
        the query is O(1) however many cycles have run.
        """
        row = (
            await self._session.execute(
                select(SearchRunModel)
                .where(SearchRunModel.candidate_id == str(candidate_id))
                .order_by(SearchRunModel.window_end.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return _to_mapping(row) if row is not None else None

    async def insert_run(self, *, run: Mapping[str, Any]) -> None:
        """Insert one run row; a duplicate `run_key` is rejected.

        Only the run key's own refusal is named as one. The flush
        writes every change the surrounding transaction staged, so
        an integrity failure here can belong to any of them; calling
        a foreign-key violation "a duplicate run key" sends a reader
        looking for the wrong thing.
        """
        try:
            self._session.add(_to_model(run))
            await self._session.flush()
        except IntegrityError as exc:
            raise PermanentError(
                "the discovery cycle could not be recorded",
                details=_integrity_details(exc, run_key=str(run["run_key"])),
            ) from exc


#: The constraint that makes `run_key` unique, and the only integrity
#: failure this store owns.
RUN_KEY_CONSTRAINT = "uq_search_runs_run_key"


def _integrity_details(exc: IntegrityError, *, run_key: str) -> dict[str, Any]:
    """What refused the write: the run key, or whatever else it was.

    A duplicate `run_key` is the documented replay and keeps the
    message the port promises. Anything else — a foreign key from a
    row this cycle staged, say — is reported as itself so the run
    row carries the constraint that actually refused it.
    """
    original = getattr(exc, "orig", None)
    constraint = getattr(original, "constraint_name", None) or getattr(
        getattr(original, "diag", None), "constraint_name", None
    )
    if constraint == RUN_KEY_CONSTRAINT:
        return {
            "run_key": run_key,
            "reason": "duplicate_run_key",
            "constraint": constraint,
        }
    return {
        "run_key": run_key,
        "reason": "integrity_violation",
        "constraint": str(constraint) if constraint else type(original).__name__,
    }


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
        source_health=dict(run.get("source_health") or {}),
        search_plan=dict(run.get("search_plan") or {}),
        jobs_fetched_raw=int(run.get("jobs_fetched_raw", 0)),
        jobs_unique_live=int(run.get("jobs_unique_live", 0)),
        discover_deficit=int(run.get("discover_deficit", 0)),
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
        "source_health": row.source_health,
        "search_plan": row.search_plan,
        "jobs_fetched_raw": row.jobs_fetched_raw,
        "jobs_unique_live": row.jobs_unique_live,
        "discover_deficit": row.discover_deficit,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


__all__ = ["SqlSearchRunStore"]
