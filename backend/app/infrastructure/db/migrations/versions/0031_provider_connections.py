"""Account-scoped provider restrictions, additive to service preferences.

Rollback drops only provider restrictions. Deployment configuration and existing
service preferences remain intact; stop application processes before downgrading.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0031_provider_connections"
down_revision = "0030_mcp_operation_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_connections",
        sa.Column("candidate_id", sa.Text(), primary_key=True),
        sa.Column("service_type", sa.Text(), primary_key=True),
        sa.Column("provider_id", sa.Text(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("allowed_scopes", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.CheckConstraint("revision > 0", name="ck_provider_connection_revision"),
    )


def downgrade() -> None:
    op.drop_table("provider_connections")
