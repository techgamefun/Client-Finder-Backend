"""add B2 object reference for full crawl page data

Revision ID: ca31d8f6b204
Revises: b9c84e7216af
Create Date: 2026-11-30 19:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "ca31d8f6b204"
down_revision: Union[str, Sequence[str], None] = "b9c84e7216af"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "website_crawls",
        sa.Column("page_data_object_key", sa.String(length=1024), nullable=True),
    )
    op.add_column(
        "website_crawls",
        sa.Column("page_data_schema_version", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("website_crawls", "page_data_schema_version")
    op.drop_column("website_crawls", "page_data_object_key")
