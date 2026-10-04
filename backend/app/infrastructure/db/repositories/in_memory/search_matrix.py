"""In-memory search-matrix store — the unit-test double.

Same semantics as the SQL store: "replace" deactivates
the candidate's active rows — committed or staged — and
stages the new entries, so the active set is always the
latest matrix and the history stays readable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.domain.common.ids import CandidateId
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository


class InMemorySearchMatrixStore(MemoryRepository):
    """In-memory `SearchMatrixStore` over the shared `MemorySession`."""

    table = "search_matrix_entries"

    async def replace_matrix(
        self,
        *,
        candidate_id: CandidateId,
        run_key: str,  # noqa: ARG002 - the Protocol signature
        entries: Sequence[Mapping[str, Any]],
    ) -> None:
        """Replace the candidate's active matrix with `entries`."""
        key = str(candidate_id)
        for row in self._active_rows(key):
            row["is_active"] = False
        for entry in entries:
            self._session.stage(self.table, _to_row(key, entry))

    def _active_rows(self, candidate_id: str) -> list[dict[str, Any]]:
        """The candidate's active rows, committed or staged."""
        return [
            row
            for row in self._session.committed_rows(self.table)
            + self._session.pending.get(self.table, [])
            if row.get("candidate_id") == candidate_id and row.get("is_active")
        ]


def _to_row(candidate_id: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    """A matrix entry mapping as a row."""
    return {
        "candidate_id": candidate_id,
        "role_family": str(entry["role_family"]),
        "seniority": str(entry["seniority"]),
        "locations": list(entry.get("locations") or ()),
        "remote_only": bool(entry.get("remote_only", False)),
        "keywords": list(entry.get("keywords") or ()),
        "excluded_companies": list(entry.get("excluded_companies") or ()),
        "min_salary_egp_annual": entry.get("min_salary_egp_annual"),
        "min_salary_usd_annual": entry.get("min_salary_usd_annual"),
        "currency_floor_mode": str(entry.get("currency_floor_mode", "MAX")),
        "is_active": bool(entry.get("is_active", True)),
        "max_applications": entry.get("max_applications"),
    }


__all__ = ["InMemorySearchMatrixStore"]
