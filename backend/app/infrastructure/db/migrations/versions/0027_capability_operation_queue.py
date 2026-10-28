"""Store queued operation commands atomically with identity and lease claims."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0027_capability_operation_queue"
down_revision = "0026_capability_operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "capability_operations",
        sa.Column(
            "arguments",
            JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "capability_operations", sa.Column("lease_expires_at", sa.DateTime(timezone=True))
    )

    op.create_index(
        "ix_capability_operations_state_created_id",
        "capability_operations",
        ["state", "created_at", "id"],
    )
    op.create_index(
        "ix_capability_operations_state_lease",
        "capability_operations",
        ["state", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_capability_operations_state_lease", "capability_operations")
    op.drop_index("ix_capability_operations_state_created_id", "capability_operations")
    op.drop_column("capability_operations", "lease_expires_at")
    op.drop_column("capability_operations", "arguments")
