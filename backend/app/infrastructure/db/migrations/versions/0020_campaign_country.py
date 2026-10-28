"""Keep the requested eligibility country distinct from listing location filters."""

import sqlalchemy as sa
from alembic import op

revision = "0020_campaign_country"
down_revision = "0019_search_campaigns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("search_campaigns")
    }
    if "eligibility_country" not in columns:
        op.add_column(
            "search_campaigns", sa.Column("eligibility_country", sa.Text(), nullable=True)
        )


def downgrade() -> None:
    op.drop_column("search_campaigns", "eligibility_country")
