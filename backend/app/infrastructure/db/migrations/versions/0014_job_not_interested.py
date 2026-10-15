"""0014 - the candidate's not-interested decision (plan 41, workstream B)

"Skip" was a browser-side judgement about one view: it lived in the
query cache, disappeared on reload, and told the candidate nothing the
next session could use. The candidate needs a durable decision - "this
posting is not for me" - that their listing and their dashboard
recommendations honour, and that they can undo.

That decision is deliberately *not* a `jobs.status`. Shortlisting is a
statement about the posting's lifecycle and the pipeline can act on it;
a dismissal is a statement about the candidate, and an employer's
posting must be unchanged by it. So it gets a table of its own:

* `job_not_interested` holds one row per `(candidate_id, job_id)`, which
  is unique, so a dismissal recorded twice is one row rather than two;
* `reason` is the candidate's own words, nullable because a reason is
  optional and a blank one is no reason at all;
* `job_id` cascades with the posting, so a deleted posting cannot leave
  an orphaned decision behind;
* the undo is the row's removal, which is what makes restoring a
  posting exact: nothing else about the posting was ever written.

The candidate is in the unique key rather than in a separate table per
candidate, because tenancy is a column everywhere else in this schema.

Idempotent, like the rest of the chain: a database whose schema came
from `Base.metadata.create_all` already carries the table and its
indexes, because the ORM declares them, while its `alembic_version` may
claim an earlier revision. Creating them again would fail with "already
exists".

Revision ID: 0014_job_not_interested
Revises: 0013_dry_run_status
Create Date: 2026-10-15
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0014_job_not_interested"
down_revision: str | None = "0013_dry_run_status"
branch_labels: str | None = None
depends_on: str | None = None

_TABLE: Final[str] = "job_not_interested"
_JOB_TABLE: Final[str] = "jobs"
_UNIQUE: Final[str] = "uq_job_not_interested_candidate_id_job_id"
#: The read indexes, as `(name, column)` pairs. The candidate lookup is
#: the listing's filter; the job lookup is the detail read.
_INDEXES: Final[tuple[tuple[str, str], ...]] = (
    ("ix_job_not_interested_candidate_id", "candidate_id"),
    ("ix_job_not_interested_job_id", "job_id"),
)


def _tables() -> Sequence[str]:
    """The tables already present in the current schema."""
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                "select table_name from information_schema.tables "
                "where table_schema = current_schema()"
            )
        )
        .fetchall()
    )
    return tuple(str(row[0]) for row in rows)


def _indexes() -> Sequence[str]:
    """The indexes already present in the current schema."""
    rows = (
        op.get_bind()
        .execute(sa.text("select indexname from pg_indexes where schemaname = current_schema()"))
        .fetchall()
    )
    return tuple(str(row[0]) for row in rows)


def upgrade() -> None:
    if _TABLE in _tables():
        return
    op.create_table(
        _TABLE,
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("candidate_id", sa.Text(), nullable=False),
        sa.Column("job_id", UUID(as_uuid=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            [f"{_JOB_TABLE}.id"],
            name="fk_job_not_interested_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("candidate_id", "job_id", name=_UNIQUE),
    )
    for index, column in _INDEXES:
        if index not in _indexes():
            op.create_index(index, _TABLE, [column])


def downgrade() -> None:
    if _TABLE not in _tables():
        return
    for index, _column in reversed(_INDEXES):
        if index in _indexes():
            op.drop_index(index, table_name=_TABLE)
    op.drop_table(_TABLE)


__all__: Sequence[str] = ("downgrade", "upgrade")
