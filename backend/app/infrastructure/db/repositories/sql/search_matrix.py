"""SQL search-matrix store (spec §66).

"Replace" is a soft swap: the candidate's currently
active rows are deactivated, not deleted, so a re-run
keeps the matrix's history — the
`ix_search_matrix_entries_candidate_id_is_active` index
exists to read exactly the active set. The port's
`run_key` is accepted for signature parity but not
persisted: the `search_matrix_entries` table has no
`run_key` column, and the matrix is scoped by
`candidate_id` alone.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.ids import CandidateId
from app.infrastructure.db.models import (
    SearchMatrixEntry as SearchMatrixEntryModel,
)


class SqlSearchMatrixStore:
    """Postgres-backed `SearchMatrixStore` port."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace_matrix(
        self,
        *,
        candidate_id: CandidateId,
        run_key: str,  # noqa: ARG002 - the Protocol signature
        entries: Sequence[Mapping[str, Any]],
    ) -> None:
        """Replace the candidate's active matrix with `entries`."""
        key = str(candidate_id)
        rows = (
            (
                await self._session.execute(
                    select(SearchMatrixEntryModel).where(
                        SearchMatrixEntryModel.candidate_id == key,
                        SearchMatrixEntryModel.is_active.is_(True),
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            row.is_active = False
        for entry in entries:
            self._session.add(_to_model(key, entry))
        # The flush is here, not at commit, so the swap is
        # visible to the rest of the transaction and a
        # constraint violation surfaces at the boundary.
        await self._session.flush()


def _to_model(candidate_id: str, entry: Mapping[str, Any]) -> SearchMatrixEntryModel:
    """A matrix entry mapping as a row."""
    return SearchMatrixEntryModel(
        candidate_id=candidate_id,
        role_family=str(entry["role_family"]),
        seniority=str(entry["seniority"]),
        locations=list(entry.get("locations") or ()),
        remote_only=bool(entry.get("remote_only", False)),
        keywords=list(entry.get("keywords") or ()),
        excluded_companies=list(entry.get("excluded_companies") or ()),
        min_salary_egp_annual=_amount(entry.get("min_salary_egp_annual")),
        min_salary_usd_annual=_amount(entry.get("min_salary_usd_annual")),
        currency_floor_mode=str(entry.get("currency_floor_mode", "MAX")),
        is_active=bool(entry.get("is_active", True)),
        max_applications=entry.get("max_applications"),
    )


def _amount(value: Any) -> Decimal | None:
    """The numeric floor amount, or `None`."""
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value))


__all__ = ["SqlSearchMatrixStore"]
