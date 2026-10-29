"""Safe append-only MCP operation state receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0030_mcp_operation_audit"
down_revision = "0029_mcp_request_windows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_operation_audit",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("operation_id", sa.Text(), nullable=False),
        sa.Column("principal", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_mcp_audit_operation_created", "mcp_operation_audit", ["operation_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_mcp_audit_operation_created", "mcp_operation_audit")
    op.drop_table("mcp_operation_audit")
