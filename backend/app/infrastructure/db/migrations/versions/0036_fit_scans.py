"""0036 - the candidate's explicit scan requests

Recommendations come from a judgement. Without a model key the judgement is
the host agent's, and the host agent only looks when the candidate asks: the
dashboard's "Start scan" or the `/recommend` command. This table is that ask,
so the dashboard can say "waiting for the host agent" rather than showing an
empty list that reads like a failure.

`ANSWERED` means at least one batch came back; it is not "finished", because a
candidate with hundreds of unjudged postings may run several batches and a row
that claimed completeness would be guessing.

Idempotent like the rest of the chain: a database whose schema came from
`Base.metadata.create_all` already carries the table.

Revision ID: 0036_fit_scans
Revises: 0035_search_run_plan
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0036_fit_scans"
down_revision: str | None = "0035_search_run_plan"
branch_labels: str | None = None
depends_on: str | None = None


def _exists() -> bool:
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                "select table_name from information_schema.tables "
                "where table_schema = current_schema() and table_name = 'fit_scans'"
            )
        )
        .fetchall()
    )
    return bool(rows)


def upgrade() -> None:
    if _exists():
        return
    op.create_table(
        "fit_scans",
        sa.Column(
            "id",
            sa.Uuid(),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="REQUESTED"),
        sa.Column("jobs_requested", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("jobs_reviewed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('REQUESTED','ANSWERED','CANCELLED')", name="fit_scans_status"
        ),
    )
    op.create_index(
        "ix_fit_scans_candidate_id_requested_at",
        "fit_scans",
        ["candidate_id", "requested_at"],
    )


def downgrade() -> None:
    if not _exists():
        return
    op.drop_index("ix_fit_scans_candidate_id_requested_at", table_name="fit_scans")
    op.drop_table("fit_scans")


__all__: Sequence[str] = ("downgrade", "upgrade")
