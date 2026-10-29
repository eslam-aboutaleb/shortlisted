"""Explicit candidate/issuer/subject/client links for inbound hosted MCP."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0028_mcp_client_grants"
down_revision = "0027_capability_operation_queue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_client_grants",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("issuer", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("scopes", ARRAY(sa.Text()), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("issuer", "subject", "client_id", name="uq_mcp_grant_identity"),
    )
    op.create_index("ix_mcp_client_grants_candidate_id", "mcp_client_grants", ["candidate_id"])


def downgrade() -> None:
    op.drop_index("ix_mcp_client_grants_candidate_id", "mcp_client_grants")
    op.drop_table("mcp_client_grants")
