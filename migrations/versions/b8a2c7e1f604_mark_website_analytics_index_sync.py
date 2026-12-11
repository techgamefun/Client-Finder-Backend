"""mark website analytics index synchronization

Revision ID: b8a2c7e1f604
Revises: ad7d5f0b2c91
Create Date: 2026-12-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b8a2c7e1f604"
down_revision: Union[str, Sequence[str], None] = "ad7d5f0b2c91"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "website_analytics_indexes",
        sa.Column("synced_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_column("website_analytics_indexes", "synced_at")
