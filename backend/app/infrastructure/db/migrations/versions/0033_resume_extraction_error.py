"""0033 - the resume row remembers why its extraction failed.

Profile extraction runs on the worker, outside the upload request.
Until now a failed run left no trace the API could serve: the resume
row looked exactly like one whose extraction was still in progress,
and a poll for the profile only learned "not yet" until its own
timeout gave up. Two nullable columns close that gap:

- `extraction_error` - what the failed run said, capped by the worker;
- `extraction_failed_at` - when it failed.

Both are NULL while no failure is known, and a successful extraction
clears them in the same transaction as the facts it produced, so the
record never outlives the failure it describes. No backfill: a row
that pre-dates the columns simply has nothing to say.

Revision ID: 0033_resume_extraction_error
Revises: 0032_autopilot
Create Date: 2026-11-26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0033_resume_extraction_error"
down_revision: str | None = "0032_autopilot"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("resumes", sa.Column("extraction_error", sa.Text(), nullable=True))
    op.add_column(
        "resumes",
        sa.Column("extraction_failed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("resumes", "extraction_failed_at")
    op.drop_column("resumes", "extraction_error")
