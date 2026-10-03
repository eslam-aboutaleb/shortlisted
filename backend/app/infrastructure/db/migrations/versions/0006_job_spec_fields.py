"""0006 - job spec §12 fields

The `jobs` table was built for the dedup groundwork
(§13): identity, salary projection and full-text
search. The source-agnostic job model (§12) carries
more than those columns held:

- `locations` replaces the single `location_raw`
  string with the ordered list the spec requires,
  so a posting's "Cairo, Egypt" and "Egypt, Cairo"
  are two facts, not one opaque blob.
- `remote_type` replaces the `remote` boolean: a
  bool cannot represent HYBRID, so the tri-state
  (plus UNKNOWN) needs its own column.
- `requirements`, `preferred_requirements` and
  `skills` are the §12 lists; `tags` stays as the
  source's free-form tags.
- `deadline`, `apply_url` and `easy_apply` are the
  application-relevant fields the discovery pipeline
  filters on.
- `raw_source_data` keeps the posting exactly as the
  source delivered it, for auditability (§12).
- `salary_data` stores the full salary value object
  as JSONB so a round trip loses nothing, while the
  existing `salary_*` columns stay as the queryable
  projection for hard salary filters.

The legacy `location_raw` and `remote` columns are
left in place (superseded, no longer written by the
mapper) so the change is additive and reversible.

Revision ID: 0006_job_spec_fields
Revises: 0005_settings_version
Create Date: 2026-10-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_job_spec_fields"
down_revision: str | None = "0005_settings_version"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column(
            "locations",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "jobs",
        sa.Column(
            "remote_type",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'UNKNOWN'"),
        ),
    )
    op.add_column(
        "jobs",
        sa.Column(
            "requirements",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "jobs",
        sa.Column(
            "preferred_requirements",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "jobs",
        sa.Column(
            "skills",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "jobs",
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("jobs", sa.Column("apply_url", sa.Text(), nullable=True))
    op.add_column("jobs", sa.Column("easy_apply", sa.Boolean(), nullable=True))
    op.add_column("jobs", sa.Column("raw_source_data", postgresql.JSONB(), nullable=True))
    op.add_column("jobs", sa.Column("salary_data", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "salary_data")
    op.drop_column("jobs", "raw_source_data")
    op.drop_column("jobs", "easy_apply")
    op.drop_column("jobs", "apply_url")
    op.drop_column("jobs", "deadline")
    op.drop_column("jobs", "skills")
    op.drop_column("jobs", "preferred_requirements")
    op.drop_column("jobs", "requirements")
    op.drop_column("jobs", "remote_type")
    op.drop_column("jobs", "locations")


__all__: Sequence[str] = ("downgrade", "upgrade")
