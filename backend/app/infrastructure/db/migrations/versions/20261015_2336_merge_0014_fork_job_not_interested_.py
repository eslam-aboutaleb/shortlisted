"""merge 0014 fork: job_not_interested + unmatched_questions

Revision ID: 6e645257c436
Revises: 0014_unmatched_questions, 0014_job_not_interested
Create Date: 2026-10-15 23:36:10.988352
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "6e645257c436"
down_revision: str | Sequence[str] | None = (
    "0014_unmatched_questions",
    "0014_job_not_interested",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
