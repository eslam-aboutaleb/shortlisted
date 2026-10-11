"""0011 - user accounts: passwords, per-user candidate ids and sessions

`local_single_user` authenticates by comparing one configured string, which
is enough for a loopback install and nothing else. Accounts mode needs three
things the schema does not have:

* somewhere to keep a password, so `users.password_hash` is added - nullable,
  because a row whose subject is an external identity and which has never had
  a password must stay representable, and such a row cannot authenticate by
  password at all;
* a candidate identity of the account's own, so `users.candidate_id` is added,
  unique and nullable - filled in with the account's own `str(id)` at
  registration, which is why no second id space is introduced and why the
  column is part of no foreign key yet; and
* somewhere to keep issued sessions, so `auth_sessions` is created. It stores
  only the SHA-256 digest of a token, never the token: a dump of this table
  must not hand out live sessions.

Idempotent, like the rest of the chain: a database whose schema came from
`Base.metadata.create_all` already carries the columns and the table, because
the ORM declares them, while its `alembic_version` may claim an earlier
revision. Adding them again would fail with "column already exists".

Revision ID: 0011_user_accounts
Revises: 0010_discovery_audit_counters
Create Date: 2026-10-11
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0011_user_accounts"
down_revision: str | None = "0010_discovery_audit_counters"
branch_labels: str | None = None
depends_on: str | None = None

#: The columns added to `users`, as `(column, type)`. Both nullable: a user row
#: that predates accounts mode has neither a password nor a candidate id, and
#: inventing either for it would be a lie about what the deployment asked for.
_USER_COLUMNS: Final[tuple[tuple[str, sa.types.TypeEngine[object]], ...]] = (
    ("password_hash", sa.Text()),
    ("candidate_id", sa.Text()),
)

_SESSION_TABLE: Final[str] = "auth_sessions"
_USER_TABLE: Final[str] = "users"
_CANDIDATE_CONSTRAINT: Final[str] = "uq_users_candidate_id"


def _columns(table: str) -> Sequence[str]:
    """The columns already present on `table`."""
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                "select column_name from information_schema.columns "
                "where table_schema = current_schema() and table_name = :table"
            ),
            {"table": table},
        )
        .fetchall()
    )
    return tuple(str(row[0]) for row in rows)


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


def _constraints(table: str) -> Sequence[str]:
    """The named constraints already present on `table`."""
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                "select constraint_name from information_schema.table_constraints "
                "where table_schema = current_schema() and table_name = :table"
            ),
            {"table": table},
        )
        .fetchall()
    )
    return tuple(str(row[0]) for row in rows)


def upgrade() -> None:
    present = _columns(_USER_TABLE)
    for column, column_type in _USER_COLUMNS:
        if column in present:
            continue
        op.add_column(_USER_TABLE, sa.Column(column, column_type, nullable=True))
    if _CANDIDATE_CONSTRAINT not in _constraints(_USER_TABLE):
        op.create_unique_constraint(_CANDIDATE_CONSTRAINT, _USER_TABLE, ["candidate_id"])
    if _SESSION_TABLE in _tables():
        return
    op.create_table(
        _SESSION_TABLE,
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
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            [f"{_USER_TABLE}.id"],
            name="fk_auth_sessions_user_id_users",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
    )
    op.create_index(f"ix_{_SESSION_TABLE}_user_id", _SESSION_TABLE, ["user_id"])


def downgrade() -> None:
    if _SESSION_TABLE in _tables():
        op.drop_index(f"ix_{_SESSION_TABLE}_user_id", table_name=_SESSION_TABLE)
        op.drop_table(_SESSION_TABLE)
    if _CANDIDATE_CONSTRAINT in _constraints(_USER_TABLE):
        op.drop_constraint(_CANDIDATE_CONSTRAINT, _USER_TABLE, type_="unique")
    present = _columns(_USER_TABLE)
    for column, _column_type in reversed(_USER_COLUMNS):
        if column not in present:
            continue
        op.drop_column(_USER_TABLE, column)


__all__: Sequence[str] = ("downgrade", "upgrade")
