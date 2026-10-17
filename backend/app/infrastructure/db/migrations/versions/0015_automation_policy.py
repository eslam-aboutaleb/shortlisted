"""0015 - candidate automation policy (Plan 42)

Revision ID: 0015_automation_policy
Revises: 6e645257c436
Create Date: 2026-10-17
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015_automation_policy"
down_revision: str | None = "6e645257c436"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE: Final[str] = "automation_policies"


def _tables() -> Sequence[str]:
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                "select table_name from information_schema.tables "
                "where table_schema = current_schema()"
            )
        )
        .fetchall()
    )
    return tuple(str(row[0]) for row in rows)


def upgrade() -> None:
    if _TABLE in _tables():
        return

    op.create_table(
        _TABLE,
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("roles", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("locations", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("seniority_levels", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("remote_types", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("source_allowlist", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("excluded_domains", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("excluded_companies", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("min_fit_score", sa.Integer(), server_default="60", nullable=False),
        sa.Column("salary_unknown_policy", sa.Text(), server_default="'ACCEPT'", nullable=False),
        sa.Column("max_apps_per_run", sa.Integer(), server_default="10", nullable=False),
        sa.Column("max_apps_per_day", sa.Integer(), server_default="5", nullable=False),
        sa.Column("max_apps_per_week", sa.Integer(), server_default="20", nullable=False),
        sa.Column("max_apps_per_employer", sa.Integer(), server_default="1", nullable=False),
        sa.Column("schedule", sa.Text(), nullable=True),
        sa.Column("is_recurring_submit", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("policy_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_automation_policies_candidate_id", _TABLE, ["candidate_id"])
    op.create_index(
        "ix_automation_policies_candidate_revoked", _TABLE, ["candidate_id", "revoked_at"]
    )


def downgrade() -> None:
    if _TABLE in _tables():
        op.drop_table(_TABLE)
