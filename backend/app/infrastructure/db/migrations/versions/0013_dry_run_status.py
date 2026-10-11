"""application dry run status (plan 30).

`ApplicationStatus.DRY_RUN_COMPLETED` is where an opt-in dry run comes to
rest: the form is filled, the review page is screenshotted, and the vendor's
submit control is never clicked. The `applications.status` check constraint
carries the whole vocabulary by design - the database must refuse a bad
status even if a caller bypasses the domain layer - so widening the domain
enum means widening this constraint here rather than by editing a revision
that has already been applied somewhere.

The downgrade refuses while any row still reads `DRY_RUN_COMPLETED`:
narrowing the admitted values underneath a live row would leave a status the
table no longer agrees with, and the next write to that row - a retry, an
expiry, anything - would fail on a constraint nobody asked it to satisfy.
Such an application is one the candidate has already reviewed: `/retry`
returns it to `DISCOVERED`, and then this revision can be rolled back.

Idempotent like the rest of the chain: a database whose schema came from
`Base.metadata.create_all` already carries the widened constraint, because
the model declares it, and dropping and recreating it leaves it exactly as
it was.

Revision ID: 0013_dry_run_status
Revises: 0012_discovery_overfetch
Create Date: 2026-10-11
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import sqlalchemy as sa
from alembic import op

from app.infrastructure.db.migrations.versions.v0002_phase1_schema import APPLICATION_STATUSES

#: The status this revision adds to the admitted vocabulary.
ADDED_STATUS: str = "DRY_RUN_COMPLETED"

#: The revision this one is applied on top of.
revision: str = "0013_dry_run_status"
down_revision: str | Sequence[str] | None = "0012_discovery_overfetch"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _status_constraint(statuses: Iterable[str]) -> str:
    """The `applications.status` check over `statuses`.

    Written out rather than reflected from `Base.metadata`, because a
    migration's DDL is a statement about what the constraint *is* - not a
    snapshot of whatever the model happens to declare on the day it runs.
    """
    return f"status IN ({', '.join(repr(status) for status in statuses)})"


def upgrade() -> None:
    """Admit `DRY_RUN_COMPLETED` in `applications.status`.

    A check constraint is not editable in Postgres, so widening it is
    replacing it. The constraint's name is the one the model declares - the
    shared `ck_%(table_name)s_%(constraint_name)s` convention resolves
    `status` against `applications` - so the replacement is
    indistinguishable from the original, which is what keeps the schema
    test's name assertion and `alembic revision --autogenerate` both quiet.
    """
    assert ADDED_STATUS in APPLICATION_STATUSES, "the domain no longer declares the added status"
    op.drop_constraint("status", "applications", type_="check")
    op.create_check_constraint("status", "applications", _status_constraint(APPLICATION_STATUSES))


def downgrade() -> None:
    """Back to the vocabulary without `DRY_RUN_COMPLETED`, if no row uses it."""
    rows = op.get_bind().execute(
        sa.text("SELECT count(*) FROM applications WHERE status = :status").bindparams(
            status=ADDED_STATUS
        )
    )
    abandoned = int(rows.scalar_one())
    if abandoned:
        raise RuntimeError(
            f"{abandoned} application(s) still read {ADDED_STATUS}; "
            "retry or skip them before rolling this revision back"
        )
    op.drop_constraint("status", "applications", type_="check")
    op.create_check_constraint(
        "status",
        "applications",
        _status_constraint(status for status in APPLICATION_STATUSES if status != ADDED_STATUS),
    )
