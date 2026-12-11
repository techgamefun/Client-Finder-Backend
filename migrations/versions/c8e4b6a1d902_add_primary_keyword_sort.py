"""add primary keyword sort

Revision ID: c8e4b6a1d902
Revises: f8c3a5d2e791
Create Date: 2026-12-12 01:04:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c8e4b6a1d902"
down_revision: Union[str, Sequence[str], None] = "f8c3a5d2e791"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "website_analytics_indexes",
        sa.Column("primary_keyword", sa.String(length=255), nullable=True),
    )
    op.create_index(
        "ix_website_analytics_indexes_org_primary_keyword",
        "website_analytics_indexes",
        ["organization_id", "primary_keyword"],
    )
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                """
                UPDATE website_analytics_indexes
                SET primary_keyword = LOWER(corpus_words->0->>'word')
                WHERE jsonb_array_length(corpus_words) > 0
                """
            )
        )
    else:
        op.execute(
            sa.text(
                """
                UPDATE website_analytics_indexes
                SET primary_keyword = LOWER(json_extract(corpus_words, '$[0].word'))
                WHERE json_array_length(corpus_words) > 0
                """
            )
        )


def downgrade() -> None:
    op.drop_index(
        "ix_website_analytics_indexes_org_primary_keyword",
        table_name="website_analytics_indexes",
    )
    op.drop_column("website_analytics_indexes", "primary_keyword")
