"""0012 - the discovery overfetch counters

`SearchLimits.overfetch_factor` lets one discovery cycle fetch wider
than the discover cap, so a cycle whose raw fetch was mostly expired or
duplicated postings still has enough left to fill the shortlist. Three
numbers the cycle now computes had nowhere to go:

* `jobs_fetched_raw` - what the sources actually handed back. The
  funnel's own `jobs_discovered` counts normalized postings, and dumping
  the pair side by side is the only way to see a source that answers
  with less than it was asked for.
* `jobs_unique_live` - how many unique, still-live postings survived
  dedup, the salary policy, the hard filters and the liveness probe.
  This is the number the discover quota is measured against, and it is
  not recoverable from any other column: `jobs_discovered` counts
  duplicates and dead postings, and `jobs_shortlisted` is capped.
* `discover_deficit` - how much of the discover cap went unspent, so the
  next cycle may spend it. Bounded by `MAX_DISCOVER` when it is applied,
  so a run that keeps under-delivering widens its own fetch up to the
  hard ceiling and no further.

The deficit is deliberately *not* backfilled from history. A row written
before this migration has no counter to derive one from, and inventing
a carry from the funnel arithmetic would have the next cycle fetch wider
for a shortfall nobody measured. Zero is the honest value: nothing was
recorded, nothing rolls forward.

Idempotent, like the rest of the chain: a database whose schema came
from `Base.metadata.create_all` already carries the columns, because the
ORM declares them, while its `alembic_version` may claim an earlier
revision. Adding them again would fail with "column already exists".

Revision ID: 0012_discovery_overfetch
Revises: 0011_user_accounts
Create Date: 2026-10-11
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0012_discovery_overfetch"
down_revision: str | None = "0011_user_accounts"
branch_labels: str | None = None
depends_on: str | None = None

#: The counters, as `(column, backfill value)` pairs. Every one of them
#: defaults to zero: a pre-existing row recorded none of these numbers,
#: and a false zero is honest about that where a guess would not be.
_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("jobs_fetched_raw", "0"),
    ("jobs_unique_live", "0"),
    ("discover_deficit", "0"),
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


def downgrade() -> None:
    for column, _default in reversed(_COLUMNS):
        del _default
        if not _has(column):
            continue
        op.drop_column("search_runs", column)


__all__: Sequence[str] = ("downgrade", "upgrade")
