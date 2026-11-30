"""In-memory search-run store — the unit-test double.

Same semantics as the SQL store: `run_key` is unique
globally (the SQL constraint is not per-candidate), and
`find_run` is scoped to the candidate, so a key owned by
another candidate is invisible to `find_run` but still
rejected by `insert_run`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository


class InMemorySearchRunStore(MemoryRepository):
    """In-memory `SearchRunStore` over the shared `MemorySession`."""

    table = "search_runs"

    async def find_run(
        self, *, candidate_id: CandidateId, run_key: str
    ) -> Mapping[str, Any] | None:
        """The stored row for `run_key`, or `None`."""
        return await self._find(candidate_id=str(candidate_id), run_key=run_key)

    async def find_last_run(self, *, candidate_id: CandidateId) -> Mapping[str, Any] | None:
        """The candidate's most recent run row, or `None`.

        What the discovery carry reads: the previous cycle's deficit.
        Newest `window_end` first, one row, and only this candidate's.
        """
        mine = await self._all(candidate_id=str(candidate_id))
        if not mine:
            return None
        return max(mine, key=lambda row: row["window_end"])

    async def insert_run(self, *, run: Mapping[str, Any]) -> None:
        """Insert one run row; a duplicate `run_key` is rejected.

        Both committed and staged rows are checked, so two
        inserts of the same key inside one transaction cannot
        both land at commit.
        """
        key = str(run["run_key"])
        if self._exists(run_key=key):
            raise _duplicate(key)
        self._session.stage(self.table, _to_row(run))

    def _exists(self, *, run_key: str) -> bool:
        return any(
            row.get("run_key") == run_key
            for row in self._session.committed_rows(self.table)
            + self._session.pending.get(self.table, [])
        )


def _to_row(run: Mapping[str, Any]) -> dict[str, Any]:
    """The run mapping as a row, with the schema's defaults applied."""
    return {
        "candidate_id": str(run["candidate_id"]),
        "run_key": str(run["run_key"]),
        "preferences_hash": str(run["preferences_hash"]),
        "window_start": run["window_start"],
        "window_end": run["window_end"],
        "status": run.get("status", "RUNNING"),
        "jobs_discovered": run.get("jobs_discovered", 0),
        "jobs_deduplicated": run.get("jobs_deduplicated", 0),
        "jobs_filtered_out": run.get("jobs_filtered_out", 0),
        "error": run.get("error"),
        # The audit counters the funnel computes and a replay reads back.
        # `jobs_shortlisted` is the cap the live run applied — the funnel
        # arithmetic cannot recover a capped count — and
        # `salary_unverified` counts the postings kept because their
        # cross-currency floor could not be evaluated.
        "jobs_shortlisted": run.get("jobs_shortlisted", 0),
        "salary_unverified": run.get("salary_unverified", 0),
        "jobs_fetched_raw": run.get("jobs_fetched_raw", 0),
        "jobs_unique_live": run.get("jobs_unique_live", 0),
        "discover_deficit": run.get("discover_deficit", 0),
        "search_plan": dict(run.get("search_plan") or {}),
    }


def _duplicate(run_key: str) -> PermanentError:
    return PermanentError(
        "a search run with this run_key already exists",
        details={"run_key": run_key},
    )


__all__ = ["InMemorySearchRunStore"]
