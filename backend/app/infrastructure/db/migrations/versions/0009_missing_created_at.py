"""0009 - the created_at the migrations never created

Every model inherits `id` and `created_at` from the `_Base` declarative
mixin in `models.py`. Six tables were created without the
`created_at` column that mixin declares, so the ORM selects a column the
database does not have and any full-entity SELECT against them fails with
`UndefinedColumnError: column <table>.created_at does not exist`:

    fx_rates, llm_call_log, source_compliance_overrides, job_matches,
    application_screenshots, workflow_events

This is the same class of defect as the `_fk(table=...)` calls that broke
`v0002_phase1_schema.py`: a migration and the models disagree, and the
disagreement stays invisible for as long as nothing selects those rows
through the ORM. `job_matches` hid until Plan 06's dashboard had to count
scored jobs, which is the first code to load one.

`nullable=False` with `server_default=now()` matches the mixin, so this
adds the column to existing rows without a backfill pass: the default
supplies the value. `NOT NULL` is applied after the default exists, which
is why the column is added nullable, backfilled, then tightened.

The revision id stays within `varchar(32)`.

Revision ID: 0009_missing_created_at
Revises: 0008_failure_evidence
Create Date: 2026-10-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_missing_created_at"
down_revision: str | None = "0008_failure_evidence"
branch_labels: str | None = None
depends_on: str | None = None

_TABLES = (
    "fx_rates",
    "llm_call_log",
    "source_compliance_overrides",
    "job_matches",
    "application_screenshots",
    "workflow_events",
)


def _has_created_at(table: str) -> bool:
    """Whether this table already carries the column.

    A repair migration has to be safe on a database whose schema came from
    `Base.metadata.create_all` rather than from the migration chain: such a
    database has the column, because the ORM's mixin declares it, while its
    `alembic_version` may still claim to be at an earlier revision. Adding
    it again would fail with "column already exists".
    """
    return (
        op.get_bind()
        .execute(
            sa.text(
                "select 1 from information_schema.columns "
                "where table_schema = current_schema() "
                "and table_name = :table and column_name = 'created_at'"
            ),
            {"table": table},
        )
        .fetchone()
        is not None
    )


def upgrade() -> None:
    for table in _TABLES:
        if _has_created_at(table):
            continue
        op.add_column(
            table,
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )
        # The identifier is interpolated, but it comes from `_TABLES` above and
        # never from configuration or a request, so there is nothing to inject.
        statement = f'UPDATE "{table}" SET created_at = now() WHERE created_at IS NULL'  # noqa: S608
        op.execute(sa.text(statement))
        op.alter_column(
            table,
            "created_at",
            nullable=False,
            server_default=sa.text("now()"),
        )


def downgrade() -> None:
    for table in _TABLES:
        if not _has_created_at(table):
            continue
        op.drop_column(table, "created_at")


__all__: Sequence[str] = ("downgrade", "upgrade")
