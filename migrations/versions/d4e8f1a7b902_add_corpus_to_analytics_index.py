"""add corpus read model to website analytics index

Revision ID: d4e8f1a7b902
Revises: c0d8f6a2b741
Create Date: 2026-12-12 00:18:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "d4e8f1a7b902"
down_revision: Union[str, Sequence[str], None] = "c0d8f6a2b741"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "website_analytics_indexes",
        sa.Column(
            "corpus_words",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "website_analytics_indexes",
        sa.Column("corpus_algorithm_version", sa.Integer()),
    )
    op.add_column(
        "website_analytics_indexes",
        sa.Column("corpus_source_crawled_at", sa.DateTime(timezone=True)),
    )
    op.add_column(
        "website_analytics_indexes",
        sa.Column("corpus_computed_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_column("website_analytics_indexes", "corpus_computed_at")
    op.drop_column("website_analytics_indexes", "corpus_source_crawled_at")
    op.drop_column("website_analytics_indexes", "corpus_algorithm_version")
    op.drop_column("website_analytics_indexes", "corpus_words")
