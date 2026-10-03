"""0003 - career_facts truthfulness columns + profile links

`career_facts` was created without the columns that make a fact
quotable: where it came from (`origin`), how much we trust it
(`confidence`), whether it may appear in an application
(`allowed_for_application`), and the evidence spans that ground it
(`evidence`). Without them a fact cannot be traced back to the CV
text it came from, which is the system's core guarantee (spec §18).

`candidate_profiles` gains `links`, which the domain aggregate has
always carried but the schema never persisted, so a round-trip
silently dropped the candidate's LinkedIn/GitHub URLs.

Revision ID: 0003_career_fact_columns
Revises: 0002_phase1_schema
Create Date: 2026-10-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_career_fact_columns"
down_revision: str | None = "0002_phase1_schema"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "candidate_profiles",
        sa.Column("links", postgresql.ARRAY(sa.Text()), nullable=True),
    )
    op.add_column(
        "career_facts",
        sa.Column("origin", sa.Text(), nullable=False, server_default="cv"),
    )
    op.add_column(
        "career_facts",
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
    )
    op.add_column(
        "career_facts",
        sa.Column(
            "allowed_for_application",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
    )
    op.add_column(
        "career_facts",
        sa.Column("evidence", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("career_facts", "evidence")
    op.drop_column("career_facts", "allowed_for_application")
    op.drop_column("career_facts", "confidence")
    op.drop_column("career_facts", "origin")
    op.drop_column("candidate_profiles", "links")


__all__: Sequence[str] = ("downgrade", "upgrade")
