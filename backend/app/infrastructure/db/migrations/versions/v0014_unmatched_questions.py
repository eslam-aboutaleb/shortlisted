"""0014 - the unanswered-question triage queue (plan 27)

Two changes, both of them about the failure→improvement loop the
triage queue closes.

**`unmatched_questions`.** One row per question the answer pipeline
could not match, deduplicated by `(candidate_id,
normalized_question)` through a unique constraint. The constraint
is the dedupe: two runs asking "Years of Python?" at the same time
must still produce one row, and only the database can promise that.
`question_text` holds an AES-256-GCM envelope sealed by the
repository, because the question a vendor asked is candidate data;
`normalized_question` is the plaintext canonical form the
constraint matches on, which is a dedupe key rather than the
question itself.

There is no foreign key to `applications`, deliberately: the
question outlives the application that first asked it, and a
cascade would delete the lesson the day the application was
cleaned up. `application_id` records the first one that asked.

**Four columns on `answer_bank`.** The `BankedAnswer` domain
carries an approval, question variants, the employer an answer was
written for and the evidence it was grounded in, and the table had
no columns for any of them - so a banked answer read back through
a repository was a different object from the one written into it.
The answer-bank API (plan 27's real router) serves exactly those
fields, and a contract the storage cannot represent is a contract
the storage would silently narrow. All four are additive with safe
defaults: an existing row is simply an unapproved, company-less,
variant-free answer with no recorded evidence, which is the
honest reading of a row that predates the columns.

Idempotent, like the rest of the chain: a database whose schema
came from `Base.metadata.create_all` already carries the table and
the columns, because the ORM declares them, while its
`alembic_version` may claim an earlier revision.

Revision ID: 0014_unmatched_questions
Revises: 0013_dry_run_status
Create Date: 2026-10-11
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

#: The FieldKind vocabulary, duplicated on purpose: the database must
#: reject a bad field type even if a caller bypasses the domain layer.
#: The integration test asserts this tuple equals the domain enum.
UNMATCHED_QUESTION_FIELD_TYPES: Final[tuple[str, ...]] = (
    "TEXT",
    "EMAIL",
    "PHONE",
    "TEXTAREA",
    "SELECT",
    "MULTISELECT",
    "CHECKBOX",
    "RADIO",
    "FILE",
    "DATE",
    "URL",
    "UNKNOWN",
)

#: The QuestionCategory vocabulary, duplicated for the same reason.
UNMATCHED_QUESTION_CATEGORIES: Final[tuple[str, ...]] = (
    "personal",
    "education",
    "technical",
    "numeric",
    "yes_no",
    "open_ended",
    "salary",
    "work_authorization",
    "sponsorship",
    "relocation",
    "remote",
    "eeo",
    "legal",
    "unknown",
)

#: The columns this revision adds to `answer_bank`, as
#: `(column, DDL)` pairs, applied in order and dropped in reverse.
_ANSWER_BANK_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("approved_at", "timestamptz"),
    ("variants", "text[] NOT NULL DEFAULT '{}'"),
    ("company", "text"),
    ("evidence_ids", "text[] NOT NULL DEFAULT '{}'"),
)

revision: str = "0014_unmatched_questions"
down_revision: str | None = "0013_dry_run_status"
branch_labels: str | None = None
depends_on: str | None = None


def _exists(kind: str, name: str) -> bool:
    """Whether a table (or an `answer_bank` column) is already there.

    The guard that makes the revision idempotent, the same way 0012
    guards its counters: a schema built by `create_all` already has
    the table and the columns, and adding them again would fail.
    """
    if kind == "table":
        statement = (
            "select table_name from information_schema.tables "
            "where table_schema = current_schema() and table_name = :name"
        )
    else:
        statement = (
            "select column_name from information_schema.columns "
            "where table_schema = current_schema() and table_name = 'answer_bank' "
            "and column_name = :name"
        )
    rows = op.get_bind().execute(sa.text(statement), {"name": name}).fetchall()
    return bool(rows)


def upgrade() -> None:
    """Create the triage queue, and widen `answer_bank` to its domain shape."""
    if not _exists("table", "unmatched_questions"):
        op.create_table(
            "unmatched_questions",
            sa.Column(
                "id",
                UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.Column("candidate_id", sa.Text(), nullable=False),
            sa.Column("application_id", UUID(as_uuid=True), nullable=False),
            # The envelope, never the question: the repository seals and
            # opens this column, and nothing above it sees plaintext.
            sa.Column("question_text", sa.Text(), nullable=False),
            # The plaintext dedupe key: a canonical form, not the question.
            sa.Column("normalized_question", sa.Text(), nullable=False),
            sa.Column("field_type", sa.Text(), nullable=False, server_default=sa.text("'UNKNOWN'")),
            sa.Column("category", sa.Text(), nullable=False, server_default=sa.text("'unknown'")),
            sa.Column("banked_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint(
                "candidate_id",
                "normalized_question",
                name="uq_unmatched_questions_candidate_id_normalized_question",
            ),
            sa.CheckConstraint(
                "field_type IN ("
                + ",".join(f"'{f}'" for f in UNMATCHED_QUESTION_FIELD_TYPES)
                + ")",
                name="field_type",
            ),
            sa.CheckConstraint(
                "category IN (" + ",".join(f"'{c}'" for c in UNMATCHED_QUESTION_CATEGORIES) + ")",
                name="category",
            ),
        )
        op.create_index(
            "ix_unmatched_questions_candidate_id", "unmatched_questions", ["candidate_id"]
        )
        op.create_index(
            "ix_unmatched_questions_banked_at", "unmatched_questions", ["candidate_id", "banked_at"]
        )
    for column, ddl in _ANSWER_BANK_COLUMNS:
        if _exists("column", column):
            continue
        # The identifier comes from `_ANSWER_BANK_COLUMNS` above and never
        # from configuration or a request, so there is nothing to inject.
        statement = f'ALTER TABLE "answer_bank" ADD COLUMN "{column}" {ddl}'
        op.execute(sa.text(statement))


def downgrade() -> None:
    """Drop the widened columns and the queue, newest column first."""
    for column, _ddl in reversed(_ANSWER_BANK_COLUMNS):
        if not _exists("column", column):
            continue
        op.drop_column("answer_bank", column)
    if _exists("table", "unmatched_questions"):
        op.drop_index("ix_unmatched_questions_banked_at", table_name="unmatched_questions")
        op.drop_index("ix_unmatched_questions_candidate_id", table_name="unmatched_questions")
        op.drop_table("unmatched_questions")


__all__: Sequence[str] = (
    "UNMATCHED_QUESTION_CATEGORIES",
    "UNMATCHED_QUESTION_FIELD_TYPES",
    "downgrade",
    "revision",
    "upgrade",
)
