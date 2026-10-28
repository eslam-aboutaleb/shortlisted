"""Support candidate-scoped activity paging and direct per-job association reads."""

from alembic import op

revision = "0024_application_list_indexes"
down_revision = "0023_ats_journal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_applications_candidate_activity", "applications", ["candidate_id", "updated_at", "id"]
    )
    op.create_index(
        "ix_applications_candidate_job_activity",
        "applications",
        ["candidate_id", "job_id", "updated_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_applications_candidate_job_activity", table_name="applications")
    op.drop_index("ix_applications_candidate_activity", table_name="applications")
