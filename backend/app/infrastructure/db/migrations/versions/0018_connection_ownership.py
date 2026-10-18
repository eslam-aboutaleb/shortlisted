"""Scope service connection state to its candidate."""

import sqlalchemy as sa
from alembic import op

revision = "0018_connection_ownership"
down_revision = "0017_threads_connections"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Some supported upgrade fixtures were created from ORM metadata, which
    # already contains the latest column/constraint. Never replace their owners.
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("tool_connections")}
    constraints = {
        constraint["name"] for constraint in inspector.get_unique_constraints("tool_connections")
    }
    if "candidate_id" not in columns:
        op.add_column(
            "tool_connections",
            sa.Column("candidate_id", sa.Text(), nullable=False, server_default="local-candidate"),
        )
    if "uq_tool_connections_service_type" in constraints:
        op.drop_constraint("uq_tool_connections_service_type", "tool_connections", type_="unique")
    if "uq_tool_connections_candidate_service" not in constraints:
        op.create_unique_constraint(
            "uq_tool_connections_candidate_service",
            "tool_connections",
            ["candidate_id", "service_type"],
        )
    op.alter_column("tool_connections", "candidate_id", server_default=None)


def downgrade() -> None:
    # Never merge different candidates' connection state on downgrade.
    other_candidates = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM tool_connections WHERE candidate_id <> 'local-candidate'")
    )
    if other_candidates:
        raise RuntimeError("Cannot downgrade while candidate-scoped connections exist")
    op.drop_constraint("uq_tool_connections_candidate_service", "tool_connections", type_="unique")
    op.create_unique_constraint(
        "uq_tool_connections_service_type", "tool_connections", ["service_type"]
    )
    op.drop_column("tool_connections", "candidate_id")
