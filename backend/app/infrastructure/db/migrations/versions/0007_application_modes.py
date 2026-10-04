"""0007 - the four operation modes of spec §43

The `applications.mode` check constraint was written when the
domain knew only two modes:

    mode IN ('PREPARE_ONLY','REVIEW_AND_SUBMIT')

§43 defines four, as a ladder of increasing capability:

- `SEARCH_ONLY` discovers and scores postings. It opens no
  browser and creates no application, so it is a run-level mode;
  a row may still carry it, and the constraint must not lie
  about which values are legal.
- `PREPARE_ONLY` builds a reviewable plan, no browser.
- `FILL_ONLY` drives the form to the review page and stops.
- `REVIEW_AND_SUBMIT` is the only mode that may submit.

The constraint is widened rather than replaced, and the old
constraint is dropped by name first so the change is reversible.

Note on the name: `v0002` created this check as `mode`, and this
migration keeps that name. `models.py` had it as `status`, colliding
with the status check on the same table - the ORM and the migration
disagreed, which `alembic revision --autogenerate` reports as a diff.
The model is corrected here; the database was always `mode`.

Widening this constraint does not widen what may submit. The
submission gate is `assert_mode_allows_submission`, an
allow-list over `OperationMode`, so the two extra modes are
refused at the domain boundary regardless of what a row says.

Revision ID: 0007_application_modes
Revises: 0006_job_spec_fields
Create Date: 2026-10-04
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007_application_modes"
down_revision: str | None = "0006_job_spec_fields"
branch_labels: str | None = None
depends_on: str | None = None

#: The §43 ladder. Kept adjacent to the migration so a reader can
#: see the constraint and the vocabulary it admits side by side.
OPERATION_MODES: Sequence[str] = (
    "SEARCH_ONLY",
    "PREPARE_ONLY",
    "FILL_ONLY",
    "REVIEW_AND_SUBMIT",
)

_PREVIOUS_MODES: Sequence[str] = ("PREPARE_ONLY", "REVIEW_AND_SUBMIT")


def _constraint(modes: Sequence[str]) -> str:
    return "mode IN (" + ",".join(f"'{mode}'" for mode in modes) + ")"


def upgrade() -> None:
    op.drop_constraint("mode", "applications", type_="check")
    op.create_check_constraint(
        "mode",
        "applications",
        _constraint(OPERATION_MODES),
    )


def downgrade() -> None:
    op.drop_constraint("mode", "applications", type_="check")
    op.create_check_constraint(
        "mode",
        "applications",
        _constraint(_PREVIOUS_MODES),
    )


__all__: Sequence[str] = ("OPERATION_MODES", "downgrade", "upgrade")
