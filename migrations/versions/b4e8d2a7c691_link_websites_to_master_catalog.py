"""link tenant website rows to the shared master catalog

Revision ID: b4e8d2a7c691
Revises: a7b3c9d2e615
Create Date: 2026-12-05
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b4e8d2a7c691"
down_revision: Union[str, Sequence[str], None] = "a7b3c9d2e615"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "websites",
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.create_index(
        "ix_websites_master_website_id",
        "websites",
        ["master_website_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_websites_master_website_id", table_name="websites")
    op.drop_column("websites", "master_website_id")
