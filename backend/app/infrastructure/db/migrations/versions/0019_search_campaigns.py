"""Persist candidate-owned search campaign snapshots."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0019_search_campaigns"
down_revision = "0018_connection_ownership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("search_campaigns"):
        return
    op.create_table(
        "search_campaigns",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("preferences", postgresql.JSONB(), nullable=False),
        sa.Column("preferences_version", sa.Text(), nullable=False),
        sa.Column("source_names", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("policy_id", sa.Text()),
        sa.Column("policy_version", sa.Integer()),
        sa.Column("last_run_key", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('ACTIVE','PAUSED','CANCELLED')", name="status"),
    )
    op.create_index("ix_search_campaigns_candidate_id", "search_campaigns", ["candidate_id"])


def downgrade() -> None:
    op.drop_table("search_campaigns")
