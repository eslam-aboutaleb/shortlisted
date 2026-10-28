"""Persist accepted capability operation identities and revision-safe cancellation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0026_capability_operations"
down_revision = "0025_source_observations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "capability_operations",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("principal", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("result", JSONB()),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.CheckConstraint("revision >= 0", name="revision_nonnegative"),
        sa.CheckConstraint(
            "state IN ('queued','running','needs_user_action','ready_for_review',"
            "'succeeded','failed','cancelled','uncertain')",
            name="valid_state",
        ),
    )
    op.create_index(
        "ix_capability_operations_principal_created_at",
        "capability_operations",
        ["principal", "created_at"],
    )
    op.create_table(
        "capability_operation_keys",
        sa.Column("principal", sa.Text(), primary_key=True),
        sa.Column("tool", sa.Text(), primary_key=True),
        sa.Column("idempotency_key", sa.Text(), primary_key=True),
        sa.Column("operation_id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["operation_id"], ["capability_operations.id"]),
    )


def downgrade() -> None:
    op.drop_table("capability_operation_keys")
    op.drop_index("ix_capability_operations_principal_created_at", "capability_operations")
    op.drop_table("capability_operations")
