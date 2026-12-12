"""add latest crawl to website analytics index

Revision ID: c3d8e1a4b705
Revises: b8a2c7e1f604
Create Date: 2026-12-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c3d8e1a4b705"
down_revision: Union[str, Sequence[str], None] = "b8a2c7e1f604"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns(
            "website_analytics_indexes"
        )
    }

    if "latest_crawled_at" not in columns:
        op.add_column(
            "website_analytics_indexes",
            sa.Column("latest_crawled_at", sa.DateTime(timezone=True)),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns(
            "website_analytics_indexes"
        )
    }

    if "latest_crawled_at" in columns:
        op.drop_column("website_analytics_indexes", "latest_crawled_at")
