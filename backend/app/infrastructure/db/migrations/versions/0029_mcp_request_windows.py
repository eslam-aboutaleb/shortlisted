"""Shared hosted MCP request quotas; one row per candidate."""

import sqlalchemy as sa
from alembic import op

revision = "0029_mcp_request_windows"
down_revision = "0028_mcp_client_grants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_request_windows",
        sa.Column("candidate_id", sa.Text(), primary_key=True),
        sa.Column("window", sa.Integer(), nullable=False),
        sa.Column("requests", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("mcp_request_windows")
