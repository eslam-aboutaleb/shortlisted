"""0005 - settings version column for optimistic concurrency

`settings` holds the candidate's search preferences (spec §56),
edited through `PATCH /api/settings`. Concurrent edits must not
silently overwrite each other: the `version` column gives the
update an atomic compare-and-set — the check lives in the UPDATE's
WHERE clause, so a stale write affects zero rows and the API
answers 409 instead of losing the other writer's change.

The never-persisted baseline configuration is version 0; the
column default of 1 is the first saved version.

Revision ID: 0005_settings_version
Revises: 0004_resume_variants
Create Date: 2026-10-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_settings_version"
down_revision: str | None = "0004_resume_variants"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "settings",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("settings", "version")


__all__: Sequence[str] = ("downgrade", "upgrade")
