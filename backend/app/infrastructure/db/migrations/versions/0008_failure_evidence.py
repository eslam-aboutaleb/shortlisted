"""0008 - the evidence of a failed submission

Spec §44 asks for a failed application to carry what was on screen
when it failed: the screenshot, the DOM, the error. The submission
controller collected all three and then dropped them on the floor -
they ended up in the details of a raised error and nowhere else, so a
row sitting in `FAILED` said nothing about why.

`failure_evidence` is one nullable JSONB column for exactly those
artefacts, mirroring `confirmation_evidence` on the success side: the
evidence for the submission that worked and the evidence for the one
that did not are both candidate data that belongs in the row, not in a
log line. `applications.error` already exists and carries the same
message as plain text; this column does not replace it, it holds what
does not fit in a sentence.

Nullable and additive: every row that exists today keeps working, and
the downgrade is a plain drop.

The revision id is short on purpose: `alembic_version.version_num` is
`varchar(32)`, and a longer id fails at the moment it is stamped -
after the migration itself has already run.

Revision ID: 0008_failure_evidence
Revises: 0007_application_modes
Create Date: 2026-10-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_failure_evidence"
down_revision: str | None = "0007_application_modes"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "applications",
        sa.Column("failure_evidence", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("applications", "failure_evidence")


__all__: Sequence[str] = ("downgrade", "upgrade")
