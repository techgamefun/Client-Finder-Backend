"""Add platform administrator identity flag.

Revision ID: c8d4a19f6b20
Revises: b4e8d2a7c691
Create Date: 2026-12-05
"""

from alembic import op
import sqlalchemy as sa


revision = "c8d4a19f6b20"
down_revision = "b4e8d2a7c691"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "is_platform_admin",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "is_platform_admin")
