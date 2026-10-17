"""0017 - assistant threads and tool connections (Plan 43 / Issue #2)

Revision ID: 0017_assistant_threads_and_connections
Revises: 0016_batch_runs
Create Date: 2026-10-17
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017_assistant_threads_and_connections"
down_revision: str | None = "0016_batch_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_THREADS_TABLE: Final[str] = "assistant_threads"
_MESSAGES_TABLE: Final[str] = "assistant_messages"
_CONNECTIONS_TABLE: Final[str] = "tool_connections"


def _tables() -> Sequence[str]:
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


def upgrade() -> None:
    tables = _tables()
    if _THREADS_TABLE not in tables:
        op.create_table(
            _THREADS_TABLE,
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("candidate_id", sa.Text(), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("campaign_id", sa.Text(), nullable=True),
            sa.Column("active_application_id", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column(
                "metadata",
                postgresql.JSONB(),
                server_default=sa.text("'{}'::jsonb"),
                nullable=False,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
        op.create_index("ix_assistant_threads_candidate_id", _THREADS_TABLE, ["candidate_id"])

    if _MESSAGES_TABLE not in tables:
        op.create_table(
            _MESSAGES_TABLE,
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("thread_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("role", sa.Text(), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("provenance", sa.Text(), nullable=False),
            sa.Column(
                "attachments",
                postgresql.JSONB(),
                server_default=sa.text("'[]'::jsonb"),
                nullable=False,
            ),
            sa.Column(
                "tool_calls",
                postgresql.JSONB(),
                server_default=sa.text("'[]'::jsonb"),
                nullable=False,
            ),
            sa.Column(
                "metadata",
                postgresql.JSONB(),
                server_default=sa.text("'{}'::jsonb"),
                nullable=False,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
        op.create_index("ix_assistant_messages_thread_id", _MESSAGES_TABLE, ["thread_id"])

    if _CONNECTIONS_TABLE not in tables:
        op.create_table(
            _CONNECTIONS_TABLE,
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column("service_type", sa.Text(), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False),
            sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
            sa.Column("scopes", postgresql.ARRAY(sa.Text()), nullable=False),
            sa.Column(
                "metadata",
                postgresql.JSONB(),
                server_default=sa.text("'{}'::jsonb"),
                nullable=False,
            ),
            sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.UniqueConstraint("service_type", name="uq_tool_connections_service_type"),
        )
        op.create_index("ix_tool_connections_service_type", _CONNECTIONS_TABLE, ["service_type"])


def downgrade() -> None:
    tables = _tables()
    if _CONNECTIONS_TABLE in tables:
        op.drop_table(_CONNECTIONS_TABLE)
    if _MESSAGES_TABLE in tables:
        op.drop_table(_MESSAGES_TABLE)
    if _THREADS_TABLE in tables:
        op.drop_table(_THREADS_TABLE)
