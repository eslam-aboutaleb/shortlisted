"""0034 - the candidate's standing decisions.

One row per approve, skip or exclude-company decision. The unique constraint on
`(candidate_id, kind, subject_key)` makes a repeated decision one row. The host
agent reads these back so it does not offer again what the candidate settled.

Idempotent: a database built from `Base.metadata.create_all` already has the table.

Revision ID: 0034_user_decisions
Revises: 0033_resume_extraction_error
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0034_user_decisions"
down_revision: str | None = "0033_resume_extraction_error"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("user_decisions"):
        return
    op.create_table(
        "user_decisions",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("subject_key", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('approve','skip','exclude_company')", name="ck_user_decisions_kind"
        ),
        sa.UniqueConstraint(
            "candidate_id", "kind", "subject_key", name="uq_user_decisions_candidate_kind_subject"
        ),
    )
    op.create_index("ix_user_decisions_candidate_id", "user_decisions", ["candidate_id"])


def downgrade() -> None:
    op.drop_index("ix_user_decisions_candidate_id", table_name="user_decisions")
    op.drop_table("user_decisions")
