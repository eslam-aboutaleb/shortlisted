"""0004 - resume variants and tailoring records

`resumes` gains the variant identity columns (§2.4.1):
`label` is the name the candidate gave a derivation,
`kind` says how a document relates to the upload
(original / variant / tailored, stored as the
`ResumeKind` name), and `parent_resume_id` is the
one-level chain back to the original. Without them a
re-formatted CV cannot be told apart from the upload
it came from, and the selection screen cannot show
the chain.

`resume_versions` gains `operations` (§2.4.8): the
recorded operation list of a tailoring, so a tailored
resume is reconstructable from its row - parent
version, operation list, prompt version and the
validation result that gated it.

Revision ID: 0004_resume_variants
Revises: 0003_career_fact_columns
Create Date: 2026-10-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_resume_variants"
down_revision: str | None = "0003_career_fact_columns"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("resumes", sa.Column("label", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "resumes",
        sa.Column("kind", sa.Text(), nullable=False, server_default="ORIGINAL"),
    )
    op.add_column(
        "resumes",
        sa.Column("parent_resume_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "resume_versions",
        sa.Column("operations", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("resume_versions", "operations")
    op.drop_column("resumes", "parent_resume_id")
    op.drop_column("resumes", "kind")
    op.drop_column("resumes", "label")


__all__: Sequence[str] = ("downgrade", "upgrade")
