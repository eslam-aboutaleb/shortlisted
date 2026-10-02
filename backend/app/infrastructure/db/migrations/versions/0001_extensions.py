"""0001 - extensions

pgvector for hybrid retrieval embeddings; pgcrypto for `gen_random_uuid()`
defaults so an id is never supplied by application code that could get it wrong.

Revision ID: 0001_extensions
Revises:
Create Date: 2026-10-02
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001_extensions"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # IF NOT EXISTS makes this migration idempotent: re-running `upgrade head`
    # on a database that already has them must not fail.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    # Trigram support for fuzzy company/title matching during dedup.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")


def downgrade() -> None:
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
    op.execute("DROP EXTENSION IF EXISTS pgcrypto")
    op.execute("DROP EXTENSION IF EXISTS vector")


__all__: Sequence[str] = ("downgrade", "upgrade")
