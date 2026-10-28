"""Persist observed source coverage and retain fetch history across failed runs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0025_source_observations"
down_revision = "0024_application_list_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "search_runs",
        sa.Column(
            "source_health",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("search_runs", "source_health")
