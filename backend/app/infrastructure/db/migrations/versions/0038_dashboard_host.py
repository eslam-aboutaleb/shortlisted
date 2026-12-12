"""Durable dashboard-to-host inbox and session binding."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0038_dashboard_host"
down_revision: str | None = "0037_profile_cv_hash"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dashboard_host_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("event_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("summary", sa.Text()),
        sa.Column("error", sa.Text()),
        sa.UniqueConstraint("candidate_id", "event_key"),
    )
    op.create_index(
        "ix_dashboard_host_events_candidate_id", "dashboard_host_events", ["candidate_id"]
    )
    op.create_index("ix_dashboard_host_events_state", "dashboard_host_events", ["state"])
    op.create_table(
        "dashboard_host_sessions",
        sa.Column("candidate_id", sa.Text(), primary_key=True),
        sa.Column("session_id", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("dashboard_host_events")
    op.drop_table("dashboard_host_sessions")
