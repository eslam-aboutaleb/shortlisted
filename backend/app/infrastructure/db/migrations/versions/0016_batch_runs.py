"""0016 - batch runs and batch items (Plan 42)

Revision ID: 0016_batch_runs
Revises: 0015_automation_policy
Create Date: 2026-10-17
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016_batch_runs"
down_revision: str | None = "0015_automation_policy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUNS_TABLE: Final[str] = "batch_runs"
_ITEMS_TABLE: Final[str] = "batch_run_items"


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
    tables = _tables()
    if _RUNS_TABLE not in tables:
        op.create_table(
            _RUNS_TABLE,
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("candidate_id", sa.Text(), nullable=False),
            sa.Column("policy_id", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("mode", sa.Text(), nullable=False),
            sa.Column("job_ids", postgresql.JSONB(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False),
            sa.Column("total", sa.Integer(), server_default="0", nullable=False),
            sa.Column("succeeded", sa.Integer(), server_default="0", nullable=False),
            sa.Column("failed", sa.Integer(), server_default="0", nullable=False),
            sa.Column("skipped", sa.Integer(), server_default="0", nullable=False),
            sa.Column("uncertain", sa.Integer(), server_default="0", nullable=False),
            sa.Column("idempotency_key", sa.Text(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint(
                "candidate_id", "idempotency_key", name="uq_batch_runs_candidate_id_idempotency_key"
            ),
        )
        op.create_index("ix_batch_runs_candidate_id", _RUNS_TABLE, ["candidate_id"])

    if _ITEMS_TABLE not in tables:
        op.create_table(
            _ITEMS_TABLE,
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("batch_run_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("candidate_id", sa.Text(), nullable=False),
            sa.Column("job_id", sa.Text(), nullable=False),
            sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("status", sa.Text(), nullable=False),
            sa.Column("attempt", sa.Integer(), server_default="0", nullable=False),
            sa.Column("policy_version", sa.Integer(), server_default="1", nullable=False),
            sa.Column("error_detail", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.UniqueConstraint(
                "batch_run_id", "job_id", name="uq_batch_run_items_batch_run_id_job_id"
            ),
        )
        op.create_index("ix_batch_run_items_batch_run_id", _ITEMS_TABLE, ["batch_run_id"])
        op.create_index("ix_batch_run_items_candidate_id", _ITEMS_TABLE, ["candidate_id"])


def downgrade() -> None:
    tables = _tables()
    if _ITEMS_TABLE in tables:
        op.drop_table(_ITEMS_TABLE)
    if _RUNS_TABLE in tables:
        op.drop_table(_RUNS_TABLE)
