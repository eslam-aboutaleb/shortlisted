"""Bind a cached parsed profile to its exact uploaded CV bytes.

Revision ID: 0037_profile_cv_hash
Revises: 0036_fit_scans
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037_profile_cv_hash"
down_revision: str | None = "0036_fit_scans"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("candidate_profiles")
    }
    if "source_content_hash" not in columns:
        op.add_column(
            "candidate_profiles", sa.Column("source_content_hash", sa.Text(), nullable=True)
        )


def downgrade() -> None:
    op.drop_column("candidate_profiles", "source_content_hash")
