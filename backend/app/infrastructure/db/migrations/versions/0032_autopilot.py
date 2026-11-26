"""0032 - the opt-in AUTOPILOT mode and its audit log.

Two changes, one theme:

1. The `applications.mode` check constraint admits `AUTOPILOT`, the
   fifth rung of the ladder. As with `0007`, widening the constraint
   does not widen what may submit: the submission gate is
   `assert_mode_allows_submission`, an allow-list over
   `OperationMode`, and the submission controller applies the stop
   gate, the checklist, the daily cap and the audit log on top.

2. A new append-only `autopilot_events` table: every autonomous run
   leaves a receipt - what was attempted, which job, which mode
   (live or dry-run), what happened, and the verification code when
   a signup needed one. The table has no update path; a receipt is
   written and kept. Mail content is never stored here, only the
   code it carried.

Revision ID: 0032_autopilot
Revises: 0031_provider_connections
Create Date: 2026-11-26
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032_autopilot"
down_revision: str | None = "0031_provider_connections"
branch_labels: str | None = None
depends_on: str | None = None

OPERATION_MODES: Sequence[str] = (
    "SEARCH_ONLY",
    "PREPARE_ONLY",
    "FILL_ONLY",
    "REVIEW_AND_SUBMIT",
    "AUTOPILOT",
)

_PREVIOUS_MODES: Sequence[str] = (
    "SEARCH_ONLY",
    "PREPARE_ONLY",
    "FILL_ONLY",
    "REVIEW_AND_SUBMIT",
)


def _constraint(modes: Sequence[str]) -> str:
    return "mode IN (" + ",".join(f"'{mode}'" for mode in modes) + ")"


def upgrade() -> None:
    op.drop_constraint("mode", "applications", type_="check")
    op.create_check_constraint("mode", "applications", _constraint(OPERATION_MODES))

    op.create_table(
        "autopilot_events",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("application_id", sa.Text(), nullable=True),
        sa.Column("job_id", sa.Text(), nullable=True),
        # One of: run_started, fill_completed, submit_clicked,
        # dry_run_completed, interrupted, refused, failed, submitted,
        # verification_code_used, account_created.
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("dry_run", sa.Boolean(), nullable=False),
        sa.Column("detail", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_autopilot_events_candidate_created",
        "autopilot_events",
        ["candidate_id", "created_at"],
    )
    op.create_index("ix_autopilot_events_application", "autopilot_events", ["application_id"])


def downgrade() -> None:
    op.drop_index("ix_autopilot_events_application", "autopilot_events")
    op.drop_index("ix_autopilot_events_candidate_created", "autopilot_events")
    op.drop_table("autopilot_events")

    op.drop_constraint("mode", "applications", type_="check")
    op.create_check_constraint("mode", "applications", _constraint(_PREVIOUS_MODES))
