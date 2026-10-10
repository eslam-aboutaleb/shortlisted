"""0010 - the discovery audit counters the funnel already computed

`DiscoverJobsUseCase` computes two numbers it could not store: the
shortlist it actually kept after the cap, and the postings it kept
because their cross-currency floor could not be evaluated. Both stores
dropped them, so

* a replay recomputed `jobs_discovered - jobs_deduplicated -
  jobs_filtered_out` and reported a shortlist larger than the one the
  run stored on every capped run, and
* `salary_unverified` was invisible — an unwired FX process and an
  enforced one produced the same run row.

Neither column can be derived later, so both are added and backfilled
from the data already present where that is possible:
`jobs_shortlisted` is backfilled with the funnel arithmetic a capped
run used to replay (correct for every uncapped run), and
`salary_unverified` defaults to 0 — a pre-existing row's unchecked
postings cannot be recovered, and a false zero is honest about that.

Idempotent, like the rest of the chain: a database whose schema came
from `Base.metadata.create_all` already carries the columns, because
the ORM declares them, while its `alembic_version` may claim an earlier
revision. Adding them again would fail with "column already exists".

Revision ID: 0010_discovery_audit_counters
Revises: 0009_missing_created_at
Create Date: 2026-10-10
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0010_discovery_audit_counters"
down_revision: str | None = "0009_missing_created_at"
branch_labels: str | None = None
depends_on: str | None = None

#: The counters, as `(column, backfill value)` pairs.
_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("jobs_shortlisted", "0"),
    ("salary_unverified", "0"),
)


def _columns() -> Sequence[str]:
    """The counters already present on `search_runs`."""
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                "select column_name from information_schema.columns "
                "where table_schema = current_schema() and table_name = 'search_runs'"
            )
        )
        .fetchall()
    )
    return tuple(str(row[0]) for row in rows)


def _has(column: str) -> bool:
    return column in _columns()


def upgrade() -> None:
    for column, default in _COLUMNS:
        if _has(column):
            continue
        op.add_column(
            "search_runs",
            sa.Column(column, sa.Integer(), nullable=True),
        )
        # The identifier is interpolated, but it comes from `_COLUMNS`
        # above and never from configuration or a request, so there is
        # nothing to inject.
        statement = f'UPDATE "search_runs" SET "{column}" = {default} WHERE "{column}" IS NULL'  # noqa: S608
        op.execute(sa.text(statement))
        op.alter_column(
            "search_runs",
            column,
            nullable=False,
            server_default=default,
        )
        if column != "jobs_shortlisted":
            continue
        # A run row that predates the column gets the best count its own
        # columns support: the funnel arithmetic a replay used to apply.
        # It over-reports a capped run, which is what that replay
        # reported, and it is exact for every uncapped one. Only rows
        # written before the column existed are touched — the column is
        # brand new in this branch — so a second run of this migration
        # rewrites nothing.
        op.execute(
            sa.text(
                "update search_runs set jobs_shortlisted = greatest("
                "coalesce(jobs_discovered, 0) - coalesce(jobs_deduplicated, 0) "
                "- coalesce(jobs_filtered_out, 0), 0) "
                "where jobs_shortlisted = 0"
            )
        )


def downgrade() -> None:
    for column, _default in reversed(_COLUMNS):
        del _default
        if not _has(column):
            continue
        op.drop_column("search_runs", column)


__all__: Sequence[str] = ("downgrade", "upgrade")
