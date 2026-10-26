"""Durable model spending reservations and denied-call audit."""

import sqlalchemy as sa
from alembic import op

revision = "0021_llm_budget"
down_revision = "0020_campaign_country"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("llm_call_log", "cost_usd", nullable=True, server_default=None)
    op.create_table(
        "llm_budget_entries",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text()),
        sa.Column("application_id", sa.Text()),
        sa.Column("billing_day", sa.Date(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("price_version", sa.Text()),
        sa.Column("quoted_max", sa.Numeric(30, 16)),
        sa.Column("actual_cost", sa.Numeric(30, 16)),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("candidate_id", "idempotency_key", name="uq_llm_budget_attempt"),
        sa.CheckConstraint(
            "state IN ('RESERVED','CHARGED','UNKNOWN_CHARGE','DENIED')", name="ck_llm_budget_state"
        ),
        sa.CheckConstraint(
            "quoted_max >= 0 AND (actual_cost IS NULL OR actual_cost >= 0)",
            name="ck_llm_budget_nonnegative",
        ),
    )
    op.create_index(
        "ix_llm_budget_candidate_day", "llm_budget_entries", ["candidate_id", "billing_day"]
    )


def downgrade() -> None:
    op.drop_table("llm_budget_entries")
    op.execute("UPDATE llm_call_log SET cost_usd = 0 WHERE cost_usd IS NULL")
    op.alter_column("llm_call_log", "cost_usd", nullable=False)
