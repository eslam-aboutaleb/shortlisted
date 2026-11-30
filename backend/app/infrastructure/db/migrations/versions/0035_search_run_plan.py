"""0035 - what a discovery cycle searched with

`search_runs` recorded a hash of the preferences and a funnel, and neither
answers the question a candidate actually asks of their own run list: what
did this search look for? The settings that produced a run can be edited
afterwards, and a hash cannot be read back, so a run could not explain
itself even a day later.

`search_plan` holds the dimensions that narrowed the search, in the words
the candidate set: roles, excluded roles, technologies, locations,
workplace types, seniority levels, remote scope, freshness window and the
shortlist cap. It is JSONB rather than columns because it is a record of
one cycle's inputs, read whole and never queried by field.

A row written before this migration reads `{}`, which the API reports as
"not recorded" - never as a run that searched for nothing. No backfill is
attempted: the preferences that produced an old run are gone, and
reconstructing them from the current settings would attribute today's
search to yesterday's run.

Idempotent like the rest of the chain: a database whose schema came from
`Base.metadata.create_all` already carries the column, because the ORM
declares it.

Revision ID: 0035_search_run_plan
Revises: 0034_user_decisions
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035_search_run_plan"
down_revision: str | None = "0034_user_decisions"
branch_labels: str | None = None
depends_on: str | None = None


def _has_column() -> bool:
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
    return "search_plan" in {str(row[0]) for row in rows}


def upgrade() -> None:
    if _has_column():
        return
    op.add_column(
        "search_runs",
        sa.Column("search_plan", sa.dialects.postgresql.JSONB(), nullable=True),
    )
    op.execute(
        sa.text('UPDATE "search_runs" SET "search_plan" = \'{}\' WHERE "search_plan" IS NULL')
    )
    op.alter_column(
        "search_runs",
        "search_plan",
        nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    )


def downgrade() -> None:
    if not _has_column():
        return
    op.drop_column("search_runs", "search_plan")


__all__: Sequence[str] = ("downgrade", "upgrade")
