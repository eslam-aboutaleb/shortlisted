"""Retain review metadata and selected CV after application preparation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0039_application_plan"
down_revision = "0038_dashboard_host"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("plan_snapshot", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "plan_snapshot")
