"""persist precomputed website analytics per organization

Revision ID: 4d8c2f6a1b39
Revises: f19c2e8a4b70
Create Date: 2026-12-08
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "4d8c2f6a1b39"
down_revision: Union[str, Sequence[str], None] = "f19c2e8a4b70"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "website_analytics_snapshots",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "refresh_requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("organization_id"),
    )
    op.create_index(
        "ix_website_analytics_snapshots_refresh",
        "website_analytics_snapshots",
        ["refresh_requested_at", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_website_analytics_snapshots_refresh",
        table_name="website_analytics_snapshots",
    )
    op.drop_table("website_analytics_snapshots")
