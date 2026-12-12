"""add mature content fields

Revision ID: g4c8d2a6f913
Revises: c8e4b6a1d902
Create Date: 2026-12-12 02:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "g4c8d2a6f913"
down_revision: Union[str, Sequence[str], None] = "c8e4b6a1d902"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "websites",
        sa.Column("content_rating", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "websites",
        sa.Column(
            "content_tags",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )
    op.add_column(
        "websites",
        sa.Column(
            "content_classification_manual",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_check_constraint(
        "ck_websites_content_rating_allowed",
        "websites",
        "content_rating IS NULL OR content_rating IN "
        "('ALL_AGES', '13_PLUS', '18_PLUS', 'UNKNOWN')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_websites_content_rating_allowed",
        "websites",
        type_="check",
    )
    op.drop_column("websites", "content_classification_manual")
    op.drop_column("websites", "content_tags")
    op.drop_column("websites", "content_rating")
